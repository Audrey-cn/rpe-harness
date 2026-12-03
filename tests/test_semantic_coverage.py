"""Mixed cache workloads preserve each request's intent and current usage."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
from threading import Event

import pytest

from rpe_harness import local_claude
from rpe_harness.semantic_skills import SemanticResolutionError, resolve_skills
from rpe_harness.skill_catalog import SkillCatalog


SHEETS = 'List every worksheet in the provided planning.xlsx.'
ROWS = 'Return all raw rows of the active sheet in the provided planning.xlsx.'
REFUSE = 'Sort the provided planning.xlsx by the first column and save it.'
ANSWERS = {
    SHEETS: {'source': 'xlsx', 'status': 'supported', 'mode': 'sheets'},
    ROWS: {'source': 'xlsx', 'status': 'supported', 'mode': 'rows'},
    REFUSE: {'source': 'xlsx', 'status': 'unsupported', 'mode': None},
}


@pytest.fixture
def workload(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    shutil.copytree(Path(__file__).parent / 'fixtures/skills/productivity/xlsx',
                    source / '.archive/xlsx')
    catalog = SkillCatalog(tmp_path / 'catalog.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://fixture.invalid')
    monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'fixture-token')
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    calls = []

    def transport(argv, **kwargs):
        query = json.loads(kwargs['input'])
        calls.append((query, argv[argv.index('--model') + 1],
                      kwargs['env']['ANTHROPIC_BASE_URL']))
        answer = ANSWERS[query]
        if query == SHEETS and calls[-1][1:] != ('fixture-v1', 'https://fixture.invalid'):
            answer = {'source': 'xlsx', 'status': 'clarify', 'mode': None}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({
            'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 1,
            'result': json.dumps(answer), 'session_id': f'coverage-{len(calls)}',
            'modelUsage': {'fixture': {}}, 'usage': {
                'input_tokens': 17, 'output_tokens': 8,
                'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0},
        }))

    monkeypatch.setattr(local_claude, '_run_claude', transport)

    def resolve(query, *, model='fixture-v1'):
        return resolve_skills(catalog, query, claude='claude', model=model,
                              intent_cache=tmp_path / 'cache')

    return catalog, resolve, transport, calls


def assert_mode(result, mode):
    assert result['intent']['mode'] == mode
    assert result['candidates'][0]['skill_id'] == 'productivity/xlsx'
    assert result['candidates'][0]['matched_output_mode'] == mode
    assert result['kind'] == 'suggestion_only'
    assert result['candidates'][0]['executable'] is False


def test_hot_sheet_is_available_while_two_cold_row_callers_share_one_plan(workload, monkeypatch):
    # A global lock or a key omitting the query would break this mixed workload.
    _, resolve, transport, calls = workload
    assert_mode(resolve(SHEETS), 'sheets')
    entered, release = Event(), Event()

    def blocked_rows(argv, **kwargs):
        if json.loads(kwargs['input']) == ROWS:
            entered.set()
            assert release.wait(5), 'test did not release the cold planner'
        return transport(argv, **kwargs)

    monkeypatch.setattr(local_claude, '_run_claude', blocked_rows)
    with ThreadPoolExecutor(max_workers=3) as pool:
        leader = pool.submit(resolve, ROWS)
        assert entered.wait(2)
        follower = pool.submit(resolve, ROWS)
        warm = pool.submit(resolve, SHEETS)
        try:
            hit = warm.result(timeout=2)
            assert_mode(hit, 'sheets')
            assert hit['planner_usage']['status'] == 'not_invoked'
            assert hit['planner_usage']['usage'] is None
            assert not leader.done()
        finally:
            release.set()
        cold = [leader.result(timeout=3), follower.result(timeout=3)]
    for result in cold:
        assert_mode(result, 'rows')
    assert sorted(r['planner_usage']['status'] for r in cold) == ['not_invoked', 'turn_completed']
    assert [query for query, _, _ in calls] == [SHEETS, ROWS]


def test_different_query_refusal_does_not_reuse_a_supported_answer(workload):
    _, resolve, _, calls = workload
    assert_mode(resolve(SHEETS), 'sheets')
    refused = resolve(REFUSE)
    assert refused['candidates'] == [] and refused['reason'] == 'unsupported'
    assert refused['planner_usage']['status'] == 'turn_completed'
    refused_hit = resolve(REFUSE)
    assert refused_hit['candidates'] == [] and refused_hit['reason'] == 'unsupported'
    assert refused_hit['planner_usage']['status'] == 'not_invoked'
    assert_mode(resolve(SHEETS), 'sheets')
    assert [query for query, _, _ in calls] == [SHEETS, REFUSE]


@pytest.mark.parametrize('change', ['model', 'route'])
def test_return_to_original_model_or_route_reuses_only_its_original_intent(
        workload, monkeypatch, change):
    _, resolve, _, calls = workload
    assert_mode(resolve(SHEETS), 'sheets')
    if change == 'route':
        monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://other.invalid')
    changed = resolve(SHEETS, model='fixture-v2' if change == 'model' else 'fixture-v1')
    assert changed['reason'] == 'clarify' and changed['candidates'] == []
    assert changed['planner_usage']['status'] == 'turn_completed'
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://fixture.invalid')
    restored = resolve(SHEETS)
    assert_mode(restored, 'sheets')
    assert restored['planner_usage']['status'] == 'not_invoked'
    assert restored['planner_usage']['usage'] is None
    assert restored['planner_usage']['session_id'] is None
    assert len(calls) == 2


def test_final_catalog_failure_keeps_current_receipt_and_cached_failure_has_no_old_usage(
        workload, monkeypatch):
    # Failure after successful planning must not become an unaccounted model call.
    catalog, resolve, _, calls = workload
    original = catalog.query

    def fail_rows(*args, **kwargs):
        if kwargs.get('output_mode') == 'rows':
            raise ValueError('controlled source validation failure')
        return original(*args, **kwargs)

    monkeypatch.setattr(catalog, 'query', fail_rows)
    with pytest.raises(SemanticResolutionError, match='revalidation') as cold:
        resolve(ROWS)
    assert cold.value.planner_usage['status'] == 'turn_completed'
    assert cold.value.planner_usage['session_id'] == 'coverage-1'
    assert cold.value.planner_usage['usage'] == {
        'input_tokens': 17, 'output_tokens': 8,
        'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}
    with pytest.raises(SemanticResolutionError, match='revalidation') as hot:
        resolve(ROWS)
    assert hot.value.planner_usage['status'] == 'not_invoked'
    assert hot.value.planner_usage['usage'] is None
    assert hot.value.planner_usage['session_id'] is None
    monkeypatch.setattr(catalog, 'query', original)
    recovered = resolve(ROWS)
    assert_mode(recovered, 'rows')
    assert recovered['planner_usage']['status'] == 'not_invoked'
    assert len(calls) == 1
