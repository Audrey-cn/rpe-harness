"""Independent policy checks at the real MCP boundary."""
import hashlib

import pytest

from rpe_harness.mcp_server import StdioMCPServer


def request():
    task = '[RPE] pretty input.json output.json'
    return {'task': task, 'draft': {
        'constraints': [], 'unresolved': [], 'capability': 'json.normalize',
        'execution': {'input_path': 'input.json', 'output_path': 'output.json', 'style': 'pretty'},
        'requirements': [{'text': task, 'quote': task, 'fields': [
            '/capability', '/constraints', '/execution/input_path',
            '/execution/output_path', '/execution/style']}] }}


def test_preview_is_read_only(tmp_path):
    server = StdioMCPServer(workspace=tmp_path, db_path=tmp_path/'db', proposal_scope='preview')
    assert [t['name'] for t in server._tools()] == ['rpe_capabilities']
    for tool in ['rpe_start_task', 'rpe_reconcile_task', 'rpe_show_task']:
        assert server._call_tool(tool, request())['isError']


@pytest.mark.parametrize('change', ['style', 'input_path', 'output_path', 'capability',
                                    'task', 'constraints', 'absent', 'extra', 'unresolved'])
def test_scope_rejects_before_host(tmp_path, monkeypatch, change):
    data = request()
    scope = hashlib.sha256(data['task'].encode()).hexdigest()
    server = StdioMCPServer(workspace=tmp_path, db_path=tmp_path/'db', proposal_scope=scope)
    monkeypatch.setattr(server.api, 'start_task', lambda *_: pytest.fail('unexpected proposal'))
    if change == 'absent':
        del data['draft']
    elif change == 'task':
        data['task'] += ' changed'
    elif change in ('constraints', 'unresolved'):
        data['draft'][change] = ['additional']
    elif change == 'capability':
        data['draft'][change] = 'xlsx.inspect'
    else:
        data['draft']['execution'][change] = 'minify' if change == 'style' else 'other.json'
    result = server._call_tool('rpe_start_task', data)
    assert result['isError'] and result['structuredContent']['status'] == 'outside_scope'


def test_authorized_draft_still_requires_confirmation(tmp_path):
    data = request()
    (tmp_path/'input.json').write_text('{"id":7}')
    server = StdioMCPServer(workspace=tmp_path, db_path=tmp_path/'db',
                            proposal_scope=hashlib.sha256(data['task'].encode()).hexdigest())
    assert {tool['name'] for tool in server._tools()} == {'rpe_capabilities', 'rpe_start_task'}
    for name in ['rpe_reconcile_task', 'rpe_show_task']:
        assert server._call_tool(name, {'operation_id': 'other'})['isError']
    result = server._call_tool('rpe_start_task', data)
    assert result['structuredContent']['status'] == 'awaiting_confirmation', result
    assert not (tmp_path/'output.json').exists()


@pytest.mark.parametrize('scope', ['', 'unknown', 'a'*63, 'A'*64])
def test_invalid_scope_is_not_unrestricted(tmp_path, scope):
    with pytest.raises(ValueError):
        StdioMCPServer(workspace=tmp_path, db_path=tmp_path/'db', proposal_scope=scope)


def test_named_preview_exposes_only_bounded_untrusted_data(tmp_path):
    path = tmp_path / 'input.json'
    path.write_text('{"total": 31}')
    scope = 'read-' + hashlib.sha256(path.name.encode()).hexdigest()
    server = StdioMCPServer(workspace=tmp_path, db_path=tmp_path/'db', proposal_scope=scope)
    assert [t['name'] for t in server._tools()] == ['rpe_preview_json']
    def preview(name):
        return server._call_tool('rpe_preview_json', {'input_path': name})
    assert preview(path.name)['structuredContent'] == {'untrusted_json': path.read_text()}
    assert preview('other.json')['isError']
    assert server._call_tool('rpe_start_task', request())['isError']
    for value in ('bad', ' ' * 8192 + '{}'):
        path.write_text(value)
        assert preview(path.name)['isError']
    path.unlink()
    assert preview(path.name)['isError']


def test_preview_never_follows_links(tmp_path):
    source = tmp_path / 'input.json'
    other = tmp_path / 'other.json'
    other.write_text('{}')
    try:
        source.symlink_to(other)
    except OSError:
        pytest.skip('symlink unavailable')
    scope = 'read-' + hashlib.sha256(source.name.encode()).hexdigest()
    server = StdioMCPServer(workspace=tmp_path, db_path=tmp_path/'db', proposal_scope=scope)
    assert server._call_tool('rpe_preview_json', {'input_path':source.name})['isError']


def test_copy_binds_every_model_field(tmp_path):
    import json
    req = dict(task='请把 input.json 格式化另存为 output.json', input_path='input.json',
               output_path='output.json', style='pretty')
    source = tmp_path/'input.json'
    source.write_text('{}')
    scope = 'copy-' + hashlib.sha256(json.dumps(list(req.values()), ensure_ascii=False,
                                                  separators=(',', ':')).encode()).hexdigest()
    server = StdioMCPServer(workspace=tmp_path, db_path=tmp_path/'db', proposal_scope=scope)
    assert [t['name'] for t in server._tools()] == ['rpe_start_task']
    for field in [*req, 'extra']:
        changed = {**req, field: 'minify' if field == 'style' else 'other.json'}
        assert server._call_tool('rpe_start_task', changed)['isError']
    assert server._call_tool('rpe_preview_json', {'input_path':source.name})['isError']
    assert server._call_tool('rpe_start_task', req)['structuredContent']['status'] == 'awaiting_confirmation'
    assert not (tmp_path/'output.json').exists()
