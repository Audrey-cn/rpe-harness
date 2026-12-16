"""D3-07 acceptance: capabilities self-description, error contracts, path hardening.

Covers what the platform reports about itself (metadata/schemas/readiness,
platform and sandbox gates, plugin load failures), that every ``ready``
capability can build a reviewable draft from that self-description alone, the
localized review render, inbox outcome display and the host exit-code matrix.
"""
import argparse
import builtins
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import types
from pathlib import Path

import pytest

from rpe_harness import capability_catalog
from rpe_harness.cli import _host_exit_code, main
from rpe_harness.contract_sdk import ContractPlugin, DEFAULT_REGISTRY
from rpe_harness.host_api import HostAPI, TrustedHostAction
from rpe_harness import inbox
from rpe_harness import mcp_server
from rpe_harness.mcp_server import StdioMCPServer
from rpe_harness.proposal import _rows as review_rows
from rpe_harness.proposal import render_review

_JSON_DRAFT = '{ "name" : [1, 2] }'


def _host(db, *argv):
    """Run one host subcommand through the real CLI parse/print/exit path."""
    return main(['host', *argv, '--db', str(db)])


def _example_value(schema):
    if 'enum' in schema:
        return schema['enum'][0]
    kind = schema.get('type')
    if kind == 'array':
        return [_example_value(schema['items'])]
    if kind == 'object':
        return {name: _example_value(prop) for name, prop in schema['properties'].items()
                if name in schema.get('required', ())}
    if kind == 'string':
        return 'x'
    if kind == 'integer':
        return 1
    if kind == 'boolean':
        return False
    return None


def _draft_for(metadata, schema, capability):
    """Build a reviewable draft using only the capability self-description.

    Input/output names carry the capability's first input format, because plan
    admission requires matching extensions; the model learns that from
    ``input_formats`` plus the workspace file list.
    """
    fmt = metadata['input_formats'][0]
    suffix = '.env' if fmt == 'env' else '.' + fmt
    execution = {'input_path': 'in' + suffix,
                 'output_path': 'out.csv' if capability == 'sqlite.query_export' else 'out' + suffix}
    for name in schema['required']:
        if name not in execution:
            execution[name] = _example_value(schema['properties'][name])
            if name == 'operations':
                # set operations require a value at plan admission
                items = schema['properties'][name]['items']
                for op in execution[name]:
                    if op['op'] == 'set' and 'value' not in op:
                        value_schema = items['properties'].get('value')
                        op['value'] = (_example_value(value_schema)
                                       if value_schema is not None else 1)
            elif name == 'query':
                execution[name] = 'SELECT 1'  # schema cannot carry valid SQL
            elif capability == 'tabular.filter' and execution.get('operator') in (
                    'equals', 'not_equals'):
                # schema marks value as required for these operators
                execution['value'] = 'x'
    requirements = [
        {'text': f'Use capability {capability}', 'quote': None, 'fields': ['/capability']},
        {'text': 'No extra constraints', 'quote': None, 'fields': ['/constraints']},
    ] + [{'text': f'Set {name}', 'quote': None, 'fields': [f'/execution/{name}']}
         for name in execution]
    return {'capability': capability, 'constraints': [], 'execution': execution,
            'requirements': requirements, 'unresolved': []}


def _materialize_input(workspace, fmt):
    target = workspace / ('in' + ('.env' if fmt == 'env' else '.' + fmt))
    if fmt == 'sqlite':
        connection = sqlite3.connect(target)
        connection.execute('CREATE TABLE t (x TEXT)')
        connection.execute('INSERT INTO t VALUES (?)', ('1',))
        connection.commit()
        connection.close()
    elif fmt == 'env':
        target.write_text('A=1\n')
    elif fmt == 'csv':
        target.write_text('x\n1\n')
    elif fmt == 'json':
        target.write_text('{ "name" : [1, 2] }')
    else:
        raise ValueError(f'no input fixture for format {fmt}')


