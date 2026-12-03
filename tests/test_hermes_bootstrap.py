"""Provider usage telemetry keeps missing cache fields distinct from reported zero."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
import rpe_harness
from test_hermes_request_budget import offline_provider_key


BOOTSTRAP_PATH = (
    Path(rpe_harness.__file__).resolve().parent / "integrations/hermes_bootstrap.py"
)


def bootstrap():
    assert BOOTSTRAP_PATH.is_file(), "the isolated Hermes bootstrap is missing"
    spec = importlib.util.spec_from_file_location("tested_hermes_bootstrap", BOOTSTRAP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_reported_zero_cache_tokens_are_retained_with_their_source_fields():
    usage = {
        "prompt_tokens": 31,
        "completion_tokens": 7,
        "total_tokens": 38,
        "prompt_tokens_details": {"cached_tokens": 0, "audio_tokens": None},
        "prompt_cache_hit_tokens": 0,
        "prompt_cache_miss_tokens": 31,
        "authorization": "must-not-be-captured",
    }
    raw, present = bootstrap().extract_provider_usage(usage)
    assert raw == {
        "prompt_tokens": 31,
        "completion_tokens": 7,
        "total_tokens": 38,
        "prompt_tokens_details": {"cached_tokens": 0},
        "prompt_cache_hit_tokens": 0,
        "prompt_cache_miss_tokens": 31,
    }
    assert present == [
        "completion_tokens",
        "prompt_cache_hit_tokens",
        "prompt_cache_miss_tokens",
        "prompt_tokens",
        "prompt_tokens_details.cached_tokens",
        "total_tokens",
    ]


def test_sdk_default_zero_is_not_treated_as_a_provider_report():
    details = SimpleNamespace(cached_tokens=0, model_fields_set=set())
    usage = SimpleNamespace(
        prompt_tokens=11,
        completion_tokens=3,
        total_tokens=14,
        prompt_tokens_details=details,
        cache_read_input_tokens=0,
        model_fields_set={
            "prompt_tokens", "completion_tokens", "total_tokens", "prompt_tokens_details"
        },
    )
    raw, present = bootstrap().extract_provider_usage(usage)
    assert raw == {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}
    assert "cache_read_input_tokens" not in present
    assert "prompt_tokens_details.cached_tokens" not in present

    details.model_fields_set.add("cached_tokens")
    raw, present = bootstrap().extract_provider_usage(usage)
    assert raw["prompt_tokens_details"] == {"cached_tokens": 0}
    assert "prompt_tokens_details.cached_tokens" in present


def test_nested_cache_usage_is_numeric_allowlisted_and_json_safe():
    raw, present = bootstrap().extract_provider_usage(
        {
            "input_tokens": 100,
            "output_tokens": 5,
            "input_tokens_details": {"cached_tokens": 80, "secret": "hidden"},
            "output_tokens_details": {"reasoning_tokens": 2},
            "cache_creation": {"ephemeral_5m_input_tokens": 20},
            "cache_read_input_tokens": None,
            "cache_creation_input_tokens": False,
            "total_tokens": float("nan"),
            "prompt_cache_hit_tokens": float("inf"),
            "prompt_cache_miss_tokens": "0",
            "unknown_tokens": 999,
            "full_response": {"content": "hidden"},
        }
    )
    assert raw == {
        "input_tokens": 100,
        "output_tokens": 5,
        "input_tokens_details": {"cached_tokens": 80},
        "output_tokens_details": {"reasoning_tokens": 2},
        "cache_creation": {"ephemeral_5m_input_tokens": 20},
    }
    assert present == [
        "cache_creation.ephemeral_5m_input_tokens",
        "input_tokens",
        "input_tokens_details.cached_tokens",
        "output_tokens",
        "output_tokens_details.reasoning_tokens",
    ]
    json.dumps(raw, allow_nan=False)


def test_augmented_summary_preserves_accounting_and_restricts_response_identity():
    original = {"input_tokens": 11, "output_tokens": 3, "cache_read_tokens": 0}
    response = SimpleNamespace(
        id="chatcmpl-test",
        model="mimo-v2.6-pro",
        provider="xiaomi",
        usage={"prompt_tokens": 11, "completion_tokens": 3},
        choices=[{"message": {"content": "private-content"}}],
        api_key="private-key",
    )
    result = bootstrap().augment_usage_summary(original, response)
    assert {key: result[key] for key in original} == original
    assert original == {"input_tokens": 11, "output_tokens": 3, "cache_read_tokens": 0}
    assert result["raw_provider_usage"] == {"prompt_tokens": 11, "completion_tokens": 3}
    assert result["present_fields"] == ["completion_tokens", "prompt_tokens"]
    assert result["response_identity"] == {
        "id": "chatcmpl-test", "model": "mimo-v2.6-pro", "provider": "xiaomi"
    }
    assert "private" not in json.dumps(result)


def test_missing_usage_retains_identity_without_fabricated_zero_usage():
    result = bootstrap().augment_usage_summary(
        None, SimpleNamespace(id="chatcmpl-no-usage", model="mimo-v2.6-pro", usage=None)
    )
    assert result == {
        "raw_provider_usage": {},
        "present_fields": [],
        "response_identity": {"id": "chatcmpl-no-usage", "model": "mimo-v2.6-pro"},
    }
    assert bootstrap().augment_usage_summary(None, None) is None


def test_runtime_patch_is_idempotent_and_leaves_original_accounting_active():
    class Hooks:
        def __init__(self):
            self.accounted = 0

        def _usage_summary_for_api_request_hook(self, response):
            self.accounted += response.usage["total_tokens"]
            return {"total_tokens": self.accounted, "cache_read_tokens": 0}

    module = bootstrap()
    module.install_usage_telemetry(Hooks)
    module.install_usage_telemetry(Hooks)
    instance = Hooks()
    result = instance._usage_summary_for_api_request_hook(
        SimpleNamespace(id="resp-one", usage={"total_tokens": 17})
    )
    assert instance.accounted == 17
    assert result["total_tokens"] == 17
    assert result["cache_read_tokens"] == 0
    assert result["raw_provider_usage"] == {"total_tokens": 17}
    assert result["present_fields"] == ["total_tokens"]


def test_file_bootstrap_dispatches_cli_after_patch_without_modifying_installation(tmp_path):
    install_root = tmp_path / "installed-hermes"
    agent_dir = install_root / "agent"
    cli_dir = install_root / "hermes_cli"
    agent_dir.mkdir(parents=True)
    cli_dir.mkdir()
    sources = {
        install_root / "hermes_bootstrap.py": "",
        agent_dir / "__init__.py": "",
        cli_dir / "__init__.py": "",
        agent_dir / "api_request_hooks.py": (
            "class ApiRequestHooksMixin:\n"
            "    def _usage_summary_for_api_request_hook(self, response):\n"
            "        return {'cache_read_tokens': 0, 'total_tokens': 9}\n"
        ),
        cli_dir / "main.py": (
            "import json, sys\n"
            "from types import SimpleNamespace\n"
            "from agent.api_request_hooks import ApiRequestHooksMixin\n"
            "def main():\n"
            "    response = SimpleNamespace(id='resp-cli', model='mimo-v2.6-pro',\n"
            "                               usage={'prompt_tokens': 9})\n"
            "    usage = ApiRequestHooksMixin()._usage_summary_for_api_request_hook(response)\n"
            "    print(json.dumps({'argv': sys.argv[1:], 'usage': usage}))\n"
            "    return 7\n"
        ),
    }
    for path, source in sources.items():
        path.write_text(source, encoding="utf-8")
    environment = dict(os.environ, RPE_HERMES_INSTALL_ROOT=str(install_root))
    completed = subprocess.run(
        [sys.executable, "-B", str(BOOTSTRAP_PATH), "chat", "--source", "rpe-v11"],
        env=environment, capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 7, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["argv"] == ["chat", "--source", "rpe-v11"]
    assert payload["usage"] == {
        "cache_read_tokens": 0,
        "total_tokens": 9,
        "raw_provider_usage": {"prompt_tokens": 9},
        "present_fields": ["prompt_tokens"],
        "response_identity": {"id": "resp-cli", "model": "mimo-v2.6-pro"},
    }
    assert {path: path.read_text(encoding="utf-8") for path in sources} == sources
    assert not list(install_root.rglob("__pycache__"))


def test_legacy_cli_receives_pipe_key_without_forwarding_to_children(tmp_path):
    install = tmp_path / 'installed-hermes'
    for directory in ('agent', 'hermes_cli'):
        (install / directory).mkdir(parents=True)
        (install / directory / '__init__.py').touch()
    (install / 'hermes_bootstrap.py').touch()
    (install / 'agent/api_request_hooks.py').write_text('''class ApiRequestHooksMixin:
    def _usage_summary_for_api_request_hook(self, response): return {}
''')
    (install / 'hermes_cli/main.py').write_text('''import os, subprocess, sys
def main():
    assert os.environ['XIAOMI_API_KEY'] == 'offline-not-secret'
    assert os.environ['XIAOMI_BASE_URL'] == 'https://example.invalid/v1'
    assert 'RPE_HERMES_PROVIDER_KEY_FD' not in os.environ
    cmd = [sys.executable, '-B', '-c', "import os;assert 'XIAOMI_API_KEY' not in os.environ"]
    subprocess.run(cmd, check=True)
    subprocess.run(cmd, env=dict(os.environ), check=True)
    return 0
''')
    home = tmp_path / 'home'
    home.mkdir()
    (home / 'config.yaml').write_text(json.dumps({'model': {'provider': 'xiaomi',
        'default': 'test-model', 'base_url': 'https://example.invalid/v1'}}))
    prompt = tmp_path / 'prompt.txt'
    prompt.write_text('Legacy credential probe')
    environment = {key: value for key, value in os.environ.items() if key in {'HOME', 'PATH', 'LANG'}}
    environment.update(RPE_HERMES_INSTALL_ROOT=str(install), HERMES_HOME=str(home),
        RPE_HERMES_WORKSPACE=str(tmp_path), RPE_HERMES_PROCESS_PATH=str(tmp_path / 'children.jsonl'))
    with offline_provider_key(environment) as provider_fd:
        child = subprocess.run([sys.executable, '-B', str(BOOTSTRAP_PATH), 'chat', '--cli',
            '--query-file', str(prompt), '--oneshot', '-Q', '--format', 'stream-json', '--source', 'rpe-harness',
            '--provider', 'xiaomi', '--model', 'test-model', '--toolsets', 'terminal,file', '--max-turns', '2',
            '--run-budget', '17', '--ignore-rules'], env=environment, cwd=tmp_path,
            capture_output=True, text=True, timeout=10, pass_fds=(provider_fd,))
    assert child.returncode == 0, child.stderr
    assert not (home / '.env').exists()


def test_spawn_registry_captures_detached_child_before_short_parent_returns(tmp_path):
    registry = tmp_path / "processes.jsonl"
    code = '''import importlib.util,json,os,pathlib,subprocess,sys,time
spec=importlib.util.spec_from_file_location('private_bootstrap',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
original_class=subprocess.Popen
module.install_process_telemetry();module.install_process_telemetry()
child=subprocess.Popen([sys.executable,'-B','-c','import time;time.sleep(30)',
                        'never-log-command-secret'],start_new_session=True,
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
rows=[json.loads(line) for line in pathlib.Path(os.environ['RPE_HERMES_PROCESS_PATH']).read_text().splitlines()]
assert subprocess.Popen is original_class and isinstance(child,original_class)
assert len(rows)==1 and rows[0]['pid']==child.pid
assert {'pid','parent_pid','lstart'} <= set(rows[0])
assert rows[0]['parent_pid']==os.getpid()
print(json.dumps(rows[0]),flush=True)
time.sleep(.1)
'''
    completed = subprocess.run(
        [sys.executable, "-B", "-c", code, str(BOOTSTRAP_PATH)],
        env=dict(os.environ, RPE_HERMES_PROCESS_PATH=str(registry)),
        capture_output=True, text=True, timeout=5,
    )
    assert completed.returncode == 0, completed.stderr
    record = json.loads(completed.stdout)
    try:
        assert registry.stat().st_mode & 0o777 == 0o600
        assert "never-log" not in registry.read_text()
        identity = subprocess.run(
            ["/bin/ps", "-p", str(record["pid"]), "-o", "lstart="],
            capture_output=True, text=True, check=True,
        ).stdout.split()
        identity = " ".join(identity)
        assert identity == record["lstart"]
        # The owner has already exited, yet its detached child is identifiable.
        assert record["parent_pid"] != record["pid"]
    finally:
        os.kill(record["pid"], 9)


def test_registry_write_failure_kills_spawned_child_without_leaking_error_details(tmp_path):
    code = '''import importlib.util,json,os,subprocess,sys
spec=importlib.util.spec_from_file_location('private_bootstrap',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
spawned=[]
original_init=subprocess.Popen.__init__
def track(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    if kwargs.get('start_new_session'):
        spawned.append(self)
subprocess.Popen.__init__=track
def failed_sync(fd):
    raise OSError('private-file-secret')
module.os.fsync=failed_sync
module.install_process_telemetry()
try:
    subprocess.Popen([sys.executable,'-B','-c','import time;time.sleep(30)',
                      'private-command-secret'],start_new_session=True,
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
except RuntimeError as exc:
    print(json.dumps({'error':str(exc),'alive':spawned[0].poll() is None}))
else:
    spawned[0].kill();spawned[0].wait()
    raise AssertionError('telemetry failure was ignored')
'''
    completed = subprocess.run(
        [sys.executable, "-B", "-c", code, str(BOOTSTRAP_PATH)],
        env=dict(os.environ, RPE_HERMES_PROCESS_PATH=str(tmp_path / "processes.jsonl")),
        capture_output=True, text=True, timeout=5,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload == {"error": "cannot persist isolated child process identity", "alive": False}
    assert "private-" not in completed.stdout + completed.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="actual macOS Hermes sandbox")
def test_spawn_registry_works_under_the_actual_launcher_sandbox_profile(native_sandbox_tmp_path):
    from rpe_harness.integrations.hermes_session import sandbox_profile

    tmp_path = native_sandbox_tmp_path
    # This probe needs only stdlib. The repo's venv is intentionally unreadable
    # under native_import_root, so launch its underlying Python installation.
    interpreter = Path(sys._base_executable)
    sibling = tmp_path.parent / "owner-private.txt"
    sibling.write_text("owner-private-state")
    profile = tmp_path / "hermes.sb"
    profile.write_text(sandbox_profile(
        [tmp_path], Path.home() / ".hermes", Path.home() / ".hermes/hermes-agent",
        read_roots=[interpreter.parent.parent, Path.home() / ".hermes/tools"],
        native_import_root=BOOTSTRAP_PATH.parents[2],
        owner_read_scope=(tmp_path.parent, [tmp_path]),
    ))
    registry = tmp_path / "processes.jsonl"
    code = '''import importlib.util,json,os,pathlib,subprocess,sys
spec=importlib.util.spec_from_file_location('private_bootstrap',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
for denied in sys.argv[2:]:
    try:
        pathlib.Path(denied).read_text()
    except PermissionError:
        pass
    else:
        raise AssertionError('native sandbox exposed private state')
module.install_process_telemetry()
child=subprocess.Popen(['/bin/sleep','2'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
try:
    record=json.loads(pathlib.Path(os.environ['RPE_HERMES_PROCESS_PATH']).read_text())
    assert record['pid']==child.pid and child.poll() is None
    assert isinstance(record['start_sec'],int) and 0<=record['start_usec']<1000000
    print(json.dumps({'recorded':True,'identity':bool(record['lstart'])}))
finally:
    child.kill();child.wait()
'''
    completed = subprocess.run(
        ["/usr/bin/sandbox-exec", "-f", str(profile), str(interpreter), "-B", "-c", code,
         str(BOOTSTRAP_PATH), str(BOOTSTRAP_PATH.with_name("hermes_gate.py")), str(sibling)],
        cwd=tmp_path, env=dict(os.environ, RPE_HERMES_PROCESS_PATH=str(registry)),
        capture_output=True, text=True, timeout=5,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"recorded": True, "identity": True}


@pytest.mark.parametrize('entry_mode', [None, 'optional', 'clean'])
def test_non_review_file_bootstrap_never_imports_review_adapter(tmp_path, monkeypatch, entry_mode):
    module = bootstrap()
    install_root = tmp_path / 'installed-hermes'
    (install_root / 'hermes_cli').mkdir(parents=True)
    (install_root / 'hermes_cli/main.py').write_text('')
    monkeypatch.setenv('RPE_HERMES_INSTALL_ROOT', str(install_root))
    monkeypatch.delenv('RPE_HERMES_NATIVE_EXECUTION_KEY_FD', raising=False)
    if entry_mode is None:
        monkeypatch.delenv('RPE_HERMES_ENTRY_MODE', raising=False)
    else:
        monkeypatch.setenv('RPE_HERMES_ENTRY_MODE', entry_mode)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    for name in ('install_process_telemetry', 'install_producer_toolset',
                 'install_usage_telemetry', 'install_clean_ingress_guard'):
        monkeypatch.setattr(module, name, lambda: None)
    imported = []
    def native_import(name):
        imported.append(name)
        if name == 'hermes_bootstrap':
            return SimpleNamespace()
        if name == 'hermes_cli.main':
            return SimpleNamespace(main=lambda: 17)
        raise AssertionError('native bootstrap unexpectedly imports ' + name)
    monkeypatch.setattr(module.importlib, 'import_module', native_import)
    assert module.main() == 17
    assert imported == ['hermes_bootstrap', 'hermes_cli.main']


def test_gateway_backed_chat_rejects_nonisolated_args_without_cli_fallback(tmp_path, monkeypatch, capsys):
    module = bootstrap()
    cli = tmp_path / 'hermes_cli'
    cli.mkdir()
    (cli / 'main.py').touch()
    (cli / 'gateway_chat_startup.py').touch()
    monkeypatch.setenv('RPE_HERMES_INSTALL_ROOT', str(tmp_path))
    for name in ('RPE_HERMES_ENTRY_MODE', 'RPE_HERMES_NATIVE_EXECUTION_KEY_FD',
                 'RPE_HERMES_REQUEST_BUDGET_CONFIG', 'RPE_HERMES_NATIVE_FINISH_ENABLED'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(sys, 'argv', list(sys.argv))
    for name in ('install_process_telemetry', 'install_producer_toolset',
                 'install_usage_telemetry', 'install_clean_ingress_guard'):
        monkeypatch.setattr(module, name, lambda: None)

    def native_import(name):
        assert name == 'hermes_bootstrap', 'unexpected gateway or provider dispatch'
        return SimpleNamespace()

    monkeypatch.setattr(module.importlib, 'import_module', native_import)
    with pytest.raises(SystemExit) as failed:
        module.main(['chat', '--resume', 'daily-session'])
    assert failed.value.code == 2
    assert 'RPE isolated Hermes chat' in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != 'darwin' or not Path('/usr/bin/sandbox-exec').is_file(),
                    reason='actual macOS installed Hermes native-clean startup')
@pytest.mark.parametrize('with_key', [False, True])
def test_installed_native_clean_file_bootstrap_reaches_constructor_without_harness_import(
        native_sandbox_tmp_path, with_key):
    from rpe_harness.integrations.hermes_session import prepare_home, sandbox_profile
    tmp_path = native_sandbox_tmp_path
    hermes_root = Path(os.environ.get('RPE_HERMES_SOURCE', Path.home() / '.hermes' / 'hermes-agent'))
    interpreter = hermes_root / '.venv/bin/python'
    if not interpreter.is_file():
        pytest.skip('installed Hermes runtime unavailable')
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    prompt = workspace / 'prompt.txt'
    prompt.write_text('Constructor probe only')
    home = prepare_home(tmp_path / 'native-session', workspace, tmp_path / 'runs.sqlite',
        tool_enabled=False, public_contract='review', preserve_native_tool_search=True,
        settings={'provider': 'xiaomi', 'model': 'test-model', 'api_key': 'provider-free-key',
                  'base_url': 'https://example.invalid/v1'})
    (home / '.no-bundled-skills').touch()
    for name in ('runtime', 'cache', 'tmp'):
        (home / name).mkdir()
    environment = {key: value for key, value in os.environ.items() if key in {
        'USER', 'LOGNAME', 'SHELL', 'PATH', 'LANG', 'LC_ALL', 'LC_CTYPE'}}
    environment.update(HOME=str(home), HERMES_HOME=str(home), XDG_CACHE_HOME=str(home / 'cache'),
        HERMES_RUNTIME_DIR=str(home / 'runtime'), TMPDIR=str(home / 'tmp'),
        HERMES_SAFE_MODE='0', HERMES_ENABLE_PROJECT_PLUGINS='0', HERMES_DISABLE_LAZY_INSTALLS='1',
        PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(hermes_root),
        RPE_HERMES_INSTALL_ROOT=str(hermes_root), RPE_HERMES_ENTRY_MODE='optional',
        RPE_HERMES_TOOL_ENABLED='0', RPE_HERMES_DB=str(tmp_path / 'runs.sqlite'),
        RPE_HERMES_WORKSPACE=str(workspace),
        RPE_HARNESS_IMPORT_ROOT=str(BOOTSTRAP_PATH.parents[2]),
        RPE_HERMES_PROCESS_PATH=str(home / 'processes.jsonl'))
    profile = tmp_path / 'native-clean.sb'
    profile.write_text(sandbox_profile([tmp_path], Path.home() / '.hermes', hermes_root,
        tmp_path / 'runs.sqlite', read_roots=[interpreter.parent.parent, Path.home() / '.hermes/tools'],
        native_import_root=BOOTSTRAP_PATH.parents[2],
        owner_read_scope=(tmp_path.parent, [tmp_path])))
    program = r'''import importlib.util,json,os,socket,subprocess,sys
network_attempts=[]
def deny_network(self,address):
    network_attempts.append(True)
    raise AssertionError('network disabled in native-clean constructor smoke')
socket.socket.connect=deny_network
assert importlib.util.find_spec('rpe_harness') is None,'Harness unexpectedly importable at native entry'
spec=importlib.util.spec_from_file_location('actual_native_file_bootstrap',sys.argv[1])
bootstrap=importlib.util.module_from_spec(spec);spec.loader.exec_module(bootstrap)
initial_pythonpath=os.environ.get('PYTHONPATH')
key_fd=int(os.environ['RPE_HERMES_NATIVE_EXECUTION_KEY_FD']) if sys.argv[2]=='key' else None
prompt=sys.argv[3]
actual_constructor_called=[]
def check_native_constructor(agent):
    assert os.environ.get('PYTHONPATH')==initial_pythonpath
    assert os.environ['RPE_HARNESS_IMPORT_ROOT'] not in sys.path
    if key_fd is not None:
        assert 'RPE_HERMES_NATIVE_EXECUTION_KEY_FD' not in os.environ
        try: os.fstat(key_fd)
        except OSError: pass
        else: raise AssertionError('key descriptor was not closed')
        from rpe_harness.integrations import hermes_native_process as process
        assert process._SIGNING_KEY==b'K'*32
        assert process is sys.modules['rpe_harness.integrations.hermes_native_process']
    probe=subprocess.run([sys.executable,'-B','-c',
        "import importlib.util,os;assert importlib.util.find_spec('rpe_harness') is None;assert 'RPE_HERMES_NATIVE_EXECUTION_KEY_FD' not in os.environ"],
        capture_output=True,text=True,timeout=5)
    assert probe.returncode==0,probe.stderr
    assert 'terminal' in agent.valid_tool_names,sorted(agent.valid_tool_names)
    assert not {'rpe_propose','rpe_task','rpe_confirm'} & agent.valid_tool_names
    actual_constructor_called.append(True)
def constructor_main():
    from run_agent import AIAgent
    agent=AIAgent(api_key='provider-free-test-key',base_url='http://127.0.0.1:9/v1',
        provider='openai',api_mode='chat_completions',model='test-model',max_iterations=2,
        quiet_mode=True,skip_context_files=True,skip_memory=True,save_trajectories=False,
        session_id='native-clean-constructor',platform='cli',enabled_toolsets=['terminal','file'])
    try: check_native_constructor(agent)
    finally: agent.close()
    return 0
if os.path.isfile(os.path.join(os.environ['RPE_HERMES_INSTALL_ROOT'],'hermes_cli/gateway_chat_startup.py')):
    # Stop after the installed SDK constructor, before a provider can run.
    original_turn=bootstrap._run_isolated_turn
    def constructor_only(options, provider_key):
        from run_agent import AIAgent
        def checked_turn(agent, **kwargs):
            check_native_constructor(agent)
            assert agent.model=='test-model' and agent.provider=='xiaomi'
            assert agent.max_iterations==2 and agent.run_budget_seconds==17
            assert agent.suppress_status_output is True
            assert 'XIAOMI_API_KEY' not in os.environ and 'RPE_HERMES_PROVIDER_KEY_FD' not in os.environ
            assert kwargs['user_message']=='Constructor probe only'
            assert kwargs['task_id']==agent.session_id
            return {'final_response':'offline constructor probe'}
        AIAgent.run_conversation=checked_turn
        return original_turn(options, provider_key)
    bootstrap._run_isolated_turn=constructor_only
else:
    original_import=bootstrap.importlib.import_module
    def dispatch(name,package=None):
        module=original_import(name,package=package)
        if name=='hermes_cli.main':
            bootstrap.importlib.import_module=original_import
            module.main=constructor_main
        return module
    bootstrap.importlib.import_module=dispatch
assert bootstrap.main(['chat','--cli','--query-file',prompt,'--oneshot','-Q',
    '--format','stream-json','--source','rpe-harness','--provider','xiaomi','--model','test-model',
    '--toolsets','terminal,file','--max-turns','2','--run-budget','17','--ignore-rules'])==0
assert actual_constructor_called==[True] and network_attempts==[]
print(json.dumps({'actual_file_bootstrap':True,'installed_constructor':True,
    'harness_importable_at_entry':False,'network_attempts':len(network_attempts),'provider_requests':0,
    'key_requested':key_fd is not None,'key_fd_consumed':key_fd is not None,'child_harness_importable':False}))
'''
    key_descriptor = None
    if with_key:
        key_descriptor, writer = os.pipe()
        os.write(writer, b'K' * 32)
        os.close(writer)
        environment['RPE_HERMES_NATIVE_EXECUTION_KEY_FD'] = str(key_descriptor)
    try:
        with offline_provider_key(environment) as provider_fd:
            child = subprocess.run(['/usr/bin/sandbox-exec', '-f', str(profile), str(interpreter),
                '-B', '-c', program, str(BOOTSTRAP_PATH), 'key' if with_key else 'no-key', str(prompt)],
                cwd=workspace, env=environment, capture_output=True, text=True, timeout=45,
                pass_fds=(provider_fd, key_descriptor) if with_key else (provider_fd,))
    finally:
        if key_descriptor is not None:
            os.close(key_descriptor)
    (tmp_path / 'native-clean-bootstrap.stderr.log').write_text(child.stderr)
    assert child.returncode == 0, child.stderr[-7000:] + child.stdout[-2000:]
    result = json.loads(child.stdout.strip().splitlines()[-1])
    assert result == {'actual_file_bootstrap': True, 'installed_constructor': True,
        'harness_importable_at_entry': False, 'network_attempts': 0, 'provider_requests': 0,
        'key_requested': with_key, 'key_fd_consumed': with_key, 'child_harness_importable': False}
    (tmp_path / 'native-clean-bootstrap-proof.json').write_text(json.dumps(result, indent=2))
