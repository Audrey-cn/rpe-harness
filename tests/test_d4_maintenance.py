"""D4-00 (C-29/C-05): doctor/snapshot CLI semantics and the schema watermark:
new databases are stamped, future versions are refused with no write, legacy
databases are reported but never silently migrated by maintenance commands."""
from __future__ import annotations

import json
import sqlite3
import stat
import subprocess
import threading
import time

import pytest

from rpe_harness.cli import main
from rpe_harness.host_api import HostAPI
from rpe_harness.maintenance import doctor_database, snapshot_database
from rpe_harness.proposal import _claim_lease_path
from rpe_harness.storage import STATE_SCHEMA_VERSION, RunStore, StateSchemaTooNew

from test_d4_execution_claims import admitted
from test_review_execution_selection import review


def _fresh(tmp_path):
    api = HostAPI(tmp_path / 'state.sqlite')
    return api


def _legacy(db_path):
    with sqlite3.connect(db_path, timeout=10) as db:
        db.execute('CREATE TABLE legacy_marker (id INTEGER PRIMARY KEY)')
        assert db.execute('PRAGMA user_version').fetchone()[0] == 0


def test_doctor_reports_healthy_database_with_current_watermark(tmp_path, capsys):
    api = _fresh(tmp_path)
    report, code = doctor_database(api.db_path)
    assert code == 0 and report['status'] == 'ok'
    assert report['user_version'] == STATE_SCHEMA_VERSION
    assert report['legacy'] is False and report['integrity'] == 'ok'
    assert main(['doctor', '--db', str(api.db_path)]) == 0
    cli_report = json.loads(capsys.readouterr().out)
    assert cli_report['status'] == 'ok'
    assert cli_report['supported_version'] == STATE_SCHEMA_VERSION


