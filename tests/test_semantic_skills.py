"""Opt-in interpretation must preserve typed catalog bounds and advisory trust."""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from rpe_harness.cli import main
from rpe_harness import local_claude
from rpe_harness.semantic_skills import INTENT_RULES, SemanticResolutionError, resolve_skills
from rpe_harness.skill_catalog import SkillCatalog


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    shutil.copytree(Path(__file__).parent / 'fixtures/skills/productivity/xlsx',
                    root / '.archive/xlsx')
    catalog = SkillCatalog(tmp_path / 'skills.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://fixture.invalid')
    monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'synthetic-token')
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    return catalog


def terminal(answer, **overrides):
    return {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 1,
            'result': answer if isinstance(answer, str) else json.dumps(answer),
            'session_id': 'fresh-intent-session', 'modelUsage': {'reported-model': {}},
            'usage': {'input_tokens': 17, 'output_tokens': 8, 'cache_read_input_tokens': 0},
            **overrides}


def stub_turn(monkeypatch, answer):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(terminal(answer)))

    monkeypatch.setattr(local_claude, '_run_claude', run)
    return calls


@pytest.mark.parametrize('mode', ['sheets', 'rows', 'formulas'])
def test_explicit_resolution_uses_canonical_typed_query_and_original_trust(catalog, monkeypatch, mode):
    calls = stub_turn(monkeypatch, {'source': 'xlsx', 'status': 'supported', 'mode': mode})
    query = 'The attached workbook has the requested native collection.'
    result = resolve_skills(catalog, query, claude='claude', model='requested-model')
    expected = catalog.query(mode, input_format='xlsx', capability='xlsx.inspect', output_mode=mode)
    assert {key: result[key] for key in expected} == expected
    assert result['kind'] == 'suggestion_only'
    assert result['candidates'][0]['executable'] is False
    assert result['intent'] == {'source': 'xlsx', 'status': 'supported', 'mode': mode}
    receipt = result['planner_usage']
    assert (receipt['requested_model'], receipt['reported_models']) == ('requested-model', ['reported-model'])
    assert receipt['usage']['cache_read_input_tokens'] == 0
    assert 'cache_creation_input_tokens' not in receipt['usage']
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[argv.index('--tools') + 1] == '' and '--no-session-persistence' in argv
    assert argv[argv.index('--model') + 1] == 'requested-model'
    assert Path(kwargs['env']['CLAUDE_CONFIG_DIR']).parent == Path(kwargs['cwd'])
    assert 'HOME' not in kwargs['env']
    assert kwargs['input'] == json.dumps(query)
    assert argv[argv.index('--system-prompt') + 1] == INTENT_RULES
    assert 'formula' in INTENT_RULES and 'content, function, or attributes' in INTENT_RULES
    assert 'declared workbook as missing because this session has no files' in INTENT_RULES


@pytest.mark.parametrize('source,status', [('other', 'unsupported'), ('missing', 'unsupported'),
                                         ('unknown', 'clarify'), ('xlsx', 'clarify')])
def test_non_supported_intents_never_fall_back_to_natural_query(catalog, monkeypatch, source, status):
    stub_turn(monkeypatch, {'source': source, 'status': status, 'mode': None})
    result = resolve_skills(catalog, 'List all worksheet names in the attached workbook.',
                            claude='claude', model='requested-model')
    assert result['candidates'] == [] and result['reason'] == status
    assert result['planner_usage']['status'] == 'turn_completed'


@pytest.mark.parametrize('options', [
    {'query': '汉' * 1366}, {'query': ''}, {'limit': 0}, {'limit': 11},
    {'include_cold': 1}, {'snapshot_id': 'not-a-snapshot'}, {'model': ''},
])
def test_invalid_bounds_and_snapshot_are_rejected_before_model_call(catalog, monkeypatch, options):
    def unexpected(*args, **kwargs):
        pytest.fail('invalid input reached the planner')

    monkeypatch.setattr(local_claude, '_run_claude', unexpected)
    kwargs = {'query': 'Show the workbook rows.', 'claude': 'claude', 'model': 'requested-model', **options}
    with pytest.raises(ValueError):
        resolve_skills(catalog, **kwargs)


