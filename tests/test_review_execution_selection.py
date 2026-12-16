"""The review digest covers the implementation the worker actually consumes."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from rpe_harness.assets.lifecycle import propose_asset
from rpe_harness.evolution import EvolutionStore, apply_candidate, cycle, rollback, validate_candidate
from rpe_harness.host_api import HostAPI, TrustedHostAction
from rpe_harness.mcp_server import StdioMCPServer
from test_asset_lifecycle import signed_asset
from test_asset_trust import signing_key as signing_key, trusted_identity as trusted_identity
from test_capability_catalog import trusted_catalog
from test_json_cycle import json_run


@pytest.mark.parametrize('journal', ['wal', 'delete'])
def test_read_only_selection_preserves_writer_lock_across_processes(tmp_path, journal):
    path = tmp_path / 'host.sqlite'
    store = EvolutionStore(path, owned_root=tmp_path)
    # A connection in this process could see SQLite's internal lock bookkeeping
    # even if the kernel has already dropped the underlying file locks.
    probe = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=0)
try:
    db.execute('PRAGMA locking_mode=EXCLUSIVE')
    db.execute('BEGIN EXCLUSIVE')
except sqlite3.OperationalError as exc:
    if str(exc) != 'database is locked':
        raise
    print('busy')
else:
    db.rollback()
    print('acquired')
finally:
    db.close()
"""

    def contender():
        return subprocess.check_output([sys.executable, '-I', '-c', probe, str(path)],
                                       text=True, timeout=10).strip()

    with store.connect() as db:
        assert db.execute(f'PRAGMA journal_mode={journal}').fetchone()[0] == journal
        db.execute('BEGIN IMMEDIATE')
        assert contender() == 'busy'
        EvolutionStore.read_only(path)
        assert contender() == 'busy'
    assert contender() == 'acquired'


def capabilities(server):
    result = server._call_tool('rpe_capabilities', {})
    assert result['isError'] is False
    return result['structuredContent']


def test_contract_readiness_default_and_mcp_guidance(tmp_path):
    api = HostAPI.capabilities()
    assert set(api['contract_readiness']) == set(api['contracts'])
    expected_xlsx = ({'status': 'unsupported', 'reason': 'no_adapter'}
                     if sys.platform == 'darwin' else
                     {'status': 'unavailable', 'reason': 'platform_unsupported'})
    assert api['contract_readiness']['xlsx.inspect'] == expected_xlsx
    assert api['contract_readiness']['json.normalize'] == {'status': 'ready'}
    server = StdioMCPServer(db_path=tmp_path / 'state.db', workspace=tmp_path)
    assert capabilities(server)['contract_readiness'] == api['contract_readiness']
    msg = server.handle_message({'id': 1, 'jsonrpc': '2.0', 'method': 'tools/list'})
    descriptions = {t['name']: t['description'] for t in msg['result']['tools']}
    for tool in ('rpe_capabilities', 'rpe_start_task'):
        assert 'contract_readiness' in descriptions[tool] and 'unsupported' in descriptions[tool]


@pytest.mark.parametrize('change', ['trust', 'script', 'source'])
def test_mcp_readiness_rechecks_trusted_binding_without_exposing_paths(tmp_path, change):
    catalog, skills = trusted_catalog(tmp_path)
    server = StdioMCPServer(db_path=skills.db_path, workspace=tmp_path, catalog_root=skills.owned_root)
    before = capabilities(server)
    assert before['catalog_sha256'] == catalog.snapshot_id
    if sys.platform == 'darwin':
        assert before['contract_readiness']['xlsx.inspect'] == {'status': 'ready'}
    else:
        assert before['contract_readiness']['xlsx.inspect'] == {
            'status': 'unavailable', 'reason': 'platform_unsupported'}
    assert str(tmp_path) not in json.dumps(before)
    if change == 'trust':
        with sqlite3.connect(skills.db_path) as db:
            db.execute('DELETE FROM rpe_skill_trust')
    else:
        path = (Path(skills.lookup('productivity/xlsx')['skill_binding']['script_path'])
                if change == 'script' else tmp_path / 'skills/productivity/xlsx/scripts/xlsx_read.py')
        path.chmod(0o600)
        path.write_text('changed')
    after = capabilities(server)
    assert after['catalog_sha256'] != before['catalog_sha256']
    assert after['contract_readiness']['xlsx.inspect']['status'] != 'ready'
    assert after['contract_readiness']['xlsx.inspect']['reason']
    assert after['contract_readiness']['tabular.deduplicate'] == {'status': 'ready'}


