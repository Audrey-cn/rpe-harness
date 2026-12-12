"""Opt in with a local Hermes checkout. No desktop, credentials or provider required."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
BACKEND = os.environ.get('RPE_TEST_HERMES_ROOT')
REQUEST = '按「客户编号」「地区」去重，保留首条，另存为 result.csv'

# Run in a fresh interpreter so importing Hermes cannot claim pytest's global plugin manager.
_ISOLATED = """
import base64, hashlib, json, os, sys
from pathlib import Path
def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'subprocess.Popen'):
        raise PermissionError('offline native delivery test: ' + event)
sys.addaudithook(offline)
sys.path[:0] = sys.argv[3:]
"""

_CLI = _ISOLATED + """
from types import SimpleNamespace
import cli
from hermes_cli import plugins
plugins.discover_plugins(force=True)
assert 'rpe-csv' in plugins.get_plugin_commands()
session = SimpleNamespace(session_id='test-session', agent=None, _clarify_callback=None)
output = []
cli._cprint = output.append
def send(text):
    cli.HermesCLI._run_plugin_slash_command(session, '/rpe-csv', text)
    return json.loads(output.pop())
assert send(sys.argv[1] + '，并立即执行')['status'] == 'unsupported'
assert not os.path.exists(os.environ['RPE_HERMES_DB'])
proposed = send(sys.argv[1])
assert proposed['status'] == 'awaiting_confirmation', proposed
session.session_id = 'other'
assert send(sys.argv[1])['reason'] == 'attachment_session_mismatch'
print('RPE_REPLY=' + json.dumps(proposed), file=sys.__stdout__)
"""

_GATEWAY = _ISOLATED + """
from tui_gateway import server
server._sessions['test-runtime'] = dict(session_key='test-session', agent=None,
    source='desktop', cwd=os.environ['RPE_HERMES_WORKSPACE'], explicit_cwd=True)
data = Path(sys.argv[2]).read_bytes()
upload = server._methods['file.attach'](-1, dict(session_id='test-runtime', name='received.csv',
    data_url='data:text/csv;base64,' + base64.b64encode(data).decode('ascii')))
assert upload.get('result', {}).get('attached'), upload
path = Path(upload['result']['path'])
assert path.is_relative_to(os.environ['RPE_HERMES_WORKSPACE']) and path.read_bytes() == data, upload
os.environ['RPE_HERMES_ATTACHMENT'] = str(path)
os.environ['RPE_HERMES_ATTACHMENT_SHA256'] = hashlib.sha256(data).hexdigest()
from hermes_cli import plugins
plugins.discover_plugins(force=True)
assert 'rpe-csv' in plugins.get_plugin_commands(), plugins.get_plugin_manager().list_plugins()
from gateway.config import Platform
from gateway.session import SessionSource, build_session_key
from rpe_harness.integrations.hermes_delivery import _local_session
for transport, chat_type, bot, accepted in (
    (Platform.LOCAL, 'dm', False, True), (Platform.LOCAL, 'group', False, False),
    (Platform.LOCAL, 'dm', True, False), (Platform.TELEGRAM, 'dm', False, False),
):
    src = SessionSource(platform=transport, chat_id='local-demo', chat_type=chat_type, is_bot=bot)
    assert _local_session('local', src, build_session_key(src)) is accepted
    assert not _local_session('local', src, 'other-chat')
refused = server._methods['command.dispatch'](
    0, dict(session_id='test-runtime', name='rpe-csv', arg=sys.argv[1] + '，并立即执行'))
