"""Opt-in host-bound file delivery. No model, approval or execution in prepare."""
from __future__ import annotations

import codecs
import csv
import hashlib
import io
from pathlib import Path
import re

from .host_api import HostAPI, TrustedHostAction
from .intent import _path
from .json_verification import MAX_INPUT_BYTES, inspect_json_bytes, verify_json_normalization
from .path_binding import read_regular_file
from .skill_catalog import _absolute


# Keep the admission language deliberately narrow. Never discard a trailing instruction.
_COMMAND = re.compile(
    r'按\s*((?:「[^「」\r\n]+」)+)\s*去重\s*[,，]\s*保留首条\s*[,，]\s*'
    r'另存为\s*([\w-]{1,100}\.csv)\s*[。]?')
_MAX_INPUT = 4 * 1024 * 1024
_CAPABILITY = 'tabular.deduplicate'
_JSON = re.compile(
    r'(?P<action>(?ai:Minify|Pretty-print))[ \t]+(?P<source>[\w-]{1,100}\.(?ai:json))'
    r'[ \t]+(?ai:into)[ \t]+(?P<output>[\w-]{1,100}\.(?ai:json))\.?')


def _json_execution(task):
    match = _JSON.fullmatch(task.strip()) if isinstance(task, str) and len(task) <= 4096 else None
    if not match:
        raise ValueError('expected Minify or Pretty-print source.json into output.json')
    return {'input_path': match['source'], 'output_path': match['output'],
            'style': 'minify' if match['action'].lower() == 'minify' else 'pretty'}


def parse_delivery_request(task):
    """Read exact column names and destination from a complete user command."""
    match = _COMMAND.fullmatch(task.strip()) if isinstance(task, str) and len(task) <= 4096 else None
    if not match:
        raise ValueError('expected 按「列名」去重，保留首条，另存为 result.csv')
    keys = re.findall('「([^「」]+)」', match[1])
    if len(set(keys)) != len(keys) or len(keys) > 32 or any(not key.strip() for key in keys):
        raise ValueError('each key must be specified once')
    return keys, match[2]


def _records(raw):
    rows = []
    cells = 0
    for row in csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True):
        cells += len(row)
        if len(rows) > 100_000 or cells > 500_000:
            raise ValueError('CSV exceeds delivery preview limits')
        rows.append(row)
    if not rows or not rows[0] or any(not name.strip() for name in rows[0]):
        raise ValueError('missing header')
    if len(set(rows[0])) != len(rows[0]) or any(len(row) != len(rows[0]) for row in rows):
        raise ValueError('invalid CSV structure')
    return rows


def _retained(rows, keys):
    """Independent expectation from the request. Record 1 is the header."""
    columns = [rows[0].index(key) for key in keys]
    seen, kept, merged = {}, [], []
    for number, row in enumerate(rows[1:], 2):
        key = tuple(row[i] for i in columns)
        if not all(value.strip() for value in key):
            raise ValueError('empty key')
        if key not in seen:
            kept.append(number)
            seen[key] = number
        elif len(merged) < 10:
            merged.append({'kept': seen[key], 'removed': number})
    return kept, {'input_rows': len(rows)-1, 'output_rows': len(kept), 'key_columns': keys,
                  'removed_rows': len(rows)-1-len(kept), 'merged_records': merged}


def _stop(status, reason, **details):
    return {'status': status, 'reason': reason, **details}


def prepare_selected(api, task, context, selection):
    """Construct a proposal exclusively from a complete request and a pinned host selection."""
    if (type(selection) is not dict or set(selection) != {'path', 'sha256'}
            or type(selection['path']) is not str or not selection['path']
            or type(selection['sha256']) is not str or not re.fullmatch('[0-9a-f]{64}', selection['sha256'])):
        return _stop('needs_context', 'invalid_selection')
    attachment, digest = selection['path'], selection['sha256']
    try:
        execution = _json_execution(task)
    except ValueError:
        try:
            keys, output = parse_delivery_request(task)
        except ValueError:
            return _stop('needs_context', 'clarify_request')
        return _prepare_csv(api.db_path, context, task, attachment, output, keys, digest, api=api)
    try:
        root = Path(context['workspace'])
        source = Path(_path(attachment, root))
        if source != root / execution['input_path']:
            return _stop('conflict', 'input_path_mismatch')
        if Path(_path(execution['output_path'], root)).exists():
            return _stop('conflict', 'output_exists')
        draft = {'capability': 'json.normalize', 'execution': execution, 'unresolved': [],
                 'constraints': ['preserve_original', 'preserve_order'], 'requirements': [
                     {'text': '按原文要求排版 JSON 并另存新文件', 'quote': task,
                      'fields': ['/capability', '/execution/input_path', '/execution/output_path',
                                 '/execution/style']},
                     {'text': '保留原件和 JSON 词元顺序', 'quote': None, 'fields': ['/constraints']}]}
        return api.start_task({'task': task, 'draft': draft}, context, delivery_sha256=digest)
    except FileNotFoundError:
        return _stop('needs_context', 'missing_attachment')
    except (ValueError, OSError):
        return _stop('needs_context', 'invalid_json_or_path')


