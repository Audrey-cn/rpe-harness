"""A revoked workbook approval cannot revive after the catalog is restored."""
import json
from pathlib import Path
import sqlite3

from openpyxl import Workbook
import pytest

from rpe_harness.cli import main
from rpe_harness.host_api import HostAPI, TrustedHostAction
from rpe_harness.integrations.review_skills import selection_for
from test_capability_catalog import trusted_catalog


@pytest.fixture
def workbook_review(tmp_path, monkeypatch):
    from rpe_harness import capability_catalog
    # Catalog revocation logic is host-independent; neutralize only the sandbox readiness gate.
    monkeypatch.setattr(capability_catalog, 'platform_unavailable_reason', lambda entry: None)
    catalog, skills = trusted_catalog(tmp_path)
    book = Workbook()
    book.active.append(['id', 'name'])
    book.save(tmp_path / 'book.xlsx')
    book.close()
    api = HostAPI(skills.db_path)
    raw = 'Inspect sheets in book.xlsx to out.json and preserve the original.'
    request = {
        'raw': raw, 'catalog_root': str(skills.owned_root),
        'skill_snapshot_id': catalog.source['current_snapshot_id'],
        'draft': {'capability': 'xlsx.inspect', 'constraints': ['preserve_original'],
                  'execution': {'input_path': 'book.xlsx', 'output_path': 'out.json', 'mode': 'sheets'},
                  'requirements': [{'text': raw, 'quote': raw, 'fields': [
                      '/capability', '/constraints', '/execution/input_path',
                      '/execution/output_path', '/execution/mode']}], 'unresolved': []}}
    context = {'owner': 'alice', 'session_id': 'session', 'workspace': str(tmp_path)}
    return api, skills, request, context


def approve(api, request, context):
    op = api.start_task(request, context)
    assert op['status'] == 'awaiting_confirmation'
    action = TrustedHostAction('alice', op['operation_id'], op['generation'], op['digest'])
    receipt = api.confirm_task(op['operation_id'], op['digest'], action)
    assert receipt['status'] == 'confirmed'
    return receipt


def assert_rejected(view, receipt):
    assert view['status'] == 'rejected'
    assert view['run_id'] is None and view['run'] is None and view['artifact'] is None
    result = view['execution_result']
    assert result['status'] == 'rejected'
    assert result['error']['code'] == 'capability_catalog_changed'
    assert all(result[key] == receipt[key] for key in ('proposal_id', 'event_id', 'confirmation_id'))
    assert result['worker_cleanup']['cleanup_complete'] is True


