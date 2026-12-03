"""Interrupt after the original check or after its remote cleanup transaction."""

import copy
import hashlib
import io
import json
from zipfile import ZipFile

import pytest

from test_inventory_rehearsal_inflight import active as active
from test_inventory_rehearsal_recovery import (
    CID, IMAGE, JOB, NAME, RUN, RUNNER, encode, operator, world as world,
)

FETCH_LOG = operator.public_log


@pytest.fixture
def verified(active, monkeypatch):
    active.complete()
    original = operator.Rehearsal.from_receipt(active.path)
    original.collect_result()
    active.cleanup = {"name": NAME, "id": CID, "image": IMAGE, "auto_remove": True,
                      "auto_destroy": True, "natural_exit": True, "forced_remove": False,
                      "containers_remaining": 0, "owned_after": [],
                      "docker_events": [{"action": event, "container_id": CID, **extra}
                                        for event, extra in (("create", {}), ("start", {}),
                                                             ("die", {"exit_code": 0}), ("destroy", {}))]}
    active.remote_receipt = (json.dumps(active.cleanup, sort_keys=True) + "\n").encode()
    active.listed_containers = b""
    basic = active.shell

    def shell(text, **kwargs):
        if "flock -s -w" in text:
            assert original.helper + "." + original.instance + ".json" in text
            return active.remote_receipt
        if text.startswith("docker ps -aq --no-trunc"):
            assert "id=" + CID in text
            return active.listed_containers
        return basic(text, **kwargs)

    monkeypatch.setattr(active, "shell", shell)
    return active


def test_resume_adopts_exact_deleted_container_receipt_and_replays_offline(verified):
    before = verified.read()
    original = hashlib.sha256(verified.remote_receipt).hexdigest()
    assert "container_cleanup" not in before
    operator.main()
    final = verified.read()
    assert final["verified_result"] == before["verified_result"]
    assert final["material_after"] == before["material_after"]
    assert final["container_cleanup"] == verified.cleanup
    assert final["cleanup_receipt_sha256"] == final["recovery"]["cleanup_receipt_sha256"] == original
    assert final["recovery"]["checkpoint"] == "verified_result"
    assert final["recovery"]["binding"] == "adopted_verified_result"
    assert final["recovery"]["run_id"] == RUN and final["recovery"]["job_id"] == JOB
    assert final["status"] == "passed" and final["cleanup_complete"]
    assert verified.effects == ["remove_helper"]
    verified.effects.clear()
    verified.reads.clear()
    operator.main()
    assert not verified.effects and not verified.reads


@pytest.mark.parametrize("bad", ["run", "runner", "replaced-job", "saved-material", "wrong-container",
                                 "foreign-event", "forced", "reused-name", "missing-destroy", "extra-attempt"])
def test_conflicting_terminal_evidence_preserves_resources(verified, bad):
    if bad == "run":
        verified.run_rows[0]["head_sha"] = "f" * 40
    elif bad == "runner":
        verified.assignment["runner_id"] = RUNNER + 1
    elif bad == "replaced-job":
        verified.assignment["id"] = JOB + 1
    elif bad == "saved-material":
        record = verified.read()
        record["material_after"]["records"][0]["sha256"] = "0" * 64
        verified.path.write_bytes(encode(record))
    elif bad == "extra-attempt":
        verified.assignment["run_attempt"] = 2
    elif bad == "reused-name":
        verified.listed_containers = b"f" * 64
    else:
        remote = copy.deepcopy(verified.cleanup)
        if bad == "wrong-container":
            remote["id"] = "f" * 64
        elif bad == "foreign-event":
            remote["docker_events"][-1]["container_id"] = "f" * 64
        elif bad == "forced":
            remote["forced_remove"] = True
        elif bad == "missing-destroy":
            remote["docker_events"].pop()
        verified.remote_receipt = encode(remote)
    with pytest.raises(RuntimeError):
        operator.main()
    assert verified.read()["status"] == "started" and not verified.effects


def test_reconnection_before_remote_cleanup_finishes_original_once(verified):
    verified.remote_receipt = b""
    verified.listed_containers = CID.encode()
    operator.main()
    assert verified.read()["status"] == "passed"
    assert verified.effects == ["finish", "remove_helper"]


def test_replay_after_helper_directory_removed_uses_locally_acknowledged_receipt(verified):
    operator.main()
    row = verified.read()
    original_sha = row["cleanup_receipt_sha256"]
    row["status"] = "started"  # return from remove_session lost before terminal commit
    verified.path.write_bytes(encode(row))
    verified.remote_receipt = b""
    verified.effects.clear()
    operator.main()
    assert verified.read()["status"] == "passed"
    assert verified.read()["recovery"]["cleanup_receipt_sha256"] == original_sha
    assert verified.effects == ["remove_helper"]


def test_binding_after_check_write_retains_original_record_sha(active):
    active.complete()
    operator.main()
    row = active.read()
    original = row["material_after"]["records"][0]["sha256"]
    assert row["recovery"]["check_record_sha256"] == row["verified_result"]["check_record_sha256"] == original
    assert row["material_after"]["check_records"] == row["material_after"]["attempts"] == 1


def test_changed_check_between_reconnect_and_final_capture_fails(active, monkeypatch):
    active.complete()
    capture = operator.Rehearsal.capture
    calls = []

    def replaced(self):
        material = capture(self)
        if calls:
            material["records"][0]["sha256"] = "0" * 64
        calls.append(1)
        return material

    monkeypatch.setattr(operator.Rehearsal, "capture", replaced)
    with pytest.raises(RuntimeError, match="original verification record changed"):
        operator.main()
    assert "verified_result" not in active.read()