def _start(api, workspace, capability='json.normalize', caps=None):
    caps = caps or HostAPI.capabilities()
    metadata = caps['contract_metadata'][capability]
    _materialize_input(workspace, metadata['input_formats'][0])
    draft = _draft_for(metadata, caps['contract_schemas'][capability], capability)
    return api.start_task({'raw': 'reviewable draft', 'draft': draft}, {
        'host_id': 'd3-test', 'owner': 'alice', 'session_id': 'd3-session',
        'workspace': str(workspace), 'source_ref': 'd3-acceptance'})


def _confirm(api, op, digest=None, generation=None):
    return api.confirm_task(op['operation_id'], digest if digest is not None else op['digest'],
                            TrustedHostAction(owner='alice', operation_id=op['operation_id'],
                                              generation=generation if generation is not None
                                              else op['generation'],
                                              digest=digest if digest is not None else op['digest'],
                                              actor='alice'))


def _caps(db_path):
    return HostAPI.capabilities(db_path=str(db_path))


# ---------------------------------------------------------------- capabilities

def test_capabilities_self_description_is_complete_and_backward_compatible(tmp_path):
    caps = _caps(tmp_path / 'runs.sqlite')
    names = caps['contracts']
    assert names and len(set(names)) == len(names)
    assert caps['methods'] == ['start', 'show', 'confirm', 'execute', 'cancel',
                               'reconcile', 'handoff']
    assert caps['trusted_confirmation_required'] is True and caps['mcp_stdio'] is True
    for name in names:
        meta = caps['contract_metadata'][name]
        assert set(meta) == {'capability', 'entry_id', 'contract_version', 'description',
                             'input_formats', 'required_execution', 'execution_fields',
                             'option_keys', 'constraints', 'platform_requirements',
                             'schema_status'}
        schema = caps['contract_schemas'][name]
        assert (schema is None) == (meta['schema_status'] == 'schema_pending')
        if schema is not None:
            assert schema['required'] == meta['required_execution']
            assert set(schema['required']) <= set(schema['properties'])
            assert schema['additionalProperties'] is False
        readiness = caps['contract_readiness'][name]
        assert readiness == {'status': 'ready'} or 'reason' in readiness
        assert meta['platform_requirements']['platforms'] and meta['contract_version'] >= 1
        assert caps['plugin_load_errors'] == []
    assert set(caps) >= {'schema_version', 'version', 'platform', 'sandbox_backend',
                         'sandbox_capabilities', 'contracts', 'contract_readiness',
                         'contract_metadata', 'contract_schemas', 'plugin_load_errors',
                         'catalog_sha256', 'methods', 'mcp_stdio', 'automatic_confirmation',
                         'automatic_execution', 'trusted_confirmation_required'}


def test_every_ready_capability_builds_a_reviewable_draft_from_capabilities(tmp_path):
    caps = _caps(tmp_path / 'runs.sqlite')
    ready = [name for name, state in caps['contract_readiness'].items()
             if state == {'status': 'ready'}]
    assert ready, 'this host must report a nonempty ready set'
    for name in ready:
        draft = _draft_for(caps['contract_metadata'][name], caps['contract_schemas'][name], name)
        rows, missing, errors = review_rows('construct from capabilities', draft)
        assert not missing and not errors, f'{name}: missing={missing} errors={errors}'
        assert rows and {row['fields'][0] for row in rows}


def test_ready_drafts_start_through_host_api(tmp_path):
    db = tmp_path / 'runs.sqlite'
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    api = HostAPI(db)
    caps = _caps(db)
    ready = [name for name, state in caps['contract_readiness'].items()
             if state == {'status': 'ready'}]
    assert ready, 'this host must report a nonempty ready set'
    for name in ready:
        op = _start(api, workspace, name, caps)
        assert op['status'] == 'awaiting_confirmation', (name, op.get('errors'))


