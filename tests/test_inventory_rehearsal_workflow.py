"""Check the public workflow boundary without requiring the private runner."""

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/inventory-rehearsal.yml"
COMMANDS = [
    'python3 -I -B .inventory-gate-tool/scripts/release_inventory_preflight.py --from-env '
    '2>"$RUNNER_TEMP/inventory-preflight.stderr"',
    'python3 -I -B .inventory-gate-tool/scripts/release_inventory_check.py --from-env '
    '2>"$RUNNER_TEMP/inventory-verify.stderr"',
]


def test_dispatch_uses_only_pinned_read_only_steps():
    yaml = pytest.importorskip("yaml", reason="YAML structure check requires PyYAML")
    workflow = yaml.safe_load(WORKFLOW.read_text())
    events = workflow.get("on", workflow.get(True))
    assert set(events) == {"workflow_dispatch"}
    inputs = events["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"inventory_run_sha256", "runner_instance", "cancellation_probe"}
    assert inputs["inventory_run_sha256"]["required"] is True
    assert inputs["runner_instance"]["type"] == "string"
    assert inputs["runner_instance"]["default"] == ""
    assert not inputs["runner_instance"].get("required", False)
    assert inputs["cancellation_probe"]["type"] == "boolean"
    assert inputs["cancellation_probe"]["default"] is False
    assert not inputs["cancellation_probe"].get("required", False)
    assert workflow["run-name"] == "Inventory rehearsal ${{ inputs.runner_instance || 'manual' }}"
    assert workflow["permissions"] == {"contents": "read"}
    job, = workflow["jobs"].values()
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["runs-on"] == "rpe-inventory-rehearsal"
    assert job["env"] == {
        "RPE_INVENTORY_ENABLED": "true", "RPE_INVENTORY_PHASE": "verify",
        "RPE_INVENTORY_PUBLIC_SUMMARY": "true",
        "RPE_INVENTORY_RUN_SHA256": "${{ inputs.inventory_run_sha256 }}",
        "RPE_INVENTORY_EXPECTED_RELEASE_REF": "${{ github.sha }}",
    }
    assignment, checkout, preflight, observation, verify = job["steps"]
    assert assignment == {
        "name": "Confirm runner assignment",
        "if": "inputs.runner_instance != ''",
        "env": {"EXPECTED_RUNNER": "${{ format('rpe-inventory-rehearsal-{0}', inputs.runner_instance) }}"},
        "run": 'test "$RUNNER_NAME" = "$EXPECTED_RUNNER"',
    }
    assert checkout["uses"] == "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
    assert checkout["with"] == {"persist-credentials": False, "path": ".inventory-gate-tool"}
    assert preflight == {"name": "Read-only preflight", "run": COMMANDS[0]}
    assert observation == {"name": "Cancellation observation window",
                           "if": "inputs.cancellation_probe", "run": "sleep 90"}
    assert verify == {"name": "Verify inventory", "run": COMMANDS[1]}


def test_actual_commands_hide_private_errors_and_keep_failure_exit(tmp_path):
    shell = shutil.which("bash")
    if not shell or not shutil.which("python3") or os.name == "nt":
        pytest.skip("literal GitHub Actions shell replay needs POSIX bash and python3")
    commands = re.findall(r"^        run: (python3 .+)$", WORKFLOW.read_text(), re.MULTILINE)
    assert commands == COMMANDS
    scripts = tmp_path / ".inventory-gate-tool/scripts"
    scripts.mkdir(parents=True)
    for script in ("release_inventory_preflight.py", "release_inventory_check.py"):
        shutil.copyfile(ROOT / "scripts" / script, scripts / script)
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), RPE_INVENTORY_ENABLED="true",
               RPE_INVENTORY_PUBLIC_SUMMARY="true", RPE_INVENTORY_RUN_SHA256="a" * 64,
               RPE_INVENTORY_EXPECTED_RELEASE_REF="b" * 40, RPE_INVENTORY_PHASE="verify",
               RPE_INVENTORY_RUN=str(tmp_path / "private-run"),
               RPE_INVENTORY_BATCH=str(tmp_path / "private-batch"))
    for command in commands:
        result = subprocess.run([shell, "-e", "-o", "pipefail", "-c", command], cwd=tmp_path,
                                env=env, capture_output=True, text=True, timeout=5)
        assert result.returncode == 1
        assert '"status": "error"' in result.stdout
        assert str(tmp_path) not in result.stdout
        assert "private-" not in result.stdout
        assert result.stderr == ""