def test_cli_bound_catalog_and_live_plugin_readiness(tmp_path, capsys):
    from rpe_harness.cli import main
    from rpe_harness.contract_sdk import ContractPlugin, DEFAULT_REGISTRY
    catalog, skills = trusted_catalog(tmp_path)
    assert main(['host', 'capabilities', '--catalog-root', str(skills.owned_root),
                 '--db', str(skills.db_path), '--skill-snapshot-id', catalog.source['current_snapshot_id']]) == 0
    expected_xlsx = ({'status': 'ready'} if sys.platform == 'darwin' else
                     {'status': 'unavailable', 'reason': 'platform_unsupported'})
    assert json.loads(capsys.readouterr().out)['contract_readiness']['xlsx.inspect'] == expected_xlsx
    plugin = ContractPlugin(
        capability='acme.review-ready', executor_id='acme/review-ready', input_formats=('txt',),
        validate_options=lambda options, raw: options,
        execute=lambda plan, raw: (raw, {}), verify=lambda plan, raw, staged: {'passed': staged == raw})
    DEFAULT_REGISTRY.register(plugin)
    try:
        live = HostAPI.capabilities()
        assert live['contract_readiness'][plugin.capability] == {'status': 'ready'}
        assert live['contract_readiness']['json.patch'] == {'status': 'ready'}
    finally:
        DEFAULT_REGISTRY.unregister(plugin.capability)
    assert plugin.capability not in HostAPI.capabilities()['contracts']


def test_invalid_catalog_is_unavailable_and_does_not_fall_back_to_default(tmp_path):
    server = StdioMCPServer(db_path=tmp_path / 'state.db', workspace=tmp_path,
                            catalog_root=tmp_path / 'catalog', skill_snapshot_id='0' * 64)
    result = capabilities(server)
    assert all(value == {'status': 'unavailable', 'reason': 'catalog_unavailable'}
               for value in result['contract_readiness'].values())
    assert str(tmp_path) not in json.dumps(result)


def review(api, root, name, *, csv=False, confirm=True):
    execution = ({'input_path': 'orders.csv', 'output_path': name + '.csv', 'key_columns': ['订单号']}
                 if csv else {'input_path': 'seed.json', 'output_path': name + '.json', 'style': 'minify'})
    raw = 'Please process ' + json.dumps(execution, ensure_ascii=False)
    draft = {'capability': 'tabular.deduplicate' if csv else 'json.normalize',
             'constraints': ['preserve_original', 'preserve_order'] if csv else [],
             'execution': execution, 'unresolved': [],
             'requirements': [{'text': raw, 'quote': raw, 'fields': [
                 '/capability', '/constraints', *('/execution/' + key for key in execution)]}]}
    context = {'owner': 'alice', 'session_id': 'session-' + name, 'workspace': str(root)}
    op = api.start_task({'raw': raw, 'draft': draft}, context)
    assert op['status'] == 'awaiting_confirmation', op
    action = TrustedHostAction(owner='alice', operation_id=op['operation_id'], generation=1,
                               digest=op['digest'], actor='human:alice')
    if not confirm:
        return op, action
    receipt = api.confirm_task(op['operation_id'], op['digest'], action)
    assert receipt['status'] == 'confirmed'
    return receipt


def execute(api, receipt):
    return api.execute_task(receipt['operation_id'], 'alice', confirmation_id=receipt['confirmation_id'])