def test_xlsx_inspect_is_unavailable_off_darwin(monkeypatch, tmp_path):
    for platform in ('linux', 'win32'):
        monkeypatch.setattr(capability_catalog, 'host_platform', lambda: platform)
        caps = _caps(tmp_path / 'runs.sqlite')
        readiness = caps['contract_readiness']['xlsx.inspect']
        assert readiness == {'status': 'unavailable', 'reason': 'platform_unsupported'}
        assert readiness != {'status': 'ready'}
        meta = caps['contract_metadata']['xlsx.inspect']
        assert meta['platform_requirements'] == {'platforms': ['darwin'], 'sandbox': 'sandbox-exec'}
        resolved = capability_catalog.CapabilityCatalog().resolve('xlsx.inspect')
        assert resolved['status'] == 'unsupported' and resolved['reason'] == 'platform_unsupported'
        assert caps['contract_readiness']['json.normalize'] == {'status': 'ready'}


def test_xlsx_inspect_unavailable_when_sandbox_exec_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(capability_catalog, 'host_platform', lambda: 'darwin')

    class WithoutSandboxExec(type(Path())):
        def is_file(self):
            if str(self) == '/usr/bin/sandbox-exec':
                return False
            return super().is_file()

    monkeypatch.setattr(capability_catalog, 'Path', WithoutSandboxExec)
    caps = _caps(tmp_path / 'runs.sqlite')
    assert caps['contract_readiness']['xlsx.inspect'] == {
        'status': 'unavailable', 'reason': 'sandbox_unavailable'}


def test_plugin_with_declared_options_is_schema_pending_not_ready(tmp_path):
    plugin = ContractPlugin(
        capability='acme.pending', executor_id='plugin/acme-pending', input_formats=('txt',),
        option_keys=('mode',),
        validate_options=lambda opts, raw: {},
        execute=lambda plan, raw: (b'', {}),
        verify=lambda plan, raw, staged: {'passed': True})
    DEFAULT_REGISTRY.register(plugin)
    try:
        caps = _caps(tmp_path / 'runs.sqlite')
        assert caps['contract_metadata']['acme.pending']['schema_status'] == 'schema_pending'
        assert caps['contract_schemas']['acme.pending'] is None
        assert caps['contract_readiness']['acme.pending'] == {
            'status': 'schema_pending', 'reason': 'schema_unavailable'}
        ready = {name for name, state in caps['contract_readiness'].items()
                 if state == {'status': 'ready'}}
        assert 'acme.pending' not in ready
    finally:
        DEFAULT_REGISTRY.unregister('acme.pending')


def test_plugin_load_errors_visible_in_api_cli_and_mcp(tmp_path, monkeypatch, capsys):
    broken = types.SimpleNamespace(
        name='broken', load=lambda: (_ for _ in ()).throw(RuntimeError('boom')))
    saved_loaded = DEFAULT_REGISTRY._entry_points_loaded
    saved_errors = list(DEFAULT_REGISTRY.load_errors)
    monkeypatch.setattr(DEFAULT_REGISTRY, '_entry_points_loaded', False)
    DEFAULT_REGISTRY.load_errors.clear()
    monkeypatch.setattr(DEFAULT_REGISTRY, 'load_errors', [])
    monkeypatch.setattr('rpe_harness.contract_sdk.entry_points', lambda group: [broken])
    try:
        caps = _caps(tmp_path / 'runs.sqlite')
        assert {'entry_point': 'broken', 'error': 'RuntimeError: boom'} in caps['plugin_load_errors']

        capsys.readouterr()
        code = _host(tmp_path / 'runs.sqlite', 'capabilities')
        assert code == 0
        assert {'entry_point': 'broken', 'error': 'RuntimeError: boom'} in \
            json.loads(capsys.readouterr().out)['plugin_load_errors']

        server = StdioMCPServer(db_path=tmp_path / 'runs.sqlite', owner='alice',
                                workspace=tmp_path)
        response = server.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                          'params': {'name': 'rpe_capabilities', 'arguments': {}}})
        assert {'entry_point': 'broken', 'error': 'RuntimeError: boom'} in \
            response['result']['structuredContent']['plugin_load_errors']
    finally:
        DEFAULT_REGISTRY.load_errors[:] = saved_errors
        DEFAULT_REGISTRY._entry_points_loaded = saved_loaded


