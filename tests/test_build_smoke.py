"""Unit checks for the build-smoke helper; full venv smoke runs via scripts/build_smoke.py."""
import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_smoke.py"


@pytest.fixture
def smoke():
    spec = importlib.util.spec_from_file_location("build_smoke", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_dist(tmp_path, version="2.5.0rc1"):
    dist = tmp_path / "dist"
    dist.mkdir()
    wheel = dist / f"rpe_harness-{version}-py3-none-any.whl"
    sdist = dist / f"rpe_harness-{version}.tar.gz"
    wheel.write_bytes(b"wheel-bytes")
    sdist.write_bytes(b"sdist-bytes")
    return dist, wheel, sdist


def test_expected_version_matches_pyproject(smoke):
    assert smoke.expected_version(ROOT) == "2.5.0rc1"


def test_discover_artifacts_requires_exact_version(smoke, tmp_path):
    dist, wheel, sdist = fake_dist(tmp_path)
    assert smoke.discover_artifacts(dist, "2.5.0rc1") == (wheel, sdist)
    with pytest.raises(SystemExit):
        smoke.discover_artifacts(dist, "9.9.9")
    (dist / "rpe_harness-2.5.0rc1-extra.whl").write_bytes(b"duplicate")
    with pytest.raises(SystemExit):
        smoke.discover_artifacts(dist, "2.5.0rc1")


def test_verify_sha256sums_accepts_valid_and_rejects_tampering(smoke, tmp_path):
    dist, wheel, sdist = fake_dist(tmp_path)
    assert smoke.verify_sha256sums(dist) is False
    lines = [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
        for path in (wheel, sdist)
    ]
    (dist / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    assert smoke.verify_sha256sums(dist) is True
    wheel.write_bytes(b"tampered")
    with pytest.raises(SystemExit):
        smoke.verify_sha256sums(dist)


def test_clean_environment_drops_source_checkout_overrides(smoke, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/source/src")
    monkeypatch.setenv("PYTHONHOME", "/wrong")
    monkeypatch.setenv("VIRTUAL_ENV", "/old")
    env = smoke.clean_environment(tmp_path)
    assert "PYTHONPATH" not in env and "PYTHONHOME" not in env
    assert env["VIRTUAL_ENV"] == str(tmp_path)
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_hostapi_program_is_valid_python_source(smoke):
    compile(smoke.HOSTAPI_PROGRAM, "build-smoke-hostapi", "exec")
    assert sys.version_info >= (3, 11)
