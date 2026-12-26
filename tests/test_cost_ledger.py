import pytest


def ledger_module():
    from rpe_harness.experiments import cost_ledger
    return cost_ledger


def usage(tokens):
    return {'api_requests': 1, 'known_total_tokens': tokens,
            'total_tokens': tokens, 'coverage_complete': True,
            'missing_observations': 0}


def test_reservation_and_completion_are_immutable_and_recover_pending(tmp_path):
    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path)
    ledger.reserve('learned', 'generation', 'attempt-1')
    with pytest.raises(FileExistsError):
        ledger.reserve('learned', 'generation', 'attempt-1')
    assert module.PhaseLedger(tmp_path).records()[0]['status'] == 'incomplete'
    ledger.finish('attempt-1', {'status': 'failed', 'elapsed_seconds': 2.0,
                              'usage': usage(17), 'error_code': 'generation_timed_out'})
    with pytest.raises(FileExistsError):
        ledger.finish('attempt-1', {'status': 'completed', 'elapsed_seconds': 1.0,
                                  'usage': usage(1)})
    assert ledger.records()[0]['status'] == 'failed'


def test_total_includes_failed_generation_validation_and_production(tmp_path):
    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path)
    for name, phase, tokens in [('failed', 'generation', 17), ('retry', 'generation', 23),
                                 ('production', 'production', 41)]:
        ledger.reserve('learned', phase, name)
        ledger.finish(name, {'status': 'failed' if name == 'failed' else 'completed',
                            'elapsed_seconds': 2.0, 'usage': usage(tokens)})
    ledger.reserve('learned', 'qualification', 'qualification', api_expected=False)
    ledger.finish('qualification', {'status': 'completed', 'elapsed_seconds': 3.0})
    summary = module.summarize_phases(ledger.records())
    assert summary['total_tokens'] == 81 and summary['known_total_tokens'] == 81
    assert summary['api_requests'] == 3 and summary['elapsed_seconds_sum'] == 9.0
    assert summary['failed_phases'] == 1 and summary['phase_count'] == 4
    assert summary['billing_verified_cost'] is None


def test_missing_usage_and_unfinished_attempt_do_not_become_zero_cost(tmp_path):
    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path)
    ledger.reserve('learned', 'generation', 'timed-out')
    ledger.finish('timed-out', {'status': 'timed_out', 'elapsed_seconds': 5.0,
                              'usage': {'known_total_tokens': 19, 'total_tokens': None,
                                        'api_requests': 2, 'coverage_complete': False,
                                        'missing_observations': 1}})
    ledger.reserve('learned', 'generation', 'never-finished')
    summary = module.summarize_phases(ledger.records())
    assert summary['total_tokens'] is None and summary['known_total_tokens'] == 19
    assert summary['api_requests'] is None and summary['known_api_requests'] == 2
    assert summary['usage_complete'] is False and summary['incomplete_phases'] == 1
    assert summary['elapsed_seconds_sum'] is None and summary['known_elapsed_seconds_sum'] == 5.0


def test_research_and_shared_allocations_are_explicit_and_rss_not_added(tmp_path):
    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path)
    for name, arm, scope, peak in [('train', 'shared_rpe', 'operational', 90),
                                    ('g0', 'research', 'research', 110),
                                    ('reuse', 'learned', 'operational', 80)]:
        ledger.reserve(arm, 'training', name, api_expected=False, scope=scope)
        ledger.finish(name, {'status': 'completed', 'elapsed_seconds': 1.0,
                            'observed_peak_rss_bytes': peak})
    whole = module.summarize_phases(ledger.records())
    operational = module.summarize_phases([r for r in ledger.records() if r['scope'] == 'operational'])
    assert whole['phase_count'] == 3 and operational['phase_count'] == 2
    assert whole['observed_peak_rss_bytes'] == 110
    assert operational['observed_peak_rss_bytes'] == 90


@pytest.mark.parametrize('name', ['../outside', '/outside', '', 'a/b', 'a'*129])
def test_unsafe_attempt_names_are_rejected_before_writing(tmp_path, name):
    with pytest.raises(ValueError):
        ledger_module().PhaseLedger(tmp_path).reserve('native', 'production', name)
    assert not list(tmp_path.rglob('*.json'))


