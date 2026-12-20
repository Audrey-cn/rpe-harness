"""Build target-bound rehearsal inputs, or read a prepared workspace without running verify."""

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import tempfile
import tomllib
from zipfile import ZipFile


# Frozen prepare fixture, dependency archives and tool wheels pinned for the reference rehearsal.
# The release wheel and target/ sources are always replaced from the requested commit.
BASELINE_SHA256 = "4bb890ea2225ca7ac0a4aeddc587a8124b12e4aab803b0302d92b2bb6b2700b8"
WORKFLOWS = [f".github/workflows/{name}.yml" for name in ("ci", "release", "inventory-rehearsal")]
GATE_SCRIPTS = ["scripts/release_inventory_check.py", "scripts/release_inventory_preflight.py"]
ITEMS = {"runtime-dependencies", "windows-regression-list", "review-closure"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read(path):
    return json.loads(path.read_bytes())


def archive_files(archive):
    files = {}
    for member in archive:
        path = Path(member.name)
        require(not path.is_absolute() and ".." not in path.parts, "unsafe archive member")
        if member.isdir():
            continue
        require(member.isfile() and member.name not in files, "unexpected archive member")
        files[member.name] = archive.extractfile(member).read()
    return files


def from_git(repo, target, paths):
    data = subprocess.check_output(["git", "-C", str(repo), "archive", target, "--", *sorted(paths)])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        return archive_files(archive)


def build_wheel(source, project, output):
    # Pin the same build backend used for the baseline. uv caches build dependencies.
    for name, data in source.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    constraints = project.parent / "constraints.txt"
    constraints.write_text("hatchling==1.33.0\n", encoding="utf-8")
    env = {**os.environ, "SOURCE_DATE_EPOCH": "1580601600"}
    subprocess.run(["uv", "build", "--no-config", "--no-sources", "--wheel",
                    "--build-constraints", str(constraints), "--out-dir", str(output), str(project)],
                   env=env, check=True)
    wheel, = output.glob("*.whl")
    with ZipFile(wheel) as archive:
        installed = {name: archive.read(name) for name in archive.namelist()
                     if name.startswith("rpe_harness/")}
        expected = {name[4:]: data for name, data in source.items() if name.startswith("src/")}
        require(expected and installed == expected, "built wheel differs from the target package")
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            if name in source:
                suffix = f".dist-info/licenses/{name}"
                entry, = [path for path in archive.namelist() if path.endswith(suffix)]
                require(archive.read(entry) == source[name], f"built wheel {name} differs from target")
    return wheel.name, wheel.read_bytes()


def build(args):
    frozen = args.payload.read_bytes()
    require(sha(frozen) == BASELINE_SHA256, "unexpected baseline payload SHA-256")
    target = args.target
    require(re.fullmatch(r"[0-9a-f]{40}", target), "target must be a full commit SHA")
    commit = subprocess.check_output(["git", "-C", str(args.repo), "rev-parse", "--verify",
                                      target + "^{commit}"], text=True).strip()
    require(commit == target, "target is not a commit")
    with tarfile.open(fileobj=io.BytesIO(frozen), mode="r:gz") as archive:
        files = archive_files(archive)
    baseline = json.loads(files.pop("provenance.json"))
    require({name: sha(data) for name, data in files.items()} == baseline["files"],
            "baseline member manifest mismatch")
    files = {name: data for name, data in files.items()
             if not name.startswith(("target/", "release-wheel/"))}
    sources = from_git(args.repo, target, [*WORKFLOWS, *GATE_SCRIPTS, "pyproject.toml"])
    tests = set()
    for name in WORKFLOWS:
        tests.update(re.findall(r"\btests/[\w./-]+\.py\b", sources[name].decode()))
    if tests:
        sources.update(from_git(args.repo, target, tests))
    require(set(sources) == set(WORKFLOWS + GATE_SCRIPTS + ["pyproject.toml"]) | tests,
            "target source selection mismatch")
    files.update({"target/" + name: data for name, data in sources.items()})
    package_paths = ["src/rpe_harness", "pyproject.toml", "LICENSE", "README.md", ".gitignore"]
    # Older targets only include the root license in their wheels.
    project = tomllib.loads(sources["pyproject.toml"].decode())["project"]
    if "THIRD_PARTY_NOTICES.md" in project.get("license-files", []):
        package_paths.append("THIRD_PARTY_NOTICES.md")
    package = from_git(args.repo, target, package_paths)
    with tempfile.TemporaryDirectory(prefix="rpe-rehearsal-build-") as stage:
        wheel_name, wheel_data = build_wheel(package, Path(stage) / "src", Path(stage) / "dist")
    files["release-wheel/" + wheel_name] = wheel_data
    files["inventory_rehearsal_material.py"] = Path(__file__).read_bytes()
    provenance = {**baseline, "commit": target, "baseline_commit": baseline["commit"],
                  "baseline_payload_sha256": BASELINE_SHA256, "release_wheel": wheel_name,
                  "release_build": {"commit": target, "backend": "hatchling==1.33.0",
                                    "input_sha256": {name: sha(data) for name, data in package.items()}},
                  "files": {name: sha(data) for name, data in files.items()}}
    files["provenance.json"] = encoded(provenance) + b"\n"
    # Normalize member headers and gzip timestamps. Never replace a prior result.
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0, filename="") as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.GNU_FORMAT) as archive:
            for name, data in sorted(files.items()):
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                entry.mode = 0o600
                archive.addfile(entry, io.BytesIO(data))
    data = buffer.getvalue()
    with args.output.open("xb") as output:
        output.write(data)
    return {"target": target, "archive": str(args.output), "sha256": sha(data), "bytes": len(data),
            "baseline_payload_sha256": BASELINE_SHA256, "release_wheel_sha256": sha(wheel_data),
            "provenance_sha256": sha(files["provenance.json"])}


