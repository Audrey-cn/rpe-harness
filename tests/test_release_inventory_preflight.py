"""Readiness checks must preserve all evidence and never run a business command."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).parents[1] / "scripts/release_inventory_preflight.py"
IDS = ["runtime-dependencies", "windows-regression-list", "review-closure"]
REF = "a" * 40


@pytest.fixture
def preflight():
    if not SCRIPT.is_file():
        pytest.skip("entrypoint existence is tested separately")
    spec = importlib.util.spec_from_file_location("release_inventory_preflight", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_read_only_preflight_entrypoint_exists():
    assert SCRIPT.is_file(), "read-only release inventory preflight has not been implemented"


def call(module, capsys, args):
    code = module.main(args)
    result = json.loads(capsys.readouterr().out)
    assert result["schema"] == "rpe.release-inventory-preflight/v1"
    assert result["read_only"] is True
    assert result["gate_passed"] is False
    assert result["release_approval"] is False
    assert result["github_connection_verified"] is False
    return code, result


def test_default_skip_does_not_read_paths_or_launch_process(preflight, monkeypatch, capsys):
    monkeypatch.setattr(preflight.os, "lstat", lambda *a, **k: pytest.fail("filesystem used"))
    monkeypatch.setattr(preflight.subprocess, "run", lambda *a, **k: pytest.fail("tool used"))
    code, result = call(preflight, capsys, ["--run", "/absent", "--batch", "/absent"])
    assert code == 0 and result["status"] == "skipped"


def test_enabled_requires_explicit_pins(preflight, capsys):
    code, result = call(preflight, capsys, ["--enabled"])
    assert code == 1 and result["status"] == "error"
    assert "required" in result["error"]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def evidence(tmp_path):
    root = tmp_path.resolve()
    run, batch, config = root / "run", root / "batch", root / "config.json"
    prepared = run / "prepared"
    dump(config, {"schema": "uaek.release-inventory-config/v1", "projects": [],
                  "workflows": [], "reviews": []})
    snapshot = prepared / "sources/0000.bin"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(config.read_bytes())
    sources = [{"original_path": str(config), "snapshot_path": str(snapshot),
                "role": "config", "sha256": sha(config.read_bytes()),
                "size_bytes": config.stat().st_size}]
    items = []
    for item_id in IDS:
        source = prepared / "inputs" / (item_id + ".csv")
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(b"name\nexample\n")
        steps = [{"capability": "tabular.deduplicate", "options": {
            "key_columns": ["name"], "keep": "first"}},
            {"capability": "tabular.filter", "options": {
                "column": "name", "operator": "equals", "value": "example"}}]
        task = prepared / "tasks" / item_id
        item = {"item_id": item_id, "title": "Example request", "remaining": "Example goal",
                "header": ["name"], "steps": steps, "source_csv": str(source),
                "source_csv_sha256": sha(source.read_bytes()), "row_count": 1}
        execution = {**steps[0]["options"], "input_path": "source.csv",
                     "output_path": "artifact.csv", "encoding": "utf-8", "delimiter": ","}
        request = {"raw": item["title"], "draft": {
            "capability": steps[0]["capability"],
            "constraints": ["preserve_original", "preserve_order"], "execution": execution,
            "requirements": [{"text": item["title"], "quote": None,
                "fields": ["/capability", "/constraints", *["/execution/" + k
                                                          for k in execution]]}],
            "unresolved": []}}
        for field, filename, obj in [
            ("first_request_path", "first-request.json", request),
            ("expected_step_path", "expected-step.json", steps[1]),
            ("response_path", "response.json", {**steps[1], "remaining": ""}),
        ]:
            path = task / filename
            dump(path, obj)
            item[field] = str(path)
        workspace = batch / "items" / item_id / "uaek-rpe-fixture"
        workspace.mkdir(parents=True)
        members = {}
        for filename, raw in {"source.csv": source.read_bytes(),
                              "artifact.csv": source.read_bytes(),
                              "snapshot.sqlite": b"snapshot bytes",
                              "expected-step.json": json.dumps(steps[1]).encode(),
                              "response.json": json.dumps({**steps[1], "remaining": ""}).encode(),
                              "packet.json": json.dumps({"remaining": item["remaining"]}).encode(),
                              "receipt.json": b"{}", "snapshot-manifest.json": b"{}"}.items():
            (workspace / filename).write_bytes(raw)
            members[filename] = {"sha256": sha(raw), "size": len(raw)}
        dump(workspace / "manifest.json", {"schema": "uaek.rpe-handoff-bundle/v1",
                                            "members": members})
        (workspace / "continued.csv").write_bytes(source.read_bytes())
        (workspace / "fresh-host.sqlite").write_bytes(b"host state")
        dump(batch / "completions" / (item_id + ".json"), {
            "status": "succeeded", "host_context": {"workspace": str(workspace)},
            "artifact": {"path": str(workspace / "continued.csv"),
                         "sha256": sha(source.read_bytes())}})
        items.append(item)
    for name in ("ledger.sqlite", "lock.sqlite"):
        (batch / name).write_bytes(b"database bytes")
    manifest = {"schema": "uaek.release-inventory-prepared/v1", "prepared_root": str(prepared),
                "sources": sources, "items": items, "observations": {}}
    dump(prepared / "manifest.json", manifest)
    checkpoint = {"schema": "rpe.release-inventory-check-run/v1", "run_root": str(run),
                  "config": str(config), "prepared_root": str(prepared), "release_ref": REF,
                  "manifest_sha256": sha((prepared / "manifest.json").read_bytes()),
                  "tool_python": sys.executable, "state": "awaiting_host_completion"}
    dump(run / "checkpoint.json", checkpoint)
    return {"root": root, "run": run, "batch": batch, "config": config,
            "prepared": prepared, "checkpoint": checkpoint, "manifest": manifest}


def args(evidence):
    return ["--enabled", "--run", str(evidence["run"]), "--batch", str(evidence["batch"]),
            "--trusted-run-sha256", sha((evidence["run"] / "checkpoint.json").read_bytes()),
            "--expected-release-ref", REF]


@pytest.fixture
def probe(preflight, monkeypatch):
    state = {"calls": [], "bad": None}

    def run(command, **kwargs):
        state["calls"].append(command)
        assert command[1:4] == ["-I", "-B", "-c"]
        assert kwargs["shell"] is False and 0 < kwargs["timeout"] <= 20
        assert kwargs["stdout"] == subprocess.PIPE and kwargs["stderr"] == subprocess.PIPE
        if state["bad"] == "timeout":
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if state["bad"] == "nonzero":
            return subprocess.CompletedProcess(command, 3, b"", b"missing installed module")
        obj = {"module": "src.cli", "origin": str(Path(__file__).resolve()),
               "isolated": True, "dont_write_bytecode": True}
        if state["bad"] == "malformed":
            return subprocess.CompletedProcess(command, 0, b"not json", b"")
        if state["bad"] == "unisolated":
            obj["isolated"] = False
        return subprocess.CompletedProcess(command, 0, json.dumps(obj).encode(), b"")

    monkeypatch.setattr(preflight.subprocess, "run", run)
    return state


def tree(root):
    return {str(p.relative_to(root)): (p.lstat().st_mode, p.read_bytes() if p.is_file() else None)
            for p in root.rglob("*")}


def test_ready_preserves_all_evidence_and_does_not_pass_gate(
        preflight, evidence, probe, capsys):
    before = tree(evidence["root"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == 0 and result["status"] == "ready"
    assert len(probe["calls"]) == 1
    assert tree(evidence["root"]) == before
    assert not (evidence["run"] / "checks").exists()


@pytest.mark.parametrize("field", ["--run", "--batch", "--trusted-run-sha256",
                                  "--expected-release-ref"])
def test_each_required_pin_fails_before_probe(preflight, evidence, probe, capsys, field):
    cli = args(evidence)
    offset = cli.index(field)
    del cli[offset:offset + 2]
    code, result = call(preflight, capsys, cli)
    assert code == 1 and result["status"] == "error" and not probe["calls"]


@pytest.mark.parametrize("field,value", [("--trusted-run-sha256", "0" * 64),
    ("--trusted-run-sha256", "A" * 64), ("--expected-release-ref", "b" * 40),
    ("--expected-release-ref", "main"), ("--timeout-seconds", "nan"),
    ("--timeout-seconds", "0")])
def test_bad_pins_fail_before_probe(preflight, evidence, probe, capsys, field, value):
    cli = args(evidence)
    if field in cli:
        cli[cli.index(field) + 1] = value
    else:
        cli.extend([field, value])
    code, result = call(preflight, capsys, cli)
    assert code == 1 and result["status"] == "error" and not probe["calls"]


@pytest.mark.parametrize("change", ["manifest", "source", "snapshot", "csv", "request",
    "expected", "batch-source", "batch-member", "batch-output", "missing-ledger",
    "missing-host", "symlink-source", "symlink-batch", "moved-run", "config-schema"])
def test_drift_missing_or_symlink_data_refuses_before_probe(
        preflight, evidence, probe, capsys, change):
    cli = args(evidence)
    prepared, batch = evidence["prepared"], evidence["batch"]
    workspace = batch / "items" / IDS[0] / "uaek-rpe-fixture"
    paths = {"manifest": prepared / "manifest.json", "source": evidence["config"],
             "snapshot": prepared / "sources/0000.bin",
             "csv": prepared / "inputs" / (IDS[0] + ".csv"),
             "request": prepared / "tasks" / IDS[0] / "first-request.json",
             "expected": prepared / "tasks" / IDS[0] / "expected-step.json",
             "batch-source": workspace / "source.csv", "batch-member": workspace / "packet.json",
             "batch-output": workspace / "continued.csv"}
    if change in paths:
        paths[change].write_text("drift")
    elif change in ("missing-ledger", "missing-host"):
        (batch / "ledger.sqlite" if change == "missing-ledger"
         else workspace / "fresh-host.sqlite").unlink()
    elif change == "symlink-source":
        source = evidence["config"]
        target = source.with_suffix(".original")
        source.rename(target)
        source.symlink_to(target)
    elif change == "symlink-batch":
        link = evidence["root"] / "linked-batch"
        link.symlink_to(batch, target_is_directory=True)
        cli[cli.index("--batch") + 1] = str(link)
    elif change == "moved-run":
        moved = evidence["root"] / "moved"
        shutil.copytree(evidence["run"], moved)
        cli[cli.index("--run") + 1] = str(moved)
    else:
        dump(evidence["config"], {"schema": "wrong"})
    code, result = call(preflight, capsys, cli)
    assert code == 1 and result["status"] == "error" and not probe["calls"]


@pytest.mark.parametrize("bad", ["timeout", "nonzero", "malformed", "unisolated"])
def test_probe_failure_is_json_error_without_evidence_changes(
        preflight, evidence, probe, capsys, bad):
    before = tree(evidence["root"])
    probe["bad"] = bad
    code, result = call(preflight, capsys, args(evidence))
    assert code == 1 and result["status"] == "error" and result["error"]
    assert tree(evidence["root"]) == before


def test_missing_interpreter_fails_without_probe(preflight, evidence, probe, capsys):
    evidence["checkpoint"]["tool_python"] = str(evidence["root"] / "missing-python")
    dump(evidence["run"] / "checkpoint.json", evidence["checkpoint"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == 1 and result["status"] == "error" and not probe["calls"]


def test_from_env_and_cli_override(preflight, evidence, probe, capsys, monkeypatch):
    values = {"ENABLED": "true", "RUN": str(evidence["run"]),
              "RUN_SHA256": sha((evidence["run"] / "checkpoint.json").read_bytes()),
              "BATCH": str(evidence["batch"]), "EXPECTED_RELEASE_REF": "b" * 40}
    for key, value in values.items():
        monkeypatch.setenv("RPE_INVENTORY_" + key, value)
    code, result = call(preflight, capsys, ["--from-env", "--expected-release-ref", REF])
    assert code == 0 and result["status"] == "ready"


def test_invalid_enabled_env_returns_json(preflight, capsys, monkeypatch):
    monkeypatch.setenv("RPE_INVENTORY_ENABLED", "perhaps")
    code, result = call(preflight, capsys, ["--from-env"])
    assert code == 1 and result["status"] == "error"


def test_changed_during_probe_never_reports_ready(preflight, evidence, probe, monkeypatch, capsys):
    original = preflight.subprocess.run

    def run(*args, **kwargs):
        result = original(*args, **kwargs)
        evidence["config"].write_text("changed during probe")
        return result

    monkeypatch.setattr(preflight.subprocess, "run", run)
    code, result = call(preflight, capsys, args(evidence))
    assert code == 1 and result["status"] == "error"
    assert "changed during" in result["error"]


@pytest.mark.parametrize("field,value", [("schema", "wrong"), ("state", "ready"),
                                        ("prepared_root", "/somewhere/else")])
def test_repinned_invalid_checkpoint_schema_or_paths_refuses(
        preflight, evidence, probe, capsys, field, value):
    evidence["checkpoint"][field] = value
    dump(evidence["run"] / "checkpoint.json", evidence["checkpoint"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == 1 and result["status"] == "error" and not probe["calls"]


def test_real_isolated_probe_only_locates_module_without_importing_it(
        preflight, evidence, capsys, tmp_path):
    env = tmp_path / "installed-venv"
    subprocess.run([sys.executable, "-I", "-B", "-m", "venv", "--without-pip", str(env)],
                   check=True, capture_output=True)
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    locate = subprocess.run([str(python), "-I", "-B", "-c",
                             "import sysconfig; print(sysconfig.get_path('purelib'))"],
                            check=True, capture_output=True, text=True)
    package = Path(locate.stdout.strip()) / "src"
    package.mkdir()
    (package / "__init__.py").write_text("raise RuntimeError('src was imported')")
    (package / "cli.py").write_text("raise RuntimeError('CLI was executed')")
    evidence["checkpoint"]["tool_python"] = str(python)
    dump(evidence["run"] / "checkpoint.json", evidence["checkpoint"])
    before = tree(evidence["root"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == 0 and result["status"] == "ready"
    assert result["tool"]["origin"] == str(package / "cli.py")
    assert tree(evidence["root"]) == before


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
def test_local_runner_files_do_not_claim_github_connectivity(
        preflight, evidence, probe, capsys, monkeypatch, bom):
    runner = evidence["root"] / "runner"
    dump(runner / ".runner", {"agentId": 42, "agentName": "fixture"})
    metadata = runner / ".runner"
    metadata.write_bytes(bom + metadata.read_bytes())
    listener = runner / "bin" / ("Runner.Listener.exe" if os.name == "nt"
                                else "Runner.Listener")
    listener.parent.mkdir()
    listener.write_text("never executed")
    monkeypatch.setenv("RUNNER_TEMP", str(runner / "_work" / "_temp"))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    before = tree(evidence["root"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == 0 and result["runner"]["registered_locally"] is True
    assert result["runner"]["github_connection_verified"] is False
    assert tree(evidence["root"]) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable fixture")
def test_real_timeout_terminates_the_probe(preflight, evidence, capsys):
    tool = evidence["root"] / "slow-python"
    tool.write_text("#!/bin/sh\nexec sleep 10\n")
    tool.chmod(0o700)
    evidence["checkpoint"]["tool_python"] = str(tool)
    dump(evidence["run"] / "checkpoint.json", evidence["checkpoint"])
    before = tree(evidence["root"])
    code, result = call(preflight, capsys, args(evidence) + ["--timeout-seconds", "0.05"])
    assert code == 1 and result["status"] == "error"
    assert "timed out" in result["error"]
    assert tree(evidence["root"]) == before


def test_recorded_python_without_installed_cli_refuses_in_isolation(
        preflight, evidence, capsys, tmp_path):
    env = tmp_path / "empty-venv"
    subprocess.run([sys.executable, "-I", "-B", "-m", "venv", "--without-pip", str(env)],
                   check=True, capture_output=True)
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    evidence["checkpoint"]["tool_python"] = str(python)
    dump(evidence["run"] / "checkpoint.json", evidence["checkpoint"])
    before = tree(evidence["root"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == 1 and result["status"] == "error"
    assert tree(evidence["root"]) == before


def configured_sources(evidence, *, symlink_traversal=False):
    folder = evidence["root"] / "config-inputs"
    folder.mkdir()
    references = [("pyproject.toml", "pyproject", b"[project]\nname = 'fixture'\n"),
                  ("fixture.whl", "release_wheel", b"wheel fixture bytes"),
                  ("ci.yml", "workflow", b"jobs: {}\n"),
                  ("review.json", "review", b'{"passed": true}')]
    for filename, role, raw in references:
        path = folder / filename
        path.write_bytes(raw)
        index = len(evidence["manifest"]["sources"])
        snapshot = evidence["prepared"] / "sources" / f"{index:04d}.bin"
        snapshot.write_bytes(raw)
        evidence["manifest"]["sources"].append({
            "original_path": str(path), "snapshot_path": str(snapshot),
            "role": role, "sha256": sha(raw), "size_bytes": len(raw)})
    pyproject = "config-inputs/pyproject.toml"
    if symlink_traversal:
        (evidence["root"] / "alias").symlink_to(folder, target_is_directory=True)
        pyproject = "alias/../config-inputs/pyproject.toml"
    config = {"schema": "uaek.release-inventory-config/v1",
              "projects": [{"id": "fixture", "pyproject": pyproject,
                            "wheel": "config-inputs/fixture.whl"}],
              "workflows": [{"project": "fixture", "path": "config-inputs/ci.yml"}],
              "reviews": [{"project": "fixture", "path": "config-inputs/review.json"}]}
    dump(evidence["config"], config)
    raw = evidence["config"].read_bytes()
    first = evidence["manifest"]["sources"][0]
    Path(first["snapshot_path"]).write_bytes(raw)
    first.update(sha256=sha(raw), size_bytes=len(raw))
    repin_manifest(evidence)


def repin_manifest(evidence, *, sorted_keys=False):
    manifest = evidence["prepared"] / "manifest.json"
    manifest.write_text(json.dumps(evidence["manifest"], sort_keys=sorted_keys))
    evidence["checkpoint"]["manifest_sha256"] = sha(manifest.read_bytes())
    dump(evidence["run"] / "checkpoint.json", evidence["checkpoint"])


def test_relative_config_references_use_original_config_directory(
        preflight, evidence, probe, capsys, monkeypatch):
    configured_sources(evidence)
    before = tree(evidence["root"])
    # Resolution must depend on config location rather than the process cwd.
    monkeypatch.chdir(evidence["batch"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == 0 and result["status"] == "ready"
    assert tree(evidence["root"]) == before
    assert all(Path(s["original_path"]).is_absolute()
               for s in evidence["manifest"]["sources"])


def test_relative_config_path_does_not_normalize_away_symlink(
        preflight, evidence, probe, capsys):
    configured_sources(evidence, symlink_traversal=True)
    code, result = call(preflight, capsys, args(evidence))
    assert code == 1 and result["status"] == "error" and not probe["calls"]
    assert "symlink" in result["error"]


def test_sorted_manifest_preserves_real_request_requirement_field_order(
        preflight, evidence, probe, capsys):
    # UAEK serializes the manifest with sorted keys after generating requests.
    # The request's fields list retains the original options insertion order.
    repin_manifest(evidence, sorted_keys=True)
    before = tree(evidence["root"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == 0 and result["status"] == "ready"
    assert tree(evidence["root"]) == before


@pytest.mark.parametrize("change", ["duplicate", "missing", "extra"])
def test_request_requirement_fields_must_be_unique_complete_references(
        preflight, evidence, probe, capsys, change):
    path = evidence["prepared"] / "tasks" / IDS[0] / "first-request.json"
    request = json.loads(path.read_text())
    fields = request["draft"]["requirements"][0]["fields"]
    if change == "duplicate":
        fields.append(fields[0])
    elif change == "missing":
        fields.pop()
    else:
        fields.append("/execution/not_declared")
    dump(path, request)
    code, result = call(preflight, capsys, args(evidence))
    assert code == 1 and result["status"] == "error" and not probe["calls"]


@pytest.mark.parametrize("timeout", ["1e100", "121", "120.001"])
def test_timeout_above_bound_returns_json_without_touching_evidence(
        preflight, evidence, probe, capsys, timeout):
    before = tree(evidence["root"])
    code, result = call(preflight, capsys, args(evidence) + ["--timeout-seconds", timeout])
    assert code == 1 and result["status"] == "error" and not probe["calls"]
    assert "120" in result["error"]
    assert tree(evidence["root"]) == before


@pytest.mark.parametrize("drift", [False, True])
def test_one_pinned_source_can_have_multiple_config_roles(
        preflight, evidence, probe, capsys, drift):
    configured_sources(evidence)
    config = json.loads(evidence["config"].read_text())
    config["reviews"][0]["path"] = config["workflows"][0]["path"]
    shared = evidence["root"] / config["workflows"][0]["path"]
    shared.write_bytes(b'{"jobs": {}, "results": []}')
    source = evidence["manifest"]["sources"][3]
    source.update(sha256=sha(shared.read_bytes()), size_bytes=shared.stat().st_size)
    Path(source["snapshot_path"]).write_bytes(shared.read_bytes())
    removed = evidence["manifest"]["sources"].pop()
    Path(removed["snapshot_path"]).unlink()
    dump(evidence["config"], config)
    raw = evidence["config"].read_bytes()
    first = evidence["manifest"]["sources"][0]
    first.update(sha256=sha(raw), size_bytes=len(raw))
    Path(first["snapshot_path"]).write_bytes(raw)
    repin_manifest(evidence)
    if drift:
        shared.write_text("changed shared source")
    before = tree(evidence["root"])
    code, result = call(preflight, capsys, args(evidence))
    assert code == (1 if drift else 0)
    assert result["status"] == ("error" if drift else "ready")
    if drift:
        assert not probe["calls"]
    assert tree(evidence["root"]) == before


def test_public_summary_only_exposes_counts_digests_and_status(
        preflight, evidence, probe, capsys, monkeypatch):
    monkeypatch.setenv("RPE_INVENTORY_PUBLIC_SUMMARY", "true")
    monkeypatch.delenv("RUNNER_TEMP", raising=False)
    monkeypatch.delenv("RUNNER_WORKSPACE", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    cli = args(evidence)
    assert preflight.main(cli) == 0
    summary = json.loads(capsys.readouterr().out)
    checked_files = summary.pop("checked_files")
    assert type(checked_files) is int and checked_files > 0
    assert summary == {"status": "ready", "read_only": True, "gate_passed": False,
                       "release_approval": False, "registered_locally": False,
                       "github_actions_context": True, "release_ref": REF,
                       "manifest_sha256": evidence["checkpoint"]["manifest_sha256"],
                       "checkpoint_sha256": sha((evidence["run"] / "checkpoint.json").read_bytes())}

    cli[cli.index("--run") + 1] = str(evidence["root"] / "private-missing-directory")
    assert preflight.main(cli) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "error", "read_only": True, "gate_passed": False, "release_approval": False}
