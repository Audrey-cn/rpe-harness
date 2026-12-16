"""D4-03 (C-26): only structure/digest/state mismatches invalidate a selection.
Busy/locked/io failures stay retryable: no rejected write, no consumed event."""
from __future__ import annotations

import sqlite3

import pytest

from rpe_harness.intent import MinimalStateStore
from rpe_harness.review_selection import SelectionChanged, _selection_fault
from rpe_harness.runtime import HarnessRuntime
from rpe_harness.storage import RunStore

from test_json_cycle import json_run
from test_review_execution_selection import review, reviewed_request


def _busy_error(code=sqlite3.SQLITE_BUSY):
    error = sqlite3.OperationalError('database is locked')
    error.sqlite_errorcode = code
    return error


@pytest.mark.parametrize('error', [
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
    getattr(sqlite3, 'SQLITE_BUSY_SNAPSHOT', 517),
    getattr(sqlite3, 'SQLITE_IOERR', 10),
])
def test_transient_sqlite_codes_propagate_untouched(error):
    exc = _busy_error(error)
    with pytest.raises(sqlite3.OperationalError) as raised:
        _selection_fault(exc)
    assert raised.value is exc


def test_oserror_and_permanent_mismatches_are_classified():
    source = OSError('disk full')
    with pytest.raises(OSError) as raised:
        _selection_fault(source)
    assert raised.value is source
    with pytest.raises(SelectionChanged):
        _selection_fault(ValueError('digest changed'))
    with pytest.raises(SelectionChanged):
        _selection_fault(sqlite3.OperationalError('no such table: evolution_active'))
    with pytest.raises(SelectionChanged):
        _selection_fault(TypeError('unexpected shape'))


def test_transient_selection_error_keeps_event_retryable(tmp_path, monkeypatch):
    db, _ = json_run(tmp_path)
    from rpe_harness.host_api import HostAPI
    api = HostAPI(db)
    receipt = review(api, tmp_path, 'retryable')
    request = reviewed_request(api, receipt)
    event_id = request['event_id']
    runtime = HarnessRuntime(db_path=db)
    original = MinimalStateStore.resolve

    def busy_once(*args, **kwargs):
        monkeypatch.setattr(MinimalStateStore, 'resolve', original)
        raise _busy_error()

    monkeypatch.setattr(MinimalStateStore, 'resolve', busy_once)
    with pytest.raises(sqlite3.OperationalError):
        runtime.run(request)
    # No rejected receipt and no consumed event: the retry starts fresh.
    with sqlite3.connect(db, timeout=10) as conn:
        assert conn.execute('SELECT COUNT(*) FROM events WHERE event_id=?',
                            (event_id,)).fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM runs r JOIN events e ON r.event_fk=e.id '
                            'WHERE e.event_id=?', (event_id,)).fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM rpe_proposal_executions '
                            'WHERE confirmation_id=?',
                            (receipt['confirmation_id'],)).fetchone()[0] == 0
    retried = runtime.run(request)
    assert retried['status'] == 'succeeded'
    assert (tmp_path / 'retryable.json').exists()
    with sqlite3.connect(db, timeout=10) as conn:
        assert conn.execute('SELECT COUNT(*) FROM events WHERE event_id=?',
                            (event_id,)).fetchone()[0] == 1


def test_busy_snapshot_during_selection_check_is_retryable(tmp_path, monkeypatch):
    from rpe_harness import review_selection
    db, _ = json_run(tmp_path)
    from rpe_harness.host_api import HostAPI
    api = HostAPI(db)
    receipt = review(api, tmp_path, 'snapshot')
    request = reviewed_request(api, receipt)
    original = review_selection.check_selection

    def busy_once(*args, **kwargs):
        monkeypatch.setattr(review_selection, 'check_selection', original)
        raise _busy_error(getattr(sqlite3, 'SQLITE_BUSY_SNAPSHOT', 517))

    monkeypatch.setattr(review_selection, 'check_selection', busy_once)
    runtime = HarnessRuntime(db_path=db)
    with pytest.raises(sqlite3.OperationalError):
        runtime.run(request)
    with sqlite3.connect(db, timeout=10) as conn:
        assert conn.execute('SELECT COUNT(*) FROM events WHERE event_id=?',
                            (request['event_id'],)).fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM runs r JOIN events e ON r.event_fk=e.id '
                            'WHERE e.event_id=?', (request['event_id'],)).fetchone()[0] == 0
    assert runtime.run(request)['status'] == 'succeeded'


def test_permanent_mismatch_still_rejects_and_consumes_the_event(tmp_path, monkeypatch):
    db, _ = json_run(tmp_path)
    from rpe_harness.host_api import HostAPI
    api = HostAPI(db)
    receipt = review(api, tmp_path, 'permanent')
    request = reviewed_request(api, receipt)
    runtime = HarnessRuntime(db_path=db)
    original = MinimalStateStore.resolve

    def mismatch_once(*args, **kwargs):
        monkeypatch.setattr(MinimalStateStore, 'resolve', original)
        raise ValueError('minimal state source/session integrity failed')

    monkeypatch.setattr(MinimalStateStore, 'resolve', mismatch_once)
    result = runtime.run(request)
    assert result['status'] == 'rejected'
    assert result['error']['code'] == 'execution_selection_changed'
    with sqlite3.connect(db, timeout=10) as conn:
        assert conn.execute('SELECT COUNT(*) FROM events WHERE event_id=?',
                            (request['event_id'],)).fetchone()[0] == 1
    # The rejected receipt is durable: a replay returns the same record.
    assert runtime.run(request) == result
    assert not (tmp_path / 'permanent.json').exists()


def test_discard_refuses_a_claim_with_publication_evidence(tmp_path):
    store = RunStore(tmp_path / 'runs.sqlite')
    record, fresh = store.claim_event('local', 'published-event',
                                      {'event_id': 'published-event'})
    assert fresh
    store.step(record['run_id'], 'publish', {'plan_sha256': 'x'})
    with pytest.raises(RuntimeError):
        store.discard_unstarted_claim(record['run_id'])
    with sqlite3.connect(store.path, timeout=10) as conn:
        assert conn.execute('SELECT COUNT(*) FROM runs WHERE run_id=?',
                            (record['run_id'],)).fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM events WHERE event_id=?',
                            ('published-event',)).fetchone()[0] == 1