def file_hashes(root, skip=None):
    hashes = {}
    for path in sorted(root.rglob("*")):
        if skip is not None and (path == skip or skip in path.parents):
            continue
        require(not path.is_symlink(), "unexpected symlink in protected state")
        if path.is_file():
            hashes[path.relative_to(root).as_posix()] = sha(path.read_bytes())
        else:
            require(path.is_dir(), "unexpected file type in protected state")
    return hashes


def host_row(info, database, receipt_path):
    require(Path(info["receipt"]) == receipt_path and Path(info["database"]) == database,
            "Host evidence path mismatch")
    for suffix in ("-wal", "-journal"):
        sidecar = Path(str(database) + suffix)
        require(not sidecar.exists() or sidecar.stat().st_size == 0, "uncheckpointed Host database")
    receipt = read(receipt_path)
    ids = tuple(info[key] for key in ("operation_id", "confirmation_id", "run_id"))
    require(all(ids) and ids == tuple(receipt[key] for key in ("operation_id", "confirmation_id", "run_id"))
            and receipt["status"] == "succeeded", "Host receipt mismatch")
    db = sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        require(db.execute("SELECT operation_id,confirmation_id,run_id FROM rpe_operations").fetchall() == [ids]
                and db.execute("SELECT confirmation_id FROM rpe_confirmations").fetchall() == [(ids[1],)]
                and db.execute("SELECT run_id,status FROM runs").fetchall() == [(ids[2], "succeeded")],
                "Host database does not match its completed operation")
    finally:
        db.close()
    return {"operations": 1, "confirmations": 1, "runs": 1, "identity_sha256": sha(encoded(ids)),
            "database_sha256": sha(database.read_bytes()), "receipt_sha256": sha(receipt_path.read_bytes())}