# ------------------------------------------------------------- review render

_CANONICAL_ZH = (
    '任务要求审阅\n'
    '状态：awaiting_confirmation\n'
    '原始请求（完整保留；控制字符以转义形式显示）：\n'
    '  | Normalize input.json to out.json, minify.\n'
    '逐项要求与来源：\n'
    'r0001 Normalize | 字段：["/capability"] | source_quote | 引用："Normalize" | 字符范围：[0, 9]\n'
    '标准化执行合同（所有值均属于确认范围）：\n'
    '{"capability": "json.normalize", "constraints": [], "contract_version": 1, '
    '"execution": {"input_path": "/w/input.json", "output_path": "/w/out.json", "style": "minify"}}\n'
    '执行默认值（同样需要确认）：{}\n'
    '待澄清：[]\n'
    '缺少字段：[]\n'
    '问题：[]\n'
    '来源引用只证明原文位置，不证明自然语言语义完整。请对照完整原文检查遗漏、误解和默认值。\n'
    '确认表示信任的审阅者接受以上完整执行范围；模型输出、引用覆盖和草稿状态本身均不授予执行权限。')

_CANONICAL_DOC = {
    'status': 'awaiting_confirmation',
    'source': {'raw': 'Normalize input.json to out.json, minify.'},
    'requirements': [{'requirement_id': 'r0001', 'text': 'Normalize', 'fields': ['/capability'],
                      'origin': 'source_quote', 'quote': 'Normalize', 'span': [0, 9]}],
    'machine_contract': {'capability': 'json.normalize', 'constraints': [],
                         'contract_version': 1,
                         'execution': {'input_path': '/w/input.json',
                                       'output_path': '/w/out.json', 'style': 'minify'}},
    'draft': {}, 'missing': [], 'errors': [],
}


def test_render_review_zh_matches_canonical_output_and_en_localizes_only():
    assert render_review(_CANONICAL_DOC) == _CANONICAL_ZH
    en = render_review(_CANONICAL_DOC, locale='en')
    assert 'Task review' in en and 'Status: awaiting_confirmation' in en
    assert 'Original request (preserved verbatim' in en
    assert 'Requirements and sources:' in en
    assert 'Normalized execution contract' in en
    assert 'Confirmation means' in en
    assert '任务' not in en and '字段' not in en and '待澄清' not in en
    assert render_review(_CANONICAL_DOC) == _CANONICAL_ZH  # render is pure
    with pytest.raises(ValueError, match='locale'):
        render_review(_CANONICAL_DOC, locale='fr')


def test_review_summary_stays_canonical_when_en_render_is_used(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'in.json').write_text('{}')
    api = HostAPI(tmp_path / 'runs.sqlite')
    op = _start(api, workspace)
    view = api.show_task(op['operation_id'], 'alice')
    proposal = view['proposal']
    assert proposal['summary'] == render_review(proposal)
    assert proposal['summary'].startswith('任务要求审阅')
    assert 'Task review' in render_review(proposal, locale='en')
    assert api.show_task(op['operation_id'], 'alice')['proposal']['summary'] == \
        render_review(proposal)  # render never mutates the persisted summary


# -------------------------------------------------------------------- inbox

