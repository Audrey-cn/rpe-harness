"""Offline Host copy upgrades must not modify, replace or reuse a ledger."""
import sqlite3
from contextlib import closing

import pytest

from rpe_harness.host_api import HostAPI
from rpe_harness.maintenance import doctor_database, upgrade_copy


def legacy(path):
    HostAPI(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('DROP TABLE rpe_proposal_executions')
        db.execute('CREATE TABLE rpe_proposal_executions (confirmation_id TEXT PRIMARY KEY, '
                   'event_id TEXT UNIQUE NOT NULL, result BLOB)')
        db.execute('PRAGMA user_version=0')


def test_upgrade_copy_wal_and_reopen(tmp_path):
    source, target = tmp_path/'old.sqlite', tmp_path/'next.sqlite'
    legacy(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute("INSERT INTO rpe_proposal_executions VALUES('c','e','{}')")
        db.commit()
        assert source.with_name(source.name+'-wal').exists()
        report, code = upgrade_copy(source, target)
        assert code == 0, report
        assert db.execute('PRAGMA user_version').fetchone() == (0,)
        assert len(db.execute('PRAGMA table_info(rpe_proposal_executions)').fetchall()) == 3
    HostAPI(target)
    with closing(sqlite3.connect(target)) as db:
        assert db.execute('SELECT lease FROM rpe_proposal_executions').fetchall() == [('completed',)]
    assert doctor_database(target)[0]['execution_layout'] == 'current'
    assert upgrade_copy(source, target)[0]['error_code'] == 'output_exists'
    assert upgrade_copy(source, source)[1] != 0


@pytest.mark.parametrize('defect', ['future', 'partial', 'pending', 'sidecar', 'space'])
def test_unsafe_or_interrupted_copy_leaves_source_intact(tmp_path, defect, monkeypatch):
    source, target = tmp_path/'old.sqlite', tmp_path/'next.sqlite'
    legacy(source)
    with closing(sqlite3.connect(source)) as db, db:
        if defect == 'future':
            db.execute('PRAGMA user_version=2')
        if defect == 'partial':
            db.execute('PRAGMA user_version=1')
        if defect == 'pending':
            db.execute("INSERT INTO rpe_proposal_executions VALUES('c','e',NULL)")
    if defect == 'partial':
        assert doctor_database(source)[0]['error_code'] == 'incomplete_state_schema'
    if defect == 'sidecar':
        (tmp_path/'next.sqlite-wal').write_bytes(b'preserve')
    if defect == 'space':
        def fail(*args):
            raise OSError('disk full')
        monkeypatch.setattr('rpe_harness.maintenance.os.fsync', fail)
    before = source.read_bytes()
    assert upgrade_copy(source, target)[1] != 0
    assert source.read_bytes() == before
    assert not target.exists()
    if defect == 'sidecar':
        assert (tmp_path/'next.sqlite-wal').read_bytes() == b'preserve'
