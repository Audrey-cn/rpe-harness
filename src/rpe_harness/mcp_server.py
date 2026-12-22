"""Zero-dependency Model Context Protocol (MCP) JSON-RPC 2.0 server over stdio.

Security boundary:
- Only model-safe read/proposal tools are exposed (`rpe_capabilities`,
  `rpe_start_task`, `rpe_show_task`, `rpe_reconcile_task`).
- Privileged state transitions (`confirm`, `execute`, `cancel`, `handoff`) are
  deliberately NOT exposed to MCP clients. Approval must happen out-of-band in
  the trusted host (CLI, HTTP UI, or host approval callback).
- Trusted `owner`, `session_id`, and `workspace` are bound from server startup
  configuration and cannot be overridden by model tool arguments.
"""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, BinaryIO, TextIO

from . import __version__
from .host_api import HostAPI
from .intent import _bounded, _path as _execution_path
from .json_limits import check_json_nesting
from .proposal import _rows as _review_rows
from .proposal_scope import matches_scope, natural_request, natural_tool, validate_scope
from .runtime import default_db_path

PROTOCOL_VERSION = '2024-11-05'
MAX_STDIN_LINE_BYTES = 1024 * 1024

_TOOLS: list[dict[str, Any]] = [
    {
        'name': 'rpe_capabilities',
        'description': (
            'Inspect RPE-Harness host capabilities, available deterministic contracts '
            '(contract_metadata, contract_schemas, platform requirements, plugin_load_errors), '
            'sandbox backend, and trust boundary flags. Check contract_readiness before proposing '
            'a task. Skip unsupported, unavailable or schema_pending contracts, even when listed '
            'in contracts.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {},
            'additionalProperties': False,
        },
    },
    {
        'name': 'rpe_start_task',
        'description': (
            'Create a reviewable task proposal and frozen digest without confirming or '
            'executing it. First check rpe_capabilities.contract_readiness and skip unsupported, '
            'unavailable or schema_pending contracts; draft.execution must match the capability '
            'schema listed under draft.oneOf. Use workspace-relative file names as provided. '
            'The user/host must explicitly confirm and execute out-of-band. Precheck failures '
            'return isError=true with structuredContent missing/errors; accepted proposals '
            'return isError=false with structuredContent.status (for example awaiting_confirmation).'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'task': {
                    'type': 'string',
                    'description': 'Natural-language task description or structured instruction.',
                },
                'draft': {
                    'type': 'object',
                    'description': 'A complete reviewable draft. Include empty arrays when appropriate.',
                    'properties': {
                        'capability': {'type': 'string'},
                        'constraints': {'type': 'array', 'items': {'type': 'string'}},
                        'execution': {'type': 'object'},
                        'requirements': {
                            'type': 'array', 'minItems': 1, 'maxItems': 32,
                            'items': {
                                'type': 'object',
                                'properties': {
                                    'text': {'type': 'string'},
                                    'quote': {'type': ['string', 'null'],
                                              'description': 'Literal task substring or null for a proposed default.'},
                                    'fields': {
                                        'type': 'array', 'items': {'type': 'string'},
                                        'description': 'Cover only /capability, /constraints and each /execution/<key>. '
                                                       'Never map /unresolved or /requirements.',
                                    },
                                },
                                'required': ['text', 'fields'],
                            },
                        },
                        'unresolved': {'type': 'array', 'items': {'type': 'string'}},
                    },
                    'required': ['capability', 'constraints', 'execution', 'requirements', 'unresolved'],
                    'additionalProperties': False,
                },
            },
            'required': ['task'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'rpe_show_task',
        'description': 'Inspect the current status, digest, confirmation receipt, and artifact of an operation.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'operation_id': {
                    'type': 'string',
                    'description': 'The operation_id returned by rpe_start_task.',
                },
            },
            'required': ['operation_id'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'rpe_reconcile_task',
        'description': 'Reconcile and verify durable task state, run linkage, and recovery status.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'operation_id': {
                    'type': 'string',
                    'description': 'The operation_id to reconcile.',
                },
            },
            'required': ['operation_id'],
            'additionalProperties': False,
        },
    },
]


