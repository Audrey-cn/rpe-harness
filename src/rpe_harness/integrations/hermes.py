"""Native Hermes plugin bridge with durable, metadata-only observations."""
from __future__ import annotations

import json
import hashlib
import logging
import math
import os
import sqlite3
import stat
import subprocess
import time
import uuid
import threading
from contextvars import ContextVar
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_TEXT_FIELDS = frozenset({
    'session_id', 'task_id', 'turn_id', 'api_request_id', 'tool_call_id', 'tool_name',
    'model', 'provider', 'response_model', 'api_mode', 'platform', 'status', 'run_id',
    'error_type', 'error_code', 'turn_exit_reason', 'telemetry_schema_version',
    'finish_reason', 'parent_session_id',
    'receipt_id', 'entry_key', 'contract_sha256', 'input_sha256',
    'request_tool_choice', 'request_tools_sha256',
    'snapshot_id', 'skill_id', 'skill_sha256', 'script_sha256', 'load_receipt_id',
    'recovery_id', 'context_status', 'workflow_phase', 'arguments_sha256',
    'content_sha256', 'skill_source_path', 'target_path_sha256', 'request_thinking_type',
    'state_id', 'catalog_sha256', 'request_messages_sha256',
    'controller_id', 'requirements_sha256', 'source_sha256', 'understand_receipt_id',
    'request_payload_sha256',
    'proof_kind', 'helper_python_sha256', 'process_argv_sha256', 'startup_environment_sha256',
    'process_start_identity_sha256', 'output_sha256', 'output_identity_sha256', 'output_path_sha256',
    'artifact_binding', 'process_observation_error', 'process_receipt_hmac_sha256', 'tool_status',
    'process_config_sha256', 'artifact_config_sha256', 'artifact_receipt_hmac_sha256',
    'stdout_sha256', 'stdout_identity_sha256', 'stdout_path_sha256',
})
_NUMBER_FIELDS = frozenset({
    'duration_ms', 'api_duration', 'api_call_count', 'started_at', 'ended_at',
    'first_chunk_at', 'message_count', 'assistant_content_chars', 'assistant_tool_call_count',
    'task_attempt',
    'tool_exit_code', 'bytes_written', 'request_max_completion_tokens', 'request_messages_bytes',
    'pid', 'parent_pid', 'process_returncode', 'output_size', 'stdout_size',
})
_BOOL_FIELDS = frozenset({'completed', 'failed', 'interrupted', 'is_first_turn',
                          'request_parallel_tool_calls', 'verified', 'kernel_exit_observed',
                          'overlap', 'observer_joined'})
_CALL_CONTEXT = ContextVar('rpe_native_tool_context', default={})
_USAGE_FIELDS = frozenset({
    'input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens',
    'reasoning_tokens', 'request_count', 'prompt_tokens', 'completion_tokens', 'total_tokens',
})
_RAW_USAGE_FIELDS = _USAGE_FIELDS | frozenset({
    'input_tokens_details', 'output_tokens_details', 'prompt_tokens_details',
    'completion_tokens_details', 'cached_tokens', 'cache_creation_tokens', 'cache_write_tokens',
    'cache_read_input_tokens', 'cache_creation_input_tokens', 'audio_tokens', 'text_tokens',
    'image_tokens', 'accepted_prediction_tokens', 'rejected_prediction_tokens',
    'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens', 'cache_creation',
    'ephemeral_5m_input_tokens', 'ephemeral_1h_input_tokens',
    'promptTokenCount', 'candidatesTokenCount', 'totalTokenCount', 'cachedContentTokenCount',
    'thoughtsTokenCount',
})
_HOOKS = ('on_session_start', 'pre_llm_call', 'post_llm_call', 'on_session_end',
          'on_session_finalize', 'pre_tool_call', 'post_tool_call', 'pre_api_request',
          'post_api_request', 'api_request_error')
_SPOOL_SCHEMA_VERSION = 1
MAX_SPOOL_LINE_BYTES = 16 * 1024
MAX_SPOOL_BYTES = 4 * 1024 * 1024
MAX_SPOOL_LINES = 4096
# Only non-authoritative observation/receipt kinds may cross the child spool.
# confirmation/approval/state-transition events are constructed by the parent only.
SPOOL_EVENT_KINDS = frozenset({
    *_HOOKS,
    'native_artifact_observation', 'native_cold_observation', 'native_helper_process_observation',
    'rpe_task_received', 'rpe_task_returned',
    'rpe_skill_rpc_received', 'rpe_skill_api_checked', 'rpe_skill_discovered',
    'rpe_skill_loaded', 'rpe_context_recovered',
    'rpe_clean_understood',
    'rpe_address_understood', 'rpe_address_resolved',
    'rpe_review_arguments_received', 'rpe_review_arguments_checked', 'rpe_review_proposed',
    'rpe_review_protocol_recovery', 'rpe_review_skill_restored',
    'rpe_controller_task_received', 'rpe_controller_task_returned',
})
_SPOOL_KEYS = frozenset({'v', 'id', 'kind', 'source_event_id', 'received_at', 'metadata'})


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _digest_json(value):
    # Native controls can import only this observer module; hashing metadata must
    # never depend on execution or acceptance code outside that sandbox scope.
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        allow_nan=False,separators=(',',':')).encode()).hexdigest()


def _raw_usage(value: dict, depth: int = 0) -> dict:
    result = {}
    for key, item in value.items():
        if key not in _RAW_USAGE_FIELDS:
            continue
        if item is None or _number(item):
            result[key] = item
        elif isinstance(item, dict) and depth < 3:
            result[key] = _raw_usage(item, depth + 1)
    return result


def _usage_metadata(usage: dict) -> dict:
    result = {key: value for key, value in usage.items()
              if key in _USAGE_FIELDS and (value is None or _number(value))}
    raw = usage.get('raw_provider_usage')
    if isinstance(raw, dict):
        result['raw_provider_usage'] = _raw_usage(raw)
    present = usage.get('present_fields')
    if isinstance(present, list):
        result['present_fields'] = [key for key in present if isinstance(key, str)
                                    and all(part in _RAW_USAGE_FIELDS for part in key.split('.'))]
    identity = usage.get('response_identity')
    if isinstance(identity, dict):
        result['response_identity'] = {key: value for key, value in identity.items()
                                       if key in {'id', 'model', 'provider', 'object', 'created'}
                                       and (value is None or isinstance(value, str) or _number(value))}
    return result