@pytest.mark.parametrize('change', ['bytes', 'missing', 'snapshot', 'trust', 'selected', 'waiting'])
def test_changed_catalog_consumes_only_an_authorized_workbook_approval(
        tmp_path, workbook_review, change, monkeypatch):
    from rpe_harness import proposal
    from rpe_harness.runtime import HarnessRuntime
    api, skills, request, context = workbook_review
    if change == 'selected':
        request['skill_selection'] = selection_for(skills.lookup('productivity/xlsx'))
    receipt = approve(api, request, context)
    op, cid = receipt['operation_id'], receipt['confirmation_id']
    original = api.proposals.resolve(cid, session_id='session',
                                     catalog_sha256=api.show_task(op, 'alice')['proposal']['catalog_sha256'])
    path = tmp_path / 'skills/productivity/xlsx/scripts/xlsx_read.py'
    if change == 'snapshot':
        path = skills.snapshots / request['skill_snapshot_id'] / 'snapshot.json'
    data = path.read_bytes()
    if change == 'trust':
        with sqlite3.connect(skills.db_path) as db:
            db.execute('DELETE FROM rpe_skill_trust')
    elif change == 'waiting':
        acquire = proposal._worker_lock

        def lose_binding_while_waiting(*args):
            lock = acquire(*args)
            path.unlink()
            return lock

        monkeypatch.setattr(proposal, '_worker_lock', lose_binding_while_waiting)
    elif change in ('missing', 'snapshot'):
        path.unlink()
    else:
        path.write_bytes(data + b'\n# changed\n')

    assert api.execute_task(op, 'mallory', confirmation_id=cid) == {'status': 'forbidden'}
    assert api.execute_task(op, 'alice', confirmation_id='0' * 64) == {'status': 'forbidden'}
    for wrong in ({'workspace': tmp_path.parent}, {'session_id': 'foreign'},
                  {'catalog_root': tmp_path}, {'skill_snapshot_id': '0' * 64}):
        with pytest.raises(ValueError):
            api.proposals.execute(cid, **{'session_id': 'session', 'workspace': tmp_path, **wrong})
    assert api.show_task(op, 'alice')['status'] == 'confirmed'

    first = api.execute_task(op, 'alice', confirmation_id=cid)
    assert_rejected(first, receipt)
    assert first['terminal'] and first['allowed_recovery_actions'] == []
    assert str(tmp_path) not in json.dumps(first['execution_result']['error'])
    if change == 'trust':
        skills.trust_adapter('productivity/xlsx')
    else:
        path.write_bytes(data)
    cold = HostAPI(skills.db_path)
    for view in (cold.show_task(op, 'alice'), cold.reconcile_task(op, 'alice'),
                 cold.execute_task(op, 'alice', confirmation_id=cid)):
        assert_rejected(view, receipt)
        assert view['execution_result'] == first['execution_result']
    action = TrustedHostAction('alice', op, first['generation'], first['digest'])
    assert cold.confirm_task(op, first['digest'], action)['status'] == 'stale'
    with pytest.raises(ValueError, match='fresh proposal'):
        cold.proposals.confirm(first['digest'], session_id='session',
                               expected_proposal_sha256=first['digest'], actor=action.actor)
    event = {**original['request'], 'event_id': receipt['event_id']}
    assert HarnessRuntime(db_path=skills.db_path).run(event)['status'] == 'rejected'
    with sqlite3.connect(skills.db_path) as db:
        assert db.execute('SELECT count(*) FROM runs').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM rpe_proposal_executions').fetchone()[0] == 1
    assert not (tmp_path / 'out.json').exists()
    fresh = cold.start_task(request, context)
    assert fresh['status'] == 'awaiting_confirmation' and fresh['confirmation_id'] is None
    assert fresh['digest'] != first['digest']


def test_cli_reports_the_same_catalog_rejection_on_show_and_retry(workbook_review, capsys):
    api, skills, request, context = workbook_review
    receipt = approve(api, request, context)
    Path(skills.lookup('productivity/xlsx')['skill_binding']['script_path']).unlink()
    for command in ('execute', 'show', 'reconcile', 'execute'):
        args = ['host', command, receipt['operation_id'], '--owner', 'alice', '--db', str(skills.db_path)]
        if command == 'execute':
            args += ['--confirmation-id', receipt['confirmation_id']]
        assert main(args) == 2
        assert_rejected(json.loads(capsys.readouterr().out), receipt)


def test_helper_removed_during_final_plan_validation_is_a_catalog_rejection(
        tmp_path, workbook_review, monkeypatch):
    from rpe_harness import proposal
    api, _, request, context = workbook_review
    receipt = approve(api, request, context)
    make_plan = proposal.plan_from_request

    def lose_binding_before_plan(payload):
        if payload.get('event_id') == receipt['event_id']:
            (tmp_path / 'skills/productivity/xlsx/scripts/xlsx_read.py').unlink()
        return make_plan(payload)

    monkeypatch.setattr(proposal, 'plan_from_request', lose_binding_before_plan)
    result = api.execute_task(receipt['operation_id'], 'alice', confirmation_id=receipt['confirmation_id'])
    assert_rejected(result, receipt)
    assert not (tmp_path / 'out.json').exists()


def test_workbook_input_change_does_not_invalidate_the_catalog(tmp_path, workbook_review):
    from rpe_harness.intent import ChangedStateInput
    api, _, request, context = workbook_review
    receipt = approve(api, request, context)
    (tmp_path / 'book.xlsx').write_bytes(b'edited')
    with pytest.raises(ChangedStateInput):
        api.execute_task(receipt['operation_id'], 'alice', confirmation_id=receipt['confirmation_id'])
    assert api.show_task(receipt['operation_id'], 'alice')['execution_result'] is None
