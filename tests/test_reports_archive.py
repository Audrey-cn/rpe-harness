"""D6b-05: reports archive budget, index and archive-branch integrity gates."""
from __future__ import annotations

from hashlib import sha256
import io
import re
import subprocess
import tarfile
import tomllib
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_BRANCH = "archive/reports-2026-12"
ARCHIVE_INDEX = ROOT / "reports" / "ARCHIVE_INDEX.md"
ALLOWED_LOGS = {
    "reports/release-2.4.0/main-strict.log",
    "reports/release-2.4.1/before.log",
    "reports/release-2.4.1/focused.log",
    "reports/release-2.4.1/pid-focused.log",
    "reports/release-2.4.1/published/dsh.log",
    "reports/release-2.4.1/published/twine-actual.log",
    "reports/release-2.4.1/rebuild.log",
}
FIXED_KEEP_PREFIXES = (
    "reports/release-2.4.1/",
    "reports/release-2.4.0/",
    "reports/release-approval-2.4.0/",
    "reports/v1.18.0/c3-multimodel-comparison/",
    "reports/v2.3.2/long-horizon-benchmark/",
    "reports/v2.1.0/soak/",
    "reports/direction-review-2026-12-16/",
    "reports/repo-slimming-2026-12-16/",
    "reports/preregistration-2026-12-16/",
    "reports/engineering-stress-2026-12-12/",
    "reports/uaek-joint-acceptance/prospective-engineering-20/",
)
LARGE_JSON_PATHS = (
    "reports/v1.2.0/evidence/hermes-repeated-comparison.json",
    "reports/v1.4.0/evidence/tests-summary.json",
    "reports/v1.6.0/evidence/observer-facts.json",
    "reports/v1.7.0/evidence/comparison/final-formal-final.json",
    "reports/v1.7.0/evidence/comparison/final-production-before-maintenance.json",
)
ENTRY = re.compile(r"^([0-9a-f]{64})  (reports/\S.*)$")


def _tracked_reports() -> list[str]:
    raw = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "-z", "reports"])
    return sorted(path for path in raw.decode("utf-8").split("\0") if path)


def _index_entries() -> dict[str, str]:
    text = ARCHIVE_INDEX.read_text(encoding="utf-8")
    entries: dict[str, str] = {}
    inside = False
    for line in text.splitlines():
        if line == "```text":
            inside = True
            continue
        if inside and line == "```":
            break
        if inside:
            match = ENTRY.match(line)
            assert match, f"malformed archive index entry: {line!r}"
            digest, path = match.groups()
            assert path not in entries, path
            entries[path] = digest
    return entries


def test_reports_budget_blocks_relapse():
    files = _tracked_reports()
    assert len(files) < 200, f"tracked reports files: {len(files)}"
    for path in files:
        full = ROOT / path
        assert full.is_file(), f"tracked report missing from worktree: {path}"
        assert full.stat().st_size <= 500 * 1024, f"tracked report over 500 KB: {path}"
        assert not path.endswith((".whl", ".xml")), f"binary/legacy report tracked: {path}"
        if path.endswith(".log"):
            assert path in ALLOWED_LOGS, f"log tracked outside release evidence: {path}"
    for required in (
        "reports/EVIDENCE_POLICY.md",
        "reports/ARCHIVE_INDEX.md",
        "reports/release-2.4.1/evidence.controlled.sha256",
        "reports/v1.18.0/c3-multimodel-comparison/correction.json",
        "reports/v2.3.2/long-horizon-benchmark/correction.json",
    ):
        assert required in files
    for prefix in FIXED_KEEP_PREFIXES:
        assert any(path.startswith(prefix) for path in files), prefix


def test_gitignore_blocks_reports_and_dist_relapse():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    patterns = ("reports/**/*.whl", "reports/**/*.log", "reports/**/*.xml", "dist/")
    for pattern in patterns + LARGE_JSON_PATHS:
        assert pattern in lines, pattern
    for sample in ("reports/new.whl", "reports/nested/new.log", "reports/old.xml"):
        ignored = subprocess.run(
            ["git", "-C", str(ROOT), "check-ignore", "-q", "--no-index", sample],
            check=False,
        )
        assert ignored.returncode == 0, sample
    tracked_ignored = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-ci", "--exclude-standard", "reports"]
    ).decode("utf-8").splitlines()
    assert set(tracked_ignored) == ALLOWED_LOGS


def test_sdist_excludes_reports():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    sdist = config["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert sdist["exclude"] == ["/reports"]


def test_archive_index_maps_every_migrated_path():
    text = ARCHIVE_INDEX.read_text(encoding="utf-8")
    assert ARCHIVE_BRANCH in text
    assert "`rpe-2.5-integration` @ `4ad679396" in text
    entries = _index_entries()
    assert len(entries) > 1000
    assert not (set(entries) & set(_tracked_reports()))
    assert "reports/ARCHIVE_INDEX.md" not in entries
    assert ARCHIVE_INDEX.stat().st_size <= 500 * 1024


def test_archive_branch_is_byte_identical_when_available():
    probe = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", "-q",
         f"refs/heads/{ARCHIVE_BRANCH}"],
        capture_output=True, check=False,
    )
    if probe.returncode != 0:
        pytest.skip("archive branch is local-only and not fetched in this checkout")
    lineage = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-list", "--parents", "-n", "1", ARCHIVE_BRANCH],
        text=True,
    ).split()
    assert len(lineage) == 1, "archive branch must be an orphan commit"
    root_files = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-tree", "--name-only", ARCHIVE_BRANCH], text=True
    ).splitlines()
    assert root_files == [".gitattributes", "reports"]
    entries = _index_entries()
    raw = subprocess.check_output(
        ["git", "-C", str(ROOT), "archive", "--format=tar", ARCHIVE_BRANCH, "reports"]
    )
    seen = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive.getmembers():
            if member.isfile():
                stream = archive.extractfile(member)
                assert stream is not None
                seen[member.name] = sha256(stream.read()).hexdigest()
    assert set(entries) <= set(seen)
    for path, expected in entries.items():
        assert seen[path] == expected, path


def test_tracked_markdown_links_into_reports_resolve():
    raw = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "-z", "--", "*.md"])
    link = re.compile(r'!?\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)')
    for page in raw.decode("utf-8").split("\0"):
        if not page or page.startswith("reports/"):
            continue
        markdown = (ROOT / page).read_text(encoding="utf-8")
        for target in link.findall(markdown):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            clean = unquote(target.partition("#")[0])
            if not clean:
                continue
            resolved = ((ROOT / page).parent / clean).resolve()
            try:
                relative = resolved.relative_to(ROOT).as_posix()
            except ValueError:
                continue
            if relative.startswith("reports/"):
                assert resolved.exists(), f"{page}: missing link target {target}"