def capture(args):
    root = args.root.resolve(strict=True)
    state = root / "state"
    run = state / "check-run"
    batch = state / "private-batch"
    checks = run / "checks"
    meta = read(root / "provenance.json")
    for name, expected in meta["files"].items():
        require(sha((root / name).read_bytes()) == expected, "material provenance mismatch")
    gate = read(state / "prepare-result.json")
    checkpoint = read(run / "checkpoint.json")
    checkpoint_sha = sha((run / "checkpoint.json").read_bytes())
    manifest_sha = sha((run / "prepared/manifest.json").read_bytes())
    execution = read(state / "host-execution.json")
    require(args.target == meta["commit"] == checkpoint["release_ref"] == execution["commit"],
            "captured release ref mismatch")
    require(gate["checkpoint_sha256"] == checkpoint_sha and
            gate["inventory"]["manifest_sha256"] == checkpoint["manifest_sha256"] == manifest_sha,
            "checkpoint pin or manifest mismatch")
    require(checkpoint["run_root"] == str(run) and checkpoint["prepared_root"] == str(run / "prepared")
            and gate["checkpoint"] == str(run / "checkpoint.json")
            and read(state / "dispatch-inputs.json") == {"inventory_run": str(run),
                "inventory_run_sha256": checkpoint_sha, "inventory_batch": str(batch)},
            "original prepared workspace required")
    hosts, databases, receipts, run_ids = {}, set(), set(), set()
    items = gate["inventory"]["items"]
    require({item["item_id"] for item in items} == ITEMS
            and len(items) == len(execution["source"]) == len(execution["fresh"]) == 3,
            "expected three source and three fresh Host runs")
    for item, source, fresh in zip(items, execution["source"], execution["fresh"]):
        name = item["item_id"]
        directory = state / "items" / name
        fresh_db = Path(fresh["database"])
        require(fresh_db.is_relative_to(batch / "items" / name) and fresh_db.name == "fresh-host.sqlite",
                "fresh database outside original batch")
        for phase, info, db in (("source", source, directory / "source-workspace/source-host.sqlite"),
                                ("fresh", fresh, fresh_db)):
            receipt = directory / (phase + "-receipt.json")
            hosts[name + "/" + phase] = host_row(info, db, receipt)
            databases.add(db)
            receipts.add(receipt)
            run_ids.add(info["run_id"])
    require(len(run_ids) == 6 and databases == set(state.rglob("*-host.sqlite"))
            and receipts == set((state / "items").glob("*/*-receipt.json")), "Host evidence set changed")
    protected = file_hashes(state, checks)
    batch_hashes = {key[len("private-batch/"):]: value for key, value in protected.items()
                    if key.startswith("private-batch/")}
    require("ledger.sqlite" in batch_hashes, "original batch ledger missing")
    records = []
    for path in sorted(checks.rglob("check.json")):
        record = read(path)
        records.append({"sha256": sha(path.read_bytes()), "status": record["status"],
                        "gate_passed": record["gate_passed"], "release_approval": record["release_approval"],
                        "checkpoint_sha256": record["checkpoint_sha256"]})
    return {"release_ref": args.target, "checkpoint_sha256": checkpoint_sha, "manifest_sha256": manifest_sha,
            "unique_succeeded_host_runs": len(run_ids), "host_evidence": hosts, "protected_files": len(protected),
            "protected_sha256": sha(encoded(protected)), "batch_files": len(batch_hashes),
            "batch_sha256": sha(encoded(batch_hashes)), "attempts": len(list(checks.iterdir())) if checks.exists() else 0,
            "check_records": len(records), "records": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    build_parser = modes.add_parser("build", help="assemble target material from git and a pinned baseline")
    build_parser.add_argument("--repo", type=Path, default=Path.cwd())
    build_parser.add_argument("--payload", type=Path, required=True)
    build_parser.add_argument("--target", required=True)
    build_parser.add_argument("--output", type=Path, required=True)
    probe = modes.add_parser("capture", help="fingerprint the original checkpoint, batch and six Host runs")
    probe.add_argument("--root", type=Path, required=True)
    probe.add_argument("--target", required=True)
    args = parser.parse_args()
    print(json.dumps(build(args) if args.mode == "build" else capture(args), sort_keys=True))


if __name__ == "__main__":
    main()
