import json
from pathlib import Path
import subprocess

import pytest

from rpe_harness import local_claude


@pytest.fixture
def driver(tmp_path, monkeypatch):
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path))
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://fixture.invalid')
    monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'synthetic-token')
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    return local_claude


def test_loading_provider_from_existing_local_settings_never_mixes_routes(driver, tmp_path, monkeypatch):
    monkeypatch.delenv('ANTHROPIC_BASE_URL')
    monkeypatch.delenv('ANTHROPIC_AUTH_TOKEN')
    credentials = {'ANTHROPIC_BASE_URL': 'https://provider.invalid', 'ANTHROPIC_API_KEY': 'fixture'}
    (tmp_path / 'settings.json').write_text(json.dumps({
        'env': {**credentials, 'UNRELATED_SECRET': 'do-not-forward'}, 'hooks': {},
    }))
    assert driver.claude_provider_route() == credentials
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://another.invalid')
    with pytest.raises(ValueError, match='configured together'):
        driver.claude_provider_route()


def terminal(**overrides):
    draft = {'capability': 'tabular.filter', 'options': {'value': 'APAC'}, 'remaining': ''}
    return {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 1,
            'result': json.dumps(draft), 'session_id': 'fresh-session',
            'modelUsage': {'reported-model': {}}, **overrides}


def test_claude_draft_isolates_session_and_keeps_cache_counts_separate(driver, tmp_path, monkeypatch):
    def run(args, **kwargs):
        assert args[args.index('--model') + 1] == 'requested-model'
        assert args[args.index('--tools') + 1] == ''
        assert '--no-session-persistence' in args and '--strict-mcp-config' in args
        assert '--system-prompt' not in args
        assert Path(kwargs['env']['CLAUDE_CONFIG_DIR']).parent == Path(kwargs['cwd'])
        assert 'HOME' not in kwargs['env'] and 'UNRELATED_SECRET' not in kwargs['env']
        usage = {'input_tokens': 12, 'cache_read_input_tokens': 4, 'cache_creation_input_tokens': 0}
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(terminal(usage=usage)))

    monkeypatch.setenv('UNRELATED_SECRET', 'fixture')
    monkeypatch.setattr(driver, '_run_claude', run)
    draft = driver.claude_reply('claude', 'requested-model', '继续筛选', tmp_path, 'session-2')
    assert json.loads(draft)['capability'] == 'tabular.filter'
    observed = json.loads((tmp_path / 'session-2-usage.json').read_text())
    assert observed['usage'] == {'input_tokens': 12, 'cache_read_input_tokens': 4, 'cache_creation_input_tokens': 0}
    assert (observed['requested_model'], observed['reported_models']) == ('requested-model', ['reported-model'])


@pytest.mark.parametrize('reply', [
    json.dumps([terminal(), terminal()]),
    json.dumps(terminal(is_error=True)),
    json.dumps(terminal(result=[])),
])
def test_claude_requires_success_and_one_text_result(driver, tmp_path, monkeypatch, reply):
    monkeypatch.setattr(driver, '_run_claude',
                        lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout=reply))
    with pytest.raises(ValueError):
        driver.claude_reply('claude', 'requested-model', '继续筛选', tmp_path, 'session-2')
    assert json.loads((tmp_path / 'session-2-usage.json').read_text())['usage'] is None


def test_timeout_records_unknown_usage(driver, tmp_path, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args, 180)

    monkeypatch.setattr(driver, '_run_claude', timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        driver.claude_reply('claude', 'requested-model', 'test prompt', tmp_path, 'session-1')
    observed = json.loads((tmp_path / 'session-1-usage.json').read_text())
    assert (observed['status'], observed['usage']) == ('timeout', None)
