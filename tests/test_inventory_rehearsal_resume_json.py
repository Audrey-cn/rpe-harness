"""Exercise machine-readable recovery and actual process contention without network access."""
from contextlib import redirect_stderr, redirect_stdout
import errno
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_inventory_rehearsal_terminal import (
    active as active, delayed as delayed, operator, verified as verified, world as world,
)


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/inventory_rehearsal.py"
SCHEMA = "rpe.inventory-rehearsal-resume/v1"


def cli(*args):
    return subprocess.run([sys.executable, "-IB", str(SCRIPT), *map(str, args)], capture_output=True,
                          text=True, timeout=10)


def reply(code, output, expected_code, expected_status):
    assert code == expected_code, output
    line, = output.splitlines()
    data = json.loads(line)
    assert data["schema"] == SCHEMA and data["status"] == expected_status
    return data


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="uses POSIX process inheritance")
def test_only_lock_owner_reconciles_and_contender_retries_same_bytes(delayed, monkeypatch):
    # Inherit the existing offline GitHub/WSL fixture in the owner. A pipe holds the
    # existing log read open while a second, unmodified CLI process tries the real lock.
    ctx = multiprocessing.get_context("fork")
    observed, at_log = ctx.Pipe(duplex=False)
    release, allow_log = ctx.Pipe(duplex=False)
    original_log = operator.public_log
    path = delayed.path
    first = path.read_bytes()
    output = path.with_suffix(".stdout")
    diagnostics = path.with_suffix(".stderr")

    def paused_log(*args):
        at_log.send(True)
        assert release.poll(10), "timed out waiting for the lock contender"
        release.recv()
        return original_log(*args)

    monkeypatch.setattr(operator, "public_log", paused_log)

    def owner():
        with output.open("w") as out, diagnostics.open("w") as err, redirect_stdout(out), redirect_stderr(err):
            sys.argv = [str(SCRIPT), "--resume", str(path), "--resume-json"]
            code = operator.main()
            # The offline fixture rejects unexpected mutations and tracks all modeled effects.
            assert not delayed.effects
            raise SystemExit(code)

    process = ctx.Process(target=owner)
    process.start()
    try:
        assert observed.poll(10) and observed.recv()
        contender = cli("--resume", path, "--resume-json")
        busy = reply(contender.returncode, contender.stdout, 75, "busy")
        assert "receipt_sha256" not in busy and path.read_bytes() == first
        legacy = cli("--resume", path)
        assert legacy.returncode == 1 and not legacy.stdout
        assert "another coordinator holds this evidence directory" in legacy.stderr
        assert process.is_alive()
        allow_log.send(True)
        process.join(10)
        assert process.exitcode == 0, diagnostics.read_text()
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)
        for end in (observed, at_log, release, allow_log):
            end.close()
        process.close()
    accepted = path.read_bytes()
    record = json.loads(accepted)
    assert record["status"] == "passed" and record["material_after"]["check_records"] == 1
    assert record["cleanup_receipt_sha256"] == json.loads(first)["cleanup_receipt_sha256"]
    expected = hashlib.sha256(accepted).hexdigest()
    assert reply(0, output.read_text(), 0, "accepted")["receipt_sha256"] == expected
    retry = cli("--resume-json", "--resume", path)
    assert reply(retry.returncode, retry.stdout, 0, "already_accepted")["receipt_sha256"] == expected
    assert path.read_bytes() == accepted
    legacy = cli("--resume", path)
    assert legacy.returncode == 0 and legacy.stdout == f"{record['case']}: already accepted ({path})\n"


@pytest.mark.parametrize("contents", [None, b"{", b"{}"], ids=["missing", "malformed", "missing-fields"])
def test_unreadable_or_invalid_receipt_is_terminal_error(tmp_path, contents):
    path = tmp_path / "success.json"
    if contents is not None:
        path.write_bytes(contents)
    proc = cli("--resume", path, "--resume-json")
    error = reply(proc.returncode, proc.stdout, 1, "error")
    assert error["message"] and "receipt_sha256" not in error


def test_backend_error_with_lock_text_is_not_retryable(delayed, monkeypatch, capsys):
    def unavailable(*_):
        raise RuntimeError("another coordinator holds this evidence directory")

    before = delayed.path.read_bytes()
    monkeypatch.setattr(operator, "public_log", unavailable)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--resume", str(delayed.path), "--resume-json"])
    code = operator.main()
    error = reply(code, capsys.readouterr().out, 1, "error")
    assert error["message"] == "another coordinator holds this evidence directory"
    assert before == delayed.path.read_bytes()


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock permission errors")
def test_flock_permission_error_is_not_lock_contention(monkeypatch, tmp_path):
    import fcntl

    def deny(*_):
        raise PermissionError(errno.EACCES, "permission denied")

    monkeypatch.setattr(fcntl, "flock", deny)
    with pytest.raises(PermissionError, match="permission denied"), operator.receipt_lock(tmp_path / "success.json"):
        pytest.fail("lock unexpectedly acquired")


def test_json_flag_requires_resume():
    proc = cli("--resume-json")
    assert proc.returncode == 2 and not proc.stdout
    assert "--resume-json requires --resume" in proc.stderr
