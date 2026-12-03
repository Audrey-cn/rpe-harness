"""Project synthetic source receipts and independent witnesses into the public CI schema."""

from collections import Counter
import hashlib
import json
from pathlib import Path


from test_inventory_rehearsal_delayed_receipt import verify


LIVE = Path(__file__).parent / "fixtures/inventory_rehearsal/delayed_sources"
FINGERPRINT = "24ddbabd5e19585589aa0b9cf535c8eb24ab27762848cb36b81e9af6e8765d0e"
FILES = {
    "pending": "pending-receipt.json",
    "accepted": "accepted-receipt.json",
    "replay": "work/success.json",
    "supervisor": "supervisor.json",
    "calls": "coordinator-events.jsonl",
    "official": "official-while-withheld.json",
    "check": "observed-check.json",
}


def select(source, *fields):
    return {field: source[field] for field in fields}


def project_receipt(receipt):
    material = receipt["material_after"]
    (check,) = material["records"]
    return {
        "status": receipt["status"],
        "error": receipt.get("error"),
        "run_id": receipt["run_id"],
        "job_id": receipt["job"]["id"],
        "attempt": receipt["run"]["run_attempt"],
        "verification_steps": [
            s["conclusion"] for s in receipt["job"]["steps"] if s["name"] == "Verify inventory"
        ],
        "check_attempts": material["attempts"],
        "check_records": material["check_records"],
        "check_sha256": check["sha256"],
        "material_sha256": receipt["collected_material_sha256"],
        "cleanup_sha256": receipt["cleanup_receipt_sha256"],
        "cleanup_complete": receipt["cleanup_complete"],
        "container_events": [e["action"] for e in receipt["container_cleanup"]["docker_events"]],
        "remaining_containers": receipt["container_cleanup"]["containers_remaining"],
        "remaining_runners": receipt["runner_cleanup"]["owned_remaining"],
        "release_changed": receipt["release_after"] != receipt["release_before"],
        "uploaded_artifacts": receipt["uploaded_artifacts"],
        "log_sha256": receipt.get("log", {}).get("log_sha256"),
        "verified_check_sha256": receipt.get("verified_result", {}).get("check_record_sha256"),
    }


def project():
    raw = {key: (LIVE / path).read_bytes() for key, path in FILES.items()}
    digests = {key: hashlib.sha256(value).hexdigest() for key, value in raw.items()}
    assert raw["accepted"] == raw["replay"]
    receipts = {
        phase: project_receipt(json.loads(raw[phase]))
        for phase in ("pending", "accepted", "replay")
    }
    supervisor = json.loads(raw["supervisor"])
    assert (
        digests["pending"] == supervisor["pending_sha256"]
        and digests["accepted"] == supervisor["accepted_sha256"]
    )
    calls = [json.loads(line) for line in raw["calls"].splitlines()]
    counts = {
        phase: dict(Counter(e["event"] for e in calls if e["phase"] == phase))
        for phase in ("original", "reconcile", "replay")
    }
    assert sum(sum(values.values()) for values in counts.values()) == len(calls)
    (forwarded,) = [e for e in calls if e["event"] == "log_forwarded"]
    official = json.loads(raw["official"])
    prep, gate = official["summaries"]
    accepted = json.loads(raw["accepted"])
    assert accepted["log"]["summaries"] == official["summaries"]
    assert accepted["log"]["source"] == "run_archive"
    return {
        "source_sha256": digests,
        "receipts": receipts,
        "reconciliation": select(
            accepted["log_reconciliation"], "prior_status", "prior_error", "elapsed_seconds"
        ),
        "dispatch": accepted["dispatch_evidence"],
        "observed_check": select(json.loads(raw["check"]), "sha256", "attempts", "records"),
        "official": {
            **select(official, "archive_sha256", "run_id", "job_id"),
            "preflight_status": prep["status"],
            **select(
                gate,
                "status",
                "gate_passed",
                "verified_items",
                "latest_review_passed",
                "latest_review_total",
                "release_approval",
            ),
        },
        "forwarded_log": select(forwarded, "phase", "resource_id", "sha256", "exit", "endpoint"),
        "calls": counts,
        "elapsed_seconds": supervisor["elapsed_seconds"],
        "gate_open_ns": supervisor["gate_opened"]["monotonic_ns"],
        "process": {
            phase: {
                "start_ns": supervisor[phase]["launch"]["monotonic_ns"],
                "end_ns": supervisor[phase]["exit"]["monotonic_ns"],
                "exit_code": supervisor[phase]["wait_code"],
            }
            for phase in ("original", "reconcile", "replay")
        },
    }


def test_public_fixture_matches_originals_and_witnesses():
    verify(project(), expected_fingerprint=FINGERPRINT)
