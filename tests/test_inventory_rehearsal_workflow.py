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
    assert set(inputs) == {"inventory_run_sha256"}
    assert inputs["inventory_run_sha256"]["required"] is True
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
    checkout, *checks = job["steps"]
    assert checkout["uses"] == "actions/checkout@11d5960a326750d5838078e36cf38b85af677262"
    assert checkout["with"] == {"persist-credentials": False, "path": ".inventory-gate-tool"}
    assert [step["run"] for step in checks] == COMMANDS
    assert all(set(step) == {"name", "run"} for step in checks)


def test_actual_commands_hide_private_errors_and_keep_failure_exit(tmp_path):
    shell = shutil.which("bash")
    if not shell or not shutil.which("python3") or os.name == "nt":
        pytest.skip("literal GitHub Actions shell replay needs POSIX bash and python3")
    commands = re.findall(r"^        run: (.+)$", WORKFLOW.read_text(), re.MULTILINE)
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