assert refused['result']['type'] == 'plugin', refused
assert json.loads(refused['result']['output'])['status'] == 'unsupported'
assert not os.path.exists(os.environ['RPE_HERMES_DB'])
result = server._methods['slash.exec'](1, dict(session_id='test-runtime', command='/rpe-csv ' + sys.argv[1]))
assert 'result' in result, result
server._sessions['other'] = dict(server._sessions['test-runtime'], session_key='other-session')
other = server._methods['slash.exec'](2, dict(session_id='other', command='/rpe-csv ' + sys.argv[1]))
assert json.loads(other['result']['output'])['reason'] == 'attachment_session_mismatch', other
server._sessions['test-runtime']['cwd'] = os.environ['HOME']
changed = server._methods['slash.exec'](3, dict(session_id='test-runtime', command='/rpe-csv ' + sys.argv[1]))
assert json.loads(changed['result']['output'])['reason'] == 'workspace_changed', changed
print('RPE_REPLY=' + result['result']['output'], file=sys.__stdout__)
"""


@pytest.mark.skipif(not BACKEND, reason='set RPE_TEST_HERMES_ROOT to a local Hermes source checkout')
@pytest.mark.parametrize('entry', ['cli', 'gateway'])
def test_local_hermes_to_explicit_host_confirmation(tmp_path, entry):
    home = tmp_path/'hermes'
    workspace = tmp_path/'files'
    workspace.mkdir()
    (tmp_path/'empty').mkdir()
    shutil.copytree(ROOT/'integrations/hermes/rpe-harness', home/'plugins/rpe-harness',
                    ignore=shutil.ignore_patterns('__pycache__'))
    (home/'config.yaml').write_text(
        'plugins:\n  enabled: [rpe-harness]\nattachments:\n  storage: workspace\n', encoding='utf-8')
    db = tmp_path/'state.db'
    original = '客户编号,地区,姓名\n001,东,甲\n001,西,乙\n001,东,丙\n'.encode()
    selected = workspace/'selected.csv'
    selected.write_bytes(original)
    output = workspace/'result.csv'
    env = {
        'PATH': os.defpath, 'HOME': str(tmp_path), 'TMPDIR': str(tmp_path),
        'HERMES_HOME': str(home), 'HERMES_RUNTIME_DIR': str(tmp_path/'runtime'),
        'HERMES_BUNDLED_PLUGINS': str(tmp_path/'empty'),
        'HERMES_ENABLE_PROJECT_PLUGINS': '0', 'RPE_HERMES_ENTRY_MODE': 'delivery',
        'RPE_HERMES_DB': str(db), 'RPE_HERMES_OWNER': 'auditor',
        'RPE_HERMES_REQUIRE_SESSION_CWD': '1',
        'RPE_HERMES_WORKSPACE': str(workspace),
    }
    paths = [str(ROOT/'src'), str(Path(BACKEND).resolve())]
    if site := os.environ.get('RPE_TEST_HERMES_SITE'):
        paths.append(str(Path(site).resolve()))
    if entry == 'cli':
        import hashlib
        env.update(RPE_HERMES_REQUIRE_SESSION_CWD='0', RPE_HERMES_ATTACHMENT=str(selected),
                   RPE_HERMES_ATTACHMENT_SHA256=hashlib.sha256(original).hexdigest())
    script = _CLI if entry == 'cli' else _GATEWAY
    reply = subprocess.run([sys.executable, '-BIu', '-c', script, REQUEST, str(selected), *paths],
                           cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert reply.returncode == 0, reply.stderr
    [raw] = [line.removeprefix('RPE_REPLY=') for line in reply.stdout.splitlines()
             if line.startswith('RPE_REPLY=')]
    op = json.loads(raw)
    assert op['status'] == 'awaiting_confirmation' and not output.exists()
    assert op['delivery_preview']['merged_records'] == [{'kept': 2, 'removed': 4}]

    def host(verb, *args):
        cmd = [sys.executable, '-B', '-m', 'rpe_harness', 'host', verb, op['operation_id'],
               '--db', str(db), '--owner', 'auditor', *args]
        result = subprocess.run(cmd, cwd=tmp_path, env={**env, 'PYTHONPATH': paths[0]},
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, (result.stderr, result.stdout)
        return json.loads(result.stdout)

    shown = host('show')
    assert shown['host_context']['session_id'] == 'test-session'
    assert shown['digest'] == op['digest'] and not shown['confirmation_id']
    assert shown['proposal']['source']['raw'] == REQUEST
    staged = workspace/shown['proposal']['draft']['execution']['input_path']
    assert (staged == selected) == (entry == 'cli')
    assert staged.read_bytes() == original
    # Explicit test reviewer in another process. The plugin has no confirmation callback.
    approval = host('confirm', '--digest', shown['digest'], '--generation', str(shown['generation']),
                    '--actor', 'simulated-fixture-reviewer', '--trusted-action')
    assert approval['status'] == 'confirmed' and not output.exists()
    result = host('execute', '--confirmation-id', approval['confirmation_id'])
    assert result['status'] == 'succeeded' and result['delivery_verdict']['passed']
    assert result['delivery_verdict']['output_rows'] == 2
    assert selected.read_bytes() == staged.read_bytes() == original
    assert output.read_text(encoding='utf-8') == '客户编号,地区,姓名\n001,东,甲\n001,西,乙\n'