def test_doctor_missing_database_returns_nonzero(tmp_path, capsys):
    missing = tmp_path / 'missing.sqlite'
    assert main(['doctor', '--db', str(missing)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'error' and report['error_code'] == 'database_missing'
    assert not missing.exists()


def test_doctor_corrupt_database_returns_nonzero(tmp_path, capsys):
    corrupt = tmp_path / 'corrupt.sqlite'
    corrupt.write_bytes(b'this is not a sqlite database at all, padded with junk' * 8)
    assert main(['doctor', '--db', str(corrupt)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['status'] in {'corrupt', 'error'}
    assert report['error_code'] in {'database_corrupt', 'database_unavailable'}


def test_doctor_reports_legacy_database_without_migrating(tmp_path, capsys):
    legacy = tmp_path / 'legacy.sqlite'
    _legacy(legacy)
    assert main(['doctor', '--db', str(legacy)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'legacy' and report['legacy'] is True
    assert report['user_version'] == 0
    with sqlite3.connect(legacy, timeout=10) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 0


def test_doctor_future_schema_is_refused_with_structured_error(tmp_path, capsys):
    api = _fresh(tmp_path)
    with sqlite3.connect(api.db_path, timeout=10) as db:
        db.execute(f'PRAGMA user_version={STATE_SCHEMA_VERSION + 1}')
    assert main(['doctor', '--db', str(api.db_path)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'state_schema_too_new'
    assert report['error_code'] == 'state_schema_too_new'
    assert report['user_version'] == STATE_SCHEMA_VERSION + 1
    assert report['supported_version'] == STATE_SCHEMA_VERSION


def test_future_schema_blocks_writable_stores_without_any_write(tmp_path):
    api = _fresh(tmp_path)
    with sqlite3.connect(api.db_path, timeout=10) as db:
        db.execute(f'PRAGMA user_version={STATE_SCHEMA_VERSION + 1}')
        before = set(db.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    try:
        RunStore(api.db_path)
        raise AssertionError('expected StateSchemaTooNew')
    except StateSchemaTooNew as error:
        assert error.error_code == 'state_schema_too_new'
        assert error.found == STATE_SCHEMA_VERSION + 1
        assert error.supported == STATE_SCHEMA_VERSION
    with sqlite3.connect(api.db_path, timeout=10) as db:
        after = set(db.execute("SELECT name FROM sqlite_master WHERE type='table'"))
        assert before == after
        assert db.execute('PRAGMA user_version').fetchone()[0] == STATE_SCHEMA_VERSION + 1


def test_doctor_reports_residuals_and_pending_claims(tmp_path, capsys):
    (tmp_path / 'seed.json').write_bytes(b' { "id": 1.2300, "text": "\\u4e2d" } ')
    api = _fresh(tmp_path)
    receipt = review(api, tmp_path, 'residual')
    cid = admitted(api, receipt)  # durable NULL claim row + dead lease file
    staging = tmp_path / '.rpe-leftover'
    staging.write_bytes(b'partial staging bytes')
    assert main(['doctor', '--db', str(api.db_path)]) == 0
    report = json.loads(capsys.readouterr().out)
    leases = {item['path'] for item in report['residual_leases']}
    assert str(_claim_lease_path(api.db_path, cid)) in leases
    kinds = {item['path']: item['state'] for item in report['residual_leases']}
    assert kinds[str(_claim_lease_path(api.db_path, cid))] == 'stale'
    staging_paths = {item['path'] for item in report['residual_staging']}
    assert str(staging) in staging_paths
    assert any(item['confirmation_id'] == cid for item in report['pending_execution_claims'])
    assert report['status'] == 'ok'


def test_snapshot_serializes_with_writers_and_yields_consistent_copy(tmp_path):
    api = _fresh(tmp_path)
    record, fresh = RunStore(api.db_path).claim_event(
        'local', 'locked-event', {'event_id': 'locked-event', 'goal': 'serialization witness'})
    assert fresh
    # A live writer holds the admission lock; snapshot waits for it instead of
    # copying through a torn write, then holds the lock for its own backup.
    writer = sqlite3.connect(api.db_path, timeout=10)
    writer.execute('BEGIN IMMEDIATE')
    out = tmp_path / 'snapshot.sqlite'
    result = {}

    def take_snapshot():
        result['report'], result['code'] = snapshot_database(api.db_path, out)

    thread = threading.Thread(target=take_snapshot)
    thread.start()
    time.sleep(0.3)
    assert thread.is_alive(), 'snapshot must wait for the live writer lock'
    writer.execute("UPDATE runs SET stage='witness' WHERE run_id=?", (record['run_id'],))
    writer.commit()
    writer.close()
    thread.join(timeout=30)
    assert not thread.is_alive()
    report, code = result['report'], result['code']
    assert code == 0 and report['status'] == 'ok'
    assert report['backup_method'] == 'sqlite_backup_api'
    assert report['integrity'] == 'ok'
    assert report['user_version'] == STATE_SCHEMA_VERSION
    assert report['snapshot_user_version'] == STATE_SCHEMA_VERSION
    assert report['size'] == out.stat().st_size
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert not list(tmp_path.glob('.snapshot.sqlite.*.tmp'))
    with sqlite3.connect(out, timeout=10) as db:
        assert db.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 1
        assert db.execute('SELECT run_id,stage FROM runs').fetchone() == (record['run_id'], 'witness')
    digest = subprocess.run(
        ['shasum', '-a', '256', str(out)], check=True, capture_output=True, text=True)
    assert digest.stdout.split()[0] == report['sha256']
    # While snapshot itself holds the lock, a second writer is fenced.
    writer = sqlite3.connect(api.db_path, timeout=10)
    writer.execute('BEGIN IMMEDIATE')
    fence = sqlite3.connect(api.db_path, timeout=0.2)
    fence.execute('PRAGMA busy_timeout=200')
    try:
        with pytest.raises(sqlite3.OperationalError):
            fence.execute('BEGIN IMMEDIATE')
    finally:
        writer.rollback()
        writer.close()
        fence.close()


def test_snapshot_cli_and_conflict_guards(tmp_path, capsys):
    api = _fresh(tmp_path)
    out = tmp_path / 'snap.sqlite'
    assert main(['snapshot', '--db', str(api.db_path), '--out', str(out)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'ok' and out.exists()
    # Existing output is never overwritten.
    assert main(['snapshot', '--db', str(api.db_path), '--out', str(out)]) == 2
    conflict = json.loads(capsys.readouterr().out)
    assert conflict['error_code'] == 'output_exists'
    # Missing database and missing parent are distinct failures.
    assert main(['snapshot', '--db', str(tmp_path / 'none.sqlite'), '--out', str(tmp_path / 'x.sqlite')]) == 2
    missing = json.loads(capsys.readouterr().out)
    assert missing['error_code'] == 'database_missing'
    assert main(['snapshot', '--db', str(api.db_path), '--out', str(tmp_path / 'no-dir' / 'x.sqlite')]) == 2
    parent = json.loads(capsys.readouterr().out)
    assert parent['error_code'] == 'output_parent_missing'


def test_snapshot_refuses_future_schema_and_legacy_is_copied_verbatim(tmp_path, capsys):
    api = _fresh(tmp_path)
    with sqlite3.connect(api.db_path, timeout=10) as db:
        db.execute(f'PRAGMA user_version={STATE_SCHEMA_VERSION + 1}')
    out = tmp_path / 'future.sqlite'
    assert main(['snapshot', '--db', str(api.db_path), '--out', str(out)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'state_schema_too_new'
    assert not out.exists()
    # Legacy databases snapshot with their original watermark untouched.
    legacy = tmp_path / 'old.sqlite'
    _legacy(legacy)
    legacy_out = tmp_path / 'old-snap.sqlite'
    snap, code = snapshot_database(legacy, legacy_out)
    assert code == 0 and snap['legacy'] is True and snap['user_version'] == 0
    with sqlite3.connect(legacy_out, timeout=10) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 0
    with sqlite3.connect(legacy, timeout=10) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 0