def _tools_for(capabilities: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    tools = copy.deepcopy(_TOOLS)
    if not capabilities:
        return tools
    schemas = capabilities.get('contract_schemas') or {}
    available = [name for name in (capabilities.get('contracts') or [])
                 if isinstance(schemas.get(name), dict)]
    if not available:
        return tools
    for tool in tools:
        if tool['name'] != 'rpe_start_task':
            continue
        draft = tool['inputSchema']['properties']['draft']
        draft['properties']['capability'] = {
            'type': 'string', 'enum': available,
            'description': 'Catalogued contract capability; select the matching draft.oneOf branch.',
        }
        draft['properties']['execution'] = {
            'type': 'object',
            'description': 'Capability-specific execution parameters; see draft.oneOf.',
        }
        draft['oneOf'] = [
            {'properties': {'capability': {'const': name},
                            'execution': copy.deepcopy(schemas[name])},
             'required': ['capability', 'execution']}
            for name in available
        ]
        break
    return tools


class StdioMCPServer:
    """Pure stdlib JSON-RPC 2.0 MCP server bound to one trusted host identity."""

    def __init__(
        self,
        *,
        db_path: Path | str | None = None,
        owner: str = 'mcp-host',
        session_id: str = 'mcp-session',
        workspace: Path | str | None = None,
        catalog_root: Path | str | None = None,
        skill_snapshot_id: str | None = None,
        proposal_scope: str | None = None,
    ) -> None:
        validate_scope(proposal_scope)
        self.proposal_scope = proposal_scope
        self.natural = (proposal_scope or "").startswith(("read-", "copy-"))
        self.db_path = Path(db_path).expanduser().resolve() if db_path else default_db_path()
        self.owner = owner
        self.session_id = session_id
        self.workspace = Path(workspace).expanduser().resolve() if workspace else Path.cwd().resolve()
        self.catalog_root = (Path(catalog_root).expanduser().resolve()
                             if catalog_root is not None else None)
        self.skill_snapshot_id = skill_snapshot_id
        # HostAPI initialization opens and migrates the ledger, even for tools/list.
        readonly = proposal_scope == 'preview' or (proposal_scope or '').startswith('read-')
        self.api = None if readonly else HostAPI(self.db_path)

    def _tools(self) -> list[dict[str, Any]]:
        if self.natural:
            return [natural_tool(self.proposal_scope)]
        if self.proposal_scope == 'preview':
            return [tool for tool in _tools_for() if self._exposed(tool['name'])]
        try:
            caps = HostAPI.capabilities(db_path=self.db_path, catalog_root=self.catalog_root,
                                        skill_snapshot_id=self.skill_snapshot_id)
        except (ValueError, TypeError, OSError, sqlite3.Error, RuntimeError):
            caps = None
        tools = _tools_for(caps)
        return [tool for tool in tools if self._exposed(tool['name'])]

    def _exposed(self, name: str) -> bool:
        # History and recovery belong to the desktop in a scoped turn.
        return (self.proposal_scope is None or name == 'rpe_capabilities'
                or (name == 'rpe_start_task' and self.proposal_scope != 'preview'))

    def _tool_result(self, payload: Any, *, is_error: bool = False) -> dict[str, Any]:
        return {
            'content': [{'type': 'text', 'text': json.dumps(payload, ensure_ascii=False)}],
            'structuredContent': payload,
            'isError': is_error,
        }

    def _call_tool(self, name: str, arguments: Any) -> dict[str, Any]:
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return self._tool_result({'error': 'tool arguments must be a JSON object'}, is_error=True)

        if self.natural:
            try:
                if name != natural_tool(self.proposal_scope)['name']:
                    raise ValueError('wrong tool')
                arguments = natural_request(self.proposal_scope, arguments, self.workspace)
                if name == 'rpe_preview_json':
                    return self._tool_result(arguments)
            except (ValueError, OSError, RecursionError, RuntimeError):
                return self._tool_result({'status': 'outside_scope',
                                          'error': 'Check the requested JSON file and scope.'},
                                         is_error=True)
        elif not self._exposed(name) or (
            self.proposal_scope is not None and name == 'rpe_start_task'
            and not matches_scope(self.proposal_scope, arguments, self.workspace)
        ):
            return self._tool_result({
                'status': 'outside_scope',
                'error': 'This action is outside the user-selected proposal scope.',
            }, is_error=True)

        if name == 'rpe_capabilities':
            if arguments:
                return self._tool_result({'error': 'rpe_capabilities accepts no arguments'}, is_error=True)
            if self.proposal_scope == 'preview':
                # The dynamic skill catalog uses SQLite. Report built-ins only.
                return self._tool_result(HostAPI.capabilities())
            return self._tool_result(HostAPI.capabilities(
                db_path=self.db_path, catalog_root=self.catalog_root, skill_snapshot_id=self.skill_snapshot_id))

        api = self.api
        if api is None:
            return self._tool_result({'status': 'outside_scope'}, is_error=True)

        if name == 'rpe_start_task':
            forbidden_keys = set(arguments) - {'task', 'draft'}
            if forbidden_keys:
                return self._tool_result(
                    {'error': f'unsupported or privileged arguments rejected: {sorted(forbidden_keys)}'},
                    is_error=True,
                )
            task = arguments.get('task')
            if not isinstance(task, str) or not task.strip():
                return self._tool_result({'error': 'task must be a nonempty string'}, is_error=True)
            req: dict[str, Any] = {'task': task}
            if self.catalog_root is not None:
                req['catalog_root'] = str(self.catalog_root)
            if self.skill_snapshot_id is not None:
                req['skill_snapshot_id'] = self.skill_snapshot_id
            if 'draft' in arguments:
                if not isinstance(arguments['draft'], dict):
                    return self._tool_result({'error': 'draft must be a JSON object'}, is_error=True)
                required = {'capability', 'constraints', 'execution', 'requirements', 'unresolved'}
                if set(arguments['draft']) != required:
                    return self._tool_result({
                        'error': 'No operation created. Draft must contain exactly capability, '
                                 'constraints, execution, requirements, unresolved. Include '
                                 'unresolved: [] only if no requirements are unresolved.',
                    }, is_error=True)
                # Reject misplaced paths before the Host allocates durable review records.
                # Retain the verbatim draft so the Host can bind and recheck it independently.
                execution = arguments['draft']['execution']
                if isinstance(execution, dict):
                    for field in ('input_path', 'output_path'):
                        if field not in execution:
                            continue
                        try:
                            _execution_path(execution[field], self.workspace)
                        except (ValueError, OSError, RuntimeError):
                            return self._tool_result({
                                'error': f'No operation created. Invalid {field}. Use the original '
                                         'workspace-relative file name without traversal or links.',
                            }, is_error=True)
                # The Host still owns genuine ambiguity and the final evidence check.
                draft = arguments['draft']
                try:
                    _bounded(draft)
                    _, missing, missing_errors = _review_rows(task, draft)
                except (ValueError, TypeError, RecursionError):
                    return self._tool_result({
                        'error': 'No operation created. Use a bounded JSON draft (64 KiB, depth 12).',
                    }, is_error=True)
                unresolved = draft['unresolved']
                if (not isinstance(unresolved, list) or
                        any(not isinstance(item, str) or not item.strip() for item in unresolved)):
                    return self._tool_result({
                        'error': 'No operation created. unresolved must be an array of nonempty strings.',
                    }, is_error=True)
                if set(missing) - {'unresolved'}:
                    return self._tool_result({
                        'status': 'needs_context',
                        'error': 'No operation created. Supply 1 to 32 requirements with text, quote '
                                 '(literal task substring or null for a proposed default), and fields '
                                 'covering only /capability, /constraints and each /execution/<key>. '
                                 'Never map /unresolved or /requirements. Preserve any unresolved issues.',
                        'missing': sorted(set(missing) - {'unresolved'}) or sorted(set(missing)),
                        'errors': list(missing_errors),
                    }, is_error=True)
                req['draft'] = draft
            host_context = {
                'owner': self.owner,
                'session_id': self.session_id,
                'workspace': str(self.workspace),
                'source_ref': 'mcp-stdio',
            }
            result = api.start_task(req, host_context)
            if self.natural:
                # The desktop independently re-reads the review. Never forward the
                # Host context, source paths, session identifiers or internal ledger.
                result = {'status': result.get('status'), 'executed': False,
                          'operation_id': result.get('operation_id')}
            return self._tool_result(result)

        if name == 'rpe_show_task':
            if set(arguments) != {'operation_id'} or not isinstance(arguments.get('operation_id'), str):
                return self._tool_result({'error': 'operation_id string is required'}, is_error=True)
            result = api.show_task(arguments['operation_id'], self.owner)
            return self._tool_result(result, is_error=(result.get('status') == 'forbidden'))

        if name == 'rpe_reconcile_task':
            if set(arguments) != {'operation_id'} or not isinstance(arguments.get('operation_id'), str):
                return self._tool_result({'error': 'operation_id string is required'}, is_error=True)
            result = api.reconcile_task(arguments['operation_id'], self.owner)
            return self._tool_result(result, is_error=(result.get('status') == 'forbidden'))

        raise KeyError(f'tool not available over MCP (privileged transitions stay host-side): {name}')

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get('jsonrpc') != '2.0':
            return {
                'jsonrpc': '2.0',
                'id': message.get('id') if isinstance(message, dict) else None,
                'error': {'code': -32600, 'message': 'Invalid JSON-RPC 2.0 request'},
            }
        msg_id = message.get('id')
        method = message.get('method')
        params = message.get('params') or {}

        # Notifications have no id and expect no response.
        if msg_id is None and isinstance(method, str) and method.startswith('notifications/'):
            return None

        if method == 'initialize':
            client_version = params.get('protocolVersion') if isinstance(params, dict) else None
            return {
                'jsonrpc': '2.0',
                'id': msg_id,
                'result': {
                    'protocolVersion': client_version or PROTOCOL_VERSION,
                    'capabilities': {'tools': {}},
                    'serverInfo': {'name': 'rpe-harness', 'version': __version__},
                },
            }

        if method == 'ping':
            return {'jsonrpc': '2.0', 'id': msg_id, 'result': {}}

        if method == 'tools/list':
            return {'jsonrpc': '2.0', 'id': msg_id, 'result': {'tools': self._tools()}}

        if method == 'tools/call':
            if not isinstance(params, dict) or not isinstance(params.get('name'), str):
                return {
                    'jsonrpc': '2.0',
                    'id': msg_id,
                    'error': {'code': -32602, 'message': 'tools/call requires string name'},
                }
            try:
                tool_res = self._call_tool(params['name'], params.get('arguments'))
                return {'jsonrpc': '2.0', 'id': msg_id, 'result': tool_res}
            except KeyError as exc:
                return {
                    'jsonrpc': '2.0',
                    'id': msg_id,
                    'error': {'code': -32601, 'message': str(exc)},
                }
            except (ValueError, TypeError, OSError, sqlite3.Error, RuntimeError) as exc:
                error_code = ('database_error' if isinstance(exc, sqlite3.Error) else
                              'runtime_error' if isinstance(exc, RuntimeError) else
                              'invalid_request')
                return {
                    'jsonrpc': '2.0',
                    'id': msg_id,
                    'result': self._tool_result({
                        'status': 'error', 'error_code': error_code, 'error': str(exc),
                    }, is_error=True),
                }

        return {
            'jsonrpc': '2.0',
            'id': msg_id,
            'error': {'code': -32601, 'message': f'Method not found: {method}'},
        }

    def serve(self, stdin: TextIO | BinaryIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
        # Decode each complete bounded record ourselves. A TextIOWrapper may
        # otherwise decode ahead and raise outside the per-message error handler.
        source = getattr(stdin, 'buffer', stdin)
        while True:
            # Drain an oversized record in bounded chunks before accepting the
            # next record; one hostile line must produce only one parse error.
            raw_line = source.readline(MAX_STDIN_LINE_BYTES + 1)
            if not raw_line:
                break
            try:
                binary = isinstance(raw_line, bytes)
                if (len(raw_line) > MAX_STDIN_LINE_BYTES or
                        (not binary and len(raw_line.encode('utf-8')) > MAX_STDIN_LINE_BYTES)):
                    newline = b'\n' if binary else '\n'
                    while raw_line and not raw_line.endswith(newline):
                        raw_line = source.readline(MAX_STDIN_LINE_BYTES + 1)
                    raise ValueError('stdin line exceeds 1 MiB')
                if binary:
                    raw_line = raw_line.decode('utf-8')
                line = raw_line.strip()
                if not line:
                    continue
                check_json_nesting(line)
                message = json.loads(line)
                try:
                    response = self.handle_message(message)
                except (sqlite3.Error, RuntimeError) as exc:
                    response = {
                        'jsonrpc': '2.0',
                        'id': message.get('id') if isinstance(message, dict) else None,
                        'error': {'code': -32603, 'message': 'Internal error',
                                  'data': {'status': 'error',
                                           'error_code': 'database_error' if isinstance(exc, sqlite3.Error)
                                           else 'runtime_error',
                                           'error': str(exc)}},
                    }
            except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, ValueError) as exc:
                response: dict[str, Any] | None = {
                    'jsonrpc': '2.0',
                    'id': None,
                    'error': {'code': -32700, 'message': f'Parse error: {exc}'},
                }
            if response is not None:
                # Escaping also makes unpaired surrogate IDs safe on UTF-8 stdio.
                stdout.write(json.dumps(response, ensure_ascii=True) + '\n')
                stdout.flush()
        return 0


def register_mcp(subparsers) -> None:
    mcp = subparsers.add_parser(
        'mcp',
        help='run zero-dependency stdio MCP server exposing model-safe proposal/read tools only',
    )
    mcp.add_argument('--proposal-scope', help='host-selected preview, command digest, read-<digest> or copy-<digest>')
    mcp.add_argument('--db', help='SQLite path; default ~/.local/share/rpe-harness/runs.sqlite')
    mcp.add_argument('--owner', default=os.environ.get('RPE_MCP_OWNER', 'mcp-host'),
                     help='trusted host owner bound to this MCP server process')
    mcp.add_argument('--session-id', default=os.environ.get('RPE_MCP_SESSION_ID', 'mcp-session'),
                     help='trusted host session_id bound to this MCP server process')
    mcp.add_argument('--workspace', default=os.environ.get('RPE_MCP_WORKSPACE'),
                     help='trusted host workspace directory (default: current working directory)')
    mcp.add_argument('--catalog-root', help='trusted local skill catalog root')
    mcp.add_argument('--skill-snapshot-id', help='trusted skill snapshot SHA256')


def dispatch_mcp(args) -> int:
    try:
        server = StdioMCPServer(
            db_path=args.db,
            proposal_scope=getattr(args, 'proposal_scope', None),
            owner=args.owner,
            session_id=args.session_id,
            workspace=args.workspace,
            catalog_root=args.catalog_root,
            skill_snapshot_id=args.skill_snapshot_id,
        )
    except (sqlite3.Error, RuntimeError, OSError, ValueError) as exc:
        payload = {
            'jsonrpc': '2.0', 'id': None,
            'error': {'code': -32603, 'message': 'MCP server initialization failed',
                      'data': {'status': 'error',
                               'error_code': 'database_error' if isinstance(exc, sqlite3.Error)
                               else 'runtime_error' if isinstance(exc, RuntimeError)
                               else 'invalid_request',
                               'error': str(exc)}},
        }
        print(json.dumps(payload, ensure_ascii=True), flush=True)
        return 1
    return server.serve()