def rejected(api, receipt, output):
    first = execute(api, receipt)
    assert first['status'] == 'rejected', first.get('execution_result')
    assert first['execution_result']['error']['code'] == 'execution_selection_changed'
    assert not first['artifact'] and not output.exists()
    assert execute(api, receipt)['execution_result'] == first['execution_result']


def test_approval_binds_recipe_and_generation_across_activation_rollback_and_restart(tmp_path):
    db, _ = json_run(tmp_path)
    api = HostAPI(db)
    before = review(api, tmp_path, 'before')
    aba = review(api, tmp_path, 'aba')
    pending, action = review(api, tmp_path, 'displayed', confirm=False)
    cycle(db, tmp_path)
    active = EvolutionStore(db).get_active('recipe', 'json_recipe')
    rejected(HostAPI(db), before, tmp_path / 'before.json')
    assert api.confirm_task(pending['operation_id'], pending['digest'], action)['status'] == 'stale'
    after = review(api, tmp_path, 'after')
    assert after['execution_selection']['version_id'] == active['version_id']
    assert active['version_id'] in api.show_task(after['operation_id'], 'alice')['proposal']['summary']
    actual = execute(api, after)['artifact']['actual_executor']
    assert actual['recipe_version_id'] == active['version_id']
    during = review(api, tmp_path, 'during')
    assert rollback(active['version_id'], db)['rolled_back']
    rejected(api, during, tmp_path / 'during.json')
    rejected(api, aba, tmp_path / 'aba.json')
    assert execute(api, after)['artifact']['actual_executor'] == actual


def test_worker_rechecks_after_parent_admission(tmp_path, monkeypatch):
    import rpe_harness.proposal as module
    db, _ = json_run(tmp_path)
    api = HostAPI(db)
    receipt = review(api, tmp_path, 'race')
    original = module.subprocess.Popen

    def switch_then_start(*args, **kwargs):
        monkeypatch.setattr(module.subprocess, 'Popen', original)
        cycle(db, tmp_path)
        return original(*args, **kwargs)

    monkeypatch.setattr(module.subprocess, 'Popen', switch_then_start)
    rejected(api, receipt, tmp_path / 'race.json')


def test_signed_executor_cannot_change_or_run_after_trust_revocation(tmp_path, trusted_identity):
    db, run, asset, keyring = signed_asset(tmp_path, trusted_identity)
    api = HostAPI(db)
    before = review(api, tmp_path, 'before', csv=True)
    candidate = propose_asset(asset['asset_id'], db, keyring=keyring, evidence_run_ids=[run['run_id']])
    assert validate_candidate(candidate['proposal_id'], db)['passed']
    active = apply_candidate(candidate['proposal_id'], db)
    rejected(api, before, tmp_path / 'before.csv')
    after = review(api, tmp_path, 'after', csv=True)
    assert after['execution_selection']['version_id'] == active['version_id']
    assert execute(api, after)['artifact']['actual_executor']['candidate_version_id'] == active['version_id']
    revoked = review(api, tmp_path, 'revoked', csv=True)
    pending = review(api, tmp_path, 'pending', csv=True)
    original_policy = keyring.read_bytes()
    policy = json.loads(original_policy)
    policy['trusted_keys'][0]['revoked'] = True
    keyring.write_text(json.dumps(policy))
    rejected(api, revoked, tmp_path / 'revoked.csv')
    keyring.write_bytes(original_policy)
    assert rollback(active['version_id'], db)['rolled_back']
    rejected(api, pending, tmp_path / 'pending.csv')
    assert execute(api, after)['artifact']['actual_executor']['candidate_version_id'] == active['version_id']


def reviewed_request(api, receipt):
    proposal = api.show_task(receipt['operation_id'], 'alice')['proposal']
    state = api.proposals.resolve(receipt['confirmation_id'], session_id=receipt['session_id'],
                                  catalog_sha256=proposal['catalog_sha256'])
    return {**state['request'], 'event_id': receipt['event_id']}


