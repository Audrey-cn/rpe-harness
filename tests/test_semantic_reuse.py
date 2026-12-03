"""An opt-in intent cache saves planner calls without caching catalog authority."""
import json
import hashlib
from pathlib import Path
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from rpe_harness import local_claude, semantic_skills
from rpe_harness.cli import main
from rpe_harness.semantic_skills import resolve_skills
from rpe_harness.skill_catalog import SkillCatalog


QUERY = 'List every sheet in the attached private-schedule.xlsx.'
ANSWER = {'source': 'xlsx', 'status': 'supported', 'mode': 'sheets'}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    shutil.copytree(Path(__file__).parent / 'fixtures/skills/productivity/xlsx',
                    root / '.archive/xlsx')
    catalog = SkillCatalog(tmp_path / 'skills.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://fixture.invalid')
    monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'private-synthetic-token')
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        terminal = {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 1,
                    'result': json.dumps(ANSWER), 'session_id': f'session-{len(calls)}',
                    'modelUsage': {'reported-model': {}},
                    'usage': {'input_tokens': 17, 'output_tokens': 8,
                              'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(terminal))

    monkeypatch.setattr(local_claude, '_run_claude', run)
    return catalog, root, tmp_path / 'intent-cache', calls


def resolve(setup, **kwargs):
    catalog, _, cache, _ = setup
    return resolve_skills(catalog, QUERY, claude='claude', model='model-v1', intent_cache=cache,
                          **kwargs)


def test_cache_is_opt_in_and_hit_has_no_new_planner_usage(setup):
    catalog, _, cache, calls = setup
    for _ in range(2):
        result = resolve_skills(catalog, QUERY, claude='claude', model='model-v1')
        assert 'intent_cache' not in result
    assert not cache.exists() and len(calls) == 2
    first = resolve(setup)
    second = resolve(setup)
    assert len(calls) == 3
    assert first['intent_cache']['status'] == 'miss' and first['intent_cache']['stored']
    assert second['intent_cache']['status'] == 'hit'
    assert first['intent'] == second['intent'] == ANSWER
    assert second['planner_usage']['status'] == 'not_invoked'
    assert second['planner_usage']['usage'] is None
    assert second['planner_usage']['session_id'] is None
    assert second['kind'] == 'suggestion_only' and not second['candidates'][0]['executable']
    raw = next(cache.glob('*.json')).read_text()
    assert QUERY not in raw and 'private-synthetic-token' not in raw
    assert 'session-3' not in raw and 'input_tokens' not in raw and 'reported-model' not in raw


@pytest.mark.parametrize('change', ['query', 'model', 'claude', 'prompt', 'provider', 'credential',
                                   'schema', 'adapter', 'limit'])
def test_all_interpretation_conditions_are_part_of_cache_key(setup, monkeypatch, change):
    catalog, _, cache, calls = setup
    first = resolve(setup)
    kwargs = {'claude': 'claude', 'model': 'model-v1', 'intent_cache': cache}
    query = QUERY
    if change == 'query':
        query += ' Include saved dimensions.'
    elif change == 'model':
        kwargs['model'] = 'model-v2'
    elif change == 'claude':
        kwargs['claude'] = 'other-claude'
    elif change == 'prompt':
        monkeypatch.setattr(semantic_skills, 'INTENT_RULES', semantic_skills.INTENT_RULES + '\n')
    elif change == 'provider':
        monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://different.invalid')
    elif change == 'credential':
        monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'rotated-private-synthetic-token')
    elif change == 'schema':
        monkeypatch.setattr(semantic_skills, '_INTENT_CACHE_SCHEMA', 'rpe.semantic-intent-cache/v2')
    elif change == 'adapter':
        from rpe_harness import skill_inspection
        monkeypatch.setattr(skill_inspection, 'current_revisions', lambda: {'revision': 'changed'})
    elif change == 'limit':
        kwargs['limit'] = 1
    second = resolve_skills(catalog, query, **kwargs)
    assert len(calls) == 2
    assert first['intent_cache']['key'] != second['intent_cache']['key']
    assert second['intent_cache']['status'] == 'miss'


def test_hit_requeries_trust_instead_of_replaying_a_candidate(setup):
    catalog, _, _, calls = setup
    first = resolve(setup)
    assert not first['candidates'][0]['executable']
    catalog.trust_adapter('productivity/xlsx')
    second = resolve(setup)
    assert len(calls) == 1 and second['intent_cache']['status'] == 'hit'
    assert second['kind'] == 'suggestion_only'
    assert second['candidates'][0]['executable']
    assert 'skill_binding' in second['candidates'][0]


@pytest.mark.parametrize('change', ['source', 'snapshot', 'cold'])
def test_source_or_catalog_changes_are_revalidated(setup, change):
    catalog, root, _, calls = setup
    first = resolve(setup)
    if change == 'source':
        skill = root / '.archive/xlsx/SKILL.md'
        skill.write_text(skill.read_text() + '\nChanged source.\n')
    elif change == 'snapshot':
        (root / 'unrelated').mkdir()
        (root / 'unrelated/SKILL.md').write_text('---\nname: unrelated\n---\nA fixture.\n')
        catalog.sync(root)
    else:
        # Include/exclude is a query condition; the archived adapter is cold already.
        second = resolve(setup, include_cold=False)
        assert second['candidates'] == [] and len(calls) == 2
        return
    second = resolve(setup)
    assert len(calls) == 2
    assert first['intent_cache']['key'] != second['intent_cache']['key']
    if change == 'source':
        assert second['candidates'] == [] and second['reason'] == 'no_adapter'


@pytest.mark.parametrize('damage', ['json', 'digest', 'key', 'intent', 'expired', 'future', 'giant_time'])
def test_bad_entries_are_never_reused(setup, damage):
    _, _, cache, calls = setup
    resolve(setup)
    path = next(cache.glob('*.json'))
    if damage == 'json':
        path.write_text('{')
    else:
        row = json.loads(path.read_text())
        if damage == 'digest':
            row['sha256'] = '0' * 64
        elif damage == 'key':
            row['key'] = '0' * 64
        elif damage == 'intent':
            row['intent']['mode'] = 'sort'
        elif damage == 'expired':
            row['created_at'] = 0
        elif damage == 'giant_time':
            row['created_at'] = 10 ** 1000
        else:
            row['created_at'] = time.time() + 1000
        if damage != 'digest':
            # Keep the envelope checksum valid so the key, schema and lifetime
            # guards must reject the bad entry in their own right.
            body = {k: v for k, v in row.items() if k != 'sha256'}
            row['sha256'] = hashlib.sha256(json.dumps(body, sort_keys=True,
                separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
        path.write_text(json.dumps(row))
    result = resolve(setup)
    assert len(calls) == 2 and result['intent'] == ANSWER
    assert result['intent_cache']['status'] == 'miss'


def test_readonly_cache_write_failure_keeps_real_planner_receipt(setup):
    catalog, _, cache, calls = setup
    cache.mkdir(mode=0o700)
    # Pre-existing locks remain usable in a read-only directory. This reaches
    # the post-planning cache-write failure rather than failing before planning
    # because no safe lock can be created.
    checked = catalog.query('sheets', input_format='xlsx', capability='xlsx.inspect',
                            output_mode='sheets', include_cold=True, limit=5)
    key = semantic_skills._cache_key(checked, QUERY, 'claude', 'model-v1',
                                      semantic_skills.claude_provider_route(), True, 5)
    lock = cache / (key + '.lock')
    lock.touch(mode=0o600)
    cache.chmod(0o500)
    try:
        result = resolve(setup)
    finally:
        cache.chmod(0o700)
    assert len(calls) == 1
    assert result['intent_cache']['status'] == 'miss'
    assert result['intent_cache']['stored'] is False
    assert result['planner_usage']['usage']['input_tokens'] == 17


@pytest.mark.parametrize('damage', ['shared_entry', 'oversized', 'link'])
def test_untrusted_entry_files_are_not_followed_or_reused(setup, damage):
    _, _, cache, calls = setup
    resolve(setup)
    path = next(cache.glob('*.json'))
    original = path.read_bytes()
    target = cache.parent / 'outside.json'
    if damage == 'shared_entry':
        path.chmod(0o644)
    elif damage == 'oversized':
        path.write_bytes(b' ' * 4097)
    else:
        target.write_bytes(original)
        path.unlink()
        path.symlink_to(target)
    result = resolve(setup)
    assert len(calls) == 2 and result['intent_cache']['status'] == 'miss'
    if damage == 'link':
        assert target.read_bytes() == original and not path.is_symlink()


def test_failed_interpretation_is_not_stored(setup, monkeypatch):
    _, _, cache, calls = setup
    from rpe_harness.semantic_skills import SemanticResolutionError

    def bad_reply(*args, **kwargs):
        return '{"source":"xlsx","status":"supported","mode":"delete"}'

    monkeypatch.setattr(semantic_skills, 'claude_reply', bad_reply)
    with pytest.raises(SemanticResolutionError):
        resolve(setup)
    assert list(cache.glob('*.json')) == [] and calls == []
    assert len(list(cache.glob('*.lock'))) == 1


def test_write_and_cleanup_errors_do_not_hide_successful_planning(setup, monkeypatch):
    _, _, cache, calls = setup
    unlink = Path.unlink

    def denied_replace(*args, **kwargs):
        raise OSError('injected atomic publish failure')

    def denied_cleanup(path, **kwargs):
        if path.name.startswith('.intent-'):
            raise OSError('injected cleanup failure')
        return unlink(path, **kwargs)

    monkeypatch.setattr(semantic_skills.os, 'replace', denied_replace)
    monkeypatch.setattr(Path, 'unlink', denied_cleanup)
    result = resolve(setup)
    assert len(calls) == 1 and result['intent_cache']['stored'] is False
    assert result['planner_usage']['usage']['input_tokens'] == 17


@pytest.mark.parametrize('bad_path', ['shared', 'symlink'])
def test_cache_directory_must_be_private_without_links_before_any_call(setup, bad_path):
    _, _, cache, calls = setup
    if bad_path == 'shared':
        cache.mkdir(mode=0o755)
        cache.chmod(0o755)
    else:
        target = cache.parent / 'target'
        target.mkdir(mode=0o700)
        cache.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match='cache'):
        resolve(setup)
    assert calls == []


def test_cli_cache_is_explicit_and_same_query_reuses_only_intent(setup, capsys):
    catalog, _, cache, calls = setup
    args = ['skills', 'resolve', '--db', str(catalog.db_path), '--owned-root', str(catalog.owned_root),
            '--query', QUERY, '--claude', 'claude', '--model', 'model-v1', '--intent-cache', str(cache)]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert len(calls) == 1
    assert first['intent_cache']['status'] == 'miss' and second['intent_cache']['status'] == 'hit'
    assert second['planner_usage']['status'] == 'not_invoked'


def test_parallel_cold_directory_creation_is_safe(setup, monkeypatch):
    _, _, cache, calls = setup
    barrier = Barrier(2)
    exists = Path.exists

    def simultaneous_missing(path):
        if path == cache:
            barrier.wait(timeout=5)
            return False
        return exists(path)

    monkeypatch.setattr(Path, 'exists', simultaneous_missing)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: resolve(setup), range(2)))
    assert all(r['intent'] == ANSWER and r['kind'] == 'suggestion_only' for r in results)
    assert all(not r['candidates'][0]['executable'] for r in results)
    # Priming races may make one or two calls; no single-flight claim is made.
    assert 1 <= len(calls) <= 2
