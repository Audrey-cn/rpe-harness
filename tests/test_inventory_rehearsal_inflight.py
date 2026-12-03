"""Rejoin an already dispatched job via the public CLI and its original journal."""

import copy
import json

import pytest

from test_inventory_rehearsal_recovery import (
    CID, JOB, NAME, RUN, RUNNER, TARGET, encode, operator, workflow, world as world,
)


PROCESSES = {"listener": {"pid": 44, "start_ticks": 1201}, "worker": {"pid": 56, "start_ticks": 1327}}


@pytest.fixture
def active(world, monkeypatch):
    world.path = world.path.with_name("in-flight.json")
    world.inputs.update(cancellation_probe="true", inventory_run_sha256=world.material["checkpoint_sha256"])
    world.material.update(attempts=0, records=[])
    world.write_receipt(intent=True)
    receipt = world.read()
    receipt.update(case="in-flight", run_id=RUN, listener_intent={"run_id": RUN, "runner_id": RUNNER},
                   active_job={"run_id": RUN, "run_attempt": 1, "job_id": JOB, "runner_id": RUNNER,
                               "container_id": CID, "status": "in_progress", "processes": PROCESSES})
    world.path.write_bytes(encode(receipt))
    monkeypatch.setattr(operator.sys, "argv", ["inventory_rehearsal.py", "--resume", str(world.path)])
    world.run_rows = [workflow(status="in_progress")]
    world.runner_rows[0].update(status="online", busy=True)
    world.processes = copy.deepcopy(PROCESSES)
    world.assignment = {"id": JOB, "run_id": RUN, "run_attempt": 1, "runner_id": RUNNER,
                        "runner_name": NAME, "labels": [operator.LABEL]}

    def job():
        status = world.run_rows[0]["status"]
        finished = status == "completed"
        steps = {"Confirm runner assignment": "success", "Run actions/checkout@fixed": "success",
                 "Read-only preflight": "success", operator.WINDOW: "success" if finished else None,
                 "Verify inventory": "success" if finished else None}
        return {**world.assignment, "status": status, "conclusion": "success" if finished else None,
                "started_at": "2026-12-03T02:00:15Z", "completed_at": "2026-12-03T02:02:30Z" if finished else None,
                "steps": [{"name": k, "conclusion": v, "status": "completed" if v else "in_progress"}
                          for k, v in steps.items()]}

    def complete():
        world.run_rows[0].update(status="completed", conclusion="success")
        world.runner_rows.clear()
        world.processes.clear()
        world.material.update(attempts=1, check_records=1,
                              records=[{"checkpoint_sha256": world.inputs["inventory_run_sha256"],
                                        "sha256": "e" * 64, "gate_passed": True}])

    def elapse(seconds):
        world.now += seconds
        complete()

    basic_shell = world.shell

    def shell(command, **kwargs):
        if "docker exec " in command and operator.RUNNER_PROCESSES in command:
            world.reads.append("processes")
            return json.dumps(world.processes).encode()
        return basic_shell(command, **kwargs)

    monkeypatch.setattr(world, "shell", shell)
    monkeypatch.setattr(world, "job", job)
    monkeypatch.setattr(operator.time, "sleep", elapse)
    monkeypatch.setattr(operator, "public_log", lambda _run, _job: {
        "summaries": [{"status": "ready", "read_only": True, "release_approval": False,
                       "registered_locally": True, "github_actions_context": True,
                       "release_ref": TARGET, "checkpoint_sha256": world.inputs["inventory_run_sha256"]},
                      {"gate_passed": True, "release_approval": False}], "node_compatibility_warnings": 0})
    world.complete = complete
    return world


@pytest.mark.parametrize("timing", ["running", "already-finished", "worker-retires-before-github"])
def test_active_receipt_joins_original_job_without_relaunch(active, timing):
    if timing == "already-finished":
        active.complete()
    elif timing == "worker-retires-before-github":
        active.processes.clear()
        active.runner_rows.clear()
    operator.main()
    result = active.read()
    assert result["status"] == "passed" and result["cleanup_complete"]
    assert result["dispatch_evidence"]["matching_github_run_ids"] == [RUN]
    assert (result["job"]["id"], result["job"]["runner_id"]) == (JOB, RUNNER)
    assert result["material_after"]["attempts"] == result["material_after"]["check_records"] == 1
    recovery = result["recovery"]
    assert recovery["checkpoint"] == "active_job" and recovery["binding"] == "adopted_active_job"
    assert recovery["job_status"] == ("in_progress" if timing == "running" else "completed")
    if timing == "running":
        assert recovery["processes"] == PROCESSES
    assert recovery["started_unix"] <= recovery["reattached_unix"] <= recovery["bound_unix"] <= recovery["completed_unix"]
    assert active.effects == ["finish", "remove_helper"]


@pytest.mark.parametrize("wrong", ["worker-pid-reused", "unexpected-listener", "job", "attempt", "registration",
                                  "helper-container", "changed-material", "ambiguous-workflow"])
def test_mismatched_active_job_preserves_running_resources(active, wrong):
    if wrong == "worker-pid-reused":
        active.processes["worker"]["start_ticks"] += 1
    elif wrong == "unexpected-listener":
        active.processes["listener"]["pid"] += 1
    elif wrong == "job":
        active.assignment["id"] += 1
    elif wrong == "attempt":
        active.assignment["run_attempt"] = 2
    elif wrong == "registration":
        active.runner_rows[0]["id"] += 1
    elif wrong == "helper-container":
        active.docker_id = "d" * 64
    elif wrong == "changed-material":
        active.material["protected_sha256"] = "e" * 64
    elif wrong == "ambiguous-workflow":
        active.run_rows.append(workflow(RUN + 1, status="in_progress"))
    with pytest.raises(RuntimeError):
        operator.main()
    result = active.read()
    assert result["status"] == "started" and result["checkpoint_error"]
    assert result["active_job"]["processes"] == PROCESSES
    assert active.effects == []


def test_unobserved_listener_intent_does_not_restart_or_dispatch(active):
    row = active.read()
    del row["active_job"]
    active.path.write_bytes(encode(row))
    with pytest.raises(RuntimeError, match="checkpoint"):
        operator.main()
    assert not active.reads and not active.effects


def test_original_activation_persists_process_checkpoint_before_waiting(active, monkeypatch):
    # Start from the point where the original process has just bound the dispatch.
    item = operator.Rehearsal.from_receipt(active.path)
    for key in ("active_job", "listener_intent"):
        del item.record[key]
    basic_shell = active.shell

    def launch(command, **kwargs):
        if command.startswith("docker exec -d"):
            active.effects.append("listener")
            return b""
        return basic_shell(command, **kwargs)

    def observe():
        checkpoint = active.read()["active_job"]
        assert checkpoint["run_id"] == RUN and checkpoint["job_id"] == JOB
        assert checkpoint["container_id"] == CID and checkpoint["processes"] == PROCESSES
        assert checkpoint["window"]["status"] == "in_progress"

    monkeypatch.setattr(active, "shell", launch)
    monkeypatch.setattr(item, "collect_result", observe)
    item.activate_and_verify()
    assert active.effects == ["install_hook", "listener"]


def test_extra_verification_attempt_is_detected_even_if_only_one_record_passed(active):
    active.complete()
    active.material["attempts"] = 2
    with pytest.raises(RuntimeError, match="success evidence mismatch"):
        operator.main()
    assert active.read()["status"] == "failed"
    assert active.effects == ["finish", "remove_helper"]