def test_recovery_keeps_the_original_reviewed_selection(tmp_path, monkeypatch):
    from rpe_harness import json_execution
    from rpe_harness.recovery import recover_run
    from rpe_harness.runtime import HarnessRuntime
    db, _ = json_run(tmp_path)
    api = HostAPI(db)
    receipt = review(api, tmp_path, 'retry')
    runtime = HarnessRuntime(db_path=db)

    def fail(**kwargs):
        raise RuntimeError('transient failure')

    with monkeypatch.context() as patch:
        patch.setattr(json_execution, 'prepare_json_normalization', fail)
        failed = runtime.run(reviewed_request(api, receipt))
    assert failed['status'] == 'failed'
    cycle(db, tmp_path)
    retry = recover_run(runtime, failed['run_id'])
    assert retry['status'] == 'rejected'
    assert retry['error']['code'] == 'execution_selection_changed'
    assert not (tmp_path / 'retry.json').exists()


def test_direct_review_event_cannot_reinterpret_confirmed_session_or_replay_cancellation(tmp_path):
    from rpe_harness.runtime import HarnessRuntime
    db, _ = json_run(tmp_path)
    api = HostAPI(db)
    runtime = HarnessRuntime(db_path=db)
    receipt = review(api, tmp_path, 'scope')
    request = reviewed_request(api, receipt)
    foreign = runtime.run({**request, 'session_id': 'other'})
    assert foreign['status'] == 'rejected' and not (tmp_path / 'scope.json').exists()
    assert api.show_task(receipt['operation_id'], 'alice')['status'] == 'confirmed'
    assert execute(api, receipt)['status'] == 'succeeded'
    cancelled = review(api, tmp_path, 'cancelled')
    request = reviewed_request(api, cancelled)
    assert api.cancel_task(cancelled['operation_id'], cancelled['generation'], owner='alice')['status'] == 'cancelled'
    assert runtime.run(request)['status'] == 'rejected'
    assert not (tmp_path / 'cancelled.json').exists()


def test_approved_candidate_failure_records_attempt_and_verified_builtin_fallback(tmp_path, monkeypatch):
    from rpe_harness import review_selection
    from rpe_harness.runtime import HarnessRuntime
    from test_candidates import candidate
    db, proposed = candidate(tmp_path)
    assert validate_candidate(proposed['proposal_id'], db)['passed']
    active = apply_candidate(proposed['proposal_id'], db)
    api = HostAPI(db)
    receipt = review(api, tmp_path, 'fallback', csv=True)

    def fail(*args):
        raise RuntimeError('production-only candidate failure')

    monkeypatch.setattr(review_selection, '_prepare_code', fail)
    result = HarnessRuntime(db_path=db).run(reviewed_request(api, receipt))
    assert result['status'] == 'succeeded'
    assert result['artifact']['actual_executor']['kind'] == 'builtin'
    assert result['verification']['passed'] is True
    step = next(s for s in result['steps'] if s['stage'] == 'candidate_fallback')
    assert step['evidence']['actual_executor']['candidate_version_id'] == active['version_id']
    assert EvolutionStore(db).get_version(active['version_id'])['state'] == 'quarantine'


def test_pre_binding_legacy_approval_can_be_inspected_but_not_silently_upgraded(tmp_path):
    from rpe_harness.proposal import _canonical, _sha, render_review
    from test_proposal import confirmed
    store, proposal, confirmation = confirmed(tmp_path)
    legacy = {k: v for k, v in proposal.items()
              if k not in {'execution_selection', 'proposal_sha256', 'proposal_id'}}
    legacy['summary'] = render_review(legacy)
    identity = store._save(legacy)['proposal_id']
    approved = {k: v for k, v in confirmation.items() if k not in {'execution_selection', 'confirmation_id'}}
    approved.update(proposal_id=identity, proposal_sha256=identity)
    with store._connect() as db:
        db.execute('INSERT INTO rpe_confirmations VALUES (?,?,?)', (_sha(approved), identity, _canonical(approved)))
    assert store.show(identity, session_id='s')['summary'] == legacy['summary']
    result = store.execute(_sha(approved), session_id='s', workspace=tmp_path)
    assert result['status'] == 'rejected' and not (tmp_path / 'out.json').exists()
