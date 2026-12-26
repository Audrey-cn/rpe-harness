"""Offline replay of synthetic receipts for both terminal recovery cut points."""
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess

import pytest

from inventory_checkout_timing import timings, validate_binding


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/inventory_rehearsal/terminal"
FINGERPRINT = {
    "check-written": "5f6979c7e88482eb1fe7b9f920985fdaec62647d0bdb4fb87f1a5678dedeb12a",
    "cleanup-reply": "9939d7927b0ec2202de29a772c2ff726f9cf9c7744033b394d7070f389d93e7c",
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("saved-evidence replay attempted a network operation or subprocess")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)


@pytest.fixture(params=tuple(FINGERPRINT))
def trial(request):
    return request.param, json.loads((FIXTURES / (request.param + ".json")).read_bytes())


def checkpoint(record):
    """Read the frozen checkpoint contract without loading the retired runner."""
    result, = record["material_after"]["records"]
    assert re.fullmatch(r"[a-f0-9]{64}", result["sha256"])
    assert result["gate_passed"] is True
    assert result["checkpoint_sha256"] == record["material_before"]["checkpoint_sha256"]
    keys = ("case", "runner_instance", "target", "container", "runner", "dispatch_intent", "dispatch_evidence",
            "run_id", "run", "job", "material_before", "material_after", "uploaded_artifacts", "log",
            "node_warning_annotations", "release_before")
    return {"run_id": record["run_id"], "job_id": record["job"]["id"], "runner_id": record["runner"]["id"],
            "container_id": record["container"]["id"], "check_record_sha256": result["sha256"],
            "evidence_sha256": digest({k: record[k] for k in keys})}


def replay(scene, data):
    rec, witness, checkout, transport = (data[k] for k in ("receipt", "witness", "checkout", "transport"))
    identity = validate_binding(rec, transport)
    assert all(checkout[k] == witness[k] == value for k, value in identity.items())
    assert checkout["tree"] == transport["tree"] and checkout["action"] == transport["action"]
    assert all(row in checkout["markers"] for row in transport["runner_log_markers"])
    stages = timings(checkout["markers"], transport)
    assert all(checkout[k] == value for k, value in stages.items()), "checkout phase timing changed"
    assert rec["verified_result"] == checkpoint(rec), "verified evidence changed"
    assert rec["verified_result"]["check_record_sha256"] == rec["recovery"]["check_record_sha256"]
    assert rec["verified_result"]["check_record_sha256"] == witness["check_record_sha256"]
    assert rec["status"] == "passed" and rec["run"]["head_sha"] == witness["target"]
    assert rec["run"]["run_attempt"] == rec["dispatch_intent"]["attempt"] == 1
    assert rec["dispatch_evidence"] == dict(run_attempt=1, matching_github_run_ids=[witness["run_id"]],
                                            submission_intents=1)
    assert rec["material_before"]["check_records"] == rec["material_before"]["attempts"] == 0
    assert rec["material_after"]["check_records"] == rec["material_after"]["attempts"] == 1
    assert [s["conclusion"] for s in rec["job"]["steps"] if s["name"] == "Verify inventory"] == ["success"]
    assert rec["cleanup_receipt_sha256"] == witness["cleanup_receipt_sha256"] == digest(rec["cleanup"])
    assert rec["cleanup"]["id"] == witness["container_id"]
    assert rec["cleanup"]["actions"] == ["create", "start", "die", "destroy"]
    assert rec["cleanup"]["remaining"] == rec["runner_cleanup"]["owned_remaining"] == rec["uploaded_artifacts"] == 0
    assert rec["release_before"] == rec["release_after"] and not any(s["release_approval"] for s in rec["log"]["summaries"])
    assert not witness["cleanup_acknowledged_before_cut"]
    assert rec["recovery"]["checkpoint"] == witness["cut_fields"][-1]
    assert witness["cut_fields"] == (["active_job"] if scene == "check-written" else ["active_job", "verified_result"])
    cleanup_phase = "resume" if scene == "check-written" else "original"
    assert witness["actions"] == [["original", "dispatch"], ["original", "listener_start"],
                                  [cleanup_phase, "finish_transaction"]], "duplicated or misplaced action"
    launch, receipt, exit_time = witness["resume_ns"]
    assert launch <= receipt <= exit_time and (receipt-launch)/1e9 == witness["receipt_seconds"]
    assert (exit_time-launch)/1e9 == witness["exit_seconds"]
    assert digest(data) == FINGERPRINT[scene], "archived evidence fingerprint changed"


def test_accepted_receipt_and_checkout(trial):
    replay(*trial)


def test_changed_verification_digest_is_rejected(trial):
    scene, data = trial
    data["receipt"]["material_after"]["records"][0]["sha256"] = "0" * 64
    with pytest.raises(AssertionError, match="verified evidence changed"):
        replay(scene, data)


def test_changed_checkout_phase_is_rejected(trial):
    scene, data = trial
    data["checkout"]["stages_seconds"]["git_fetch_and_ref_check"] += 0.001
    with pytest.raises(AssertionError, match="checkout phase timing changed"):
        replay(scene, data)


def test_rehashed_receipt_cannot_replace_original(trial):
    scene, data = trial
    rec = data["receipt"]
    rec["log"]["log_sha256"] = "0" * 64
    rec["verified_result"] = checkpoint(rec)
    with pytest.raises(AssertionError, match="archived evidence fingerprint changed"):
        replay(scene, data)


def test_recomputed_timing_cannot_replace_original(trial):
    scene, data = trial
    checkout = data["checkout"]
    marker = checkout["markers"][-1]
    assert marker[0] == "preflight"
    stamp = datetime.fromisoformat(marker[1].replace("Z", "+00:00")) + timedelta(milliseconds=1)
    marker[1] = stamp.isoformat().replace("+00:00", "Z")
    checkout.update(timings(checkout["markers"], data["transport"]))
    with pytest.raises(AssertionError, match="archived evidence fingerprint changed"):
        replay(scene, data)


def test_duplicate_cleanup_is_rejected(trial):
    scene, data = trial
    data["witness"]["actions"].append(["resume", "finish_transaction"])
    with pytest.raises(AssertionError, match="duplicated or misplaced action"):
        replay(scene, data)
