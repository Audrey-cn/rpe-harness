"""D4-02 (C-20/C-28): every read-only entry point shares one connection
helper — read-only mode, explicit close, fail-closed on symlinks and
non-regular files, and no read disturbs a live writer lock. Store bootstrap
serializes with writers across processes under DELETE journal mode."""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rpe_harness.evolution.store import EvolutionStore
from rpe_harness.host_api import HostAPI
from rpe_harness.integrations.hermes_address import validate_address_execution
from rpe_harness.integrations.hermes_gate import _persisted_events, read_run
from rpe_harness.integrations.skill_gate import _state
from rpe_harness.maintenance import doctor_database
from rpe_harness.storage import (STATE_SCHEMA_VERSION, RunStore, StateSchemaTooNew,
                                 connect_read_only)


def test_connect_read_only_enforces_query_only_and_closes(tmp_path):
    path = tmp_path / 'state.sqlite'
    HostAPI(path)
    held = []
    with connect_read_only(path) as db:
        held.append(db)
        assert db.execute('PRAGMA query_only').fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            db.execute('CREATE TABLE forbidden (id INTEGER)')
    with pytest.raises(sqlite3.ProgrammingError):
        held[0].execute('SELECT 1')
    with RunStore.read_only(path).connect() as db:
        held.append(db)
        assert db.execute('PRAGMA query_only').fetchone()[0] == 1
        assert db.execute('PRAGMA user_version').fetchone()[0] == STATE_SCHEMA_VERSION
    with pytest.raises(sqlite3.ProgrammingError):
        held[1].execute('SELECT 1')


def test_read_only_paths_refuse_future_schema_without_any_write(tmp_path):
    path = tmp_path / 'state.sqlite'
    HostAPI(path)
    with sqlite3.connect(path, timeout=10) as db:
        db.execute(f'PRAGMA user_version={STATE_SCHEMA_VERSION + 1}')
    with pytest.raises(StateSchemaTooNew):
        with RunStore.read_only(path).connect():
            pass
    with pytest.raises(StateSchemaTooNew):
        EvolutionStore.read_only(path)


@pytest.mark.parametrize('kind', ['symlink', 'fifo', 'directory'])
def test_read_only_entry_points_fail_closed_on_non_regular_paths(tmp_path, kind):
    if kind != 'directory' and os.name == 'nt':
        pytest.skip('symlink and fifo creation require POSIX')
    path = tmp_path / 'state.sqlite'
    HostAPI(path)
    alias = tmp_path / 'alias.sqlite'
    if kind == 'symlink':
        alias.symlink_to(path)
    elif kind == 'fifo':
        os.mkfifo(alias)
    else:
        alias.mkdir()
    probes = [
        (lambda: connect_read_only(alias).__enter__(), ValueError),
        (lambda: RunStore.read_only(alias).connect().__enter__(), ValueError),
        (lambda: EvolutionStore.read_only(alias), ValueError),
        (lambda: read_run(alias, 'any-run'), ValueError),
        (lambda: _state(alias, 'any-session'), ValueError),
        (lambda: validate_address_execution(alias, tmp_path, {}, {
            'entry_key': 'e', 'session_id': 's', 'turn_id': 't'}), ValueError),
    ]
    for probe, expected in probes:
        try:
            probe()
        except expected:
            pass
        except Exception as exc:  # noqa: BLE001 - every probe must fail closed
            raise AssertionError(f'{probe} raised {type(exc).__name__}: {exc}') from exc
        else:
            raise AssertionError(f'{probe} did not raise {expected.__name__}')
    assert _persisted_events(alias, 's') == []
    report, code = doctor_database(alias)
    assert code == 1 and report['error_code'] == 'database_unavailable'


def test_delete_mode_store_bootstrap_waits_for_writer_across_processes(tmp_path):
    path = tmp_path / 'state.sqlite'
    HostAPI(path)
    with sqlite3.connect(path, timeout=10) as db:
        assert db.execute('PRAGMA journal_mode=DELETE').fetchone()[0] == 'delete'
    child = """
import sys
sys.path.insert(0, sys.argv[2])
from rpe_harness.context import ContextStore
ContextStore(sys.argv[1])
print('bootstrap-ok')
"""
    writer = sqlite3.connect(path, timeout=0)
    writer.execute('BEGIN IMMEDIATE')
    src = Path(__file__).resolve().parents[1] / 'src'
    process = subprocess.Popen([sys.executable, '-I', '-c', child, str(path), str(src)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(0.5)
    assert process.poll() is None, 'bootstrap must wait for the live writer lock'
    writer.rollback()
    writer.close()
    stdout, stderr = process.communicate(timeout=30)
    assert process.returncode == 0, stderr
    assert 'bootstrap-ok' in stdout
    with sqlite3.connect(path, timeout=10) as db:
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        assert db.execute('PRAGMA user_version').fetchone()[0] == STATE_SCHEMA_VERSION


def test_read_only_entries_never_disturb_a_writer_lock(tmp_path):
    path = tmp_path / 'state.sqlite'
    HostAPI(path)
    EvolutionStore(path, owned_root=tmp_path)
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

    with RunStore(path).connect() as db:
        db.execute('BEGIN IMMEDIATE')
        assert contender() == 'busy'
        with RunStore.read_only(path).connect() as ro:
            assert ro.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 0
        EvolutionStore.read_only(path)
        assert doctor_database(path)[1] == 0
        assert contender() == 'busy'
    assert contender() == 'acquired'
