"""Keep optional inventory contract checks and full-suite gates in hosted CI."""

from pathlib import Path
import re
import runpy
import shlex
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
INVENTORY_TESTS = {
    "tests/test_release_inventory_check.py",
    "tests/test_release_inventory_workflow.py",
    "tests/test_release_inventory_preflight.py",
    "tests/test_inventory_rehearsal_workflow.py",
    "tests/test_inventory_rehearsal_operator.py",
    "tests/test_inventory_rehearsal_recovery.py",
    "tests/test_inventory_rehearsal_resume_json.py",
    "tests/test_inventory_rehearsal_inflight.py",
    "tests/test_inventory_rehearsal_checkout.py",
    "tests/test_inventory_rehearsal_terminal.py",
    "tests/test_inventory_rehearsal_saved_evidence.py",
    "tests/test_inventory_rehearsal_delayed_receipt.py",
    "tests/test_inventory_rehearsal_delayed_sources.py",
    "tests/test_release_inventory_ci.py",
}


@pytest.fixture(scope="module")
def linux_job():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    return workflow["jobs"]["linux-core"]


def pytest_step(linux_job):
    steps = [step for step in linux_job["steps"]
             if shlex.split(step.get("run", ""))[:1] == ["pytest"]]
    assert len(steps) == 1, "Linux CI must have exactly one full pytest step"
    return steps[0]


def test_inventory_self_tests_run_unconditionally_on_all_linux_pythons(linux_job):
    assert linux_job["runs-on"] == "ubuntu-latest"
    assert linux_job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12", "3.13", "3.14"]
    assert "if" not in linux_job
    step = pytest_step(linux_job)
    assert "if" not in step
    assert step.get("continue-on-error", False) is False


def test_full_pytest_command_collects_every_test_file_without_exclusions(linux_job):
    command = shlex.split(pytest_step(linux_job)["run"])
    assert command == ["pytest", "-p", "no:cacheprovider", "-q", "tests"]
    for path in INVENTORY_TESTS:
        assert (ROOT / path).is_file(), f"inventory contract test missing: {path}"


def test_full_suite_needs_no_external_host_or_credentials(linux_job):
    assert pytest_step(linux_job).get("env") == {
        "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1",
    }
    assert "secrets." not in str(linux_job).lower()
    assert "uaek" not in str(linux_job).lower()
    assert "self-hosted" not in str(linux_job).lower()


def test_linux_ruff_includes_source_tests_scripts_integrations_and_examples(linux_job):
    lint = next(step for step in linux_job["steps"] if step.get("name") == "Lint with Ruff")
    command = shlex.split(lint["run"])
    assert command == ["ruff", "check", "src", "tests", "scripts", "integrations", "examples"]


def test_yaml_parser_is_a_dev_dependency_without_adding_a_runtime_dependency():
    tomllib = pytest.importorskip("tomllib", reason="CI metadata contract targets Python3.11+")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]

    def names(requirements):
        return {re.split(r"[\s<>=!~;\[]", requirement, maxsplit=1)[0].lower()
                for requirement in requirements}

    assert "pyyaml" in names(project["optional-dependencies"]["dev"])
    assert "pyyaml" not in names(project["dependencies"])


def test_release_workflow_checks_fail_instead_of_skip_without_yaml(monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)
    try:
        runpy.run_path(str(ROOT / "tests/test_release_inventory_workflow.py"))
    except ModuleNotFoundError as error:
        assert error.name == "yaml"
    except pytest.skip.Exception:
        pytest.fail("workflow checks must fail when their required YAML parser is unavailable")
    else:
        pytest.fail("workflow checks did not require their YAML parser")
