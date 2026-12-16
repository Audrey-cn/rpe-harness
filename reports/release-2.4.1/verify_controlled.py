"""Verify the controlled 2.4.1 evidence manifest and optionally report local logs."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def controlled_entries(manifest: Path) -> list[tuple[str, str]]:
    entries = []
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        expected, separator, relative = line.partition("  ")
        if not separator or not relative:
            raise ValueError(f"malformed manifest line: {line!r}")
        entries.append((expected, relative))
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--require-local-logs", action="store_true",
                        help="treat missing ignored local logs as a failure")
    args = parser.parse_args()
    root = args.root.resolve()
    failures: list[str] = []
    entries = controlled_entries(root / "evidence.controlled.sha256")
    if not entries:
        failures.append("empty controlled manifest")
    for expected, relative in entries:
        path = root / relative
        if not path.is_file():
            failures.append(f"missing controlled file: {relative}")
        elif digest(path) != expected:
            failures.append(f"hash mismatch: {relative}")
    local = json.loads((root / "evidence.local-logs.json").read_text(encoding="utf-8"))
    missing_local = []
    for item in local["files"]:
        path = root / item["path"]
        if not path.is_file():
            missing_local.append(item)
            print(f"optional local log missing: {item['path']} "
                  f"(expected size={item['size']} sha256={item['sha256']})")
            continue
        if path.stat().st_size != item["size"]:
            failures.append(f"local log size mismatch: {item['path']}")
        if digest(path) != item["sha256"]:
            failures.append(f"local log hash mismatch: {item['path']}")
    if args.require_local_logs and missing_local:
        failures.append("missing required local logs: " +
                        ", ".join(item["path"] for item in missing_local))
    if failures:
        print("FAILED")
        for failure in failures:
            print(" -", failure)
        return 1
    print(f"OK: {len(entries)} controlled files verified; "
          f"{len(local['files']) - len(missing_local)}/{len(local['files'])} optional local logs present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
