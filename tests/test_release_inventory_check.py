"""Adapter contract tests; the external UAEK process is a controlled boundary fixture."""

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).parents[1] / "scripts/release_inventory_check.py"
IDS = ["runtime-dependencies", "windows-regression-list", "review-closure"]
REF = "a" * 40


def test_adapter_exists():
    assert SCRIPT.is_file(), "release inventory adapter has not been implemented"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def adapter():
    assert SCRIPT.is_file(), "release inventory adapter has not been implemented"
    spec = importlib.util.spec_from_file_location("release_inventory_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tool(adapter, monkeypatch):
    state = {"calls": [], "bad": None, "unresolved": 0}

    def run(command, **kwargs):
        state["calls"].append(command)
        assert kwargs["shell"] is False
        assert command[1:6] == ["-I", "-B", "-m", "src.cli", "release-inventory"]
        if state["bad"] == "timeout":
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if state["bad"] == "nonzero":
            kwargs["stderr"].write(b"pending or drifted evidence")
            return subprocess.CompletedProcess(command, 4)
        root = Path(command[command.index("--destination") + 1])
        root.mkdir()
        if command[6] == "prepare":
            (root / "manifest.json").write_bytes(b'{"frozen":true}')
            items = []
            for item_id in IDS:
                task = root / "tasks" / item_id
                task.mkdir(parents=True)
                source = root / "inputs" / (item_id + ".csv")
                source.parent.mkdir(exist_ok=True)
                source.write_bytes(b"name\nexample\n")
                item = {"item_id": item_id, "source_csv": str(source), "row_count": 1,
                        "source_csv_sha256": sha(source.read_bytes())}
                for field, filename in [("first_request_path", "first-request.json"),
                                        ("expected_step_path", "expected-step.json"),
                                        ("response_path", "response.json")]:
                    (task / filename).write_text("{}")
                    item[field] = str(task / filename)
                items.append(item)
            response = {"status": "prepared_unapproved", "prepared": str(root),
                        "manifest": str(root / "manifest.json"),
                        "manifest_sha256": sha((root / "manifest.json").read_bytes()),
                        "items": items, "confirmation_required": True, "approval_inherited": False}
        else:
            if state["bad"] == "checkpoint_during_verify":
                (root.parents[2] / "checkpoint.json").write_text("changed during verify")
            items = []
            for item_id in IDS:
                output = root / (item_id + ".csv")
                output.write_bytes(b"name\nexample\n")
                items.append({"item_id": item_id, "output_path": str(output),
                              "sha256": sha(output.read_bytes()), "input_rows": 1,
                              "intermediate_rows": 1, "final_rows": 1,
                              "upstream_operation_id": "op1", "upstream_run_id": "run1",
                              "fresh_operation_id": "op2", "fresh_run_id": "run2"})
            response = {"status": "verified_inventory", "destination": str(root), "items": items,
                        "release_approval": False,
                        "prepared_manifest_sha256": command[
                            command.index("--trusted-manifest-sha256") + 1],
                        "observations": {"latest_review_total": 1,
                                         "latest_review_passed": 1 - state["unresolved"],
                                         "latest_review_unresolved": state["unresolved"]}}
            if state["bad"] == "bool_count":
                response["observations"]["latest_review_unresolved"] = False
            if state["bad"] == "missing_count":
                del response["observations"]["latest_review_total"]
            if state["bad"] == "wrong_sum":
                response["observations"]["latest_review_total"] = 5
            if state["bad"] == "wrong_hash":
                response["items"][0]["sha256"] = "0" * 64
            if state["bad"] == "approval":
                response["release_approval"] = True
            if state["bad"] == "extra_item":
                response["items"].append(dict(response["items"][0]))
            if state["bad"] == "item_bool_count":
                response["items"][0]["input_rows"] = True
            (root / "inventory.json").write_text(json.dumps(response))
        raw = json.dumps(response).encode()
        if state["bad"] == "malformed":
            raw = b"not JSON"
        if state["bad"] == "oversized":
            raw = b" " * (1024 * 1024 + 1)
        kwargs["stdout"].write(raw)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(adapter.subprocess, "run", run)
    return state


def call(adapter, capsys, args):
    code = adapter.main(args)
    output = json.loads(capsys.readouterr().out)
    assert output["schema"] == "rpe.optional-release-inventory-check/v1"
    assert output["release_approval"] is False
    return code, output


def prepare(adapter, tool, tmp_path, capsys):
    config = tmp_path / "config.json"
    config.write_text("{}")
    run = tmp_path / "run"
    code, output = call(adapter, capsys, ["prepare", "--enabled", "--uaek-python", sys.executable,
                                       "--config", str(config), "--run", str(run),
                                       "--release-ref", REF])
    assert code == 0 and output["status"] == "awaiting_host_completion"
    assert output["gate_passed"] is False
    return run, output


def verify_args(run, prepared, batch):
    return ["verify", "--enabled", "--run", str(run), "--batch", str(batch),
            "--trusted-run-sha256", prepared["checkpoint_sha256"],
            "--expected-release-ref", REF]


def test_disabled_never_touches_paths_or_invokes_tool(adapter, monkeypatch, capsys):
    monkeypatch.setattr(adapter.subprocess, "run", lambda *a, **k: pytest.fail("tool called"))
    monkeypatch.setattr(adapter.os, "lstat", lambda *a, **k: pytest.fail("filesystem touched"))
    code, output = call(adapter, capsys, ["--run", "/missing", "--uaek-python", "/missing"])
    assert code == 0 and output["status"] == "skipped" and not output["gate_passed"]


def test_prepare_creates_pinned_checkpoint_without_passing_gate(adapter, tool, tmp_path, capsys):
    run, output = prepare(adapter, tool, tmp_path, capsys)
    raw = (run / "checkpoint.json").read_bytes()
    checkpoint = json.loads(raw)
    assert sha(raw) == output["checkpoint_sha256"]
    assert checkpoint["release_ref"] == REF
    assert checkpoint["manifest_sha256"] == output["inventory"]["manifest_sha256"]
    assert checkpoint["state"] == "awaiting_host_completion"
    assert run.stat().st_mode & 0o777 == 0o700
    before = raw
    code, _ = call(adapter, capsys, ["prepare", "--enabled", "--uaek-python", sys.executable,
                                   "--config", str(tmp_path / "config.json"), "--run", str(run),
                                   "--release-ref", REF])
    assert code == 1 and (run / "checkpoint.json").read_bytes() == before
    assert len(tool["calls"]) == 1


def test_verify_revalidates_each_attempt_and_preserves_checkpoint(adapter, tool, tmp_path, capsys):
    run, prepared = prepare(adapter, tool, tmp_path, capsys)
    batch = tmp_path / "batch"
    batch.mkdir()
    before = (run / "checkpoint.json").read_bytes()
    results = [call(adapter, capsys, verify_args(run, prepared, batch)) for _ in range(2)]
    assert all(code == 0 and result["gate_passed"] for code, result in results)
    assert len(tool["calls"]) == 3
    assert results[0][1]["check_record"] != results[1][1]["check_record"]
    assert (run / "checkpoint.json").read_bytes() == before
    for _, result in results:
        assert json.loads(Path(result["check_record"]).read_text())["status"] == "passed"


def test_unresolved_review_preserves_inventory_but_blocks_gate(adapter, tool, tmp_path, capsys):
    run, prepared = prepare(adapter, tool, tmp_path, capsys)
    batch = tmp_path / "batch"
    batch.mkdir()
    tool["unresolved"] = 1
    code, output = call(adapter, capsys, verify_args(run, prepared, batch))
    assert code == 2 and output["status"] == "blocked" and not output["gate_passed"]
    assert Path(output["inventory"]["destination"], "inventory.json").is_file()
    assert json.loads(Path(output["check_record"]).read_text())["status"] == "blocked"


@pytest.mark.parametrize("bad", ["bool_count", "missing_count", "wrong_sum", "wrong_hash",
                                 "approval", "extra_item", "nonzero", "timeout", "malformed",
                                 "oversized", "item_bool_count", "checkpoint_during_verify"])
def test_invalid_current_verification_never_passes(adapter, tool, tmp_path, capsys, bad):
    run, prepared = prepare(adapter, tool, tmp_path, capsys)
    batch = tmp_path / "batch"
    batch.mkdir()
    tool["bad"] = bad
    code, output = call(adapter, capsys, verify_args(run, prepared, batch))
    assert code == 1 and not output["gate_passed"] and output["error"]
    assert Path(output["check_record"]).is_file()
    assert "elapsed_seconds" in output["tool"]
    if bad == "nonzero":
        assert output["tool"]["exit_code"] == 4
    if bad == "timeout":
        assert output["tool"]["timed_out"] is True


@pytest.mark.parametrize("change", ["hash", "checkpoint", "moved", "ref"])
def test_untrusted_changed_or_moved_run_refuses_before_tool(adapter, tool, tmp_path, capsys, change):
    run, prepared = prepare(adapter, tool, tmp_path, capsys)
    batch = tmp_path / "batch"
    batch.mkdir()
    args = verify_args(run, prepared, batch)
    if change == "hash":
        args[args.index("--trusted-run-sha256") + 1] = "0" * 64
    elif change == "checkpoint":
        with (run / "checkpoint.json").open("ab") as stream:
            stream.write(b" ")
    elif change == "moved":
        moved = tmp_path / "moved"
        shutil.copytree(run, moved)
        args[args.index("--run") + 1] = str(moved)
    else:
        args[args.index("--expected-release-ref") + 1] = "b" * 40
    code, output = call(adapter, capsys, args)
    assert code == 1 and not output["gate_passed"]
    assert len(tool["calls"]) == 1


def test_manifest_mutation_does_not_replace_original_trusted_digest(adapter, tool, tmp_path, capsys):
    run, prepared = prepare(adapter, tool, tmp_path, capsys)
    original = prepared["inventory"]["manifest_sha256"]
    (run / "prepared/manifest.json").write_text("changed")
    batch = tmp_path / "batch"
    batch.mkdir()
    tool["bad"] = "nonzero"
    assert call(adapter, capsys, verify_args(run, prepared, batch))[0] == 1
    command = tool["calls"][-1]
    assert command[command.index("--trusted-manifest-sha256") + 1] == original


def test_data_symlink_rejected_without_erasing_tool_venv_symlink(adapter, tool, tmp_path, capsys):
    config = tmp_path / "config.json"
    config.write_text("{}")
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    python = tmp_path / "venv-python"
    python.symlink_to(sys.executable)
    args = ["prepare", "--enabled", "--uaek-python", str(python), "--config", str(config),
            "--run", str(alias / "run"), "--release-ref", REF]
    assert call(adapter, capsys, args)[0] == 1
    assert not tool["calls"]
    args[args.index("--run") + 1] = str(tmp_path / "run")
    assert call(adapter, capsys, args)[0] == 0
    assert tool["calls"][0][0] == str(python)


@pytest.mark.parametrize("args", [["--unknown"], ["--enabled"], ["--timeout-seconds", "nan"],
                                  ["--timeout-seconds", "0"], ["wrong-phase"]])
def test_malformed_or_incomplete_arguments_fail_json(adapter, capsys, args):
    code, output = call(adapter, capsys, args)
    assert code == 1 and output["error"] and not output["gate_passed"]


def test_environment_enabled_missing_inputs_fails_and_invalid_boolean_is_not_skipped(
    adapter, capsys, monkeypatch,
):
    monkeypatch.setenv("RPE_INVENTORY_ENABLED", "TrUe")
    assert call(adapter, capsys, ["--from-env"])[0] == 1
    monkeypatch.setenv("RPE_INVENTORY_ENABLED", "yes")
    code, output = call(adapter, capsys, ["--from-env"])
    assert code == 1 and output["status"] == "error"


def test_failed_prepare_keeps_own_error_evidence(adapter, tool, tmp_path, capsys):
    config = tmp_path / "config.json"
    config.write_text("{}")
    tool["bad"] = "nonzero"
    run = tmp_path / "run"
    code, output = call(adapter, capsys, ["prepare", "--enabled", "--uaek-python", sys.executable,
                                       "--config", str(config), "--run", str(run),
                                       "--release-ref", REF])
    assert code == 1 and run.is_dir() and not (run / "checkpoint.json").exists()
    assert Path(output["check_record"]).is_file()


def test_root_path_argument_fails_as_json_without_traceback(adapter, capsys):
    code, output = call(adapter, capsys, ["verify", "--enabled", "--run", "/", "--batch", "/",
                                       "--trusted-run-sha256", "0" * 64])
    assert code == 1 and output["error"]


def test_empty_environment_phase_is_malformed(adapter, capsys, monkeypatch):
    monkeypatch.setenv("RPE_INVENTORY_ENABLED", "true")
    monkeypatch.setenv("RPE_INVENTORY_PHASE", "")
    code, output = call(adapter, capsys, ["--from-env"])
    assert code == 1 and "phase" in output["error"]


@pytest.mark.parametrize("raw", [b"{}", b'{"schema":1,"schema":2}', b"[1]",
                                 b" " * (64 * 1024 + 1)])
def test_bounded_strict_checkpoint_never_delegates(adapter, tool, tmp_path, capsys, raw):
    run = tmp_path / "run"
    run.mkdir()
    (run / "checkpoint.json").write_bytes(raw)
    code, output = call(adapter, capsys, ["--enabled", "--run", str(run), "--batch", str(tmp_path),
                                       "--trusted-run-sha256", sha(raw)])
    assert code == 1 and output["error"] and not tool["calls"]


@pytest.mark.parametrize(("unresolved", "bad", "expected_code", "status"), [
    (0, None, 0, "passed"),
    (1, None, 2, "blocked"),
    (0, "nonzero", 1, "error"),
])
def test_public_summary_keeps_gate_code_and_private_record(
        adapter, tool, tmp_path, capsys, monkeypatch, unresolved, bad, expected_code, status):
    run, prepared = prepare(adapter, tool, tmp_path, capsys)
    batch = tmp_path / "private-batch"
    batch.mkdir()
    tool.update(unresolved=unresolved, bad=bad)
    monkeypatch.setenv("RPE_INVENTORY_PUBLIC_SUMMARY", "true")
    code = adapter.main(verify_args(run, prepared, batch))
    assert code == expected_code
    raw = capsys.readouterr()
    assert raw.err == ""
    summary = json.loads(raw.out)
    expected = {"status": status, "gate_passed": status == "passed",
                "release_approval": False, "checkpoint_sha256": prepared["checkpoint_sha256"]}
    if status != "error":
        expected.update(verified_items=3, manifest_sha256=prepared["inventory"]["manifest_sha256"],
                        latest_review_total=1, latest_review_passed=1 - unresolved,
                        latest_review_unresolved=unresolved)
    assert summary == expected
    record, = (run / "checks").glob("*/check.json")
    detail = json.loads(record.read_text())
    assert detail["status"] == status
    assert str(batch) in detail["tool"]["command"]
