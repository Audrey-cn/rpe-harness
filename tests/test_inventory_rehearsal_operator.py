"""Exercise cleanup after GitHub accepts a mutation and its reply is lost."""

import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/inventory_rehearsal.py"
spec = importlib.util.spec_from_file_location("inventory_rehearsal", SCRIPT)
operator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(operator)


@pytest.mark.parametrize("pages", [
    [[{"id": 1}], [{"id": 2, "body": "line one\nline two"}]],
    [{"runners": [{"id": 1}]}, {"runners": []}],
    [[]],
])
def test_paginated_reads_keep_one_document_per_page(monkeypatch, pages):
    def gh(path, *args):
        assert path == "/sample" and args == ("--paginate", "--jq", "tojson")
        return b"".join(json.dumps(page).encode() + b"\n" for page in pages)

    monkeypatch.setattr(operator, "gh", gh)
    assert operator.pages("/sample") == pages


def test_paginated_read_rejects_missing_or_truncated_data(monkeypatch):
    monkeypatch.setattr(operator, "gh", lambda *args: b"")
    with pytest.raises(RuntimeError, match="no pagination data"):
        operator.pages("/sample")
    monkeypatch.setattr(operator, "gh", lambda *args: b'[]\n{"runners":')
    with pytest.raises(json.JSONDecodeError):
        operator.pages("/sample")


@pytest.fixture
def rehearsal(tmp_path, monkeypatch):
    now = [0.0]

    def advance(seconds):
        now[0] += seconds

    monkeypatch.setattr(operator, "time", SimpleNamespace(
        monotonic=lambda: now[0], time=lambda: now[0], sleep=advance))
    return operator.Rehearsal(None, "/tmp/session", "cancel", "a" * 40, tmp_path)


def workflow(run_id, title, sha):
    return {"id": run_id, "display_title": title, "head_sha": sha, "run_attempt": 1,
            "event": "workflow_dispatch", "path": operator.WORKFLOW_PATH, "head_branch": "main",
            "status": "queued"}


def test_lost_dispatch_reply_finds_late_run_after_main_moves_and_waits(rehearsal, monkeypatch):
    item = rehearsal
    item.dispatch_attempted = True
    own = workflow(12, item.title, "b" * 40)
    foreign = workflow(13, "Inventory rehearsal another-instance", item.target)
    listings = []
    cancellations = []
    after_cancel = []

    def get(path):
        if path.startswith(f"/actions/workflows/{operator.WORKFLOW}/runs?"):
            listings.append(path)
            return {"workflow_runs": [foreign] if len(listings) == 1 else [foreign, own]}
        assert path == "/actions/runs/12"
        if not cancellations:
            return own
        status = "in_progress" if not after_cancel else "completed"
        after_cancel.append(status)
        return dict(own, status=status)

    def gh(path, *args):
        assert args == ("--method", "POST")
        cancellations.append(path)
        return b""

    monkeypatch.setattr(operator, "get", get)
    monkeypatch.setattr(operator, "gh", gh)
    item.stop_workflow()
    assert cancellations == ["/actions/runs/12/cancel"]
    assert after_cancel == ["in_progress", "completed"]


def test_known_id_with_another_run_title_is_never_cancelled(rehearsal, monkeypatch):
    item = rehearsal
    item.run_id = 13
    item.dispatch_attempted = True
    foreign = workflow(13, "Inventory rehearsal another-instance", item.target)
    monkeypatch.setattr(operator, "get", lambda path: foreign)
    monkeypatch.setattr(operator, "gh", lambda *args: pytest.fail(f"unexpected mutation: {args}"))
    with pytest.raises(RuntimeError):
        item.stop_workflow()


def test_late_registration_is_deleted_by_its_own_id(rehearsal, monkeypatch):
    item = rehearsal
    item.registration_attempted = True
    own = {"id": 42, "name": item.name, "busy": False, "status": "offline",
           "labels": [{"name": operator.LABEL, "type": "custom"}]}
    foreign = dict(own, id=43, name="other-rehearsal")
    observations = []
    deletions = []

    def runners():
        rows = [foreign]
        if len(observations) >= 2 and not deletions:
            rows.append(own)
        observations.append([r["id"] for r in rows])
        return rows

    def gh(path, *args):
        assert args == ("--method", "DELETE")
        deletions.append(path)
        return b""

    monkeypatch.setattr(operator, "runners", runners)
    monkeypatch.setattr(operator, "gh", gh)
    item.remove_runner()
    assert deletions == ["/actions/runners/42"]
    assert observations[-1] == [43]
    assert item.record["runner_cleanup"]["owned_remaining"] == 0