def bind_delivery(task, draft, workspace, digest):
    """Only the Host computes review metadata. Never take preview numbers from a caller."""
    if isinstance(draft, dict) and draft.get('capability') == 'json.normalize':
        expected = _json_execution(task)
        if draft.get('execution') != expected:
            raise ValueError('JSON request and execution differ')
        raw = read_regular_file(Path(_path(expected['input_path'], workspace)), max_bytes=MAX_INPUT_BYTES)
        if hashlib.sha256(raw).hexdigest() != digest:
            return None
        return {'preview': {**inspect_json_bytes(raw), 'style': expected['style']},
                'attachment_sha256': digest}
    keys, output = parse_delivery_request(task)
    try:
        execution = draft['execution']
        source = _path(execution['input_path'], workspace)
        if (draft['capability'] != _CAPABILITY or execution['key_columns'] != keys
                or execution['output_path'] != output or execution['keep'] != 'first'
                or execution['delimiter'] != ',' or execution['encoding'] not in ('utf-8', 'utf-8-sig')):
            raise ValueError('delivery contract mismatch')
        raw = read_regular_file(Path(source), max_bytes=_MAX_INPUT)
        if hashlib.sha256(raw).hexdigest() != digest:
            return None
        _, preview = _retained(_records(raw), keys)
    except (KeyError, TypeError, csv.Error) as exc:
        raise ValueError('invalid delivery request or CSV') from exc
    return {'preview': preview, 'attachment_sha256': digest}


def prepare_delivery(*, db_path, workspace, owner, session_id, task, attachment, output_path,
                     key_columns, expected_sha256=None, catalog_root=None, skill_snapshot_id=None):
    """Bind the selected input to the reviewed operation, independently checking the draft."""
    context = {'owner': owner, 'session_id': session_id, 'workspace': str(workspace),
               'source_ref': 'host-csv-delivery'}
    return _prepare_csv(db_path, context, task, attachment, output_path, key_columns,
                        expected_sha256, catalog_root, skill_snapshot_id)


def _prepare_csv(db_path, context, task, attachment, output_path, key_columns, expected_sha256,
                 catalog_root=None, skill_snapshot_id=None, *, api=None):
    if not attachment:
        return _stop('needs_context', 'missing_attachment')
    try:
        keys, requested_name = parse_delivery_request(task)
    except ValueError:
        return _stop('needs_context', 'clarify_request')
    if requested_name != output_path:
        return _stop('conflict', 'output_path_mismatch')
    if (type(key_columns) is not list or not key_columns or len(key_columns) > 32
            or any(type(k) is not str or not k.strip() for k in key_columns)
            or len(set(key_columns)) != len(key_columns)):
        return _stop('needs_context', 'invalid_keys')
    try:
        root = _absolute(context['workspace'])
        source = Path(_path(str(attachment), root))
        output = Path(_path(requested_name, root))
        if source.suffix.lower() != '.csv':
            return _stop('unsupported', 'csv_required')
        if output.exists():
            return _stop('conflict', 'output_exists')
        raw = read_regular_file(source, max_bytes=_MAX_INPUT)
    except FileNotFoundError:
        return _stop('needs_context', 'missing_attachment')
    except (ValueError, OSError, TypeError):
        return _stop('needs_context', 'invalid_workspace_or_attachment')
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        return _stop('conflict', 'attachment_changed')
    readiness = HostAPI.capabilities(db_path=db_path, catalog_root=catalog_root,
                                     skill_snapshot_id=skill_snapshot_id)['contract_readiness']
    selected = readiness.get(_CAPABILITY, {})
    if selected.get('status') != 'ready':
        return _stop('unsupported', selected.get('reason', 'not_executable'))
    try:
        if set(key_columns) != set(keys):
            rows = _records(raw)
            expected, preview = _retained(rows, keys)
            proposed, alternative = _retained(rows, key_columns)
            return _stop('conflict', 'key_columns_mismatch', requested=preview, proposed=alternative,
                         different_records=sorted(set(expected) ^ set(proposed))[:10])
    except (ValueError, csv.Error):
        return _stop('needs_context', 'invalid_csv_or_key')
    execution = {'key_columns': keys, 'input_path': str(source.relative_to(root)),
                 'output_path': requested_name, 'keep': 'first', 'delimiter': ',',
                 'encoding': 'utf-8-sig' if raw.startswith(codecs.BOM_UTF8) else 'utf-8'}
    draft = {'capability': _CAPABILITY, 'constraints': ['preserve_original', 'preserve_order'],
             'execution': execution, 'unresolved': [], 'requirements': [
                 {'text': '按指定列去重并保留首条，另存新文件', 'quote': task,
                  'fields': ['/capability', '/execution/key_columns', '/execution/keep',
                             '/execution/output_path']},
                 {'text': '使用宿主选定的 CSV，保持原件和行序', 'quote': None,
                  'fields': ['/constraints', '/execution/input_path', '/execution/encoding',
                             '/execution/delimiter']}]}
    request = {'task': task, 'draft': draft, 'catalog_root': str(catalog_root) if catalog_root else None,
               'skill_snapshot_id': skill_snapshot_id}
    try:
        if api is None:
            api = HostAPI(db_path)
        op = api.start_task(request, context, delivery_sha256=digest)
    except (ValueError, OSError):
        return _stop('needs_context', 'invalid_csv_or_key')
    if op['status'] != 'awaiting_confirmation':
        op.setdefault('reason', op.get('error_code', 'proposal_not_ready'))
    return op