def test_raw_private_payload_negative_cost_and_model_text_are_not_persisted(tmp_path):
    ledger = ledger_module().PhaseLedger(tmp_path)
    ledger.reserve('native', 'production', 'case')
    for outcome in [
        {'status': 'failed', 'elapsed_seconds': 1.0, 'error_message': 'PRIVATE_SECRET'},
        {'status': 'failed', 'elapsed_seconds': -1.0},
        {'status': 'failed', 'elapsed_seconds': 1.0, 'usage': {'total_tokens': -2}},
        {'status': 'failed', 'elapsed_seconds': 1.0, 'usage': {'raw_response': 'PRIVATE_SECRET'}},
    ]:
        with pytest.raises(ValueError):
            ledger.finish('case', outcome)
    assert 'PRIVATE_SECRET' not in ''.join(p.read_text() for p in tmp_path.rglob('*.json'))


def test_symlink_ledger_root_is_rejected(tmp_path):
    real = tmp_path/'real'
    real.mkdir()
    link = tmp_path/'link'
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError):
        ledger_module().PhaseLedger(link)


def test_inconsistent_complete_usage_cannot_become_reported_savings(tmp_path):
    ledger = ledger_module().PhaseLedger(tmp_path)
    ledger.reserve('learned', 'generation', 'case')
    for value in [{'coverage_complete': True, 'total_tokens': None},
                  {'coverage_complete': True, 'total_tokens': 25, 'known_total_tokens': 10},
                  {'coverage_complete': True, 'total_tokens': 25, 'missing_observations': 1}]:
        with pytest.raises(ValueError):
            ledger.finish('case', {'status': 'completed', 'elapsed_seconds': 1.0, 'usage': value})


def test_cached_tokens_are_separate_and_absent_cache_write_stays_unknown(tmp_path):
    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path)
    ledger.reserve('learned', 'production', 'case')
    value = {**usage(200), 'cache_read_tokens': 150, 'cache_write_tokens': None,
             'input_tokens': 30, 'output_tokens': 20}
    ledger.finish('case', {'status': 'completed', 'elapsed_seconds': 1.0, 'usage': value})
    summary = module.summarize_phases(ledger.records())
    assert summary['total_tokens'] == 200 and summary['cache_read_tokens'] == 150
    assert summary['cache_write_tokens'] is None and summary['known_cache_write_tokens'] == 0


def test_unobserved_model_timeout_has_unknown_request_total(tmp_path):
    module = ledger_module()
    from rpe_harness.integrations.hermes_session import aggregate_usage
    ledger = module.PhaseLedger(tmp_path)
    ledger.reserve('learned', 'generation', 'unobserved')
    ledger.finish('unobserved', {'status': 'timed_out', 'elapsed_seconds': 180.0,
                               'usage': aggregate_usage([])})
    summary = module.summarize_phases(ledger.records())
    assert summary['api_requests'] is None and summary['known_api_requests'] == 0
    assert summary['total_tokens'] is None and summary['unknown_usage_phases'] == 1


@pytest.mark.parametrize('bucket', ['total_tokens', 'cache_read_tokens', 'output_tokens'])
def test_local_only_receipt_cannot_hide_nonzero_model_usage(tmp_path, bucket):
    ledger = ledger_module().PhaseLedger(tmp_path)
    ledger.reserve('learned', 'qualification', 'local', api_expected=False)
    with pytest.raises(ValueError):
        ledger.finish('local', {'status': 'completed', 'elapsed_seconds': 1.0,
                               'usage': {'api_requests': 0, bucket: 20}})


def test_phase_statuses_are_disjoint_and_keep_the_original_failure_total(tmp_path):
    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path)
    for status in ('completed', 'failed', 'timed_out', 'refused', 'incomplete'):
        ledger.reserve('rpe', 'delivery', status, api_expected=False)
        if status != 'incomplete':
            ledger.finish(status, {'status': status, 'elapsed_seconds': 3})
    result = module.summarize_phases(ledger.records())
    assert result['phase_status_counts'] == {
        'completed': 1, 'refused': 1, 'failed': 1, 'timed_out': 1, 'incomplete': 1,
    }
    assert sum(result['phase_status_counts'].values()) == result['phase_count'] == 5
    assert result['failed_phases'] == 2 and result['incomplete_phases'] == 1
    assert result['known_elapsed_seconds_sum'] == 12 and result['elapsed_seconds_sum'] is None
    with pytest.raises(ValueError, match='unknown cost phase status'):
        module.summarize_phases([{**ledger.records()[0], 'status': 'unknown'}])

    for name in ('incorrect', 'unreviewed'):
        ledger.reserve('rpe', 'delivery', name, api_expected=False)
        ledger.finish(name, {'status': 'refused', 'elapsed_seconds': 1})
    records = ledger.records()
    jobs = {'task': [{'phase_ids': [r['attempt_id'] for r in records]}]}
    original = module.summarize_deliveries(records, jobs)
    assert original['correct_refusals'] == original['incorrect_refusals'] == 0
    assert original['unverified_refusals'] == 3
    reviewed = module.summarize_deliveries(records, jobs,
        refusal_reviews={'refused': True, 'incorrect': False})
    assert reviewed['correct_refusals'] == reviewed['incorrect_refusals'] == reviewed['unverified_refusals'] == 1
    assert reviewed['costs'] == original['costs'] and records == ledger.records()
    assert reviewed['failed_audit_tasks'] == reviewed['accepted_tasks'] == 0
    for invalid in ({'completed': True}, {'missing': False}, {'refused': 1}, {'refused': None}, []):
        with pytest.raises(ValueError, match='refusal'):
            module.summarize_deliveries(records, jobs, refusal_reviews=invalid)


