"""D7b acceptance: product surface grouping, compatibility policy, version mirrors
and release traceability (including an upgrade/snapshot/rollback drill)."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import tomllib
from pathlib import Path

from rpe_harness import __version__, cli
from rpe_harness.maintenance import doctor_database
from rpe_harness.runtime import HarnessRuntime
from rpe_harness.server import create_server
from rpe_harness.storage import STATE_SCHEMA_VERSION, RunStore

ROOT = Path(__file__).resolve().parents[1]
HELP_SNAPSHOT = ROOT / "tests/fixtures/cli_help_snapshot.txt"
ANSI = re.compile(r"\x1b\[[0-9;]*m")

# The 20 top-level commands at the 2.6 direction-review baseline; none may be
# removed. doctor and snapshot were added afterwards by D4.
REVIEW_BASELINE_COMMANDS = {
    "assets", "benchmark", "capabilities", "context", "events", "evolution",
    "hermes", "host", "inbox", "intent", "mcp", "preview", "recover", "review",
    "route", "run", "runs", "serve", "skills", "source",
}


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _help_output(*args: str) -> str:
    env = {**os.environ, "COLUMNS": "80", "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(
        [sys.executable, "-m", "rpe_harness", *args],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert result.returncode == 0, result.stderr
    text = ANSI.sub("", result.stdout).replace("\r\n", "\n")
    return "\n".join(line.rstrip() for line in text.splitlines()) + "\n"


def _registered_commands() -> tuple[set[str], set[str]]:
    parser = cli.build_parser()
    action = next(item for item in parser._actions
                  if isinstance(item, argparse._SubParsersAction))
    return set(action.choices), {item.dest for item in action._choices_actions}


def _help_section(text: str, heading: str, next_heading: str | None) -> set[str]:
    body = text.split(f"  {heading}:\n", 1)[1]
    if next_heading is not None:
        body = body.split(f"\n  {next_heading}:\n", 1)[0]
    else:
        body = body.split("\n\n", 1)[0]
    return set(re.findall(r"^    ([a-z][a-z-]*)\s", body, flags=re.M))


def test_cli_help_groups_stable_and_experimental_commands_snapshot():
    help_text = _help_output("--help")
    assert help_text == HELP_SNAPSHOT.read_text(encoding="utf-8")

    stable = _help_section(help_text, "stable commands", "experimental commands")
    experimental = _help_section(help_text, "experimental commands", None)
    assert stable == set(cli.STABLE_COMMANDS) == {
        "capabilities", "doctor", "host", "inbox", "mcp", "snapshot",
    }
    assert experimental == set(cli.EXPERIMENTAL_COMMANDS)
    assert not cli.STABLE_COMMANDS & cli.EXPERIMENTAL_COMMANDS

    registered, listed = _registered_commands()
    assert registered == listed
    assert cli.STABLE_COMMANDS | cli.EXPERIMENTAL_COMMANDS == registered
    assert REVIEW_BASELINE_COMMANDS <= registered
    assert "doctor" in registered and "snapshot" in registered


def test_legacy_json_serve_surface_is_marked_and_write_default_denied(tmp_path):
    runtime = HarnessRuntime(db_path=tmp_path / "runs.sqlite")
    server = create_server(runtime, port=0, request_timeout=1)

    def request(method, path, payload=None):
        connection = http.client.HTTPConnection(*address, timeout=3)
        body = json.dumps(payload) if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        data = json.loads(response.read())
        result = response.status, {key.lower(): value for key, value in response.getheaders()}, data
        connection.close()
        return result

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = server.server_address
    try:
        status, headers, _ = request("GET", "/health")
        assert status == 200
        assert headers["x-rpe-surface"] == "legacy"
        status, headers, _ = request("POST", "/route", {"task_type": "data.processing", "goal": "dedupe"})
        assert status == 200
        assert headers["x-rpe-surface"] == "legacy"
        for path in ("/run", "/events", "/reload", "/skills/state"):
            status, headers, body = request("POST", path, {"event_id": "x"})
            assert status == 403, (path, status, body)
            assert "disabled" in body["error"].lower()
            assert headers["x-rpe-surface"] == "legacy"
        assert runtime.router.skills["builtin/csv-deduplicate"].enabled is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    help_text = _help_output("--help")
    assert "legacy loopback JSON HTTP service" in help_text
    assert "serve" in cli.EXPERIMENTAL_COMMANDS


def test_compatibility_policy_covers_versioned_surfaces_and_freeze():
    doc = _read("docs/compatibility.md")
    for needle in (
        "rpe.host/v1", "rpe.proposal/v1", "rpe.confirmation/v1", "rpe.contract/v1",
        "contract_version", "user_version", "state_schema_too_new",
        "rpe_capabilities", "rpe_start_task", "rpe_show_task", "rpe_reconcile_task",
        "2.4.0", "incompatible-approval-digest", "incompatible-database",
        "incompatible-interface", "major", "maintenance mode", "adapter boundary",
        "xlsx", "docs/state-upgrade.md", "tests/test_d4_maintenance.py", "doctor",
        "snapshot", "legacy", "X-RPE-Surface", "release-process.md", "frozen",
        "stable", "experimental", "hermes_session.py", "plugin.yaml",
    ):
        assert needle in doc, needle
    for command in sorted(cli.STABLE_COMMANDS | cli.EXPERIMENTAL_COMMANDS):
        assert f"`{command}`" in doc, command
    upgrade = _read("docs/state-upgrade.md")
    for needle in ("Upgrade procedure", "Rollback", "snapshot", "doctor", "user_version"):
        assert needle in upgrade, needle


def test_version_single_source_covers_readme_and_hermes_template():
    version = __version__
    project = tomllib.loads(_read("pyproject.toml"))
    assert project["project"]["version"] == version
    assert json.loads(_read("integrations/dsh/package.json"))["version"] == version
    for readme in ("README.md", "README.zh-CN.md"):
        text = _read(readme)
        assert f"v{version}" in text, readme
        assert f"rpe_harness-{version}-py3-none-any.whl" in text, readme
        assert f'"version": "{version}"' in text, readme
        assert (f"docs/releases/{version}.md" in text or
                f"docs/releases/{version}.zh-CN.md" in text), readme
        wheels = set(re.findall(r"rpe_harness-(\d+\.\d+\.\d+(?:rc[1-9]\d*)?)-py3-none-any\.whl", text))
        assert wheels == {version}, (readme, wheels)
    assert (ROOT / "docs/releases" / f"{version}.md").is_file()

    plugin = _read("integrations/hermes/rpe-harness/plugin.yaml")
    fields = dict(
        line.split(": ", 1) for line in plugin.splitlines()
        if line and not line.startswith(" ") and ": " in line
    )
    assert fields["name"] == "rpe-harness"
    assert fields["version"] == version
    assert fields["description"] == "Durable RPE task and host observations"
    session = _read("src/rpe_harness/integrations/hermes_session.py")
    assert "version: {__version__}" in session
    assert "description: Durable RPE task and host observations" in session
    process_doc = _read("docs/release-process.md")
    assert "pyproject.toml" in process_doc and "plugin.yaml" in process_doc


def test_release_traceability_matches_workflow_and_untracked_dist():
    doc = _read("docs/release-process.md")
    workflow = _read(".github/workflows/release.yml")
    for needle in (
        "SHA256SUMS", "(cd dist && sha256sum *.whl *.tar.gz > SHA256SUMS)",
        "sha256sum --check --strict SHA256SUMS",
        "twine check --strict dist/*.whl dist/*.tar.gz",
        "uses: ./.github/workflows/ci.yml", "attestations: true",
        "refs/tags/v", "dist/", "never tracked",
        "db60cffb6fbe48f69d8e85e884440083eb441914",
        "releases/2.4.1.md", "releases/2.4.0.md", "compatibility.md",
    ):
        assert needle in doc, needle
    for needle in (
        "uses: ./.github/workflows/ci.yml",
        "sha256sum *.whl *.tar.gz > SHA256SUMS",
        "sha256sum --check --strict SHA256SUMS",
        "twine check --strict dist/*.whl dist/*.tar.gz",
        "attestations: true",
        "refs/tags/v",
    ):
        assert needle in workflow, needle
    assert "dist/" in _read(".gitignore").splitlines()
    if (ROOT / ".git").exists():
        tracked = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "dist"],
            capture_output=True, text=True, timeout=60,
        )
        assert tracked.returncode == 0, tracked.stderr
        assert tracked.stdout.strip() == ""
    assert "release-process.md" in _read("docs/compatibility.md")


def test_upgrade_snapshot_and_rollback_drill(tmp_path, capsys):
    db = tmp_path / "legacy.sqlite"
    with sqlite3.connect(db, timeout=10) as connection:
        connection.execute("CREATE TABLE legacy_marker (id INTEGER PRIMARY KEY)")
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0

    report, code = doctor_database(db)
    assert code == 0 and report["status"] == "legacy"
    assert report["legacy"] is True and report["user_version"] == 0

    assert cli.main(["snapshot", "--db", str(db), "--out", str(tmp_path / "pre.sqlite")]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["status"] == "ok" and snapshot["user_version"] == 0
    assert snapshot["backup_method"] == "sqlite_backup_api"
    saved = tmp_path / "pre.sqlite"
    assert saved.is_file()

    RunStore(db)  # first 2.5 open migrates additively and stamps the watermark
    report, code = doctor_database(db)
    assert code == 0 and report["status"] == "ok"
    assert report["user_version"] == STATE_SCHEMA_VERSION and report["legacy"] is False

    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    db.write_bytes(saved.read_bytes())
    report, code = doctor_database(db)
    assert code == 0 and report["status"] == "legacy"
    assert report["user_version"] == 0 and report["integrity"] == "ok"

    RunStore(db)
    report, code = doctor_database(db)
    assert code == 0 and report["user_version"] == STATE_SCHEMA_VERSION
    assert report["integrity"] == "ok"