def test_inbox_pending_and_recent_carry_english_summary_and_outcome(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'in.json').write_text(_JSON_DRAFT)
    api = HostAPI(tmp_path / 'runs.sqlite')
    op = _start(api, workspace)
    pending = inbox.list_pending(api, owner='alice')
    assert pending[0]['operation_id'] == op['operation_id']
    assert pending[0]['summary'].startswith('任务要求审阅')
    assert 'Task review' in pending[0]['summary_en']
    _confirm(api, op)
    result = api.execute_task(op['operation_id'], 'alice',
                              confirmation_id=api.show_task(op['operation_id'], 'alice')
                              .get('confirmation_id'))
    assert result['status'] == 'succeeded'
    recent = inbox.list_recent(api, owner='alice')
    item = recent[0]
    assert item['status'] == 'succeeded' and item['verification']['passed'] is True
    assert item['artifact']['path'].endswith('out.json')
    assert 'Task review' in item['summary_en']
    assert 'Verification:' in inbox._render_html('csrf', tmp_path / 'runs.sqlite')
    assert 'Delivery verdict:' in inbox._render_html('csrf', tmp_path / 'runs.sqlite')


def _inbox_args(db, locale='zh'):
    return argparse.Namespace(db=str(db), owner='alice', web=False, json=False, locale=locale)


def test_inbox_interactive_approve_prints_artifact_and_verification(
        tmp_path, monkeypatch, capsys):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'in.json').write_text(_JSON_DRAFT)
    db = tmp_path / 'runs.sqlite'
    api = HostAPI(db)
    _start(api, workspace)
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr(builtins, 'input', lambda prompt: 'a')
    result = inbox._dispatch_inbox(_inbox_args(db))
    assert isinstance(result, dict) and result['status'] == 'ok'
    out = capsys.readouterr().out
    assert '-> status: succeeded' in out
    assert 'artifact: ' in out and 'out.json' in out
    assert '"passed": true' in out
    assert '   error: null' in out
    assert (workspace / 'out.json').read_text(encoding='utf-8').strip() == '{"name":[1,2]}'


def test_inbox_interactive_stale_approve_exits_nonzero_without_artifact(
        tmp_path, monkeypatch, capsys):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'in.json').write_text(_JSON_DRAFT)
    db = tmp_path / 'runs.sqlite'
    api = HostAPI(db)
    _start(api, workspace)
    (workspace / 'in.json').unlink()  # source changed after the draft was reviewed
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr(builtins, 'input', lambda prompt: 'a')
    assert inbox._dispatch_inbox(_inbox_args(db)) != 0
    out = capsys.readouterr().out
    assert '-> status: stale' in out
    assert 'artifact: none' in out


def test_inbox_interactive_approve_errors_are_structured_and_nonzero(
        tmp_path, monkeypatch, capsys):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'in.json').write_text(_JSON_DRAFT)
    db = tmp_path / 'runs.sqlite'
    api = HostAPI(db)
    _start(api, workspace)

    def broken_approve(*args, **kwargs):
        raise RuntimeError('approval store down')

    monkeypatch.setattr(inbox, 'approve_and_execute', broken_approve)
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr(builtins, 'input', lambda prompt: 'a')
    assert inbox._dispatch_inbox(_inbox_args(db)) != 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload['status'] == 'error' and payload['error_code'] == 'runtime_error'
    assert payload['error'] == 'approval store down'


# --------------------------------------------------------- host CLI exit codes

def test_host_exit_code_mapping():
    assert _host_exit_code({'status': 'needs_context'}, 'start') == 3
    for status in ('forbidden', 'stale', 'conflict', 'revoked', 'unsupported',
                   'rejected', 'too_late', 'error'):
        assert _host_exit_code({'status': status}, 'confirm') == 2
    for status in ('failed', 'interrupted'):
        assert _host_exit_code({'status': status}, 'execute') == 1
    assert _host_exit_code({'status': 'passed', 'passed': False}, 'execute') == 1
    assert _host_exit_code({'status': 'succeeded'}, 'execute') == 0
    assert _host_exit_code({'status': 'awaiting_confirmation'}, 'show') == 0
    assert _host_exit_code({'status': 'cancelled'}, 'cancel') == 0
    assert _host_exit_code({'status': 'cancelled'}, 'execute') == 2


def _op_via_cli(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'in.json').write_text(_JSON_DRAFT)
    db = tmp_path / 'runs.sqlite'
    api = HostAPI(db)
    op = _start(api, workspace)
    return workspace, db, api, op