def _metadata(payload: dict[str, Any]) -> dict[str, Any]:
    saved = {key: value for key, value in payload.items()
             if key in _TEXT_FIELDS and (value is None or isinstance(value, str))}
    saved.update({key: value for key, value in payload.items()
                  if key in _NUMBER_FIELDS and (value is None or _number(value))})
    saved.update({key: value for key, value in payload.items()
                  if key in _BOOL_FIELDS and type(value) is bool})
    if 'usage' in payload:
        usage = payload['usage']
        saved['usage'] = _usage_metadata(usage) if isinstance(usage, dict) else None
    error = payload.get('error')
    if isinstance(error, dict):
        saved['error'] = {key: error[key] for key in ('type', 'code')
                          if isinstance(error.get(key), str)}
    request = payload.get('request')
    body = request.get('body') if isinstance(request, dict) else None
    if isinstance(body, dict):
        choice = body.get('tool_choice')
        if isinstance(choice, dict) and choice.get('type') == 'function':
            choice = (choice.get('function') or {}).get('name')
        if isinstance(choice, str):
            saved['request_tool_choice'] = choice
        if type(body.get('parallel_tool_calls')) is bool:
            saved['request_parallel_tool_calls'] = body['parallel_tool_calls']
        extra = body.get('extra_body') or {}
        thinking = extra.get('thinking') if isinstance(extra, dict) else None
        thinking = body.get('thinking') if thinking is None else thinking
        if isinstance(thinking, dict) and thinking.get('type') in ('enabled', 'disabled'):
            saved['request_thinking_type'] = thinking['type']
        limit = body.get('max_completion_tokens')
        if type(limit) is int and limit > 0:
            saved['request_max_completion_tokens'] = limit
        tools = body.get('tools')
        if isinstance(tools, list):
            saved['request_tool_names'] = sorted((t.get('function') or {}).get('name','')
                                                for t in tools if isinstance(t,dict))
            saved['request_tools_sha256'] = _digest_json(tools)
    response = payload.get('response')
    assistant = response.get('assistant_message') if isinstance(response, dict) else None
    if isinstance(assistant, dict) and isinstance(assistant.get('tool_calls'), list):
        saved['model_tool_calls'] = []
        for call in assistant['tool_calls']:
            call = call if isinstance(call,dict) else {}
            # Hermes serializes normalized ToolCall dataclasses as id/name; older
            # SDK-shaped hook payloads put the name inside function instead.
            function = call.get('function')
            name = call.get('name') if 'name' in call else (
                function.get('name') if isinstance(function,dict) else None)
            saved['model_tool_calls'].append({
                'tool_call_id':call.get('id') if isinstance(call.get('id'),str) else None,
                'tool_name':name if isinstance(name,str) else None})
    return saved


def _secure_event_ledger(db_path):
    for suffix in ('', '-wal', '-shm', '-journal'):
        try:
            candidate = Path(str(db_path) + suffix)
            info = os.lstat(candidate)
            if not stat.S_ISLNK(info.st_mode) and stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) != 0o600:
                os.chmod(candidate, 0o600)
        except OSError:
            pass


