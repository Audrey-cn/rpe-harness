"""CI gate coverage: every test file is collected and no test is silently excluded."""
from __future__ import annotations

import datetime
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CI = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
RELEASE = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())

# Each exclusion maps a tests/test_*.py path to (reason, expiry YYYY-MM-DD).
# Zero exclusions is the target; any entry must explain why and expire.
EXCLUSIONS: dict[str, tuple[str, str]] = {}

REQUIRED_TESTS = {
    "tests/test_v231_hardening.py",
    "tests/test_v232_hardening.py",
    "tests/test_inventory_rehearsal_saved_evidence.py",
    "tests/test_inventory_rehearsal_delayed_receipt.py",
    "tests/test_inventory_rehearsal_delayed_sources.py",
    "tests/test_task_handoff_acceptance.py",
    "tests/test_release_inventory_workflow.py",
    "tests/test_release_inventory_ci.py",
}


@pytest.fixture(scope="module")
def collected_items():
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q", "tests"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    items: dict[str, list[str]] = {}
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("tests/") and "::" in line:
            path = line.split("::", 1)[0]
            items.setdefault(path, []).append(line)
    assert items, result.stdout + result.stderr
    return items


def test_every_test_file_has_collected_items(collected_items):
    files = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_*.py")}
    assert files, "no test files found"
    uncovered = sorted(files - set(collected_items) - set(EXCLUSIONS))
    assert not uncovered, f"test files with zero collected items: {uncovered}"
    unknown = sorted(set(collected_items) - files)
    assert not unknown, f"collected items from non-test files: {unknown}"
    assert all(collected_items[path] for path in files if path in collected_items)


def test_exclusions_are_empty_or_explained_and_unexpired():
    today = datetime.date.today()
    for path, entry in EXCLUSIONS.items():
        assert re.fullmatch(r"tests/test_[^/]+\.py", path)
        assert (ROOT / path).is_file()
        reason, expiry = entry
        assert isinstance(reason, str) and len(reason.strip()) >= 10
        assert datetime.date.fromisoformat(expiry) >= today, f"expired exclusion: {path}"


def test_required_hardening_version_and_inventory_tests_are_collected(collected_items):
    for path in REQUIRED_TESTS:
        assert path in collected_items, f"required test file not collected: {path}"
    assert any(path.startswith("tests/test_inventory_rehearsal_") for path in collected_items)


def _events(workflow):
    return workflow.get("on", workflow.get(True))


def _all_runs(workflow):
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            if isinstance(step.get("run"), str):
                yield step["run"]


def test_ci_is_reusable_and_least_privilege():
    events = _events(CI)
    assert "workflow_call" in events
    assert events["push"]["branches"] == ["main"]
    assert events["pull_request"]["branches"] == ["main"]
    assert CI["permissions"] == {"contents": "read"}
    assert _events(RELEASE)["push"] == {"tags": ["v*"]}
    assert RELEASE["permissions"] == {"contents": "read"}


def test_linux_matrix_runs_the_entire_suite_without_selection_flags():
    job = CI["jobs"]["linux-core"]
    assert job["runs-on"] == "ubuntu-latest"
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12", "3.13", "3.14"]
    assert 20 <= job["timeout-minutes"] <= 30
    pytest_steps = [step for step in job["steps"]
                    if shlex.split(step.get("run", ""))[:1] == ["pytest"]]
    assert len(pytest_steps) == 1
    command = shlex.split(pytest_steps[0]["run"])
    assert command == ["pytest", "-p", "no:cacheprovider", "-q", "tests"]
    assert pytest_steps[0]["env"] == {"PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"}


def test_workflows_have_no_unexplained_selection_flags():
    for workflow in (CI, RELEASE):
        for run in _all_runs(workflow):
            tokens = shlex.split(run, comments=False)
            assert "-k" not in tokens, run
            assert "--ignore" not in tokens and "--deselect" not in tokens, run
            assert not any(token.startswith(("--ignore=", "--deselect=")) for token in tokens), run


def test_ci_ruff_covers_scripts_integrations_and_examples():
    job = CI["jobs"]["linux-core"]
    lint = next(step for step in job["steps"] if step.get("name") == "Lint with Ruff")
    assert shlex.split(lint["run"]) == [
        "ruff", "check", "src", "tests", "scripts", "integrations", "examples",
    ]


def test_build_smoke_job_builds_and_installs_clean_artifacts():
    job = CI["jobs"]["build-smoke"]
    assert job["runs-on"] == "${{ matrix.os }}"
    assert set(job["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "macos-latest", "windows-latest"}
    assert 15 <= job["timeout-minutes"] <= 30
    runs = [step.get("run", "") for step in job["steps"]]
    assert "python -m build" in runs
    assert any("scripts/build_smoke.py" in run for run in runs)


def test_ci_jobs_have_explicit_portable_timeouts():
    for name, job in CI["jobs"].items():
        assert "timeout-minutes" in job, f"{name} has no explicit timeout"
        if job["runs-on"] == "windows-latest":
            assert 15 <= job["timeout-minutes"] <= 20, name
        else:
            assert 20 <= job["timeout-minutes"] <= 30, name
    for name, job in RELEASE["jobs"].items():
        if "uses" in job:
            assert "timeout-minutes" not in job, f"reusable workflow job {name} cannot set timeout"
            continue
        assert "timeout-minutes" in job, f"release job {name} has no explicit timeout"


def test_every_checkout_disables_persisted_credentials():
    for workflow in (CI, RELEASE):
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("actions/checkout@"):
                    assert step.get("with", {}).get("persist-credentials") is False


def test_pyproject_declares_python_floor_timeout_warnings_and_ruff_scope():
    import tomllib

    document = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert document["project"]["requires-python"] == ">=3.11"
    assert document["tool"]["ruff"]["target-version"] == "py311"
    ruff_select = set(document["tool"]["ruff"]["lint"]["select"])
    assert {"E", "W", "I", "F"}.issubset(ruff_select)
    pytest_options = document["tool"]["pytest"]["ini_options"]
    assert isinstance(pytest_options["timeout"], int) and pytest_options["timeout"] > 0
    filters = pytest_options["filterwarnings"]
    assert filters[0] == "error"
    assert any(entry.startswith("ignore:") for entry in filters[1:])
    for requirement in document["project"]["optional-dependencies"]["dev"]:
        assert "==" in requirement