def test_host_confirm_without_trusted_action_is_forbidden_nonzero(tmp_path, capsys):
    workspace, db, api, op = _op_via_cli(tmp_path)
    code = _host(db, 'confirm', op['operation_id'], '--digest', op['digest'],
                 '--generation', str(op['generation']), '--owner', 'alice')
    assert code == 2
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'forbidden' and out['error_code'] == 'trusted_action_required'
    assert '--trusted-action' in out['error']
    assert api.show_task(op['operation_id'], 'alice')['status'] == 'awaiting_confirmation'


def test_host_show_owner_isolation_and_awaiting_are_distinct(tmp_path, capsys):
    workspace, db, api, op = _op_via_cli(tmp_path)
    code = _host(db, 'show', op['operation_id'], '--owner', 'mallory')
    assert code == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'forbidden'
    assert _host(db, 'show', op['operation_id'], '--owner', 'alice') == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'awaiting_confirmation'


def test_host_confirm_wrong_digest_is_stale_nonzero(tmp_path, capsys):
    workspace, db, api, op = _op_via_cli(tmp_path)
    code = _host(db, 'confirm', op['operation_id'], '--digest', '0' * 64,
                 '--generation', str(op['generation']), '--owner', 'alice', '--trusted-action')
    assert code == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'stale'


def test_host_execute_without_confirmation_is_forbidden_nonzero(tmp_path, capsys):
    workspace, db, api, op = _op_via_cli(tmp_path)
    code = _host(db, 'execute', op['operation_id'], '--owner', 'alice',
                 '--confirmation-id', 'missing')
    assert code == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'forbidden'


def test_host_start_without_draft_is_needs_context_and_without_workspace_errors(
        tmp_path, capsys):
    workspace, db, api, op = _op_via_cli(tmp_path)
    code = _host(db, 'start', '--text', 'normalize input.json', '--owner', 'alice',
                 '--session-id', 's', '--workspace', str(workspace))
    assert code == 3
    assert json.loads(capsys.readouterr().out)['status'] == 'needs_context'
    code = _host(db, 'start', '--text', 'x', '--owner', 'alice', '--session-id', 's')
    assert code == 2
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'error' and 'workspace' in out['error']


def test_host_full_cli_cycle_and_help_surface(tmp_path, capsys):
    workspace, db, api, op = _op_via_cli(tmp_path)
    assert _host(db, 'confirm', op['operation_id'], '--digest', op['digest'],
                 '--generation', str(op['generation']), '--owner', 'alice',
                 '--trusted-action') == 0
    confirmation_id = json.loads(capsys.readouterr().out)['confirmation_id']
    assert _host(db, 'execute', op['operation_id'], '--owner', 'alice',
                 '--confirmation-id', confirmation_id) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'succeeded' and result['artifact']['path'].endswith('out.json')
    assert _host(db, 'show', op['operation_id'], '--owner', 'alice') == 0
    view = json.loads(capsys.readouterr().out)
    assert view['run']['verification']['passed'] is True
    assert (workspace / 'out.json').read_text(encoding='utf-8').strip() == '{"name":[1,2]}'

    with pytest.raises(SystemExit) as raised:
        main(['host', '--help'])
    assert raised.value.code == 0
    help_text = capsys.readouterr().out
    for method in ('capabilities', 'start', 'show', 'confirm', 'execute',
                   'cancel', 'reconcile', 'handoff'):
        assert method in help_text


# ------------------------------------------------------------- MCP error path