def _ensure_event_tables(db):
    # Inside the native sandbox this file is importable but storage.py is not,
    # so the event ledger keeps its local WAL pragma and state-watermark guard
    # stays on the parent-side stores only.
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('''CREATE TABLE IF NOT EXISTS hermes_host_events (
        id INTEGER PRIMARY KEY,
        ingest_event_id TEXT NOT NULL UNIQUE,
        source_event_id TEXT,
        kind TEXT NOT NULL,
        session_id TEXT,
        received_at REAL NOT NULL,
        metadata_json TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS hermes_events_session '
               'ON hermes_host_events(session_id,id)')


def _canonical_metadata(metadata):
    return json.dumps(metadata, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':'))


def _metadata_json(metadata):
    return json.dumps(metadata, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _parse_spool_line(raw):
    """Strictly parse one bounded JSONL observation line; return (event, metadata_json) or None."""
    if type(raw) is not bytes or len(raw) > MAX_SPOOL_LINE_BYTES:
        return None
    try:
        text = raw.decode('utf-8')
        value = json.loads(text, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None
    if type(value) is not dict or set(value) != _SPOOL_KEYS:
        return None
    if type(value['v']) is not int or value['v'] != _SPOOL_SCHEMA_VERSION:
        return None
    event_id = value['id']
    if type(event_id) is not str or len(event_id) != 32 or any(c not in '0123456789abcdef' for c in event_id):
        return None
    kind = value['kind']
    if type(kind) is not str or kind not in SPOOL_EVENT_KINDS:
        return None
    source_id = value['source_event_id']
    if source_id is not None and (type(source_id) is not str or len(source_id) > 256):
        return None
    received = value['received_at']
    if (type(received) not in (int, float) or not math.isfinite(received)
            or received < 0 or received > 10 ** 12):
        return None
    metadata = value['metadata']
    if type(metadata) is not dict:
        return None
    try:
        filtered = _metadata(metadata)
    except (TypeError, ValueError, KeyError, RecursionError):
        return None
    # The writer has already discarded request/response bodies. Validate their
    # projections here without accepting precomputed summaries from raw hooks.
    names = metadata.get('request_tool_names')
    if kind == 'pre_api_request' and isinstance(names, list) and all(
            isinstance(name, str) for name in names):
        filtered['request_tool_names'] = names
    calls = metadata.get('model_tool_calls')
    if kind == 'post_api_request' and isinstance(calls, list) and all(
            isinstance(call, dict) and set(call) == {'tool_call_id', 'tool_name'}
            and all(value is None or isinstance(value, str) for value in call.values())
            for call in calls):
        filtered['model_tool_calls'] = calls
    # Strict schema: no unknown keys, no coerced or mis-typed values.
    if filtered != metadata:
        return None
    try:
        encoded = _metadata_json(metadata)
    except (TypeError, ValueError):
        return None
    event = {'ingest_event_id': event_id, 'source_event_id': source_id, 'kind': kind,
             'received_at': received, **metadata}
    return event, metadata, encoded


def _read_spool_events(spool_path):
    path = Path(spool_path)
    events = []
    try:
        info = os.lstat(path)
    except OSError:
        return events
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SPOOL_BYTES:
        return events
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        try:
            raw = os.read(descriptor, MAX_SPOOL_BYTES + 1)
        finally:
            os.close(descriptor)
    except OSError:
        return events
    if len(raw) > MAX_SPOOL_BYTES:
        return events
    for line in raw.split(b'\n')[:MAX_SPOOL_LINES]:
        if not line:
            continue
        parsed = _parse_spool_line(line)
        if parsed is not None:
            events.append(parsed[0])
    return events


def ingest_host_spool(spool_path, db_path, *, max_bytes=MAX_SPOOL_BYTES,
                      max_lines=MAX_SPOOL_LINES):
    """Parent-only ingestion of child observations with strict schema and kind allowlist."""
    result = {'accepted': 0, 'duplicates': 0, 'rejected': 0, 'errors': []}

    def reject(reason):
        result['rejected'] += 1
        if len(result['errors']) < 32:
            result['errors'].append(reason)

    path = Path(spool_path)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return result
    except OSError:
        reject('spool_unreadable')
        return result
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        reject('spool_not_regular_file')
        return result
    if info.st_size > max_bytes:
        reject('spool_too_large')
        return result
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        try:
            raw = os.read(descriptor, max_bytes + 1)
        finally:
            os.close(descriptor)
    except OSError:
        reject('spool_unreadable')
        return result
    if len(raw) > max_bytes:
        reject('spool_too_large')
        return result
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    lines = raw.split(b'\n')
    if lines and lines[-1] == b'':
        lines.pop()
    accepted_limit = max(0, int(max_lines))
    with sqlite3.connect(db_path, timeout=10) as db:
        _ensure_event_tables(db)
        _secure_event_ledger(db_path)
        for index, line in enumerate(lines):
            if index >= accepted_limit:
                reject('spool_line_limit_exceeded')
                continue
            parsed = _parse_spool_line(line)
            if parsed is None:
                reject('invalid_spool_line')
                continue
            event, metadata, encoded = parsed
            existing = db.execute(
                'SELECT kind,source_event_id,metadata_json FROM hermes_host_events '
                'WHERE ingest_event_id=?', (event['ingest_event_id'],)).fetchone()
            if existing is not None:
                try:
                    same = (existing[0] == event['kind'] and existing[1] == event['source_event_id']
                            and _canonical_metadata(json.loads(existing[2])) ==
                            _canonical_metadata(json.loads(encoded)))
                except (TypeError, ValueError):
                    same = False
                if same:
                    result['duplicates'] += 1
                else:
                    reject('replay_conflict')
                continue
            db.execute('INSERT INTO hermes_host_events '
                       '(ingest_event_id,source_event_id,kind,session_id,received_at,metadata_json) '
                       'VALUES(?,?,?,?,?,?)',
                       (event['ingest_event_id'], event['source_event_id'], event['kind'],
                        metadata.get('session_id'), event['received_at'], encoded))
            result['accepted'] += 1
    _secure_event_ledger(db_path)
    return result


class HostEventStore:
    """Separate table in the Harness DB; no prompts, tool arguments or result bodies.

    Inside the Hermes sandbox (RPE_HERMES_EVENT_SPOOL set), writes append strict
    JSONL observation lines to the bounded spool instead of touching the ledger.
    """

    def __init__(self, path: str | Path, *, spool: str | Path | None = None):
        self.path = Path(path).expanduser().absolute()
        if spool is None:
            spool = os.environ.get('RPE_HERMES_EVENT_SPOOL') or None
        self.spool = Path(spool).expanduser() if spool else None
        if self.spool is not None:
            if not self.spool.is_absolute():
                raise ValueError('event spool path must be absolute')
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            _ensure_event_tables(db)
        _secure_event_ledger(self.path)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def _record_spool(self, kind, payload):
        if kind not in SPOOL_EVENT_KINDS:
            raise ValueError('event kind is not an allowed observation')
        metadata = _metadata(payload)
        source_id = payload.get('source_event_id', payload.get('event_id'))
        source_id = source_id if isinstance(source_id, str) and source_id else None
        event_id = uuid.uuid4().hex
        received_at = time.time()
        line = {'v': _SPOOL_SCHEMA_VERSION, 'id': event_id, 'kind': kind,
                'source_event_id': source_id, 'received_at': received_at, 'metadata': metadata}
        try:
            encoded = json.dumps(line, ensure_ascii=False, allow_nan=False,
                                 separators=(',', ':')).encode('utf-8')
        except (TypeError, ValueError) as error:
            raise ValueError('spool observation is not strict JSON') from error
        if len(encoded) > MAX_SPOOL_LINE_BYTES:
            raise ValueError('spool observation exceeds line limit')
        if len(encoded) + 1 > MAX_SPOOL_BYTES:
            raise ValueError('spool exceeds total size limit')
        try:
            existing = os.lstat(self.spool)
        except FileNotFoundError:
            existing = None
        except OSError as error:
            raise ValueError('spool path is unavailable') from error
        if existing is not None:
            if not stat.S_ISREG(existing.st_mode) or stat.S_ISLNK(existing.st_mode):
                raise ValueError('spool must be a regular file')
            if existing.st_size + len(encoded) + 1 > MAX_SPOOL_BYTES:
                raise ValueError('spool exceeds total size limit')
        descriptor = os.open(self.spool, os.O_WRONLY | os.O_CREAT | os.O_APPEND |
                             getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            os.write(descriptor, encoded + b'\n')
        finally:
            os.close(descriptor)
        return {'ingest_event_id': event_id, 'source_event_id': source_id,
                'kind': kind, 'received_at': received_at, **metadata}

    def record(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(kind, str) or not kind or not isinstance(payload, dict):
            raise ValueError('event kind and payload object are required')
        if self.spool is not None:
            return self._record_spool(kind, payload)
        metadata = _metadata(payload)
        source_id = payload.get('source_event_id', payload.get('event_id'))
        source_id = source_id if isinstance(source_id, str) and source_id else None
        event = {'ingest_event_id': uuid.uuid4().hex, 'source_event_id': source_id,
                 'kind': kind, 'received_at': time.time(), **metadata}
        encoded = json.dumps(metadata, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        with self._connect() as db:
            db.execute('INSERT INTO hermes_host_events '
                       '(ingest_event_id,source_event_id,kind,session_id,received_at,metadata_json) '
                       'VALUES(?,?,?,?,?,?)',
                       (event['ingest_event_id'], source_id, kind, metadata.get('session_id'),
                        event['received_at'], encoded))
        return event

    def list(self, session_id: str | None = None) -> list[dict[str, Any]]:
        query = ('SELECT ingest_event_id,source_event_id,kind,received_at,metadata_json '
                 'FROM hermes_host_events')
        params = ()
        if session_id is not None:
            query += ' WHERE session_id=?'
            params = (session_id,)
        rows = []
        if self.path.exists():
            try:
                with self._connect() as db:
                    rows = db.execute(query + ' ORDER BY id', params).fetchall()
            except sqlite3.Error:
                if self.spool is None:
                    raise
        events = [{'ingest_event_id': row[0], 'source_event_id': row[1], 'kind': row[2],
                   'received_at': row[3], **json.loads(row[4])} for row in rows]
        if self.spool is not None:
            seen = {event['ingest_event_id'] for event in events}
            for event in _read_spool_events(self.spool):
                if event['ingest_event_id'] in seen:
                    continue
                if session_id is not None and event.get('session_id') != session_id:
                    continue
                events.append(event)
                seen.add(event['ingest_event_id'])
        return events


def _workspace_path(value: Any, workspace: Path) -> str:
    if not isinstance(value, str) or not value or '\x00' in value:
        raise ValueError('input/output paths must be nonempty strings')
    requested = Path(value)
    candidate = requested if requested.is_absolute() else workspace / requested
    # Inspect the submitted chain before resolve() would erase a symlink, even when it points inside.
    cursor = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        cursor /= part
        if cursor.is_symlink():
            raise ValueError('input/output paths must not contain symlinks')
    resolved = candidate.resolve()
    if not resolved.is_relative_to(workspace):
        raise ValueError('input/output paths must remain inside the configured workspace')
    return str(resolved)


_TASK_PARAMETERS = frozenset({'input_path','output_path','key_columns','goal','constraints',
                             'sheet','keep','encoding','delimiter','capability','style'})


class TaskArgumentsError(ValueError):
    """Correctable schema facts; never include submitted business values."""
    def __init__(self, message, fields):
        super().__init__(message)
        self.fields = sorted(fields)
        self.allowed_parameters = sorted(_TASK_PARAMETERS)


def _prepare_request(args: dict[str, Any], workspace: Path, session_id: str | None) -> dict:
    if not isinstance(args, dict):
        raise TaskArgumentsError('arguments must be a JSON object', ['arguments'])
    payload = args.get('request')
    if 'request' in args and set(args) != {'request'}:
        raise TaskArgumentsError('versioned request cannot include flat task parameters', set(args)-{'request'})
    if 'request' not in args:
        unknown = set(args) - _TASK_PARAMETERS
        if unknown:
            raise TaskArgumentsError('unknown task parameter(s): '+', '.join(sorted(unknown))+
                '; allowed parameters: '+', '.join(sorted(_TASK_PARAMETERS)), unknown)
        payload = {'schema_version':2, 'event_id':'tool-'+uuid.uuid4().hex,
                   'capability':args.get('capability','tabular.deduplicate'), 'goal':args.get('goal'),
                   'constraints':args.get('constraints',[]),
                   'execution':{key:value for key,value in args.items()
                                if key not in {'goal','constraints','capability'}}}
    if not isinstance(payload, dict):
        raise TaskArgumentsError('request must be a versioned JSON object', ['request'])
    try:
        request = json.loads(json.dumps(payload, allow_nan=False))
    except (ValueError, TypeError):
        raise TaskArgumentsError('request must contain JSON values without nonfinite numbers', ['request']) from None
    version = request.get('schema_version')
    if type(version) is not int or version not in (1,2):
        raise TaskArgumentsError('schema_version must be 1 or 2', ['schema_version'])
    state = request.get('state') if version==1 else request
    if not isinstance(state,dict):
        raise TaskArgumentsError('state must be a JSON object in a version 1 request', ['state'])
    constraints = state.get('constraints',[])
    if not isinstance(constraints,list) or any(not isinstance(item,str) for item in constraints):
        raise TaskArgumentsError('constraints must be an array of strings', ['constraints'])
    if state.get('capability') == 'xlsx.inspect' and set(constraints)-{'preserve_original'}:
        raise TaskArgumentsError('xlsx.inspect constraints must be preserve_original; put task descriptions in goal',
                                 ['constraints'])
    execution = request.get('execution')
    if not isinstance(execution, dict):
        raise TaskArgumentsError('execution must be a JSON object', ['execution'])
    for key in ('input_path', 'output_path'):
        value = execution.get(key)
        if not isinstance(value,str) or not value or '\x00' in value:
            raise TaskArgumentsError(key+' must be a nonempty path string without NUL', [key])
        execution[key] = _workspace_path(value, workspace)
    _normalize_contract(request)
    if session_id:
        request['session_id'] = session_id
        if isinstance(request.get('state'), dict):
            request['state']['session_id'] = session_id
    return request


def _compact(result: dict) -> dict:
    if result.get('status') == 'error':
        return {'status': 'rejected', 'error': {
            'code': result.get('error_code', 'harness_error'),
            'message': str(result.get('error', 'Harness rejected the request'))[:1000],
        }}
    return {key: result[key] for key in ('run_id', 'status', 'stage', 'skill_id',
                                        'verification', 'artifact', 'error') if key in result}


def _mark_observer_failure(path: Path, kind: str) -> None:
    data = (json.dumps({'kind': kind, 'time': time.time()}, separators=(',', ':')) + '\n').encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        if os.write(fd, data) != len(data):
            raise OSError('incomplete observer marker write')
        os.fsync(fd)
    finally:
        os.close(fd)


def _execution_identity(payload):
    copied=json.loads(json.dumps(payload,allow_nan=False))
    for key in ('event_id','goal','source_ref','session_id'):
        copied.pop(key,None)
    if isinstance(copied.get('state'),dict):
        for key in ('goal','source_ref','session_id'):
            copied['state'].pop(key,None)
    return copied


def _normalize_contract(payload, workspace=None):
    """Keep admitted and recorded execution identities identical, without file reads."""
    if isinstance(payload, dict) and payload.get('capability') == 'xlsx.inspect':
        from ..skill_inspection import normalized_contract
        copied = json.loads(json.dumps(payload, allow_nan=False))
        if workspace is not None and isinstance(copied.get('execution'), dict):
            for key in ('input_path', 'output_path'):
                copied['execution'][key] = _workspace_path(copied['execution'].get(key), Path(workspace).resolve())
        return normalized_contract(copied)
    if not isinstance(payload, dict) or type(payload.get('schema_version')) is not int:
        raise TaskArgumentsError('versioned request required', ['schema_version'])
    version = payload['schema_version']
    if version not in (1, 2):
        raise TaskArgumentsError('schema_version must be 1 or 2', ['schema_version'])
    state = payload.get('state') if version == 1 else payload
    if not isinstance(state, dict):
        raise TaskArgumentsError('state must be a JSON object', ['state'])
    if version == 2:
        unknown = set(payload) - {'schema_version','event_id','capability','contract_version',
            'goal','constraints','execution','source_ref','session_id','task_type','input_format'}
        if unknown:
            raise TaskArgumentsError('unknown request fields: '+', '.join(sorted(unknown)), unknown)
    capability = state.get('required_capability') if version == 1 else state.get('capability')
    if capability not in ('tabular.deduplicate','json.normalize'):
        raise TaskArgumentsError('capability must be tabular.deduplicate or json.normalize', ['capability'])
    if capability == 'json.normalize' and version != 2:
        raise TaskArgumentsError('json.normalize requires schema_version 2', ['schema_version'])
    contract_version = payload.get('contract_version', 1)
    if type(contract_version) is not int or contract_version != 1:
        raise TaskArgumentsError('contract_version must be 1', ['contract_version'])
    execution = payload.get('execution')
    if not isinstance(execution, dict):
        raise TaskArgumentsError('execution must be a JSON object', ['execution'])
    allowed = ({'input_path','output_path','style'} if capability == 'json.normalize' else
               {'input_path','output_path','key_columns','sheet','keep','encoding','delimiter'})
    unknown = set(execution) - allowed
    if unknown:
        raise TaskArgumentsError('unknown execution parameter(s): '+', '.join(sorted(unknown)), unknown)
    constraints = state.get('constraints', [])
    if not isinstance(constraints, list) or any(not isinstance(c,str) for c in constraints):
        raise TaskArgumentsError('constraints must be an array of strings', ['constraints'])
    if capability == 'json.normalize':
        if set(constraints) - {'preserve_original','preserve_order'}:
            raise TaskArgumentsError('json.normalize constraints must be preserve_original or preserve_order', ['constraints'])
        if execution.get('style') not in ('pretty','minify'):
            raise TaskArgumentsError('json.normalize requires style pretty or minify', ['style'])
        normalized = {'style':execution['style']}
    else:
        columns = execution.get('key_columns')
        if (not isinstance(columns,list) or not columns or
                any(not isinstance(c,str) or not c.strip() for c in columns) or
                len(set(columns)) != len(columns)):
            raise TaskArgumentsError('tabular.deduplicate requires unique nonempty key_columns', ['key_columns'])
        normalized = {key:execution.get(key,default) for key,default in
            [('keep','first'),('encoding','utf-8-sig'),('delimiter',','),('sheet',None)]}
        normalized['key_columns'] = columns
    for key in ('input_path','output_path'):
        value = execution.get(key)
        if not isinstance(value,str) or not value or '\x00' in value:
            raise TaskArgumentsError(key+' must be a nonempty path string without NUL', [key])
        normalized[key] = _workspace_path(value,Path(workspace).resolve()) if workspace is not None else value
    return {'capability':capability,'contract_version':contract_version,
            'constraints':sorted(set(constraints)),'execution':normalized}


def _recorded_contract(payload):
    """Read original normalized semantics without consulting current file facts."""
    return _normalize_contract(payload)


def _strict_replay_payload(payload, contract, store, workspace):
    """Reuse the first durable payload only across harmless metadata changes."""
    from .hermes_gate import contract_for
    # Keep this file free of storage.py imports: the native sandbox exposes
    # only a minimal Harness allowlist that does not include storage.py.
    with sqlite3.connect(store.path.resolve().as_uri() + '?mode=ro', uri=True) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
            return payload
        row=db.execute("SELECT payload_json FROM events WHERE source='hermes' AND event_id=?",
                       (payload['event_id'],)).fetchone()
    if row is None:
        return payload
    original=json.loads(row[0])
    if contract_for(original,workspace)!=contract:
        raise ValueError('stable entry contract mismatch')

    goal=(payload.get('state') or {}).get('goal') if payload.get('schema_version')==1 else payload.get('goal')
    if (not isinstance(goal,str) or not goal.strip()
            or _execution_identity(original)!=_execution_identity(payload)):
        return payload
    # Preserve the originally admitted goal and provenance in the durable event.
    return original


def _broker_exchange(payload, receipt_id, native):
    """Contact only the parent-owned local task endpoint; never use proxy settings."""
    from urllib.parse import urlsplit
    from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, build_opener
    from urllib.error import HTTPError

    url = os.environ.get('RPE_HERMES_BROKER_URL', '')
    token = os.environ.get('RPE_HERMES_BROKER_TOKEN', '')
    parsed = urlsplit(url)
    if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1'
            or parsed.path != '/task' or parsed.query or parsed.fragment
            or parsed.username is not None or parsed.password is not None
            or parsed.port is None or not 1 <= parsed.port <= 65535
            or not token or len(token) > 256 or any(ord(c) < 33 or ord(c) > 126 for c in token)):
        raise ValueError('invalid local executor configuration')
    body = json.dumps({'payload': payload, 'receipt_id': receipt_id, 'native': native},
                      ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    if len(body) > 1_048_576:
        raise ValueError('task envelope exceeds the local executor limit')

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    req = Request(url, data=body, headers={'Content-Type': 'application/json',
                  'Authorization': 'Bearer ' + token}, method='POST')
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=125) as response:
            if response.status != 200 or response.headers.get_content_type() != 'application/json':
                raise ValueError('invalid local executor response')
            raw = response.read(1_048_577)
            if len(raw) > 1_048_576:
                raise ValueError('local executor response exceeds limit')
    except HTTPError as error:
        error.close()
        if error.code == 504:
            raise TimeoutError('local executor exceeded its time budget') from None
        raise ValueError('local executor rejected the request') from None
    envelope = json.loads(raw)
    if (not isinstance(envelope, dict) or set(envelope) != {'returncode', 'result'}
            or type(envelope['returncode']) is not int or not isinstance(envelope['result'], dict)):
        raise ValueError('invalid local executor result envelope')
    return envelope


def _execute(args, *, store, workspace, python, task_id=None, session_id=None,
             entry_key=None, required_request=None, input_sha=None, task_attempt=None,
             admission_error=None, replay_result=None) -> str:
    from .hermes_gate import contract_for, digest_json, request_input_sha
    native = {**_CALL_CONTEXT.get(), 'tool_name':'rpe_task',
              'task_id':task_id, 'session_id':session_id}
    if entry_key:
        native['entry_key'] = entry_key
    if task_attempt is not None:
        native['task_attempt'] = task_attempt
    rejection = admission_error
    argument_error = None
    try:
        payload = _prepare_request(args, workspace, session_id)
        contract = contract_for(payload, workspace)
        contract_sha = digest_json(contract)
        native['contract_sha256'] = contract_sha
        native['input_sha256'] = request_input_sha(payload,workspace)
        if required_request is not None and contract != contract_for(required_request,workspace):
            rejection = rejection or ('request_contract_mismatch','arguments differ from the fixed task contract')
        if input_sha and native['input_sha256'] != input_sha:
            rejection = rejection or ('input_changed','original input hash changed')
        if entry_key:
            payload['event_id'] = 'entry-'+digest_json([entry_key,contract_sha,native['input_sha256']])
            if not rejection:
                payload = _strict_replay_payload(payload,contract,store,workspace)
    except TaskArgumentsError as error:
        if rejection is None:
            rejection = ('invalid_task_arguments',str(error))
            argument_error = error
    except (ValueError, TypeError, OSError):
        rejection = rejection or ('workspace_violation','request must contain valid parameters and '
                                  'regular files inside the configured workspace without symlinks')
    # The receipt and its request hash are durable before starting any executor.
    receipt = store.record('rpe_task_received', native)
    if rejection:
        result = {'status':'rejected', 'error':{'code':rejection[0],'message':rejection[1]}}
        if argument_error is not None:
            result['error'].update(type='TaskArgumentsError',fields=argument_error.fields,
                                  allowed_parameters=argument_error.allowed_parameters)
    elif replay_result is not None:
        result = _compact(replay_result)
    else:
        env = os.environ.copy()
        package_root = str(Path(__file__).resolve().parents[2])
        env['PYTHONPATH'] = package_root
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        argv = [python, '-B', '-m', 'rpe_harness', 'events', 'submit', '--event', '-',
                '--db', str(store.path)]
        try:
            if ('RPE_HERMES_BROKER_URL' in os.environ or 'RPE_HERMES_BROKER_TOKEN' in os.environ):
                envelope = _broker_exchange(payload, receipt['ingest_event_id'], native)
                decoded, returncode = envelope['result'], envelope['returncode']
            else:
                child = subprocess.run(argv, input=json.dumps(payload, ensure_ascii=False, allow_nan=False),
                                       capture_output=True, text=True, cwd=workspace, env=env, timeout=120)
                decoded, returncode = json.loads(child.stdout), child.returncode
            if (not isinstance(decoded, dict)
                    or decoded.get('status') not in {'succeeded', 'rejected', 'failed', 'interrupted', 'cancelled',
                                                    'received', 'running', 'error'}
                    or (decoded.get('status') == 'succeeded' and returncode != 0)
                    or (decoded.get('status') == 'cancelled' and returncode != 1)):
                raise ValueError('invalid Harness response')
            if decoded['status'] == 'succeeded' and (
                    not isinstance(decoded.get('run_id'), str) or not decoded['run_id']
                    or not isinstance(decoded.get('verification'), dict)
                    or decoded['verification'].get('passed') is not True
                    or not isinstance(decoded.get('artifact'), dict)
                    or decoded['artifact'].get('published') is not True):
                raise ValueError('Harness success has no verified published artifact')
            result = _compact(decoded)
        except (subprocess.TimeoutExpired, TimeoutError):
            result = {'status': 'failed', 'error': {'code': 'harness_timeout',
                      'message': 'Harness execution timed out'}}
        except (ValueError, TypeError):
            result = {'status': 'failed', 'error': {'code': 'harness_protocol_error',
                      'message': 'Harness did not return a valid JSON result'}}
        except OSError:
            result = {'status': 'failed', 'error': {'code': 'harness_launch_error',
                      'message': 'Harness process could not start'}}
    error = result.get('error') or {}
    store.record('rpe_task_returned', {**native, 'receipt_id':receipt['ingest_event_id'],
                 'run_id': result.get('run_id'),
                 'status': result.get('status'), 'error_code': error.get('code'),
                 **({'error_type':'TaskArgumentsError','error':{'type':'TaskArgumentsError',
                      'code':error['code']}} if argument_error is not None else {})})
    result['receipt_id'] = receipt['ingest_event_id']
    for key in ('contract_sha256','input_sha256'):
        if key in native:
            result[key] = native[key]
    return json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


class _ProducerPolicy:
    """Constrain generation only; successful writes remain untrusted proposals."""
    ids = ('session_id', 'task_id', 'turn_id', 'api_request_id', 'tool_call_id')

    def __init__(self, workspace, store, error_path):
        self.target = workspace / 'candidate.py'
        self.store, self.error_path = store, error_path
        self.lock = threading.RLock()
        self.policies, self.pending, self.completed = {}, {}, {}

    def identity(self, context, tool=False):
        values = tuple(context.get(key) for key in self.ids[:5 if tool else 4])
        if any(type(value) is not str or not value or len(value) > 256 for value in values):
            raise ValueError('producer requires complete native call identity')
        return values

    def policy(self, request, **context):
        try:
            identity = self.identity(context)
            tools = request.get('tools') if isinstance(request, dict) else None
            if (not isinstance(tools, list) or len(tools) != 1 or not isinstance(tools[0], dict)
                    or tools[0].get('type') != 'function' or not isinstance(tools[0].get('function'), dict)
                    or tools[0]['function'].get('name') != 'write_file'):
                raise ValueError('producer requires exactly the write_file tool')
            with self.lock:
                choice = 'none' if identity[:3] in self.completed else 'write_file'
                self.policies[identity] = choice
            rewritten = {**request, 'parallel_tool_calls': False, 'tool_choice': (
                {'type': 'function', 'function': {'name': 'write_file'}} if choice == 'write_file' else 'none')}
            # The Xiaomi profile leaves generic reasoning effort off the wire.
            # Use its documented OpenAI-SDK body fields in this explicit profile.
            extra = rewritten.get('extra_body') or {}
            if not isinstance(extra, dict):
                raise ValueError('producer extra_body must be an object')
            extra = dict(extra)
            for controlled in ('max_tokens', 'max_completion_tokens', 'tools', 'tool_choice', 'parallel_tool_calls'):
                extra.pop(controlled, None)
            rewritten['extra_body'] = {**extra, 'thinking': {'type': 'disabled'}}
            rewritten.pop('max_tokens', None)
            rewritten['max_completion_tokens'] = 8192
            return {'request': rewritten, 'source': 'rpe_harness', 'reason': 'producer_only'}
        except (OSError, ValueError, TypeError):
            _mark_observer_failure(self.error_path, 'producer_request_policy')
            raise

    def arguments(self, args):
        if (not isinstance(args, dict) or set(args) != {'path', 'content'}
                or type(args['path']) is not str or type(args['content']) is not str
                or args['path'] not in ('candidate.py', './candidate.py', str(self.target))):
            raise ValueError('producer requires the exact candidate path and content')
        raw = args['content'].encode('utf-8')
        if not 1 <= len(raw) <= 65536:
            raise ValueError('producer content exceeds bounds')
        return raw

    def proof(self, args, result):
        raw = self.arguments(args)
        result = json.loads(result) if isinstance(result, str) else None
        if (not isinstance(result, dict) or result.get('verified') is not True or result.get('error')
                or type(result.get('bytes_written')) is not int or result['bytes_written'] != len(raw)):
            raise ValueError('producer requires a verified matching write result')
        descriptor = os.open(self.target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_size != len(raw):
                raise ValueError('producer candidate must be a bounded regular file')
            chunks, size = [], 0
            while size <= 65536:
                chunk = os.read(descriptor, 65537 - size)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
            after = os.fstat(descriptor)
            current = self.target.lstat()
            if (b''.join(chunks) != raw or not stat.S_ISREG(current.st_mode)
                    or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
                       (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                    or (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino)):
                raise ValueError('producer write bytes changed')
        finally:
            os.close(descriptor)
        return {'verified': True, 'bytes_written': len(raw), 'arguments_sha256': _digest_json(args),
                'content_sha256': hashlib.sha256(raw).hexdigest(),
                'target_path_sha256': hashlib.sha256(str(self.target).encode()).hexdigest()}

    def api_observed(self, identity):
        rows = self.store.list(identity[0])
        def same(row):
            return tuple(row.get(key) for key in self.ids[:4]) == identity[:4]
        pre = [row for row in rows if row['kind'] == 'pre_api_request' and same(row)]
        post = [row for row in rows if row['kind'] == 'post_api_request' and same(row)]
        return (self.policies.get(identity[:4]) == 'write_file' and len(pre) == len(post) == 1
                and pre[0].get('request_tool_choice') == 'write_file'
                and pre[0].get('request_parallel_tool_calls') is False
                and pre[0].get('request_tool_names') == ['write_file']
                and post[0].get('model_tool_calls', []).count(
                    {'tool_call_id': identity[4], 'tool_name': 'write_file'}) == 1
                and not any(row['kind'] == 'api_request_error' and same(row) for row in rows))

    def guard(self, tool_name, args, next_call, **context):
        try:
            identity = self.identity(context, tool=True)
            if tool_name != 'write_file':
                raise ValueError('producer permits only write_file')
            self.arguments(args)
            with self.lock:
                if identity[:3] in self.completed or identity in self.pending or not self.api_observed(identity):
                    raise ValueError('producer call lacks active observed API policy')
                try:
                    self.target.lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError('producer cannot overwrite an existing path')
                result = next_call(args)
                try:
                    self.pending[identity] = self.proof(args, result)
                except (OSError, ValueError, TypeError, UnicodeError):
                    # A real tool failure cannot be upgraded into write proof.
                    pass
                return result
        except (OSError, ValueError, TypeError, UnicodeError, sqlite3.Error):
            return json.dumps({'error': {'code': 'producer_call_denied',
                'message': 'Producer call requires an observed write_file request and a new exact candidate path.'}})

    def observe_write(self, payload):
        try:
            identity = self.identity(payload, tool=True)
            with self.lock:
                expected = self.pending.get(identity)
                if expected is None or payload.get('status') != 'ok' or not self.api_observed(identity):
                    return None
                proof = self.proof(payload.get('args'), payload.get('result'))
                pre = [row for row in self.store.list(identity[0]) if row['kind'] == 'pre_tool_call'
                       and tuple(row.get(key) for key in self.ids) == identity]
                posts = [row for row in self.store.list(identity[0]) if row['kind'] == 'post_tool_call'
                         and tuple(row.get(key) for key in self.ids) == identity]
                if (proof != expected or len(pre) != 1 or posts or pre[0].get('tool_name') != 'write_file'
                        or pre[0].get('arguments_sha256') != proof['arguments_sha256']):
                    return None
                payload.update(proof)
                return identity
        except (OSError, ValueError, TypeError, UnicodeError, sqlite3.Error):
            return None


def register(ctx) -> None:
    """Register native observers in both comparison arms and an optional Harness task tool."""
    if os.environ.get('RPE_HERMES_ENTRY_MODE') == 'delivery':
        # A user slash command, deliberately separate from model tools and auto-execution.
        from .hermes_delivery import register_delivery
        register_delivery(ctx)
        return
    db = Path(os.environ['RPE_HERMES_DB']).expanduser()
    workspace = Path(os.environ['RPE_HERMES_WORKSPACE']).expanduser()
    if not db.is_absolute() or not workspace.is_absolute() or not workspace.is_dir():
        raise ValueError('explicit absolute DB and existing workspace paths are required')
    workspace = workspace.resolve(strict=True)
    store = HostEventStore(db)
    error_path = Path(os.environ.get('RPE_HERMES_ERROR_PATH',
                                    str(store.path) + '.observer-errors')).expanduser()
    if not error_path.is_absolute():
        raise ValueError('RPE_HERMES_ERROR_PATH must be an absolute path')
    native_config = None
    native_config_path = os.environ.get('RPE_HERMES_SKILL_CONFIG')
    if native_config_path:
        config_path = Path(native_config_path)
        if config_path.is_symlink() or config_path.stat().st_size>8*1_048_576:
            raise ValueError('invalid native skill observation config')
        native_config = json.loads(config_path.read_text())
    producer = None
    native_evidence = None
    native_execution = None
    if os.environ.get('RPE_HERMES_NATIVE_EVIDENCE_CONFIG'):
        if os.environ.get('RPE_HERMES_TOOL_ENABLED') != '0':
            raise ValueError('native evidence requires native tools only')
        from .hermes_native import NativeEvidenceObserver
        evidence_path = Path(os.environ['RPE_HERMES_NATIVE_EVIDENCE_CONFIG'])
        if evidence_path.is_symlink() or evidence_path.stat().st_size > 65536:
            raise ValueError('invalid native evidence configuration file')
        evidence_config = json.loads(evidence_path.read_text())
        if evidence_config.get('workspace') != str(workspace):
            raise ValueError('native evidence workspace differs')
        native_evidence = NativeEvidenceObserver(evidence_config)
    if os.environ.get('RPE_HERMES_NATIVE_EXECUTION_CONFIG'):
        if os.environ.get('RPE_HERMES_TOOL_ENABLED') != '0':
            raise ValueError('native execution evidence requires native tools only')
        from .hermes_native_process import NativeExecutionObserver
        execution_path = Path(os.environ['RPE_HERMES_NATIVE_EXECUTION_CONFIG'])
        if execution_path.is_symlink() or execution_path.stat().st_size > 65536:
            raise ValueError('invalid native execution evidence configuration file')
        execution_config = json.loads(execution_path.read_text())
        if execution_config.get('workspace') != str(workspace):
            raise ValueError('native execution evidence workspace differs')
        native_execution = NativeExecutionObserver(execution_config)
    if os.environ.get('RPE_HERMES_ENTRY_MODE') == 'producer':
        if os.environ.get('RPE_HERMES_TOOL_ENABLED', '0') != '0' or native_config_path:
            raise ValueError('producer entry requires no Harness tool or skill catalog')
        producer = _ProducerPolicy(workspace, store, error_path)

    finisher = None
    if os.environ.get('RPE_HERMES_NATIVE_FINISH_ENABLED') == '1':
        if os.environ.get('RPE_HERMES_TOOL_ENABLED') != '0':
            raise ValueError('native finish requires native tools')
        from . import hermes_native_finish
        finisher = hermes_native_finish.NativeTurnFinisher(
            native_evidence.config if native_evidence else None,
            native_execution.config if native_execution else None)
        hermes_native_finish._FINISHER = finisher

    def observer(kind):
        def observe(**payload):
            producer_write = None
            if kind in ('pre_tool_call','post_tool_call') and isinstance(payload.get('args'),dict):
                payload['arguments_sha256'] = _digest_json(payload['args'])
            if native_evidence is not None and kind == 'pre_tool_call':
                native_evidence.before(payload)
            if native_execution is not None and kind == 'pre_tool_call':
                native_execution.before(payload)
            if kind == 'post_tool_call' and os.environ.get('RPE_HERMES_TOOL_ENABLED') == '0':
                try:
                    native_result = json.loads(payload.get('result',''))
                except (ValueError,TypeError):
                    native_result = None
                if isinstance(native_result,dict) and payload.get('status') == 'ok':
                    if payload.get('tool_name') == 'terminal' and type(native_result.get('exit_code')) is int:
                        payload['tool_exit_code'] = native_result['exit_code']
                        payload['status'] = 'succeeded' if native_result['exit_code']==0 else 'failed'
                    elif payload.get('tool_name') == 'skill_view' and native_config:
                        from .hermes_skill_source import _verified_native_skill_source
                        args = payload.get('args')
                        if type(args) is dict and set(args) == {'name'} and isinstance(args['name'], str):
                            matching = [row for row in native_config['entries'] if row.get('load_name') == args['name']]
                            if len(matching) == 1:
                                row = matching[0]
                                try:
                                    path = _verified_native_skill_source(native_result, path=row['skill_path'],
                                        root=native_config['materialized_root'], skill_sha256=row['skill_sha256'],
                                        name=row['name'])
                                except (OSError, ValueError, TypeError, KeyError):
                                    pass  # Preserve the ordinary native event without a skill-load receipt.
                                else:
                                    payload.update(status='loaded', skill_id=row['skill_id'],
                                        snapshot_id=native_config['snapshot_id'], skill_sha256=row['skill_sha256'],
                                        content_sha256=row['skill_sha256'], skill_source_path=path)
            if kind == 'post_tool_call' and payload.get('tool_name') == 'rpe_task':
                try:
                    result = json.loads(payload.get('result', ''))
                except (ValueError, TypeError):
                    result = None
                if isinstance(result, dict):
                    for key in ('run_id','receipt_id','contract_sha256','input_sha256'):
                        if isinstance(result.get(key),str):
                            payload[key] = result[key]
            if producer is not None and kind == 'post_tool_call' and payload.get('tool_name') == 'write_file':
                producer_write = producer.observe_write(payload)
            try:
                store.record(kind, payload)
                if finisher is not None:
                    finisher.record(kind, _metadata(payload))
                if native_evidence is not None and kind == 'post_tool_call':
                    for receipt in native_evidence.after(payload):
                        receipt_kind = receipt.pop('kind')
                        store.record(receipt_kind, receipt)
                        if finisher is not None:
                            finisher.record(receipt_kind, _metadata(receipt))
                if native_execution is not None and kind == 'post_tool_call':
                    for receipt in native_execution.after(payload):
                        receipt_kind = receipt.pop('kind')
                        store.record(receipt_kind, receipt)
                        if finisher is not None:
                            finisher.record(receipt_kind, _metadata(receipt))
            except (sqlite3.Error, OSError, ValueError):
                logger.error('Hermes observer persistence failed for %s', kind)
                try:
                    _mark_observer_failure(error_path, kind)
                except (OSError, ValueError):
                    logger.error('Hermes observer failure marker could not be persisted')
                raise
            if producer_write is not None:
                with producer.lock:
                    producer.completed[producer_write[:3]] = producer.pending.pop(producer_write)
            return None
        return observe

    for hook in _HOOKS:
        ctx.register_hook(hook, observer(hook))
    enabled = os.environ.get('RPE_HERMES_TOOL_ENABLED', '0')
    if enabled not in ('0', '1'):
        raise ValueError('RPE_HERMES_TOOL_ENABLED must be 0 or 1')
    if producer is not None:
        ctx.register_middleware('llm_request', producer.policy)
        ctx.register_middleware('tool_execution', producer.guard)
        return
    if enabled == '0':
        return
    python = str(Path(os.environ['RPE_HARNESS_PYTHON']).expanduser().absolute())
    if not Path(python).is_file() or not os.access(python, os.X_OK):
        raise ValueError('RPE_HARNESS_PYTHON must point to an executable Python')

    from .hermes_gate import contract_for, read_run, request_input_sha, _same_call, _verify_run
    entry_mode = os.environ.get('RPE_HERMES_ENTRY_MODE','optional')
    if entry_mode == 'review':
        from .hermes_review import register_review_workflow
        register_review_workflow(ctx,store=store,workspace=workspace,python=python,error_path=error_path)
        return
    if entry_mode == 'clean':
        from .hermes_clean import register_clean_workflow
        register_clean_workflow(ctx,store=store,workspace=workspace,python=python,error_path=error_path)
        return
    if entry_mode == 'address':
        from .hermes_address import register_address_workflow
        register_address_workflow(ctx,store=store,workspace=workspace,python=python,error_path=error_path)
        return
    if entry_mode == 'skills':
        from .hermes_skills import register_skill_workflow
        register_skill_workflow(ctx,store=store,workspace=workspace,python=python,error_path=error_path)
        return
    if entry_mode not in ('optional','strict'):
        raise ValueError('entry mode must be optional or strict')
    strict = entry_mode == 'strict'
    entry_key = os.environ.get('RPE_HERMES_ENTRY_KEY') if strict else None
    if strict and not entry_key:
        raise ValueError('strict entry requires a trusted entry key')
    max_attempts = int(os.environ.get('RPE_HERMES_MAX_TASK_ATTEMPTS','3'))
    if not 1 <= max_attempts <= 20:
        raise ValueError('task attempt limit must be between 1 and 20')
    required_request = None
    fixed_path = os.environ.get('RPE_HERMES_REQUIRED_REQUEST_PATH')
    if fixed_path:
        path = Path(fixed_path)
        if not path.is_absolute() or path.is_symlink() or path.stat().st_size > 1_048_576:
            raise ValueError('invalid fixed contract file')
        required_request = _prepare_request({'request':json.loads(path.read_text())},workspace,None)
        contract_for(required_request,workspace)
    input_sha = os.environ.get('RPE_HERMES_INPUT_SHA256')
    if required_request is not None and not input_sha:
        input_sha = request_input_sha(required_request,workspace)
    required_contract_sha=_digest_json(contract_for(required_request,workspace)) if required_request is not None else None
    admission_lock = threading.Lock()
    attempts = {}
    request_policies = {}

    def terminal(session_id, turn_id):
        rows = [e for e in store.list(session_id) if e.get('turn_id')==turn_id]
        for post in reversed(rows):
            if post['kind']!='post_tool_call' or post.get('tool_name')!='rpe_task' or not post.get('run_id'):
                continue
            receipt = next((e for e in rows if e['kind']=='rpe_task_received'
                            and e['ingest_event_id']==post.get('receipt_id')
                            and _same_call(post,e) and e.get('entry_key')==entry_key), None)
            returned = next((e for e in rows if e['kind']=='rpe_task_returned'
                             and e.get('receipt_id')==post.get('receipt_id')
                             and _same_call(post,e) and e.get('run_id')==post.get('run_id')), None)
            if (receipt is None or returned is None or
                    not any(e['kind']=='pre_tool_call' and _same_call(post,e) for e in rows)):
                continue
            try:
                run = read_run(store.path,post['run_id'])
                if (returned.get('status')!=run.get('status') or
                        (run.get('status')=='rejected' and returned.get('error_code')!=
                         (run.get('error') or {}).get('code'))):
                    continue
                contract_sha=receipt.get('contract_sha256')
                original_sha=receipt.get('input_sha256')
                if (not contract_sha or not original_sha or
                        _digest_json(_recorded_contract(run['event']))!=contract_sha or
                        run['event'].get('event_id')!='entry-'+_digest_json([entry_key,contract_sha,original_sha]) or
                        (required_contract_sha is not None and contract_sha!=required_contract_sha) or
                        (input_sha is not None and original_sha!=input_sha)):
                    continue
                # A linked durable terminal outcome closes admission permanently.
                # Later damage to source/output must never authorize reinterpretation.
                if run['status']=='succeeded':
                    verification,artifact=run.get('verification') or {},run.get('artifact') or {}
                    if (verification.get('passed') is not True or artifact.get('published') is not True or
                            verification.get('input_sha256')!=original_sha or artifact.get('input_sha256')!=original_sha):
                        continue
                elif (run['status'] not in {'rejected', 'cancelled'} or
                      run['status'] == 'rejected' and not (run.get('error') or {}).get('code')):
                    continue
            except (OSError,ValueError,TypeError,KeyError,AttributeError,sqlite3.Error):
                continue
            return run,post,receipt
        return None

    def policy(request, session_id='', turn_id='', **kwargs):
        if not strict:
            return None
        try:
            rewritten = dict(request)
            rewritten['parallel_tool_calls'] = False
            identity=(session_id,kwargs.get('task_id'),turn_id,kwargs.get('api_request_id'))
            if any(not isinstance(value,str) or not value for value in identity):
                raise ValueError('native API request identity required')
            choice='rpe_task' if terminal(session_id,turn_id) is None else 'none'
            rewritten['tool_choice'] = ({'type':'function','function':{'name':'rpe_task'}}
                                         if choice=='rpe_task' else 'none')
            with admission_lock:
                request_policies[identity]=choice
            return {'request':rewritten,'source':'rpe_harness','reason':'required_entry'}
        except (OSError,ValueError,TypeError,sqlite3.Error):
            _mark_observer_failure(error_path,'llm_request_policy')
            raise

    def bind_call(tool_name, args, next_call, **context):
        if tool_name!='rpe_task':
            return next_call(args)
        real = {key:context.get(key) for key in
                ('session_id','task_id','turn_id','api_request_id','tool_call_id')}
        token = _CALL_CONTEXT.set(real)
        try:
            return next_call(args)
        finally:
            _CALL_CONTEXT.reset(token)

    ctx.register_middleware('tool_execution',bind_call)
    if strict:
        ctx.register_middleware('llm_request',policy)

    def handle(args, task_id=None, session_id=None, **kwargs):
        attempt = None
        admission_error = None
        replay_result = None
        replay_input_sha = input_sha
        if strict:
            identity = _CALL_CONTEXT.get()
            turn_id = identity.get('turn_id')
            if (any(not isinstance(identity.get(key),str) or not identity[key] for key in
                    ('session_id','task_id','turn_id','api_request_id','tool_call_id'))
                    or identity.get('session_id')!=session_id or identity.get('task_id')!=task_id):
                admission_error = ('entry_context_missing','native task execution context required')
            with admission_lock:
                key = (session_id,turn_id)
                policy_key=tuple(identity.get(k) for k in ('session_id','task_id','turn_id','api_request_id'))
                observed=[e for e in store.list(session_id) if e['kind']=='pre_api_request'
                          and tuple(e.get(k) for k in ('session_id','task_id','turn_id','api_request_id'))==policy_key]
                # Actual pre-API policy has priority; an earlier rewrite cannot
                # authorize execution when another middleware changed it to none.
                actual_choice=observed[0].get('request_tool_choice') if len(observed)==1 else None
                recorded_choice=request_policies.get(policy_key)
                if actual_choice=='none' or recorded_choice=='none':
                    admission_error=admission_error or ('entry_policy_none','this API request forbids task execution')
                elif (actual_choice!='rpe_task' or recorded_choice!='rpe_task'
                      or observed[0].get('request_parallel_tool_calls') is not False
                      or observed[0].get('request_tool_names')!=['rpe_task']):
                    admission_error=admission_error or ('entry_policy_missing','complete native API policy required')
                outcome=terminal(session_id,turn_id) if not admission_error else None
                if outcome is not None:
                    run,post,receipt=outcome
                    # Re-delivery of the very same named native call is a read-only
                    # replay. New calls in this turn cannot create another contract.
                    try:
                        candidate=_prepare_request(args,workspace,session_id) if _same_call(identity,post) else None
                        valid_replay=(candidate is not None and
                            _execution_identity(candidate)==_execution_identity(run['event']) and
                            contract_for(candidate,workspace)==contract_for(run['event'],workspace) and
                            request_input_sha(candidate,workspace)==receipt.get('input_sha256'))
                        if valid_replay:
                            # Fresh files decide whether a read-only replay can
                            # report success; failure cannot reopen this turn.
                            _verify_run(run,receipt,workspace,required_request)
                    except (ValueError,TypeError,OSError):
                        valid_replay=False
                    if valid_replay:
                        replay_result=run
                        replay_input_sha=receipt['input_sha256']
                        attempt=receipt.get('task_attempt')
                    else:
                        admission_error=('entry_closed','this turn already has an acceptable durable outcome')
                if replay_result is None:
                    attempts[key] = attempts.get(key,0)+1
                    attempt = attempts[key]
                if replay_result is None and attempt > max_attempts:
                    admission_error = ('task_attempt_limit','bounded task argument attempts exhausted')
        return _execute(args, store=store, workspace=workspace, python=python,
                        task_id=task_id, session_id=session_id,entry_key=entry_key,
                        required_request=required_request,input_sha=replay_input_sha,
                        task_attempt=attempt,admission_error=admission_error,replay_result=replay_result)

    properties = {
        'capability':{'type':'string','enum':['tabular.deduplicate','json.normalize']},
        'style':{'type':'string','enum':['pretty','minify']},
        'input_path':{'type':'string','minLength':1},
        'output_path':{'type':'string','minLength':1},
        'key_columns':{'type':'array','minItems':1,'items':{'type':'string','minLength':1}},
        'goal':{'type':'string','minLength':1},
        'constraints':{'type':'array','items':{'type':'string','enum':[
            'preserve_original','preserve_order','preserve_formulas']}},
        'sheet':{'type':'string'},'keep':{'type':'string','enum':['first']},
        'encoding':{'type':'string'},'delimiter':{'type':'string'},
    }
    ctx.register_tool(name='rpe_task', toolset='rpe_harness', handler=handle, schema={
        'name': 'rpe_task',
        'description':'Execute an explicit capability with independently verified output. '
                      'Use capability json.normalize with required style pretty or minify to change '
                      'only JSON whitespace; do not pass tabular options. Missing capability selects '
                      'tabular.deduplicate, requiring key_columns and keeping first records in order. '
                      'Pass input_path, a new output_path and a short goal; paths are workspace relative. '
                      'For XLSX name the sheet and use preserve_formulas when required. '
                      'Unsupported formats and unsafe dependencies are durably rejected. '
                      'The returned durable status is authoritative.',
        'parameters':{'type':'object','properties':properties,
                      'required':['input_path','output_path','goal'],
                      'additionalProperties':False},
    })