def audited(run_id, passed):
    return {'status': 'succeeded' if passed else 'failed', 'run_id': run_id,
            'delivery_verdict': {'passed': passed}}


def test_delivery_metrics_count_all_work_and_each_final_verdict_once(tmp_path):
    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path)
    for name, status in [('try', 'timed_out'), ('retry', 'completed'),
                         ('other', 'completed'), ('bad-output', 'completed')]:
        ledger.reserve('rpe', 'generation', name)
        ledger.finish(name, {'status': status, 'elapsed_seconds': 2, 'usage': usage(5)})
    jobs = {
        'repeat': [{'phase_ids': ['try'], 'human_seconds': 2},
                   {'phase_ids': ['retry'], 'view': audited('r1', True), 'human_seconds': 3}],
        'one': [{'phase_ids': ['other'], 'view': audited('r2', True), 'human_seconds': 0}],
        'bad': [{'phase_ids': ['bad-output'], 'view': audited('r3', False), 'human_seconds': 1}],
    }
    report = module.summarize_deliveries(ledger.records(), jobs)
    assert report['task_count'] == 3 and report['attempt_count'] == 4
    assert report['first_pass_accepted_tasks'] == report['first_pass_unknown_tasks'] == 1
    assert report['reworked_tasks'] == report['rework_attempts'] == 1
    assert report['first_pass_rate'] is None and report['rework_human_seconds'] == 3
    assert report['accepted_tasks'] == 2 and report['failed_audit_tasks'] == 1
    assert report['unknown_audit_tasks'] == report['missing_human_seconds_attempts'] == 0
    assert report['per_accepted_task'] == {'tokens': 10, 'phase_seconds': 4, 'human_seconds': 3}
    del jobs['bad'][0]['human_seconds']
    assert module.summarize_deliveries(ledger.records(), jobs)['per_accepted_task']['human_seconds'] is None


def test_first_pass_and_rework_use_distinct_measurement_windows():
    summarize = ledger_module().summarize_deliveries
    first = {'phase_ids': [], 'view': audited('first', False)}
    retry = {'phase_ids': [], 'view': audited('second', True), 'human_seconds': 0}
    jobs = {'repeat': [first, retry], 'one': [{'phase_ids': [], 'view': audited('third', True)}]}
    report = summarize([], jobs)
    assert report['first_pass_rate'] == 0.5 and report['accepted_tasks'] == 2
    assert report['rework_human_seconds'] == 0 and report['per_accepted_task']['human_seconds'] is None
    del retry['human_seconds']
    assert summarize([], jobs)['rework_human_seconds'] is None
    assert summarize([], {})['first_pass_rate'] is None


@pytest.mark.parametrize('missing', [None, {'status': 'succeeded'},
                          {'run_id': 'legacy', 'delivery_verdict': {'passed': True}},
                          {'status': 'succeeded', 'delivery_verdict': {'passed': True}},
                          {'status': 'failed', 'run_id': 'unknown',
                           'delivery_verdict': {'passed': False, 'reason': 'cannot_verify_delivery'}}])
def test_missing_audit_never_becomes_a_pass_failure_or_zero_cost(missing):
    jobs = {'missing': [{'phase_ids': [], 'view': missing, 'human_seconds': 0}],
            'known': [{'phase_ids': [], 'view': audited('other', True), 'human_seconds': 0}]}
    report = ledger_module().summarize_deliveries([], jobs)
    assert report['unknown_audit_tasks'] == report['accepted_tasks'] == 1
    assert not report['failed_audit_tasks'] and report['unmetered_attempts'] == 2
    assert report['first_pass_rate'] is None
    assert all(v is None for v in report['per_accepted_task'].values())