def test_mcp_tools_list_draft_oneof_matches_capability_schemas(tmp_path):
    db = tmp_path / 'runs.sqlite'
    server = StdioMCPServer(db_path=db, owner='alice', workspace=tmp_path)
    caps = _caps(db)
    response = server.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
    tools = {tool['name']: tool for tool in response['result']['tools']}
    draft = tools['rpe_start_task']['inputSchema']['properties']['draft']
    branches = {branch['properties']['capability']['const']: branch
                for branch in draft['oneOf']}
    schema_ready = {name for name, schema in caps['contract_schemas'].items()
                    if isinstance(schema, dict)}
    assert set(branches) == schema_ready
    assert draft['properties']['capability']['enum'] == [
        name for name in caps['contracts']
        if isinstance(caps['contract_schemas'][name], dict)]
    for name, branch in branches.items():
        assert branch['properties']['execution'] == caps['contract_schemas'][name]
        assert branch['required'] == ['capability', 'execution']
    assert branches['json.normalize']['properties']['execution']['properties']['style']['enum'] \
        == ['minify', 'pretty']


def test_mcp_start_task_precheck_is_structured_needs_context(tmp_path):
    server = StdioMCPServer(db_path=tmp_path / 'runs.sqlite', owner='alice',
                            workspace=tmp_path)
    caps = _caps(tmp_path / 'runs.sqlite')
    metadata = caps['contract_metadata']['json.normalize']
    draft = _draft_for(metadata, caps['contract_schemas']['json.normalize'], 'json.normalize')
    draft['requirements'] = draft['requirements'][:2]  # drop the input/output coverage rows
    response = server.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                      'params': {'name': 'rpe_start_task', 'arguments': {
                                          'task': 'run it', 'draft': draft}}})
    result = response['result']
    assert result['isError'] is True
    content = result['structuredContent']
    assert content['status'] == 'needs_context'
    assert 'No operation created' in content['error']
    assert any(field in content['missing'] for field in ('/execution/input_path',
                                                         '/execution/output_path'))
    assert isinstance(content['errors'], list)


def test_mcp_tool_errors_are_structured_iserror(tmp_path, monkeypatch):
    server = StdioMCPServer(db_path=tmp_path / 'runs.sqlite', owner='alice',
                            workspace=tmp_path)
    caps = _caps(tmp_path / 'runs.sqlite')
    message = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
               'params': {'name': 'rpe_start_task', 'arguments': {
                   'task': 'run it',
                   'draft': _draft_for(caps['contract_metadata']['json.normalize'],
                                       caps['contract_schemas']['json.normalize'],
                                       'json.normalize')}}}

    def raise_error(request, host_context):
        raise error

    for error, error_code in ((sqlite3.OperationalError('database is locked'), 'database_error'),
                              (RuntimeError('boom'), 'runtime_error')):
        monkeypatch.setattr(server.api, 'start_task', raise_error)
        response = server.handle_message(message)
        result = response['result']
        assert result['isError'] is True
        assert result['structuredContent'] == {
            'status': 'error', 'error_code': error_code, 'error': str(error)}


def test_mcp_serve_wraps_runtime_errors_as_jsonrpc_internal_error(tmp_path, monkeypatch):
    server = StdioMCPServer(db_path=tmp_path / 'runs.sqlite', owner='alice',
                            workspace=tmp_path)

    def boom(message):
        raise RuntimeError('kernel panic')

    monkeypatch.setattr(server, 'handle_message', boom)
    out = io.StringIO()
    assert server.serve(stdin=io.StringIO('{"jsonrpc":"2.0","id":7,"method":"ping"}\n'),
                        stdout=out) == 0
    payload = json.loads(out.getvalue())
    assert payload['error']['code'] == -32603
    assert payload['error']['data']['error_code'] == 'runtime_error'
    assert payload['error']['data']['error'] == 'kernel panic'


def test_mcp_dispatch_init_failure_is_jsonrpc_error(tmp_path, monkeypatch, capsys):
    def broken_server(*args, **kwargs):
        raise sqlite3.OperationalError('cannot open database')

    monkeypatch.setattr(mcp_server, 'StdioMCPServer', broken_server)
    args = argparse.Namespace(db=str(tmp_path / 'runs.sqlite'), owner='alice',
                              session_id='s', workspace=None, catalog_root=None,
                              skill_snapshot_id=None)
    assert mcp_server.dispatch_mcp(args) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload['error']['code'] == -32603
    assert payload['error']['data']['error_code'] == 'database_error'