def test_matching_name_with_another_label_is_never_deleted(rehearsal, monkeypatch):
    item = rehearsal
    item.registration_attempted = True
    foreign = {"id": 43, "name": item.name, "busy": False, "status": "offline",
               "labels": [{"name": "another-label", "type": "custom"}]}
    monkeypatch.setattr(operator, "runners", lambda: [foreign])
    monkeypatch.setattr(operator, "gh", lambda *args: pytest.fail(f"unexpected mutation: {args}"))
    with pytest.raises(RuntimeError):
        item.remove_runner()


def test_dispatch_waits_for_run_name_before_starting_listener(rehearsal, monkeypatch):
    rehearsal.run_id = 42
    early = workflow(42, "Inventory Rehearsal (No Publish)", rehearsal.target)
    resolved = workflow(42, rehearsal.title, rehearsal.target)
    responses = iter([early, resolved])
    monkeypatch.setattr(operator, "get", lambda path: next(responses))
    assert rehearsal.workflow_run() == resolved
    assert rehearsal.record["pending_run_identity"]["display_title"] == early["display_title"]


@pytest.mark.parametrize("known_id", [None, "c" * 64], ids=["partial-start", "pinned-container"])
def test_container_is_reclaimed_if_github_unavailable_during_deregistration(rehearsal, monkeypatch, known_id):
    rehearsal.start_attempted = rehearsal.registration_attempted = True
    rehearsal.runner_id = 12
    rehearsal.record["job"] = {"id": 42}
    if known_id:
        rehearsal.record["container"] = {"id": known_id}
    events = []

    def registration_list():
        events.append("github")
        if len(events) == 1:
            raise RuntimeError("GitHub unavailable")
        return []

    def finish_container(command, timeout):
        events.append("docker")
        if known_id:
            assert f"RPE_INVENTORY_EXPECTED_CONTAINER_ID={known_id} " in command
        else:
            assert "RPE_INVENTORY_EXPECTED_CONTAINER_ID=" not in command
        return json.dumps({"id": known_id, "containers_remaining": 0}).encode()

    monkeypatch.setattr(operator, "runners", registration_list)
    rehearsal.host = SimpleNamespace(shell=finish_container)
    rehearsal.cleanup()
    assert events == ["github", "docker", "github", "github"]
    assert rehearsal.record["cleanup_complete"]


@pytest.mark.skipif(os.name == "nt", reason="the WSL helper runs on Linux")
def test_wsl_finish_rejects_replaced_reservation_before_docker_or_journal_changes(tmp_path, monkeypatch):
    script = SCRIPT.with_name("inventory_rehearsal_wsl.sh")
    source = script.read_text().split("<<'PY'\n", 1)[1].removesuffix("PY\n")
    helper = {"__name__": "wsl_helper"}
    exec(compile(source, str(script), "exec"), helper)
    root = tmp_path / "reservations"
    root.mkdir(mode=0o700)
    name = "rpe-inventory-rehearsal-test"
    journal = root / (name + ".json")
    original = json.dumps({"id": "a" * 64, "name": name, "daemon": "local", "owner": "replacement"}).encode()
    journal.write_bytes(original)
    helper["ROOT"] = root
    helper["docker"] = lambda *args: pytest.fail(f"unexpected Docker call: {args}")
    monkeypatch.setenv("RPE_INVENTORY_EXPECTED_CONTAINER_ID", "b" * 64)
    monkeypatch.setattr(sys, "argv", [str(script), "finish", name])
    old_umask = os.umask(0o077)
    try:
        with pytest.raises(ValueError, match="expected container ID"):
            helper["main"]()
    finally:
        os.umask(old_umask)
    assert list(root.iterdir()) == [journal]
    assert journal.read_bytes() == original