def test_second_reconnect_cannot_replace_first_adopted_check(active):
    active.complete()
    item = operator.Rehearsal.from_receipt(active.path)
    item.reattach_active_job()
    assert active.read()["adopted_check_sha256"] == "e" * 64
    active.material["records"][0]["sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="original verification record changed"):
        operator.main()
    assert active.read()["status"] == "started" and not active.effects


def zipped_logs(names):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, 'timestamp {"release_approval": false}\n')
    return buffer.getvalue()


@pytest.mark.parametrize("reply", ["job", "later", "absent", "ambiguous", "denied"])
def test_official_completed_log_wait_has_a_deadline_and_keeps_identity(world, monkeypatch, reply):
    routes = []

    def fetch(path):
        routes.append(path)
        if reply == "denied":
            raise RuntimeError("gh: HTTP 403")
        if path == f"/actions/runs/{RUN}/logs":
            if reply == "ambiguous":
                return zipped_logs(["one.txt", "two.txt"])
            if reply == "later" and len(routes) > 2:
                return zipped_logs(["complete.txt"])
            return zipped_logs([])
        assert path == f"/actions/jobs/{JOB}/logs"
        if reply == "job":
            return b'timestamp {"release_approval": false}\n'
        raise RuntimeError("gh: HTTP 404")

    monkeypatch.setattr(operator, "gh", fetch)
    start = world.now
    if reply in ("job", "later"):
        result = FETCH_LOG(RUN, JOB)
        assert result["summaries"] == [{"release_approval": False}]
        assert result["source"] == ("job_log" if reply == "job" else "run_archive")
    else:
        with pytest.raises((RuntimeError, TimeoutError)):
            FETCH_LOG(RUN, JOB)
        if reply == "absent":
            assert world.now - start == 90
        else:
            assert len(routes) == 1


@pytest.fixture
def delayed(verified, monkeypatch):
    row = verified.read()
    for key in ("verified_result", "dispatch_evidence", "log", "collected_material_sha256"):
        del row[key]
    check = row["material_after"]["records"][0]
    check.update(status="passed", release_approval=False)
    row.update(adopted_check_sha256=check["sha256"], status="failed", error="expected one complete job log",
               cleanup_complete=True, runner_cleanup={"owned_remaining": 0, "manual_fallback": False},
               release_after=row["release_before"], container_cleanup=verified.cleanup,
               cleanup_receipt_sha256=hashlib.sha256(verified.remote_receipt).hexdigest(),
               recovery={"job_id": JOB, "run_id": RUN, "check_record_sha256": check["sha256"]})
    verified.path.write_bytes(encode(row))
    actual = operator.public_log(RUN, JOB)
    actual["summaries"][-1]["checkpoint_sha256"] = check["checkpoint_sha256"]
    monkeypatch.setattr(operator, "public_log", lambda rid, jid: actual)
    verified.delayed_log = actual
    return verified


def test_delayed_official_log_reconciles_existing_failure_without_cleanup(delayed):
    prior = delayed.read()
    operator.main()
    final = delayed.read()
    assert final["status"] == "passed"
    assert final["log_reconciliation"]["prior_error"] == prior["error"]
    for key in ("recovery", "material_after", "container_cleanup", "cleanup_receipt_sha256"):
        assert final[key] == prior[key]
    assert final["verified_result"]["check_record_sha256"] == prior["adopted_check_sha256"]
    assert not delayed.effects


def test_log_can_be_reconciled_from_original_collector_material_without_prior_resume(delayed):
    row = delayed.read()
    for key in ("active_job", "adopted_check_sha256", "recovery"):
        del row[key]
    row["collected_material_sha256"] = hashlib.sha256(json.dumps(row["material_after"], sort_keys=True).encode()).hexdigest()
    row["error"] = operator.LOG_PENDING
    delayed.path.write_bytes(encode(row))
    operator.main()
    assert delayed.read()["status"] == "passed" and not delayed.effects


@pytest.mark.parametrize("invalid", ["unavailable", "partial", "bad-approval", "wrong-pin", "wrong-cleanup",
                                     "foreign-check", "different-failure", "runner-present", "double-verify"])
def test_delayed_log_cannot_overwrite_original_failure_without_complete_proof(delayed, monkeypatch, invalid):
    row = delayed.read()
    if invalid == "unavailable":
        def unavailable(*args):
            raise TimeoutError(operator.LOG_PENDING)
        monkeypatch.setattr(operator, "public_log", unavailable)
    elif invalid == "partial":
        delayed.delayed_log["summaries"].pop()
    elif invalid == "bad-approval":
        delayed.delayed_log["summaries"][-1]["release_approval"] = True
    elif invalid == "wrong-pin":
        delayed.delayed_log["summaries"][-1]["checkpoint_sha256"] = "0" * 64
    elif invalid == "wrong-cleanup":
        row["container_cleanup"]["natural_exit"] = False
    elif invalid == "foreign-check":
        row["adopted_check_sha256"] = "f" * 64
    elif invalid == "different-failure":
        row["error"] = "success evidence mismatch"
    elif invalid == "runner-present":
        delayed.runner_rows.append({"id": RUNNER, "name": NAME})
    elif invalid == "double-verify":
        row["material_after"]["attempts"] = 2
    delayed.path.write_bytes(encode(row))
    before = delayed.path.read_bytes()
    with pytest.raises((RuntimeError, TimeoutError)):
        operator.main()
    assert delayed.path.read_bytes() == before and not delayed.effects
