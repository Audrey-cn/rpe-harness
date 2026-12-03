"""Offline replay of the published evidence from GitHub Actions run 47036998682."""

import hashlib
import json
from pathlib import Path

import pytest


FIXTURE = Path(__file__).parent / "fixtures/inventory_rehearsal/delayed_receipt.json"
# Pinned after deriving this public subset from the raw receipts and independent witnesses.
ORIGINAL = "42d5434c70f8a686b3899aba7d105f3b63450beae72914b260e9c7ad308126a3"
PENDING_LOG = "completed job log is not available yet"


@pytest.fixture
def trial():
    return json.loads(FIXTURE.read_bytes())


def verify(trial, expected_fingerprint=ORIGINAL):
    pending, accepted, replay = (trial["receipts"][k] for k in ("pending", "accepted", "replay"))
    source = trial["source_sha256"]
    assert pending["status"] == "failed" and pending["error"] == PENDING_LOG
    assert pending["log_sha256"] is None and pending["verified_check_sha256"] is None
    assert accepted["status"] == "passed" and accepted["error"] is None
    assert trial["reconciliation"]["prior_status"] == pending["status"]
    assert trial["reconciliation"]["prior_error"] == pending["error"]
    assert source["pending"] != source["accepted"] == source["replay"], (
        "terminal receipt bytes changed"
    )
    assert accepted == replay, "terminal receipt content changed"
    changed = {key for key in pending if pending[key] != accepted[key]}
    assert changed == {"status", "error", "log_sha256", "verified_check_sha256"}, (
        "original material changed"
    )
    assert trial["dispatch"] == {
        "matching_github_run_ids": [accepted["run_id"]],
        "run_attempt": 1,
        "submission_intents": 1,
    }
    assert accepted["verification_steps"] == ["success"] and accepted["attempt"] == 1
    observed = trial["observed_check"]
    assert (
        accepted["check_records"]
        == accepted["check_attempts"]
        == observed["records"]
        == observed["attempts"]
        == 1
    )
    assert observed["sha256"] == accepted["check_sha256"] == accepted["verified_check_sha256"]
    assert accepted["cleanup_complete"] and accepted["container_events"] == [
        "create",
        "start",
        "die",
        "destroy",
    ]
    assert (
        accepted["remaining_containers"]
        == accepted["remaining_runners"]
        == accepted["uploaded_artifacts"]
        == 0
    )
    assert accepted["release_changed"] is False

    official = trial["official"]
    assert (official["run_id"], official["job_id"]) == (accepted["run_id"], accepted["job_id"])
    assert (
        official["preflight_status"] == "ready"
        and official["status"] == "passed"
        and official["gate_passed"]
    )
    assert (
        official["verified_items"] == 3
        and official["latest_review_passed"] == official["latest_review_total"] == 27
    )
    assert official["release_approval"] is False
    assert accepted["log_sha256"] == official["archive_sha256"]
    assert trial["forwarded_log"] == {
        "sha256": official["archive_sha256"],
        "phase": "reconcile",
        "resource_id": accepted["run_id"],
        "endpoint": "runs",
        "exit": 0,
    }
    calls = trial["calls"]
    assert all(
        calls["original"][event] == 1
        for event in ("dispatch", "listener_start", "finish_transaction")
    )
    assert set(calls["reconcile"]) == {"absent_container_read", "gh_read", "log_forwarded"}, (
        "recovery side effects"
    )
    assert calls["reconcile"]["log_forwarded"] == 1 and not calls["replay"], (
        "terminal replay made external calls"
    )

    first, second, third = (trial["process"][k] for k in ("original", "reconcile", "replay"))
    assert (first["exit_code"], second["exit_code"], third["exit_code"]) == (1, 0, 0)
    assert (
        first["end_ns"]
        <= trial["gate_open_ns"]
        <= second["start_ns"]
        < second["end_ns"]
        <= third["start_ns"]
        < third["end_ns"]
    )
    measured = {
        "release_to_exit": (second["end_ns"] - trial["gate_open_ns"]) / 1e9,
        "reconcile": (second["end_ns"] - second["start_ns"]) / 1e9,
        "terminal_replay": (third["end_ns"] - third["start_ns"]) / 1e9,
    }
    assert trial["elapsed_seconds"] == {
        key: round(seconds, 6) for key, seconds in measured.items()
    }, "duration mismatch"
    assert 0 < trial["reconciliation"]["elapsed_seconds"] <= measured["reconcile"]
    canonical = json.dumps(trial, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(canonical).hexdigest() == expected_fingerprint, (
        "original evidence fingerprint changed"
    )


def test_real_pending_accepted_and_replayed_receipts(trial):
    verify(trial)


def test_rehashed_log_is_not_the_original(trial):
    substitute = "0" * 64
    for phase in ("accepted", "replay"):
        trial["receipts"][phase]["log_sha256"] = substitute
    trial["official"]["archive_sha256"] = trial["forwarded_log"]["sha256"] = substitute
    with pytest.raises(AssertionError, match="original evidence fingerprint changed"):
        verify(trial)


def test_repeated_cleanup_during_reconciliation_is_rejected(trial):
    trial["calls"]["reconcile"]["finish_transaction"] = 1
    with pytest.raises(AssertionError, match="recovery side effects"):
        verify(trial)


def test_replay_receipt_with_different_bytes_is_rejected(trial):
    trial["source_sha256"]["replay"] = "0" * 64
    with pytest.raises(AssertionError, match="terminal receipt bytes changed"):
        verify(trial)


def test_extra_read_after_terminal_state_is_rejected(trial):
    trial["calls"]["replay"]["gh_read"] = 1
    with pytest.raises(AssertionError, match="terminal replay made external calls"):
        verify(trial)


def test_changed_resume_duration_is_rejected(trial):
    trial["elapsed_seconds"]["reconcile"] += 0.001
    with pytest.raises(AssertionError, match="duration mismatch"):
        verify(trial)
