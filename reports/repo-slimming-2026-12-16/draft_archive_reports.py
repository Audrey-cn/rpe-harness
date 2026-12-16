"""Superseded draft migration planner for reports/ slimming (D6b-05, Q6).

D6b-05 was executed on 2026-12-16 using the reviewed keep/move manifest and
archive branch described in ../ARCHIVE_INDEX.md and MIGRATION.md. This file is
kept as the original draft only: its reference scan is incomplete (it misses
directory-prefix references and report-internal links), so do not run its
emitted git commands as-is, and do not delete, move, stage, commit, or rewrite
Git state with it.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]

FIXED_KEEP_PREFIXES = (
    "reports/release-2.4.1/",
    "reports/release-2.4.0/",
    "reports/release-approval-2.4.0/",
    "reports/v1.18.0/c3-multimodel-comparison/",
    "reports/v2.3.2/long-horizon-benchmark/",
    "reports/v2.1.0/soak/",
    "reports/direction-review-2026-12-16/",
    "reports/repo-slimming-2026-12-16/",
)
FIXED_KEEP_FILES = {"reports/EVIDENCE_POLICY.md"}
REFERENCE_ROOTS = (
    "README.md", "README.zh-CN.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md",
    "docs", "tests", "scripts", "src", "integrations", "examples", ".github",
)
TEXT_SUFFIXES = (".md", ".py", ".mjs", ".yml", ".yaml", ".json", ".txt", ".sh")
REPORTS_PATH = re.compile(r"reports/[^\s)\"`<>]+")


def tracked_reports() -> list[str]:
    raw = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z", "reports"], text=True
    )
    return sorted(path for path in raw.split("\0") if path)


def referenced_paths() -> set[str]:
    chunks: list[str] = []
    for name in REFERENCE_ROOTS:
        path = ROOT / name
        if path.is_file():
            chunks.append(path.read_text(encoding="utf-8", errors="ignore"))
        elif path.is_dir():
            for child in path.rglob("*"):
                if child.is_file() and child.suffix in TEXT_SUFFIXES:
                    try:
                        chunks.append(child.read_text(encoding="utf-8", errors="ignore"))
                    except OSError:
                        pass
    refs: set[str] = set()
    for chunk in chunks:
        for match in REPORTS_PATH.findall(chunk):
            cleaned = match.rstrip(".,;:)]`\"'。，；：）")
            if cleaned.startswith("reports/"):
                refs.add(cleaned)
    return refs


def build_plan() -> dict:
    files = tracked_reports()
    refs = referenced_paths()
    keep: set[str] = set()
    for path in files:
        if path in FIXED_KEEP_FILES or path in refs:
            keep.add(path)
        elif any(path.startswith(prefix) for prefix in FIXED_KEEP_PREFIXES):
            keep.add(path)
    move = [path for path in files if path not in keep]
    keep_sorted = sorted(keep)

    def size(path: str) -> int:
        full = ROOT / path
        return full.stat().st_size if full.exists() else 0

    return {
        "generated_at": "draft",
        "status": "DRAFT ONLY - no files were changed",
        "counts": {
            "tracked_reports": len(files),
            "keep": len(keep_sorted),
            "move": len(move),
            "keep_bytes": sum(size(p) for p in keep_sorted),
            "move_bytes": sum(size(p) for p in move),
            "tracked_wheels_in_move": sum(1 for p in move if p.endswith(".whl")),
            "log_files_in_move": sum(1 for p in move if p.endswith(".log")),
            "xml_files_in_move": sum(1 for p in move if p.endswith(".xml")),
            "json_over_500kb_in_move": sum(
                1 for p in move if p.endswith(".json") and size(p) > 500 * 1024
            ),
        },
        "keep": keep_sorted,
        "move": move,
        "references_outside_keep": sorted(
            ref for ref in refs
            if ref.startswith("reports/") and any(
                ref == p or p.startswith(ref.rstrip("/") + "/") for p in files
            ) and ref not in keep
        ),
    }


def emit_commands(plan: dict) -> str:
    archive_branch = "archive/reports-2026-12"
    move_paths = plan["move"]
    lines = [
        "# DRAFT command template for Q6 - review before running; nothing here was executed.",
        f"# Archive branch: {archive_branch} (keep complete reports/ tree before slimming)",
        "git checkout --orphan " + archive_branch,
        "git add reports",
        'git commit -m "chore(reports): archive historical reports before slimming"',
        "git checkout main",
        "# Remove moved paths from main index/worktree in a reviewed commit:",
    ]
    for start in range(0, len(move_paths), 200):
        batch = move_paths[start:start + 200]
        lines.append("git rm -r --cached -- " + " ".join(f'"{p}"' for p in batch))
    lines += [
        "# Update .gitignore for wheel/log/XML/large-JSON relapses, add reports/ARCHIVE_INDEX.md,",
        "# then verify:",
        "#   python reports/release-2.4.1/verify_controlled.py",
        "#   pytest -p no:cacheprovider -q tests/test_docs_consistency.py tests/test_evidence_append_only.py",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-out", type=Path, help="write plan JSON here (read-only planner)")
    parser.add_argument("--emit-commands", action="store_true", help="print draft git commands")
    args = parser.parse_args()
    plan = build_plan()
    if args.plan_out:
        args.plan_out.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.emit_commands:
        print(emit_commands(plan))
    else:
        print(json.dumps(plan["counts"], ensure_ascii=False, indent=2))
        print("DRAFT ONLY: no files changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
