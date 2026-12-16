"""D2-06 (C-17): state directories are 0700 and SQLite files/sidecars are 0600
regardless of the process umask."""
from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path

import pytest

from rpe_harness.host_api import HostAPI
from rpe_harness.runtime import HarnessRuntime, default_db_path
from rpe_harness.storage import secure_database_files

pytestmark = pytest.mark.skipif(
    os.name == 'nt', reason='POSIX permission bits (0700/0600) are not representable on Windows')


@contextmanager
def _umask(value):
    previous = os.umask(value)
    try:
        yield
    finally:
        os.umask(previous)


def _mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_default_state_dir_is_0700_and_database_is_0600_under_umask_022(tmp_path, monkeypatch):
    state = tmp_path / 'rpe-state-fresh'
    monkeypatch.setenv('RPE_STATE_DIR', str(state))
    with _umask(0o022):
        db_path = default_db_path()
        assert db_path == state / 'runs.sqlite'
        runtime = HarnessRuntime()
        assert _mode(state) == 0o700
        assert _mode(db_path) == 0o600
        # WAL/shm sidecars created while the runtime is live are 0600 too.
        with runtime.store.connect() as db:
            db.execute('SELECT 1')
            secure_database_files(db_path)
            for suffix in ('-wal', '-shm'):
                sidecar = Path(str(db_path) + suffix)
                if sidecar.exists():
                    assert _mode(sidecar) == 0o600, (suffix, oct(_mode(sidecar)))
        record, _ = runtime.store.claim_event('http', 'perm', {'event_id': 'perm'})
        assert record['status'] == 'received'
        leases = state / '.runs.sqlite.leases'
        assert _mode(leases) == 0o700
        lease = leases / record['run_id']
        if lease.exists():
            assert _mode(lease) == 0o600
        assert _mode(db_path) == 0o600


def test_existing_default_state_dir_is_tightened_and_proposal_store_db_is_0600(tmp_path, monkeypatch):
    state = tmp_path / 'state-existing'
    state.mkdir(mode=0o755)
    os.chmod(state, 0o755)
    monkeypatch.setenv('RPE_STATE_DIR', str(state))
    with _umask(0o022):
        api = HostAPI(default_db_path())
        assert _mode(state) == 0o700
        assert _mode(api.db_path) == 0o600
        with api._connect() as db:
            db.execute('SELECT 1')
        assert _mode(api.db_path) == 0o600


def test_secure_database_files_tightens_database_sidecars_and_leases(tmp_path):
    state = tmp_path / 'state'
    state.mkdir()
    db = state / 'runs.sqlite'
    for suffix in ('', '-wal', '-shm', '-journal'):
        path = Path(str(db) + suffix)
        path.write_bytes(b'x')
        os.chmod(path, 0o644)
    leases = state / '.runs.sqlite.leases'
    leases.mkdir()
    os.chmod(leases, 0o755)
    lock = leases / 'run1'
    lock.write_bytes(b'')
    os.chmod(lock, 0o644)
    with _umask(0o022):
        secure_database_files(db)
    for suffix in ('', '-wal', '-shm', '-journal'):
        assert _mode(Path(str(db) + suffix)) == 0o600, suffix
    assert _mode(leases) == 0o700
    assert _mode(lock) == 0o600
