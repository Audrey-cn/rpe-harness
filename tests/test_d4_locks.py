"""D4-06/C-22: bounded polling locks, jittered backoff and retryable lock_timeout."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from rpe_harness import file_lock
from rpe_harness.file_lock import LockTimeout, lock_exclusive, unlock
from rpe_harness.storage import is_transient_error

HOLDER = '''
import sys, time
from rpe_harness.file_lock import lock_exclusive, unlock
handle = open(sys.argv[1], 'a+b')
lock_exclusive(handle, blocking=False)
print('locked', flush=True)
try:
    time.sleep(float(sys.argv[2]))
finally:
    unlock(handle)
    handle.close()
'''


def held_lock(lock_path: Path, seconds: float):
    process = subprocess.Popen(
        [sys.executable, '-c', HOLDER, str(lock_path), str(seconds)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == 'locked'
    except BaseException:
        process.kill()
        process.wait()
        raise
    return process


def stop_holder(process):
    try:
        stdout, stderr = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate(timeout=5)
    assert process.returncode == 0, stderr


def test_backoff_sequence_and_jitter_bounds(monkeypatch):
    state = {'now': 0.0}
    sleeps = []
    monkeypatch.setattr(file_lock.time, 'monotonic', lambda: state['now'])
    def fake_sleep(seconds):
        sleeps.append(seconds)
        state['now'] += seconds
    monkeypatch.setattr(file_lock.time, 'sleep', fake_sleep)
    monkeypatch.setattr(file_lock.random, 'uniform', lambda low, high: 0.0)
    attempts = []
    monkeypatch.setattr(file_lock, '_try_acquire', lambda fd: attempts.append(fd) and False)
    with pytest.raises(LockTimeout) as caught:
        lock_exclusive(12345, timeout=5.0)
    assert sleeps == pytest.approx([0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 1.85], abs=1e-9)
    assert len(attempts) == 8
    error = caught.value
    assert error.error_code == error.code == 'lock_timeout'
    assert error.retryable is True
    assert error.to_dict()['timeout_seconds'] == 5.0
    assert error.to_dict()['attempts'] == 8
    assert is_transient_error(error) is True

    state['now'] = 0.0
    sleeps.clear()
    attempts.clear()
    monkeypatch.setattr(file_lock.random, 'uniform', lambda low, high: high)
    with pytest.raises(LockTimeout):
        lock_exclusive(12345, timeout=0.1)
    # 0.05 * (1 + 0.2) = 0.06, then the remaining 0.04 seconds.
    assert sleeps == pytest.approx([0.06, 0.04], abs=1e-9)


def test_timeout_configuration_defaults_and_validation(monkeypatch):
    monkeypatch.delenv('RPE_LOCK_TIMEOUT', raising=False)
    assert file_lock._resolve_timeout(None) == 300.0
    monkeypatch.setenv('RPE_LOCK_TIMEOUT', '12.5')
    assert file_lock._resolve_timeout(None) == 12.5
    monkeypatch.setenv('RPE_LOCK_TIMEOUT', 'bad')
    with pytest.raises(ValueError):
        file_lock._resolve_timeout(None)
    for bad in (0, -1, float('inf'), True, '1'):
        with pytest.raises(ValueError):
            file_lock._resolve_timeout(bad)


def test_blocking_lock_times_out_with_structured_retryable_error(tmp_path, caplog):
    lock_path = tmp_path / 'locks' / 'chain.lock'
    lock_path.parent.mkdir()
    process = held_lock(lock_path, 0.8)
    handle = open(lock_path, 'a+b')
    try:
        with caplog.at_level(logging.WARNING, logger=file_lock.__name__):
            started = time.monotonic()
            with pytest.raises(LockTimeout) as caught:
                lock_exclusive(handle, timeout=0.15)
            waited = time.monotonic() - started
        assert waited >= 0.15
        error = caught.value
        assert error.to_dict() == {
            'code': 'lock_timeout', 'error_code': 'lock_timeout', 'retryable': True,
            'timeout_seconds': 0.15, 'waited_seconds': error.waited_seconds,
            'attempts': error.attempts}
        assert error.attempts >= 2
        assert 'lock_timeout' in caplog.text and 'retryable=true' in caplog.text
        with pytest.raises(BlockingIOError):
            lock_exclusive(handle, blocking=False)
        stop_holder(process)
        lock_exclusive(handle, timeout=5.0)
        unlock(handle)
    finally:
        handle.close()
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.skipif(os.name != 'nt', reason='regresses the Windows msvcrt LK_LOCK ~10s limit')
def test_windows_long_hold_over_ten_seconds_blocks_then_acquires(tmp_path):
    lock_path = tmp_path / 'long.lock'
    process = held_lock(lock_path, 10.5)
    handle = open(lock_path, 'a+b')
    try:
        started = time.monotonic()
        lock_exclusive(handle, timeout=30.0)
        waited = time.monotonic() - started
        assert waited >= 10.0
        unlock(handle)
        stop_holder(process)
    finally:
        handle.close()
        if process.poll() is None:
            process.kill()
            process.wait()
