"""D4-01 (C-23): execution claims carry an OS lease; an owner crash converges
the abandoned claim to interrupted exactly once and it is never replayed."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys

from rpe_harness.host_api import HostAPI
from rpe_harness.proposal import (_acquire_claim_lease, _claim_lease_path,
                                  _release_claim_lease, claim_lease_active,
                                  ProposalStore)
from rpe_harness.runtime import HarnessRuntime
from rpe_harness.storage import STATE_SCHEMA_VERSION, canonical_json

from test_review_execution_selection import review, reviewed_request


def _seed(root):
    (root / 'seed.json').write_bytes(b' { "id": 1.2300, "text": "\\u4e2d" } ')


def _execution_row(db, confirmation_id):
    return db.execute('SELECT result,lease,claimant,admitted_at FROM rpe_proposal_executions '
                      'WHERE confirmation_id=?', (confirmation_id,)).fetchone()


def admitted(api, receipt):
    """ProposalStore.execute admission followed by an owner crash: the claim
    row is durable and committed, the lease descriptor dies without unlinking."""
    confirmation_id = receipt['confirmation_id']
    lease = _acquire_claim_lease(api.db_path, confirmation_id)
    with sqlite3.connect(api.db_path, timeout=10) as db:
        db.execute('INSERT INTO rpe_proposal_executions VALUES (?,?,?,?,?,?)',
                   (confirmation_id, 'review-' + confirmation_id, None,
                    'host:1:dead', 'active', 0.0))
    os.close(lease[0])  # crash: the kernel drops the lock, the file remains
    assert not claim_lease_active(api.db_path, confirmation_id)
    return confirmation_id


def test_crashed_claim_converges_once_and_never_replays(tmp_path):
    _seed(tmp_path)
    api = HostAPI(tmp_path / 'state.sqlite')
    receipt = review(api, tmp_path, 'crash')
    confirmation_id = admitted(api, receipt)

    view = api.show_task(receipt['operation_id'], 'alice')
    assert view['status'] == 'interrupted'
    assert view['execution_result']['error']['code'] == 'abandoned'
    assert view['execution_result']['abandoned'] is True

    reconciled = api.reconcile_task(receipt['operation_id'], 'alice')
    assert reconciled['status'] == 'interrupted'
    assert reconciled['execution_result']['error']['code'] == 'abandoned'
    with sqlite3.connect(api.db_path, timeout=10) as db:
        result, lease, claimant, admitted_at = _execution_row(db, confirmation_id)
        assert lease == 'abandoned' and claimant == 'host:1:dead'
        assert json.loads(result)['status'] == 'interrupted'
        assert json.loads(result)['abandoned'] is True
    assert not _claim_lease_path(api.db_path, confirmation_id).exists()

    # Reconciling again changes nothing: one receipt, no replay.
    again = api.reconcile_task(receipt['operation_id'], 'alice')
    assert again['status'] == 'interrupted'
    with sqlite3.connect(api.db_path, timeout=10) as db:
        assert db.execute('SELECT COUNT(*) FROM rpe_proposal_executions').fetchone()[0] == 1

    # Both the host execute path and direct execution return the converged
    # interrupted receipt instead of launching a second worker.
    direct = ProposalStore(api.db_path).execute(
        confirmation_id, session_id=receipt['session_id'], workspace=tmp_path)
    assert direct['status'] == 'interrupted' and direct['abandoned'] is True
    executed = api.execute_task(receipt['operation_id'], 'alice', confirmation_id=confirmation_id)
    assert executed['status'] == 'interrupted'
    assert executed['execution_result']['abandoned'] is True
    assert not (tmp_path / 'crash.json').exists()
    with sqlite3.connect(api.db_path, timeout=10) as db:
        assert db.execute("SELECT COUNT(*) FROM events WHERE event_id=?",
                          ('review-' + confirmation_id,)).fetchone()[0] == 0


def test_subprocess_crash_leaves_durable_claim_that_reconciles(tmp_path):
    _seed(tmp_path)
    api = HostAPI(tmp_path / 'state.sqlite')
    receipt = review(api, tmp_path, 'subproc')
    confirmation_id = receipt['confirmation_id']
    script = (
        'import os, sqlite3, sys\n'
        'from rpe_harness.proposal import _acquire_claim_lease\n'
        'db, cid = sys.argv[1], sys.argv[2]\n'
        'lease = _acquire_claim_lease(db, cid)\n'
        'conn = sqlite3.connect(db, timeout=10)\n'
        "conn.execute('INSERT INTO rpe_proposal_executions VALUES (?,?,?,?,?,?)',\n"
        "            (cid, 'review-' + cid, None, 'sub:1:x', 'active', 0.0))\n"
        'conn.commit()\n'
        'conn.close()\n'
        'os._exit(0)\n')
    subprocess.run([sys.executable, '-c', script, str(api.db_path), confirmation_id],
                   check=True, capture_output=True)
    assert not claim_lease_active(api.db_path, confirmation_id)
    view = api.show_task(receipt['operation_id'], 'alice')
    assert view['status'] == 'interrupted'
    reconciled = api.reconcile_task(receipt['operation_id'], 'alice')
    assert reconciled['status'] == 'interrupted'
    with sqlite3.connect(api.db_path, timeout=10) as db:
        assert _execution_row(db, confirmation_id)[1] == 'abandoned'
    assert not (tmp_path / 'subproc.json').exists()


def test_live_claim_keeps_running_and_cancel_reports_too_late(tmp_path):
    _seed(tmp_path)
    api = HostAPI(tmp_path / 'state.sqlite')
    receipt = review(api, tmp_path, 'live')
    confirmation_id = receipt['confirmation_id']
    lease = _acquire_claim_lease(api.db_path, confirmation_id)
    try:
        with sqlite3.connect(api.db_path, timeout=10) as db:
            db.execute('INSERT INTO rpe_proposal_executions VALUES (?,?,?,?,?,?)',
                       (confirmation_id, 'review-' + confirmation_id, None,
                        'host:1:live', 'active', 1.0))
        view = api.show_task(receipt['operation_id'], 'alice')
        assert view['status'] == 'running'
        cancelled = api.cancel_task(receipt['operation_id'], view['generation'], owner='alice')
        assert cancelled['status'] == 'too_late'
        with sqlite3.connect(api.db_path, timeout=10) as db:
            result, lease_value, _, _ = _execution_row(db, confirmation_id)
            assert result is None and lease_value == 'active'
    finally:
        _release_claim_lease(lease)


def test_cancel_converges_abandoned_claim_instead_of_too_late(tmp_path):
    _seed(tmp_path)
    api = HostAPI(tmp_path / 'state.sqlite')
    receipt = review(api, tmp_path, 'cancel-after-crash')
    confirmation_id = admitted(api, receipt)
    view = api.show_task(receipt['operation_id'], 'alice')
    cancelled = api.cancel_task(receipt['operation_id'], view['generation'], owner='alice')
    assert cancelled['status'] == 'interrupted'
    assert cancelled['execution_result']['error']['code'] == 'abandoned'
    with sqlite3.connect(api.db_path, timeout=10) as db:
        result, lease, _, _ = _execution_row(db, confirmation_id)
        assert lease == 'abandoned'
        assert json.loads(result)['status'] == 'interrupted'


def test_cancel_before_execution_writes_terminal_tombstone(tmp_path):
    _seed(tmp_path)
    api = HostAPI(tmp_path / 'state.sqlite')
    receipt = review(api, tmp_path, 'pre-cancel')
    view = api.show_task(receipt['operation_id'], 'alice')
    cancelled = api.cancel_task(receipt['operation_id'], view['generation'], owner='alice')
    assert cancelled['status'] == 'cancelled'
    with sqlite3.connect(api.db_path, timeout=10) as db:
        result, lease, claimant, admitted_at = _execution_row(
            db, receipt['confirmation_id'])
        assert lease == 'completed' and claimant is None and admitted_at is None
        assert json.loads(result)['status'] == 'cancelled'
    assert not claim_lease_active(api.db_path, receipt['confirmation_id'])
    assert not _claim_lease_path(api.db_path, receipt['confirmation_id']).exists()


def test_dead_claim_lease_blocks_hermes_reclaim_without_an_event(tmp_path):
    _seed(tmp_path)
    api = HostAPI(tmp_path / 'state.sqlite')
    receipt = review(api, tmp_path, 'hermes')
    confirmation_id = admitted(api, receipt)
    payload = reviewed_request(api, receipt)
    result = HarnessRuntime(db_path=api.db_path).run(payload, source='hermes')
    assert result['status'] == 'rejected'
    assert result['error']['code'] == 'execution_selection_changed'
    with sqlite3.connect(api.db_path, timeout=10) as db:
        assert db.execute('SELECT COUNT(*) FROM events WHERE event_id=?',
                          ('review-' + confirmation_id,)).fetchone()[0] == 0


def test_legacy_three_column_executions_migrates_and_backfills(tmp_path):
    db_path = tmp_path / 'legacy.sqlite'
    with sqlite3.connect(db_path, timeout=10) as db:
        db.execute('CREATE TABLE rpe_proposals (proposal_id TEXT PRIMARY KEY, document BLOB NOT NULL)')
        db.execute('CREATE TABLE rpe_confirmations (confirmation_id TEXT PRIMARY KEY, '
                   'proposal_id TEXT UNIQUE NOT NULL, document BLOB NOT NULL)')
        db.execute('CREATE TABLE rpe_proposal_executions (confirmation_id TEXT PRIMARY KEY, '
                   'event_id TEXT UNIQUE NOT NULL, result BLOB)')
        done = canonical_json({'status': 'succeeded', 'event_id': 'review-' + 'a' * 64,
                               'confirmation_id': 'a' * 64, 'proposal_id': 'b' * 64})
        db.execute('INSERT INTO rpe_proposal_executions VALUES (?,?,?)',
                   ('a' * 64, 'review-' + 'a' * 64, done))
        db.execute('INSERT INTO rpe_proposal_executions VALUES (?,?,?)',
                   ('c' * 64, 'review-' + 'c' * 64, None))
    ProposalStore(db_path)
    with sqlite3.connect(db_path, timeout=10) as db:
        columns = {row[1] for row in db.execute('PRAGMA table_info(rpe_proposal_executions)')}
        assert {'claimant', 'lease', 'admitted_at'} <= columns
        leases = dict(db.execute('SELECT confirmation_id,lease FROM rpe_proposal_executions'))
        assert leases['a' * 64] == 'completed' and leases['c' * 64] == 'abandoned'
        assert db.execute('PRAGMA user_version').fetchone()[0] == STATE_SCHEMA_VERSION
    # Reopening the migrated database is idempotent.
    ProposalStore(db_path)
    with sqlite3.connect(db_path, timeout=10) as db:
        leases = dict(db.execute('SELECT confirmation_id,lease FROM rpe_proposal_executions'))
        assert leases['a' * 64] == 'completed' and leases['c' * 64] == 'abandoned'