# ------------------------------------------------------------------ paths

def test_trusted_workspace_resolves_symlinks_and_absolute_paths(tmp_path):
    if sys.platform == 'darwin':
        workspace = Path(tempfile.mkdtemp(dir='/tmp'))  # /tmp -> /private/tmp
    else:
        workspace = tmp_path / 'workspace'
    workspace.mkdir(exist_ok=True)
    (workspace / 'in.json').write_text(_JSON_DRAFT)
    db = tmp_path / 'runs.sqlite'
    api = HostAPI(db)
    op = _start(api, workspace)
    view = api.show_task(op['operation_id'], 'alice')
    assert view['host_context']['workspace'] == str(workspace.resolve())
    _confirm(api, op)
    result = api.execute_task(op['operation_id'], 'alice',
                              confirmation_id=api.show_task(op['operation_id'], 'alice')
                              .get('confirmation_id'))
    assert result['status'] == 'succeeded'
    assert (workspace / 'out.json').read_text(encoding='utf-8').strip() == '{"name":[1,2]}'
    shutil.rmtree(workspace, ignore_errors=True)


def test_host_context_workspace_expands_home(tmp_path):
    workspace = Path(tempfile.mkdtemp(dir=str(Path.home())))
    try:
        (workspace / 'in.json').write_text('{}')
        db = tmp_path / 'runs.sqlite'
        api = HostAPI(db)
        op = api.start_task(
            {'raw': 'reviewable draft',
             'draft': _draft_for(_caps(db)['contract_metadata']['json.normalize'],
                                 _caps(db)['contract_schemas']['json.normalize'],
                                 'json.normalize')},
            {'host_id': 'd3-test', 'owner': 'alice', 'session_id': 'd3-session',
             'workspace': '~/' + workspace.name, 'source_ref': 'd3-acceptance'})
        assert op['status'] == 'awaiting_confirmation'
        assert api.show_task(op['operation_id'], 'alice')['host_context']['workspace'] == \
            str(workspace.resolve())
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def test_missing_workspace_is_rejected_with_parameter_name(tmp_path):
    db = tmp_path / 'runs.sqlite'
    api = HostAPI(db)
    with pytest.raises(ValueError, match='workspace'):
        api.start_task({'raw': 'x'}, {'owner': 'alice', 'session_id': 's',
                                      'workspace': str(tmp_path / 'missing')})


def test_model_input_symlink_is_rejected_at_review_with_no_output(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    real = workspace / 'real.json'
    real.write_text(_JSON_DRAFT)
    (workspace / 'in.json').symlink_to('real.json')
    db = tmp_path / 'runs.sqlite'
    api = HostAPI(db)
    op = _start(api, workspace)
    assert op['status'] == 'needs_context'  # symlink input is rejected before any authority
    error_text = json.dumps(op.get('proposal', {}).get('errors', []))
    assert 'symlink' in error_text or 'regular file' in error_text
    assert 'input' in error_text
    assert not (workspace / 'out.json').exists()


def test_model_input_path_traversal_error_names_the_field(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    db = tmp_path / 'runs.sqlite'
    api = HostAPI(db)
    caps = _caps(db)
    draft = _draft_for(caps['contract_metadata']['json.normalize'],
                       caps['contract_schemas']['json.normalize'], 'json.normalize')
    draft['execution']['input_path'] = '../escape.json'
    op = api.start_task({'raw': 'reviewable draft', 'draft': draft},
                        {'host_id': 'd3-test', 'owner': 'alice', 'session_id': 'd3-session',
                         'workspace': str(workspace), 'source_ref': 'd3-acceptance'})
    assert op['status'] == 'needs_context'
    error_text = json.dumps(op.get('proposal', {}).get('errors', []))
    assert 'execution.input_path' in error_text
    assert 'traversal' in error_text
