"""Temporary state for tests that exercise the native Hermes read boundary."""

from pathlib import Path
import sys
import tempfile
import venv

import pytest


@pytest.fixture
def native_sandbox_tmp_path():
    # The native profile deliberately denies the Harness repository. A pytest
    # --basetemp inside it is therefore not a valid native workspace. Keep the
    # macOS location independent of pytest's basetemp and the caller's TMPDIR.
    temporary_root = (Path("/private/tmp") if sys.platform == "darwin"
                      else Path(tempfile.gettempdir()).resolve())
    with tempfile.TemporaryDirectory(prefix="rpe-hermes-native-", dir=temporary_root) as root:
        workspace = Path(root) / "case"
        workspace.mkdir()
        yield workspace


@pytest.fixture
def owned_hermes_tmp_path(native_sandbox_tmp_path, monkeypatch):
    # Exercise the installed layout: the venv and case are siblings under one
    # owner. Even a failed write-denial assertion must not touch the real venv.
    runtime = native_sandbox_tmp_path.parent / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(runtime)
    monkeypatch.setattr(sys, "executable", str(runtime / "bin" / "python"))
    return native_sandbox_tmp_path
