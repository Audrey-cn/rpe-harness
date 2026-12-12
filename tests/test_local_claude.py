"""Real local CLI fixtures cover process ownership and failure receipts without a provider."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from rpe_harness import local_claude


BASE_RUN = subprocess.run
BASE_POPEN = subprocess.Popen
ROUTE = {'ANTHROPIC_BASE_URL': 'https://fixture.invalid',
         'ANTHROPIC_AUTH_TOKEN': 'synthetic-token'}


def running(pid):
    process = BASE_RUN(['ps', '-p', str(pid), '-o', 'stat='],
                       capture_output=True, text=True, timeout=2)
    return bool(process.stdout.strip())


def wait_gone(pid):
    deadline = time.monotonic() + 2
    while running(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    return not running(pid)


@pytest.fixture
def fake_cli(tmp_path):
    executable = tmp_path / 'fake-cli'
    executable.write_text('#!' + sys.executable + '''
import json, os, subprocess, sys, time
from pathlib import Path
request = json.loads(sys.stdin.read())
mode = request['mode']
if mode == 'silent':
    time.sleep(30)
if mode in ('hang', 'pipe'):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    Path(request['marker']).write_text(str(child.pid))
answer = json.dumps({'has_home': 'HOME' in os.environ, 'cwd':os.getcwd(),
                     'config':os.environ['CLAUDE_CONFIG_DIR']})
result = {'type':'result','subtype':'success','is_error':False,'num_turns':1,
          'result':answer,'usage':{'input_tokens':17,'output_tokens':8},
          'modelUsage':{'fixture-model':{}},'session_id':'fixture-session'}
if mode == 'invalid':
    print('bad json', flush=True)
else:
    print(json.dumps(result), flush=True)
print('fixture diagnostic', file=sys.stderr, flush=True)
if mode == 'hang':
    child.wait()
sys.exit(2 if mode == 'invalid' else 0)
''')
    executable.chmod(0o700)
    yield executable
    for marker in tmp_path.glob('*.pid'):
        pid = int(marker.read_text())
        if running(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        assert wait_gone(pid), f'fixture descendant {pid} remained after teardown'


@pytest.fixture
def short_turn_timeout(monkeypatch):
    # Only timeout scenarios need an artificial deadline. Success/configuration
    # checks retain the product's normal startup budget under full-suite load.
    monkeypatch.setattr(local_claude, '_TURN_TIMEOUT_SECONDS', 1, raising=False)
    def short_run(*args, **kwargs):
        kwargs['timeout'] = 1
        return BASE_RUN(*args, **kwargs)
    monkeypatch.setattr(subprocess, 'run', short_run)


def invoke(fake_cli, tmp_path, mode):
    marker = tmp_path / f'{mode}.pid'
    return local_claude.claude_reply(str(fake_cli), 'fixture-model',
        json.dumps({'mode': mode, 'marker': str(marker)}), tmp_path, mode, route=ROUTE)


def receipt(tmp_path, mode):
    return json.loads((tmp_path / f'{mode}-usage.json').read_text())


def test_success_isolates_config_without_repurposing_home(fake_cli, tmp_path):
    before = os.environ.get('HOME')
    answer = json.loads(invoke(fake_cli, tmp_path, 'success'))
    assert answer['has_home'] is False
    assert Path(answer['config']).parent.resolve() == Path(answer['cwd']).resolve()
    assert os.environ.get('HOME') == before
    observed = receipt(tmp_path, 'success')
    assert observed['status'] == 'turn_completed' and observed['exit_code'] == 0
    assert observed['waited'] is True
    assert observed['timeout_seconds'] == 180


@pytest.mark.skipif(os.name != 'posix', reason='POSIX process-group lifecycle')
@pytest.mark.parametrize('mode,exit_code', [('hang', -signal.SIGKILL), ('pipe', 0)])
def test_timeout_reaps_owned_group_and_preserves_observed_usage(fake_cli, tmp_path, short_turn_timeout, mode, exit_code):
    guard = BASE_POPEN([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            invoke(fake_cli, tmp_path, mode)
        observed = receipt(tmp_path, mode)
        descendant = int((tmp_path / f'{mode}.pid').read_text())
        assert wait_gone(descendant)
        assert guard.poll() is None
        assert observed['pid'] == observed['pgid']
        assert observed['waited'] is True
        assert observed['status'] == 'timeout' and observed['exit_code'] == exit_code
        assert observed['error_type'] == 'TimeoutExpired'
        assert observed['usage'] == {'input_tokens': 17, 'output_tokens': 8}
        assert observed['reported_models'] == ['fixture-model']
        assert observed['elapsed_seconds'] < 3
    finally:
        guard.kill()
        guard.wait(timeout=2)


def test_invalid_json_keeps_failed_exit_and_exception_identity(fake_cli, tmp_path):
    with pytest.raises(ValueError):
        invoke(fake_cli, tmp_path, 'invalid')
    observed = receipt(tmp_path, 'invalid')
    assert observed['status'] == 'failed' and observed['exit_code'] == 2
    assert observed['usage'] is None and observed['error_type'] == 'JSONDecodeError'
    assert observed['waited'] is True


def test_spawn_oserror_keeps_failure_identity(tmp_path):
    with pytest.raises(OSError):
        local_claude.claude_reply(str(tmp_path / 'missing-cli'), 'fixture-model', 'prompt',
                                 tmp_path, 'missing', route=ROUTE)
    observed = receipt(tmp_path, 'missing')
    assert observed['status'] == 'failed' and observed['error_type'] == 'FileNotFoundError'
    assert observed['usage'] is None and observed.get('exit_code') is None


def test_silent_timeout_keeps_usage_unknown(fake_cli, tmp_path, short_turn_timeout):
    with pytest.raises(subprocess.TimeoutExpired):
        invoke(fake_cli, tmp_path, 'silent')
    observed = receipt(tmp_path, 'silent')
    assert observed['status'] == 'timeout' and observed['usage'] is None
    assert observed['reported_models'] == [] and observed['session_id'] is None
    assert observed['waited'] is True and observed['exit_code'] == -signal.SIGKILL


@pytest.mark.skipif(os.name != 'posix', reason='POSIX cancellation cleanup')
def test_keyboard_interrupt_cleans_group_and_retains_cancelled_receipt(fake_cli, tmp_path, monkeypatch):
    def interrupting_popen(*args, **kwargs):
        process = BASE_POPEN(*args, **kwargs)
        communicate = process.communicate
        first = True
        def interrupted(input=None, timeout=None):
            nonlocal first
            if first:
                first = False
                # The fixture flushes the complete usage line after writing the
                # descendant PID. Interrupt only once that line is in the pipe.
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    try:
                        communicate(input, timeout=0.05)
                    except subprocess.TimeoutExpired as partial:
                        input = None  # resume draining the same process, never resend stdin
                        if partial.stdout and partial.stdout.endswith(b'\n'):
                            raise KeyboardInterrupt from None
                    else:
                        pytest.fail('fixture exited before cancellation')
                pytest.fail('fixture failed to emit a complete result before cancellation')
            return communicate(input, timeout=timeout)
        process.communicate = interrupted
        return process
    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(subprocess, 'Popen', interrupting_popen)
        invoke(fake_cli, tmp_path, 'hang')
    observed = receipt(tmp_path, 'hang')
    assert observed['status'] == 'cancelled' and observed['error_type'] == 'KeyboardInterrupt'
    assert observed['waited'] is True and observed['exit_code'] == -signal.SIGKILL
    assert observed['usage'] == {'input_tokens': 17, 'output_tokens': 8}
    assert wait_gone(int((tmp_path / 'hang.pid').read_text()))