@pytest.mark.parametrize('answer', [
    {'source': 'other', 'status': 'supported', 'mode': 'rows'},
    {'source': 'xlsx', 'status': 'supported', 'mode': None},
    {'source': 'xlsx', 'status': 'supported', 'mode': 'sort'},
    {'source': 'xlsx', 'status': 'unsupported', 'mode': 'rows'},
    {'source': 'xlsx', 'status': 'supported', 'mode': 'rows', 'extra': True},
    '{"source":"xlsx","status":"unsupported","mode":null,"status":"supported"}',
    'Explanation\n```json\n{"source":"xlsx","status":"supported","mode":"rows"}\n```',
    '```json\n{"source":"xlsx","status":"supported","mode":"rows"}\n```\n```\n{}\n```',
    '{} {}',
])
def test_invalid_schema_fails_closed_with_usage(catalog, monkeypatch, answer):
    stub_turn(monkeypatch, answer)
    with pytest.raises(SemanticResolutionError) as caught:
        resolve_skills(catalog, 'Read workbook rows.', claude='claude', model='requested-model')
    assert caught.value.planner_usage['status'] == 'turn_completed'


def test_single_fence_is_valid_and_cold_exclusion_is_preserved(catalog, monkeypatch):
    answer = '```json\n{"source":"xlsx","status":"supported","mode":"rows"}\n```'
    stub_turn(monkeypatch, answer)
    catalog.set_temperature('productivity/xlsx', 'cold')
    result = resolve_skills(catalog, 'Read workbook rows.', claude='claude', model='requested-model',
                            include_cold=False)
    assert result['intent']['mode'] == 'rows' and result['candidates'] == []
    assert result['reason'] == 'no_adapter'


def test_cli_success_and_timeout_return_bounded_json(catalog, monkeypatch, capsys):
    args = ['skills', 'resolve', '--db', str(catalog.db_path), '--owned-root', str(catalog.owned_root),
            '--query', 'Read workbook rows.', '--claude', 'claude', '--model', 'requested-model']
    stub_turn(monkeypatch, {'source': 'xlsx', 'status': 'supported', 'mode': 'rows'})
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)['candidates'][0]['matched_output_mode'] == 'rows'

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args, 180)

    monkeypatch.setattr(local_claude, '_run_claude', timeout)
    assert main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'error' and 'timed out' in result['error']
    assert 'candidates' not in result
    assert result['planner_usage']['status'] == 'timeout'
    assert result['planner_usage']['usage'] is None


def test_sheet_intent_contract_names_every_registered_metadata_field():
    helper = Path(__file__).parent / 'fixtures/skills/productivity/xlsx/scripts/xlsx_read.py'
    function = next(node for node in ast.parse(helper.read_text()).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'cmd_sheets')
    fields = {key.value for node in ast.walk(function) if isinstance(node, ast.Dict)
              for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}
    assert fields and all(field in INTENT_RULES for field in fields)
    assert 'Selecting worksheets by metadata predicates' in INTENT_RULES
    assert 'changing merged regions' in INTENT_RULES


@pytest.mark.parametrize(('state', 'source', 'status'), [
    ('name-only', 'unknown', 'clarify'), ('missing', 'missing', 'unsupported')])
def test_explicit_unavailable_source_bypasses_planner_and_prior_cache(
        catalog, tmp_path, monkeypatch, capsys, state, source, status):
    args = ['skills', 'resolve', '--db', str(catalog.db_path), '--owned-root', str(catalog.owned_root),
            '--query', 'List sheets in a.xlsx.', '--claude', 'claude', '--model', 'example']
    if os.name == 'posix':
        args.extend(['--intent-cache', str(tmp_path/'cache')])
    calls = stub_turn(monkeypatch, {'source': 'xlsx', 'status': 'supported', 'mode': 'sheets'})
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)['candidates']
    assert main([*args, '--attachment-status', state]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['attachment']['status'] == state and result['candidates'] == []
    assert result['intent'] == {'source': source, 'status': status, 'mode': None}
    assert result['planner_usage']['status'] == 'not_invoked' and len(calls) == 1


@pytest.mark.skipif(os.name != 'posix', reason='cold intent caches use POSIX flock')
def test_readable_uses_host_fact_and_rechecks_local_bytes(catalog, tmp_path, monkeypatch):
    from openpyxl import Workbook

    source = tmp_path / 'private-local-name.xlsx'
    book = Workbook()
    book.active['A1'] = 'private cell'
    book.save(source)
    old = source.read_bytes()
    calls = stub_turn(monkeypatch, {'source': 'xlsx', 'status': 'supported', 'mode': 'sheets'})
    options = dict(claude='claude', model='model', intent_cache=tmp_path/'cache')
    query = 'List worksheet names.'
    plain = resolve_skills(catalog, query, **options)
    first = resolve_skills(catalog, query, attachment=source, **options)
    assert first['attachment']['status'] == 'readable' and first['candidates']
    assert first['intent_cache']['key'] != plain['intent_cache']['key']
    argv, kwargs = calls[-1]
    rules = argv[argv.index('--system-prompt') + 1]
    assert rules != INTENT_RULES and 'verified' in rules and kwargs['input'] == json.dumps(query)
    assert all(secret not in str((argv, kwargs['input'])) for secret in (source.name, 'private cell'))
    assert resolve_skills(catalog, query, attachment=source, **options)['intent_cache']['status'] == 'hit'
    source.unlink()
    missing = resolve_skills(catalog, query, attachment=source, **options)
    assert missing['attachment']['status'] == 'missing' and missing['candidates'] == []
    source.write_bytes(b'not an XLSX workbook')
    invalid = resolve_skills(catalog, query, attachment=source, **options)
    assert invalid['attachment']['status'] == 'invalid' and invalid['candidates'] == []
    assert len(calls) == 2
    book.active['A1'] = 'new file contents'
    book.save(source)
    assert resolve_skills(catalog, query, attachment=source, **options)['intent_cache']['status'] == 'miss'
    source.write_bytes(old)
    assert resolve_skills(catalog, query, attachment=source, **options)['intent_cache']['status'] == 'hit'
    assert len(calls) == 3


def test_attachment_disappearing_during_planning_retains_actual_usage(catalog, tmp_path, monkeypatch):
    from openpyxl import Workbook

    source = tmp_path/'work.xlsx'
    Workbook().save(source)

    def run(argv, **kwargs):
        source.unlink()
        result = terminal({'source': 'xlsx', 'status': 'supported', 'mode': 'rows'})
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(result))

    monkeypatch.setattr(local_claude, '_run_claude', run)
    result = resolve_skills(catalog, 'Read rows.', claude='claude', model='configured', attachment=source)
    assert result['attachment']['status'] == 'missing' and result['candidates'] == []
    assert result['planner_usage']['usage']['input_tokens'] == 17