def _audit_json(view, proposal):
    # Derive the style and both paths from the saved text, not from the executor.
    workspace = _absolute(proposal['workspace'])
    expected = _json_execution(proposal['source']['raw'])
    binding = bind_delivery(proposal['source']['raw'], proposal['draft'], workspace,
                            proposal['input_sha256'])
    if binding is None:
        return {'passed': False, 'reason': 'source_changed'}
    if binding != view['host_context']['rpe_delivery_v1'] or binding['preview'] != view['delivery_preview']:
        return {'passed': False, 'reason': 'delivery_preview_mismatch'}
    output = Path(_path(expected['output_path'], workspace))
    artifact = view['artifact']
    if not artifact['published'] or output != Path(artifact['path']):
        return {'passed': False, 'reason': 'artifact_mismatch'}
    report = verify_json_normalization({
        'input_path': Path(_path(expected['input_path'], workspace)), 'input_sha256': proposal['input_sha256'],
        'staging_path': output, 'format': 'json', 'style': expected['style']})
    if not report['passed'] or report['output_sha256'] != artifact['sha256']:
        return {'passed': False, 'reason': 'artifact_mismatch'}
    return {'passed': True, **binding['preview'], 'input_sha256': report['input_sha256'],
            'output_sha256': report['output_sha256'], 'source_sha256': proposal['source']['source_sha256']}


def audit_delivery(view):
    """Recompute the live business verdict. Never rewrite the historical execution receipt."""
    proposal = view['proposal']
    try:
        if proposal['draft']['capability'] == 'json.normalize':
            return _audit_json(view, proposal)
        keys, name = parse_delivery_request(proposal['source']['raw'])
        workspace = _absolute(proposal['workspace'])
        execution = proposal['draft']['execution']
        source = Path(_path(execution['input_path'], workspace))
        output = Path(_path(name, workspace))
        artifact = view['artifact']
        if (proposal['draft']['capability'] != _CAPABILITY
                or execution['key_columns'] != keys or execution['keep'] != 'first'
                or output != Path(artifact['path']) or not artifact['published']):
            raise ValueError('contract_mismatch')
        raw = read_regular_file(source, max_bytes=_MAX_INPUT)
        if hashlib.sha256(raw).hexdigest() != proposal['input_sha256']:
            return {'passed': False, 'reason': 'source_changed'}
        delivered = read_regular_file(output, max_bytes=2*_MAX_INPUT)
        if hashlib.sha256(delivered).hexdigest() != artifact['sha256']:
            return {'passed': False, 'reason': 'artifact_changed'}
        rows = _records(raw)
        expected, preview = _retained(rows, keys)
        binding = view['host_context']['rpe_delivery_v1']
        if (binding['attachment_sha256'] != proposal['input_sha256']
                or binding['preview'] != preview or view['delivery_preview'] != preview):
            return {'passed': False, 'reason': 'delivery_preview_mismatch'}
        if _records(delivered) != [rows[0], *(rows[i-1] for i in expected)]:
            return {'passed': False, 'reason': 'wrong_rows'}
        return {'passed': True, **preview, 'input_sha256': proposal['input_sha256'],
                'output_sha256': artifact['sha256'], 'source_sha256': proposal['source']['source_sha256']}
    except (KeyError, TypeError, ValueError, OSError, csv.Error):
        return {'passed': False, 'reason': 'cannot_verify_delivery'}


def execute_delivery(*, db_path, operation_id, action):
    """Only a trusted callback for an already confirmed delivery may run it."""
    if (type(action) is not TrustedHostAction or action.action != 'execute'
            or action.operation_id != operation_id or type(action.generation) is not int):
        return {'status': 'forbidden'}
    api = HostAPI(db_path)
    op = api.show_task(operation_id, action.owner)
    if 'delivery_preview' not in op or not op.get('confirmation_id'):
        return {'status': 'forbidden'}
    if action.generation != op['generation'] or action.digest != op['digest']:
        return {'status': 'stale'}
    return api.execute_task(operation_id, action.owner, confirmation_id=op['confirmation_id'])
