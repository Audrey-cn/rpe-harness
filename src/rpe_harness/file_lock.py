"""Portable exclusive file locking (POSIX fcntl.flock + Windows msvcrt.locking).

Blocking waits are bounded by DEFAULT_LOCK_TIMEOUT_SECONDS (or RPE_LOCK_TIMEOUT),
use nonblocking attempts with jittered exponential backoff, and raise a
structured retryable LockTimeout instead of relying on msvcrt's ~10s LK_LOCK
limit or an unbounded kernel wait.
"""
from __future__ import annotations

import errno
import logging
import math
import os
import random
import time

NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
NONBLOCK = getattr(os, 'O_NONBLOCK', 0)

DEFAULT_LOCK_TIMEOUT_SECONDS = 300.0
INITIAL_BACKOFF_SECONDS = 0.05
MAX_BACKOFF_SECONDS = 2.0
JITTER_FRACTION = 0.2
_TIMEOUT_ENV = 'RPE_LOCK_TIMEOUT'
_LOG = logging.getLogger(__name__)


class LockTimeout(TimeoutError):
    """A bounded blocking lock wait expired; retryable and structured."""

    code = 'lock_timeout'
    error_code = 'lock_timeout'
    retryable = True

    def __init__(self, *, timeout_seconds: float, waited_seconds: float, attempts: int):
        self.timeout_seconds = timeout_seconds
        self.waited_seconds = waited_seconds
        self.attempts = attempts
        super().__init__(
            f'lock_timeout: waited {waited_seconds:.3f}s for a lock '
            f'(timeout {timeout_seconds:.3f}s, {attempts} attempts)')

    def to_dict(self) -> dict:
        return {'code': self.code, 'error_code': self.error_code, 'retryable': True,
                'timeout_seconds': self.timeout_seconds,
                'waited_seconds': self.waited_seconds, 'attempts': self.attempts}


def _fileno(target) -> int:
    return target if isinstance(target, int) else target.fileno()


def _resolve_timeout(timeout: float | None) -> float:
    if timeout is None:
        configured = os.environ.get(_TIMEOUT_ENV)
        if configured is None or not configured.strip():
            return DEFAULT_LOCK_TIMEOUT_SECONDS
        try:
            timeout = float(configured)
        except ValueError as error:
            raise ValueError(f'{_TIMEOUT_ENV} must be a positive finite number') from error
    if (type(timeout) not in (int, float) or isinstance(timeout, bool)
            or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError('lock timeout must be a positive finite number of seconds')
    return float(timeout)


if os.name == 'nt':
    import msvcrt

    def _try_acquire(fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK} or getattr(exc, 'winerror', None) in {32, 33, 36}:
                return False
            raise

    def unlock(target) -> None:
        try:
            fd = _fileno(target)
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except (OSError, ValueError):
            pass
else:
    import fcntl

    def _try_acquire(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                return False
            raise

    def unlock(target) -> None:
        try:
            fcntl.flock(_fileno(target), fcntl.LOCK_UN)
        except (OSError, ValueError):
            pass


def lock_exclusive(target, *, blocking: bool = True, timeout: float | None = None) -> None:
    """Acquire an exclusive one-byte file lock.

    Non-blocking calls raise BlockingIOError immediately when held. Blocking
    calls retry with jittered exponential backoff (50ms -> 2s, +/-20%) until
    timeout_seconds (default 300s or RPE_LOCK_TIMEOUT) and then raise LockTimeout.
    """
    fd = _fileno(target)
    if not blocking:
        if not _try_acquire(fd):
            raise BlockingIOError(errno.EACCES, 'lock is already held')
        return
    budget = _resolve_timeout(timeout)
    started = time.monotonic()
    deadline = started + budget
    attempts, delay = 0, INITIAL_BACKOFF_SECONDS
    while True:
        attempts += 1
        if _try_acquire(fd):
            waited = time.monotonic() - started
            if attempts > 1:
                _LOG.info('lock_acquired_after_wait waited_seconds=%.3f timeout_seconds=%.3f '
                          'attempts=%d', waited, budget, attempts)
            return
        now = time.monotonic()
        waited = now - started
        remaining = deadline - now
        if remaining <= 0:
            _LOG.warning('lock_timeout retryable=true timeout_seconds=%.3f '
                         'waited_seconds=%.3f attempts=%d', budget, waited, attempts)
            raise LockTimeout(timeout_seconds=budget, waited_seconds=waited, attempts=attempts)
        jitter = 1.0 + random.uniform(-JITTER_FRACTION, JITTER_FRACTION)
        time.sleep(min(max(0.0, delay * jitter), remaining))
        delay = min(delay * 2.0, MAX_BACKOFF_SECONDS)