def test_attachment_source_options_are_mutually_exclusive(catalog, tmp_path):
    with pytest.raises(ValueError, match='attachment'):
        resolve_skills(catalog, 'Inspect.', claude='claude', model='model',
                       attachment=tmp_path/'book.xlsx', attachment_status='missing')


@pytest.mark.parametrize('problem', ['plain_zip', 'symlink', 'oversized'])
def test_unusable_workbook_has_no_candidates_or_model_charge(catalog, tmp_path, monkeypatch, problem):
    from zipfile import ZipFile
    from rpe_harness.skill_inspection import MAX_INPUT_BYTES
    from openpyxl import Workbook

    path = tmp_path/'bound.xlsx'
    if problem == 'plain_zip':
        with ZipFile(path, 'w') as z:
            z.writestr('data.txt', 'ordinary archive')
    elif problem == 'oversized':
        with path.open('wb') as output:
            output.truncate(MAX_INPUT_BYTES + 1)
    else:
        real = tmp_path/'actual.xlsx'
        Workbook().save(real)
        try:
            path.symlink_to(real)
        except OSError:
            pytest.skip('creating symlinks is unavailable in this environment')
    calls = stub_turn(monkeypatch, {'source': 'xlsx', 'status': 'supported', 'mode': 'rows'})
    result = resolve_skills(catalog, 'Read rows.', claude='claude', model='model', attachment=path)
    assert result['attachment']['status'] == 'invalid'
    assert result['reason'] == 'unsupported' and result['candidates'] == []
    assert result['planner_usage']['status'] == 'not_invoked' and not calls


def test_replaced_workbook_during_planning_requires_new_resolution(catalog, tmp_path, monkeypatch):
    from openpyxl import Workbook

    path = tmp_path/'delivery.xlsx'
    book = Workbook()
    book.save(path)

    def run(argv, **kwargs):
        book.active['A1'] = 'a later workbook'
        book.save(path)
        result = terminal({'source': 'xlsx', 'status': 'supported', 'mode': 'sheets'})
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(result))

    monkeypatch.setattr(local_claude, '_run_claude', run)
    result = resolve_skills(catalog, 'List sheets.', claude='claude', model='model', attachment=path)
    assert result['attachment']['status'] == 'readable'
    assert result['reason'] == 'clarify' and result['candidates'] == []
    assert result['planner_usage']['usage']['input_tokens'] == 17


def test_cli_resolves_valid_workbook_without_cache(catalog, tmp_path, monkeypatch, capsys):
    from openpyxl import Workbook

    path = tmp_path/'book.xlsx'
    Workbook().save(path)
    stub_turn(monkeypatch, {'source': 'xlsx', 'status': 'supported', 'mode': 'rows'})
    args = ['skills', 'resolve', '--db', str(catalog.db_path), '--owned-root', str(catalog.owned_root),
            '--query', 'Read the saved rows.', '--claude', 'claude', '--model', 'example',
            '--attachment', str(path)]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['kind'] == 'suggestion_only' and result['attachment'] == {'status': 'readable'}
    assert result['candidates'][0]['matched_output_mode'] == 'rows' and 'intent_cache' not in result
