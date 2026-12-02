"""Opt-in, durable caller for UAEK's public release-inventory commands.

This adapter never creates or approves a Host. Prepare and verify are separate
operator actions; every verify delegates again against the original pinned run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid


SCHEMA = "rpe.optional-release-inventory-check/v1"
RUN_SCHEMA = "rpe.release-inventory-check-run/v1"
ITEMS = {"runtime-dependencies", "windows-regression-list", "review-closure"}
MAX_CHECKPOINT = 64 * 1024
MAX_RESPONSE = 1024 * 1024
MAX_CSV = 16 * 1024 * 1024


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _absolute(value):
    if type(value) is not str or not value.strip() or "\x00" in value:
        raise ValueError("path must be a nonblank string")
    return Path(os.path.abspath(value))


def _plain(path, *, directory=False):
    """Check lexical paths without normalizing away a symlink component."""
    path = _absolute(str(path))
    current = Path(path.anchor)
    info = os.lstat(current)
    for part in path.parts[1:]:
        current /= part
        info = os.lstat(current)
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("symlink data paths are not allowed")
        if current != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("path parent must be a real directory")
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode):
        raise ValueError("expected a real directory" if directory else "expected a regular file")
    return path


def _read(path, limit):
    path = _plain(path)
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError(f"file exceeds {limit} bytes or is not regular")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    final = _plain(path).lstat()

    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if len(raw) != before.st_size or identity(before) != identity(after) or (
        identity(before) != identity(final)
    ):
        raise ValueError("file changed while reading")
    return raw


def _json(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate JSON field")
        return obj

    def invalid(value):
        raise ValueError(f"invalid JSON constant: {value}")

    result = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    if type(result) is not dict:
        raise ValueError("JSON response must be an object")
    return result


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value, label):
    if type(value) is not str or re.fullmatch("[0-9a-f]{64}", value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _ref(value):
    if type(value) is not str or re.fullmatch("[0-9a-f]{40}", value) is None:
        raise ValueError("release ref must be 40 lowercase hexadecimal characters")
    return value


def _sync(directory):
    if os.name != "nt":
        descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _publish(path, value, limit=2 * MAX_RESPONSE):
    """Publish whole bytes atomically, refusing any preexisting destination."""
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    if len(raw) > limit:
        raise ValueError("record exceeds size limit")
    descriptor, name = tempfile.mkstemp(prefix=".record-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
        _sync(path.parent)
    finally:
        temporary.unlink(missing_ok=True)
    return raw


def _new_root(path):
    path = _absolute(str(path))
    _plain(path.parent, directory=True)
    path.mkdir(mode=0o700)
    _sync(path.parent)
    return path


def _python(value):
    if type(value) is not str or not value.strip():
        raise ValueError("uaek interpreter is required")
    found = shutil.which(value) if not os.path.dirname(value) else value
    if not found:
        raise ValueError("uaek interpreter was not found on PATH")
    path = _absolute(found)
    # A venv's interpreter is commonly a symlink: preserve that exact entry point.
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("uaek interpreter must be executable")
    return str(path)


def _invoke(command, timeout, envelope):
    diagnostics = {"command": command, "exit_code": None, "elapsed_seconds": 0.0,
                   "timed_out": False, "stdout": "", "stderr": ""}
    envelope["tool"] = diagnostics
    started = time.monotonic()
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        failure = None
        try:
            process = subprocess.run(command, stdout=stdout, stderr=stderr, timeout=timeout,
                                     check=False, shell=False)
            diagnostics["exit_code"] = process.returncode
        except subprocess.TimeoutExpired:
            diagnostics["timed_out"] = True
            failure = "UAEK command timed out"
        finally:
            diagnostics["elapsed_seconds"] = time.monotonic() - started
        stdout.seek(0)
        stderr.seek(0)
        raw, errors = stdout.read(MAX_RESPONSE + 1), stderr.read(64 * 1024 + 1)
    diagnostics["stdout"] = raw[:4096].decode("utf-8", errors="replace")
    diagnostics["stderr"] = errors[:4096].decode("utf-8", errors="replace")
    if failure:
        raise ValueError(failure)
    if diagnostics["exit_code"] != 0:
        raise ValueError(f"UAEK command failed with exit {diagnostics['exit_code']}")
    if len(raw) > MAX_RESPONSE or len(errors) > 64 * 1024:
        raise ValueError("UAEK command response exceeds size limit")
    return _json(raw)


def _items(value):
    if (type(value) is not list or len(value) != 3
            or any(type(item) is not dict for item in value)
            or any(type(item.get("item_id")) is not str for item in value)
            or {item["item_id"] for item in value} != ITEMS):
        raise ValueError("public result requires exactly the three inventory items")
    return value


def _count(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return value


def _path_equal(value, expected):
    if type(value) is not str or value != str(expected):
        raise ValueError("public or checkpoint path differs from its canonical location")


def _prepared(response, root):
    if (response.get("status") != "prepared_unapproved"
            or response.get("confirmation_required") is not True
            or response.get("approval_inherited") is not False):
        raise ValueError("public preparation must remain unapproved")
    _path_equal(response.get("prepared"), root)
    _path_equal(response.get("manifest"), root / "manifest.json")
    digest = _digest(response.get("manifest_sha256"), "manifest SHA")
    if _sha(_read(root / "manifest.json", 4 * MAX_RESPONSE)) != digest:
        raise ValueError("prepared manifest differs from returned digest")
    for item in _items(response.get("items")):
        name = item["item_id"]
        source = root / "inputs" / (name + ".csv")
        _path_equal(item.get("source_csv"), source)
        _count(item.get("row_count"), "row_count")
        if _sha(_read(source, MAX_CSV)) != _digest(item.get("source_csv_sha256"), "CSV SHA"):
            raise ValueError("prepared CSV differs from returned digest")
        for field, filename in (("first_request_path", "first-request.json"),
                                ("expected_step_path", "expected-step.json"),
                                ("response_path", "response.json")):
            path = root / "tasks" / name / filename
            _path_equal(item.get(field), path)
            _json(_read(path, MAX_CHECKPOINT))
    return digest


def _verified(response, destination, manifest_sha):
    if (response.get("status") != "verified_inventory"
            or response.get("release_approval") is not False
            or response.get("prepared_manifest_sha256") != manifest_sha):
        raise ValueError("public verification identity or approval state differs")
    _path_equal(response.get("destination"), destination)
    for item in _items(response.get("items")):
        output = destination / (item["item_id"] + ".csv")
        _path_equal(item.get("output_path"), output)
        if _sha(_read(output, MAX_CSV)) != _digest(item.get("sha256"), "output SHA"):
            raise ValueError("verified output differs from returned digest")
        for name in ("input_rows", "intermediate_rows", "final_rows"):
            _count(item.get(name), name)
        for name in ("upstream_operation_id", "upstream_run_id", "fresh_operation_id", "fresh_run_id"):
            if type(item.get(name)) is not str or not item[name].strip():
                raise ValueError(f"{name} must be a nonblank string")
    observations = response.get("observations")
    if type(observations) is not dict:
        raise ValueError("verification observations must be an object")
    total, passed, unresolved = (
        _count(observations.get("latest_review_" + name), "latest_review_" + name)
        for name in ("total", "passed", "unresolved")
    )
    if total != passed + unresolved:
        raise ValueError("review total must equal passed plus unresolved")
    return unresolved


def _prepare(options, envelope, context):
    tool = _python(options.uaek_python)
    config = _plain(_absolute(options.config))
    release_ref = _ref(options.release_ref)
    run = _new_root(_absolute(options.run))
    envelope["run"] = str(run)
    context["record"] = run / "prepare-error.json"
    envelope["check_record"] = str(context["record"])
    prepared = run / "prepared"
    response = _invoke([tool, "-I", "-B", "-m", "src.cli", "release-inventory", "prepare",
                        "--config", str(config), "--destination", str(prepared)],
                       options.timeout_seconds, envelope)
    manifest_sha = _prepared(response, prepared)
    checkpoint = {"schema": RUN_SCHEMA, "run_root": str(run), "config": str(config),
                  "tool_python": tool, "prepared_root": str(prepared),
                  "manifest_sha256": manifest_sha, "release_ref": release_ref,
                  "state": "awaiting_host_completion"}
    path = run / "checkpoint.json"
    raw = _publish(path, checkpoint, MAX_CHECKPOINT)
    envelope.update(status="awaiting_host_completion", inventory=response,
                    checkpoint=str(path), checkpoint_sha256=_sha(raw))
    envelope.pop("check_record")
    context.clear()


def _verify(options, envelope, context):
    trusted = _digest(options.trusted_run_sha256, "trusted run SHA")
    run = _plain(_absolute(options.run), directory=True)
    checkpoint = run / "checkpoint.json"
    raw = _read(checkpoint, MAX_CHECKPOINT)
    if _sha(raw) != trusted:
        raise ValueError("checkpoint differs from caller-pinned trusted run SHA")
    saved = _json(raw)
    keys = {"schema", "run_root", "config", "tool_python", "prepared_root", "manifest_sha256",
            "release_ref", "state"}
    if (set(saved) != keys or saved["schema"] != RUN_SCHEMA
            or saved["state"] != "awaiting_host_completion"):
        raise ValueError("invalid run checkpoint schema or state")
    _path_equal(saved["run_root"], run)
    _path_equal(saved["prepared_root"], run / "prepared")
    _path_equal(saved["config"], _absolute(saved["config"]))
    _ref(saved["release_ref"])
    if options.expected_release_ref is not None:
        if _ref(options.expected_release_ref) != saved["release_ref"]:
            raise ValueError("checkpoint release ref differs from expected release ref")
    manifest_sha = _digest(saved["manifest_sha256"], "saved manifest SHA")
    tool = _python(saved["tool_python"])
    _path_equal(saved["tool_python"], Path(tool))
    batch = _plain(_absolute(options.batch), directory=True)
    checks = run / "checks"
    try:
        checks.mkdir(mode=0o700)
        _sync(run)
    except FileExistsError:
        _plain(checks, directory=True)
    attempt = _new_root(checks / uuid.uuid4().hex)
    record = attempt / "check.json"
    context["record"] = record
    envelope.update(run=str(run), checkpoint=str(checkpoint), checkpoint_sha256=trusted,
                    check_record=str(record))
    destination = attempt / "verified"
    response = _invoke([tool, "-I", "-B", "-m", "src.cli", "release-inventory", "verify",
                        "--prepared", saved["prepared_root"], "--batch", str(batch),
                        "--trusted-manifest-sha256", manifest_sha,
                        "--destination", str(destination)], options.timeout_seconds, envelope)
    unresolved = _verified(response, destination, manifest_sha)
    if _read(checkpoint, MAX_CHECKPOINT) != raw:
        raise ValueError("checkpoint changed during verification")
    envelope["inventory"] = response
    if unresolved:
        envelope.update(status="blocked", error=f"latest review has {unresolved} unresolved controls")
        return 2
    envelope.update(status="passed", gate_passed=True)
    return 0


def _options(argv):
    parser = _Parser(description=__doc__)
    parser.add_argument("phase", nargs="?", choices=("prepare", "verify"))
    parser.add_argument("--enabled", action="store_true")
    parser.add_argument("--from-env", action="store_true")
    for name in ("uaek-python", "config", "run", "trusted-run-sha256", "batch", "release-ref",
                 "expected-release-ref"):
        parser.add_argument("--" + name)
    parser.add_argument("--timeout-seconds", type=float, default=120)
    options = parser.parse_args(argv)
    if options.from_env:
        enabled = os.environ.get("RPE_INVENTORY_ENABLED", "false").lower()
        if enabled not in ("true", "false"):
            raise ValueError("RPE_INVENTORY_ENABLED must be true or false")
        options.enabled = options.enabled or enabled == "true"
        mapping = {"phase": "PHASE", "uaek_python": "PYTHON", "config": "CONFIG", "run": "RUN",
                   "trusted_run_sha256": "RUN_SHA256", "batch": "BATCH",
                   "release_ref": "RELEASE_REF", "expected_release_ref": "EXPECTED_RELEASE_REF"}
        for field, suffix in mapping.items():
            if getattr(options, field) is None:
                setattr(options, field, os.environ.get("RPE_INVENTORY_" + suffix))
    if options.phase is None:
        options.phase = "verify"
    if options.phase not in ("prepare", "verify"):
        raise ValueError("phase must be prepare or verify")
    if not math.isfinite(options.timeout_seconds) or options.timeout_seconds <= 0:
        raise ValueError("timeout seconds must be finite and positive")
    return options


def main(argv=None):
    envelope = {"schema": SCHEMA, "enabled": False, "phase": "verify", "status": "error",
                "gate_passed": False, "release_approval": False, "error": None, "inventory": None}
    context = {}
    code = 1
    try:
        options = _options(argv)
        envelope.update(enabled=options.enabled, phase=options.phase)
        if not options.enabled:
            envelope["status"] = "skipped"
            code = 0
        elif options.phase == "prepare":
            _prepare(options, envelope, context)
            code = 0
        else:
            code = _verify(options, envelope, context)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        envelope.update(status="error", gate_passed=False, error=str(exc))
    if context.get("record") is not None:
        try:
            _publish(context["record"], envelope)
        except (OSError, ValueError, TypeError) as exc:
            envelope.update(status="error", gate_passed=False,
                            error=f"{envelope['error'] or 'check completed'}; cannot persist record: {exc}")
            code = 1
    if os.environ.get("RPE_INVENTORY_PUBLIC_SUMMARY") == "true":
        # Keep the complete check record local. Emit only adapter-validated values.
        fields = ("status", "gate_passed", "release_approval", "checkpoint_sha256")
        public = {key: envelope[key] for key in fields if key in envelope}
        if envelope["status"] in ("passed", "blocked"):
            inventory = envelope["inventory"]
            public["verified_items"] = len(inventory["items"])
            public["manifest_sha256"] = inventory["prepared_manifest_sha256"]
            for key in ("latest_review_total", "latest_review_passed", "latest_review_unresolved"):
                public[key] = inventory["observations"][key]
        envelope = public
    print(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
