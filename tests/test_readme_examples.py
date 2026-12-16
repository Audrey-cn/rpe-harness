"""D3-06: README fenced quickstart blocks stay runnable contracts.

The CI pipeline runs the full pytest suite, so these keep the en/zh README
quickstart paths (MCP tools/call draft, HostAPI embed, install status,
troubleshooting references) honest against the real API on this platform.
"""
import json
import re
from pathlib import Path

import pytest

from rpe_harness.mcp_server import StdioMCPServer

ROOT = Path(__file__).resolve().parents[1]
_READMES = ('README.md', 'README.zh-CN.md')
_BLOCK_RE = re.compile(r'^```(\w+)\n(.*?)^```$', re.M | re.S)
_JSON_DRAFT = '{ "name" : [1, 2] }'


def _blocks(readme):
    return ((lang, body) for lang, body in
            _BLOCK_RE.findall((ROOT / readme).read_text(encoding='utf-8')))


def _json_block(readme, marker):
    return next(json.loads(body) for lang, body in _blocks(readme)
                if lang == 'json' and marker in body)


def _python_block(readme, marker):
    return next(body for lang, body in _blocks(readme)
                if lang == 'python' and marker in body)


def test_readme_json_blocks_parse():
    for readme in _READMES:
        for lang, body in _blocks(readme):
            if lang == 'json':
                json.loads(body)


def test_readme_python_blocks_compile():
    for readme in _READMES:
        for lang, body in _blocks(readme):
            if lang == 'python':
                compile(body, f'{readme} python block', 'exec')


def test_installation_notes_pypi_status_and_release_wheel():
    for readme in _READMES:
        text = (ROOT / readme).read_text(encoding='utf-8')
        assert 'not yet published' in text or '尚未发布' in text
        assert '2.4.1' in text  # release-wheel install path stays documented


@pytest.mark.parametrize('readme', _READMES)
def test_mcp_quickstart_reaches_awaiting_confirmation(tmp_path, readme):
    message = _json_block(readme, '"tools/call"')
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'input.json').write_text(_JSON_DRAFT)
    server = StdioMCPServer(db_path=tmp_path / 'runs.sqlite', owner='alice',
                            session_id='readme-test', workspace=workspace)
    response = server.handle_message(message)
    result = response['result']
    assert result['isError'] is False
    content = result['structuredContent']
    assert content['status'] == 'awaiting_confirmation'
    assert content['operation_id'] and content['digest']
    assert content['generation'] == 1
    assert not (workspace / 'out.json').exists()


@pytest.mark.parametrize('readme', _READMES)
def test_hostapi_quickstart_executes_end_to_end(tmp_path, readme):
    block = _python_block(readme, 'request_payload = {')
    db = tmp_path / 'runs.sqlite'
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'input.json').write_text(_JSON_DRAFT)
    code = (block.replace('/path/to/runs.sqlite', str(db))
                 .replace('/path/to/workspace', str(workspace)))
    exec(compile(code, f'{readme} HostAPI block', 'exec'))
    assert (workspace / 'out.json').read_text(encoding='utf-8').strip() == '{"name":[1,2]}'


def test_troubleshooting_documents_seven_statuses_and_repair_tools():
    text = (ROOT / 'docs/troubleshooting.md').read_text(encoding='utf-8')
    for status in ('needs_context', 'unsupported', 'stale', 'forbidden',
                   'too_late', 'rejected', 'interrupted'):
        assert status in text
    assert 'rpe-harness doctor --db' in text
    assert 'rpe-harness snapshot --db' in text
