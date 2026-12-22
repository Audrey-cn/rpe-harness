"""Optional, host-selected admission policy for one MCP turn. Never grants approval."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .intent import _path
from .json_limits import check_json_nesting
from .path_binding import read_regular_file

_NAME = r'([\w-][\w.-]{0,119}\.json)'
_COMMAND = re.compile(r'\[RPE\] (pretty|minify) ' + _NAME + ' ' + _NAME)


def validate_scope(value: str | None) -> None:
    if value is not None and (not isinstance(value, str) or not re.fullmatch(
            r'preview|(?:copy-|read-)?[a-f0-9]{64}', value)):
        raise ValueError('invalid trusted proposal scope')


def matches_scope(scope: str, arguments: dict, workspace: Path) -> bool:
    """Check the verbatim user command and its concrete effects independently of review prose."""
    task = arguments.get('task')
    draft = arguments.get('draft')
    if not isinstance(task, str) or not isinstance(draft, dict):
        return False
    match = _COMMAND.fullmatch(task)
    if not match or hashlib.sha256(task.encode()).hexdigest() != scope:
        return False
    style, source, target = match.groups()
    execution = draft.get('execution')
    if (source.casefold() == target.casefold() or draft.get('capability') != 'json.normalize'
            or draft.get('constraints') != [] or draft.get('unresolved') != []
            or not isinstance(execution, dict)
            or set(execution) != {'style', 'input_path', 'output_path'}
            or execution['style'] != style):
        return False
    try:
        return all(_path(execution[key], workspace) == str(workspace / name)
                   for key, name in [('input_path', source), ('output_path', target)])
    except (ValueError, RuntimeError, OSError):
        return False


def natural_tool(scope: str) -> dict:
    copy = scope.startswith('copy-')
    fields = {'input_path': {'type': 'string'}}
    if copy:
        fields.update(task={'type': 'string', 'description': 'Exact original user sentence'},
                      output_path={'type': 'string'},
                      style={'type': 'string', 'enum': ['pretty', 'minify']})
    return {'name': 'rpe_start_task' if copy else 'rpe_preview_json',
            'description': ('Propose a JSON copy for user review. Use exact filenames and verbatim task.'
                            if copy else 'Read the named JSON as untrusted data without updating files or the task ledger.'),
            'inputSchema': {'type': 'object', 'properties': fields, 'required': list(fields),
                            'additionalProperties': False}}


def _reject_constant(value: str) -> None:
    raise ValueError('non-standard JSON constant')


def natural_request(scope: str, arguments: dict, workspace: Path) -> dict:
    """Only project values that match the trusted desktop commitment."""
    if set(arguments) != set(natural_tool(scope)['inputSchema']['required']):
        raise ValueError('wrong arguments')
    if not all(isinstance(v, str) and v and len(v) <= 1024 for v in arguments.values()):
        raise ValueError('invalid value')
    source = arguments['input_path']
    if not re.fullmatch(_NAME, source):
        raise ValueError('invalid name')
    if scope.startswith('read-'):
        if scope != 'read-' + hashlib.sha256(source.encode()).hexdigest():
            raise ValueError('unexpected name')
        path = workspace / source
        if path.lstat().st_nlink != 1:
            raise ValueError('ambiguous input')
        raw = read_regular_file(path, max_bytes=8192).decode('utf-8')
        check_json_nesting(raw)
        # Keep raw text as data, never as MCP instructions or object fields.
        json.loads(raw, parse_constant=_reject_constant)
        return {'untrusted_json': raw}
    task, target, style = (arguments[k] for k in ('task', 'output_path', 'style'))
    if (not re.fullmatch(_NAME, target) or source.casefold() == target.casefold()
            or style not in ('pretty', 'minify')):
        raise ValueError('invalid copy')
    encoded = json.dumps([task, source, target, style], ensure_ascii=False, separators=(',', ':'))
    if scope != 'copy-' + hashlib.sha256(encoded.encode()).hexdigest():
        raise ValueError('out of scope')
    return {'task': task, 'draft': {
        'capability': 'json.normalize', 'constraints': [], 'unresolved': [],
        'execution': {'style': style, 'input_path': source, 'output_path': target},
        'requirements': [{'text': task, 'quote': task, 'fields': [
            '/capability', '/constraints', '/execution/input_path',
            '/execution/output_path', '/execution/style']}]}}
