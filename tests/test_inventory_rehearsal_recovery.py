"""Exercise controller restart against an in-memory GitHub account and Docker host."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("inventory_rehearsal_recovery", SCRIPTS / "inventory_rehearsal.py")
operator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(operator)

TARGET = "a" * 40
CID = "c" * 64
INSTANCE = "0123456789abcdef"
NAME = f"{operator.LABEL}-{INSTANCE}"
TITLE = f"Inventory rehearsal {INSTANCE}"
HELPER = "/tmp/rpe-inventory.abcdefgh/wsl.sh"
HELPER_SHA = hashlib.sha256((SCRIPTS / "inventory_rehearsal_wsl.sh").read_bytes()).hexdigest()
IMAGE = "ghcr.io/actions/actions-runner@sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300"
RUN = 123
RUNNER = 36
JOB = 270


def workflow(run_id=RUN, **changes):
    return {
        "id": run_id, "display_title": TITLE, "head_sha": TARGET, "run_attempt": 1,
        "event": "workflow_dispatch", "path": operator.WORKFLOW_PATH, "head_branch": "main",
        "status": "queued", "conclusion": None,
        "created_at": "2026-12-03T02:00:00Z", "updated_at": "2026-12-03T02:02:00Z",
        "html_url": f"https://github.com/{operator.REPO}/actions/runs/{run_id}", **changes,
    }


def encode(value):
    return json.dumps(value).encode()


class World:
    """All external effects pass through these fakes, including unexpected mutations."""

    def __init__(self, path):
        self.path = path
        self.now = 1796263200.0
        self.material = {"release_ref": TARGET, "checkpoint_sha256": "b" * 64,
                         "unique_succeeded_host_runs": 6, "check_records": 0,
                         "protected_sha256": "d" * 64, "host_evidence": {}}
        self.inputs = {"runner_instance": INSTANCE, "inventory_run_sha256": "0" + "b" * 63,
                       "cancellation_probe": "false"}
        self.release = {"tags": {}, "releases": {}}
        self.run_rows = []
        self.runner_rows = [{"id": RUNNER, "name": NAME, "busy": False, "status": "offline",
                             "labels": [{"name": operator.LABEL, "type": "custom"}]}]
        self.docker_id = CID
        self.config = {"agentId": RUNNER, "agentName": NAME, "ephemeral": True}
        self.effects = []
        self.reads = []

    def sleep(self, seconds):
        self.now += seconds

    def read(self):
        return json.loads(self.path.read_bytes())

    def write_receipt(self, *, intent):
        coordinator = {"host": "windows-runner", "distro": "Ubuntu-24.04", "remote_helper": HELPER,
                       "helper_sha256": HELPER_SHA}
        self.path.with_name("target.json").write_bytes(encode({
            "target": TARGET, "coordinator": dict(coordinator, evidence=str(self.path.parent)),
        }))
        row = {"version": 2, "case": "preflight-failure", "status": "started", "target": TARGET,
               "name": NAME, "runner_instance": INSTANCE, **coordinator, "release_before": self.release,
               "container": {"name": NAME, "id": CID, "auto_remove": True, "image": IMAGE},
               "runner": {"id": RUNNER, "name": NAME, "ephemeral": True},
               "material_before": self.material}
        if intent:
            row["dispatch_inputs"] = self.inputs
            row["dispatch_intent"] = {"attempt": 1, "inputs": self.inputs, "created_unix": self.now - 10}
        self.path.write_bytes(encode(row))

    def run(self, argv, *, data=None, **kwargs):
        assert argv[:3] == ["gh", "workflow", "run"], argv
        self.effects.append("dispatch")
        assert json.loads(data) == self.inputs
        # A second controller could land here before GitHub returns the URL.
        assert self.read()["dispatch_intent"]["inputs"] == self.inputs
        self.run_rows.append(workflow())
        return self.run_rows[-1]["html_url"].encode()

    def gh(self, path, *args):
        self.effects.append((path, args))
        pytest.fail(f"unexpected GitHub mutation: {path} {args}")

    def get(self, path):
        self.reads.append(path)
        route = urlsplit(path)
        query = parse_qs(route.query)
        if route.path == "/commits/main":
            return {"sha": TARGET}
        if route.path == f"/actions/workflows/{operator.WORKFLOW}/runs":
            rows = self.run_rows
            if "status" in query:
                rows = [r for r in rows if r["status"] == query["status"][0]]
            offset = (int(query.get("page", ["1"])[0]) - 1) * 100
            return {"workflow_runs": rows[offset:offset + 100], "total_count": len(rows)}
        if route.path == f"/actions/runs/{RUN}":
            return next(r for r in self.run_rows if r["id"] == RUN)
        if route.path == f"/actions/runs/{RUN}/artifacts":
            return {"total_count": 0}
        if route.path == f"/actions/runs/{RUN}/jobs":
            return {"jobs": [self.job()]}
        pytest.fail(f"unexpected GitHub read: {path}")

    def job(self):
        if self.run_rows[0]["status"] == "queued":
            return {"id": JOB, "status": "queued", "runner_id": None, "labels": [operator.LABEL]}
        steps = {"Confirm runner assignment": "success", "Run actions/checkout@abc": "success",
                 "Read-only preflight": "failure", operator.WINDOW: "skipped", "Verify inventory": "skipped"}
        return {"id": JOB, "runner_id": RUNNER, "runner_name": NAME, "labels": [operator.LABEL],
                "status": "completed", "conclusion": "failure", "started_at": "2026-12-03T02:00:15Z",
                "completed_at": "2026-12-03T02:02:00Z",
                "steps": [{"name": k, "conclusion": v} for k, v in steps.items()]}

    def pipe(self, data, command):
        self.effects.append("install_hook")
        assert CID in command
        assert str(RUN).encode() in data
        assert b"GITHUB_RUN_ATTEMPT" in data

    def shell(self, command, **kwargs):
        self.reads.append(command)
        if command.startswith("sha256sum "):
            assert HELPER in command
            return f"{HELPER_SHA}  {HELPER}\n".encode()
        if command.startswith("docker inspect "):
            assert CID in command
            return encode({"Id": self.docker_id, "Name": "/" + NAME, "State": {"Running": True},
                           "Config": {"Image": IMAGE},
                           "HostConfig": {"AutoRemove": True}})
        if command.startswith("docker exec -d "):
            assert CID in shlex.split(command)
            self.effects.append("start_listener")
            self.run_rows[0].update(status="completed", conclusion="failure")
            self.runner_rows.clear()  # Ephemeral listener deregistered when the job finished.
            return b""
        if command.startswith("docker exec "):
            assert shlex.split(command)[2] == CID
            if "/home/runner/.runner" in command:
                return encode(self.config)
            if "inventory_rehearsal_material.py" in command:
                return encode(self.material)
        if " finish " in command:
            self.effects.append("finish")
            assert NAME in command
            return encode({"id": CID, "name": NAME, "containers_remaining": 0, "natural_exit": True,
                           "auto_destroy": True, "forced_remove": False})
        if command.startswith("rm -f ") and HELPER in command:
            self.effects.append("remove_helper")
            return b""
        pytest.fail(f"unexpected host command: {command}")


@pytest.fixture
def world(tmp_path, monkeypatch):
    item = World(tmp_path / "preflight-failure.json")
    monkeypatch.setattr(operator, "time", SimpleNamespace(time=lambda: item.now, monotonic=lambda: item.now,
                                                         sleep=item.sleep))
    monkeypatch.setattr(operator, "WSL", lambda host, distro: item)
    monkeypatch.setattr(operator, "run", item.run)
    monkeypatch.setattr(operator, "get", item.get)
    monkeypatch.setattr(operator, "gh", item.gh)
    monkeypatch.setattr(operator, "runners", lambda: item.runner_rows)
    monkeypatch.setattr(operator, "pages", lambda path: [[]])
    monkeypatch.setattr(operator, "release_state", lambda: item.release)
    monkeypatch.setattr(operator, "public_log", lambda run_id, job_id: {
        "summaries": [{"status": "error", "read_only": True, "release_approval": False}],
        "node_compatibility_warnings": 0,
    })
    monkeypatch.setattr(operator.sys, "argv", ["inventory_rehearsal.py", "--resume", str(item.path)])
    monkeypatch.setattr(operator, "signal", SimpleNamespace(SIGTERM=15, signal=lambda *_: None))
    old_umask = os.umask(0o077)
    try:
        yield item
    finally:
        os.umask(old_umask)


@pytest.mark.parametrize("intent", [False, True], ids=["registered", "acknowledgement-lost"])
def test_restart_finishes_once_and_terminal_replay_has_no_external_effects(world, intent):
    world.write_receipt(intent=intent)
    if intent:
        world.run_rows.append(workflow())
    operator.main()
    final = world.read()
    assert final["status"] == "passed" and final["cleanup_complete"] is True
    assert final["run_id"] == final["run"]["id"] == RUN
    assert final["job"]["runner_id"] == final["runner"]["id"] == RUNNER
    assert final["container_cleanup"]["id"] == final["container"]["id"] == CID
    assert final["recovery"]["binding"] == ("adopted_existing" if intent else "first_submission")
    assert world.effects.count("dispatch") == (0 if intent else 1)
    for effect in ("start_listener", "finish"):
        assert world.effects.count(effect) == 1
    world.effects.clear()
    world.reads.clear()
    operator.main()
    assert not world.effects
    assert not world.reads


@pytest.mark.parametrize("situation", ["no-match", "ambiguous-across-pages", "rerun", "foreign-head"])
def test_uncertain_dispatch_never_reposts_starts_or_cancels(world, situation):
    world.write_receipt(intent=True)
    if situation == "ambiguous-across-pages":
        unrelated = [workflow(1000 + n, display_title="someone else's dispatch", status="completed")
                     for n in range(99)]
        world.run_rows = [workflow(), *unrelated, workflow(999)]
    elif situation == "rerun":
        world.run_rows = [workflow(run_attempt=2)]
    elif situation == "foreign-head":
        world.run_rows = [workflow(head_sha="f" * 40)]
    with pytest.raises((RuntimeError, TimeoutError)):
        operator.main()
    assert not world.effects
    assert any(f"/{operator.WORKFLOW}/runs?" in read for read in world.reads)
    if situation == "ambiguous-across-pages":
        assert any("page=2" in read for read in world.reads)


@pytest.mark.parametrize("situation", ["container-replaced", "runner-replaced", "config-id-mismatch"])
def test_foreign_resources_are_never_used_or_reclaimed(world, situation):
    world.write_receipt(intent=False)
    if situation == "container-replaced":
        world.docker_id = "f" * 64
    elif situation == "runner-replaced":
        world.runner_rows[0]["id"] = RUNNER + 1
    else:
        world.config["agentId"] = RUNNER + 1
    with pytest.raises(RuntimeError, match="container|runner|registration"):
        operator.main()
    assert not world.effects


def test_competing_resumer_is_refused_without_mutating_checkpoint(world):
    world.write_receipt(intent=False)
    checkpoint = world.path.read_bytes()
    with operator.receipt_lock(world.path):
        with pytest.raises((RuntimeError, BlockingIOError)):
            operator.main()
    assert world.path.read_bytes() == checkpoint
    assert not world.effects


def test_copied_receipts_cannot_open_a_second_dispatch_lane(world, monkeypatch):
    world.write_receipt(intent=False)
    copied = world.path.parent / "copied"
    copied.mkdir()
    for path in (world.path, world.path.with_name("target.json")):
        shutil.copy2(path, copied)
    monkeypatch.setattr(operator.sys, "argv", ["inventory_rehearsal.py", "--resume", str(copied / world.path.name)])
    with pytest.raises(RuntimeError, match="original coordinator"):
        operator.main()
    assert not world.reads and not world.effects


def test_registered_checkpoint_with_existing_completed_run_cannot_dispatch(world):
    world.write_receipt(intent=False)
    world.run_rows = [workflow(status="completed", conclusion="success")]
    with pytest.raises(RuntimeError, match="already has a dispatch"):
        operator.main()
    assert not world.effects


def test_late_visibility_after_unsuccessful_recovery_retains_the_same_intent(world):
    world.write_receipt(intent=True)
    intent = world.read()["dispatch_intent"]
    with pytest.raises(TimeoutError):
        operator.main()
    assert world.read()["dispatch_intent"] == intent and not world.effects
    world.run_rows.append(workflow())
    operator.main()
    assert world.read()["run_id"] == RUN and world.read()["status"] == "passed"
    assert world.effects.count("dispatch") == 0


def test_lost_reply_during_first_resume_is_adopted_by_next_controller(world, monkeypatch):
    world.write_receipt(intent=False)

    def lose_reply(argv, **kwargs):
        world.run(argv, **kwargs)
        raise TimeoutError("connection closed after GitHub accepted the dispatch")

    monkeypatch.setattr(operator, "run", lose_reply)
    with pytest.raises(TimeoutError, match="connection closed"):
        operator.main()
    assert world.effects == ["dispatch"]
    assert len(world.run_rows) == 1 and "run_id" not in world.read()
    operator.main()
    assert world.read()["status"] == "passed"
    assert world.read()["recovery"]["binding"] == "adopted_existing"
    assert world.effects.count("dispatch") == world.effects.count("start_listener") == 1


@pytest.mark.parametrize("response", ["eventual", "persistent-404", "denied", "foreign-identity"])
def test_acknowledged_dispatch_only_queries_original_id_during_visibility_delay(world, monkeypatch, response):
    world.write_receipt(intent=True)
    world.run_rows = [workflow()]
    original_get = world.get
    calls = []

    def read(path):
        if path == f"/actions/runs/{RUN}":
            calls.append(path)
            if response == "denied":
                raise RuntimeError("gh: HTTP 403")
            if response == "persistent-404" or (response == "eventual" and len(calls) <= 2):
                raise RuntimeError("gh: Not Found (HTTP 404)")
            if response == "foreign-identity":
                return workflow(head_sha="f" * 40)
        return original_get(path)

    monkeypatch.setattr(operator, "get", read)
    start = world.now
    if response == "eventual":
        operator.main()
        assert len(calls) >= 3 and world.read()["run_id"] == RUN
        assert world.read()["recovery"]["binding"] == "adopted_existing"
        assert world.effects.count("start_listener") == 1
    else:
        with pytest.raises(RuntimeError):
            operator.main()
        if response == "persistent-404":
            assert 35 <= world.now - start <= 37
        else:
            assert len(calls) == 1
        assert world.read()["status"] == "started" and not world.effects
    assert world.effects.count("dispatch") == 0 and len(world.run_rows) == 1