def test_missing_usage_only_suppresses_the_affected_rate_and_no_pass_has_no_rate():
    module = ledger_module()
    phase = {'attempt_id': 'try', 'status': 'completed', 'api_expected': True, 'elapsed_seconds': 3}
    job = {'phase_ids': ['try'], 'view': audited('one', True), 'human_seconds': 0}
    report = module.summarize_deliveries([phase], {'task': [job]})
    assert report['per_accepted_task'] == {'tokens': None, 'phase_seconds': 3, 'human_seconds': 0}
    job['view'] = audited('two', False)
    report = module.summarize_deliveries([phase], {'task': [job]})
    assert all(v is None for v in report['per_accepted_task'].values())


def test_delivery_inputs_must_not_double_count_or_discard_receipts(tmp_path):
    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path)
    ledger.reserve('rpe', 'generation', 'p')
    attempt = {'phase_ids': ['p'], 'view': audited('one', True)}
    for attempts in [[], [attempt, attempt], [attempt, dict(attempt, phase_ids=[])],
                     [dict(attempt, phase_ids=['unknown'])], [dict(attempt, phase_ids=[])],
                     [dict(attempt, human_seconds=-1)], [dict(attempt, view=audited('one', 1))],
                     [dict(attempt, view=dict(audited('one', True), status='failed'))]]:
        with pytest.raises(ValueError):
            module.summarize_deliveries(ledger.records(), {'job': attempts})


def test_selected_delivery_rechecks_artifact_and_counts_refusal_separately(tmp_path):
    from hashlib import sha256

    from rpe_harness.host_api import HostAPI, TrustedHostAction

    module = ledger_module()
    ledger = module.PhaseLedger(tmp_path / 'ledger')
    api = HostAPI(tmp_path / 'state.db')
    source = tmp_path / 'input.json'
    source.write_bytes(b'{ "identifier": "0041", "price": 1.00e+2 }')
    selected = {'path': source.name, 'sha256': sha256(source.read_bytes()).hexdigest()}
    context = {'owner': 'fixture', 'session_id': 'local', 'workspace': str(tmp_path)}
    instruction = 'Minify input.json into out.json.'
    output = tmp_path / 'out.json'
    ledger.reserve('rpe', 'prepare', 'bad-selection', api_expected=False)
    denied = api.start_task(instruction, context, selected_input=dict(selected, sha256='0'*64))
    assert denied['status'] == 'conflict' and 'operation_id' not in denied and not output.exists()
    ledger.finish('bad-selection', {'status': 'refused', 'elapsed_seconds': 1})
    ledger.reserve('rpe', 'delivery', 'corrected', api_expected=False)
    op = api.start_task(instruction, context, selected_input=selected)
    action = TrustedHostAction('fixture', op['operation_id'], op['generation'], op['digest'],
                               actor='simulated-reviewer')
    approved = api.confirm_task(op['operation_id'], op['digest'], action)
    assert approved['status'] == 'confirmed' and not output.exists()
    api.execute_task(op['operation_id'], 'fixture', confirmation_id=approved['confirmation_id'])
    assert output.read_bytes() == b'{"identifier":"0041","price":1.00e+2}\n'
    ledger.finish('corrected', {'status': 'completed', 'elapsed_seconds': 2})

    def observe():
        current = api.show_task(op['operation_id'], 'fixture')
        return module.summarize_deliveries(ledger.records(), {'job': [
            {'phase_ids': ['bad-selection'], 'view': denied},
            {'phase_ids': ['corrected'], 'view': current},
        ]}, refusal_reviews={'bad-selection': True})

    report = observe()
    assert report['costs']['phase_status_counts']['refused'] == report['correct_refusals'] == 1
    assert report['incorrect_refusals'] == report['unverified_refusals'] == 0
    assert report['costs']['failed_phases'] == report['first_pass_accepted_tasks'] == 0
    assert report['accepted_tasks'] == report['reworked_tasks'] == 1
    assert report['per_accepted_task'] == {'tokens': 0, 'phase_seconds': 3, 'human_seconds': None}
    output.write_bytes(b'{}')
    changed = observe()
    assert changed['failed_audit_tasks'] == 1 and changed['accepted_tasks'] == 0
    assert changed['costs'] == report['costs']
