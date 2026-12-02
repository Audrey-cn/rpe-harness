"""Opt-in local readiness check; never verifies inventory or approves a release.

Only ordinary files and module metadata are read. No public prepare/verify,
batch inspection, Host, ledger, registration, network or publishing API is run.
This deliberately checks less than UAEK's business verification command.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys


SCHEMA = "rpe.release-inventory-preflight/v1"
MAX_JSON = 4 * 1024 * 1024
MAX_SOURCE = 32 * 1024 * 1024
ITEMS = {"runtime-dependencies", "windows-regression-list", "review-closure"}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _helpers():
    """Load only the gate's pure reading helpers without producing bytecode.

    No gate entrypoint, publisher, process invoker or other mutator is called.
    Executing compiled source avoids import-time __pycache__ creation even when
    this main() is embedded in a caller that did not specify Python's -B flag.
    """
    path = Path(__file__).with_name("release_inventory_check.py")
    namespace = {"__name__": "_read_only_inventory_helpers", "__file__": str(path)}
    with path.open("rb") as stream:
        code = compile(stream.read(), str(path), "exec")
    previous = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        exec(code, namespace)
    finally:
        sys.dont_write_bytecode = previous
    return namespace


def _canonical(value, helpers, *, directory=False):
    path = helpers["_absolute"](value)
    helpers["_path_equal"](value, path)
    return helpers["_plain"](path, directory=directory)


def _configured_source(value, config, helpers):
    if type(value) is not str or not value.strip() or "\x00" in value:
        raise ValueError("configured source path must be a nonblank string")
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = config.parent / candidate
    # Check every lexical prefix before abspath can remove '..'. In particular,
    # alias/../file must not hide traversal through a symlink called alias.
    current = Path(candidate.anchor)
    for part in candidate.parts[1:-1]:
        current /= part
        helpers["_plain"](current, directory=True)
    return helpers["_plain"](candidate)


def _request_matches(actual, expected):
    try:
        fields = actual["draft"]["requirements"][0]["fields"]
        wanted = expected["draft"]["requirements"][0]["fields"]
        if (type(fields) is not list or any(type(field) is not str for field in fields)
                or len(fields) != len(wanted) or set(fields) != set(wanted)):
            return False
        # UAEK generates this list before sorting manifest object keys. Field
        # references have no ordering semantics, but must remain unique/complete.
        expected["draft"]["requirements"][0]["fields"] = fields
        return actual == expected
    except (KeyError, IndexError, TypeError):
        return False


def _prepared(saved, helpers, read):
    root = _canonical(saved["prepared_root"], helpers, directory=True)
    raw = read(root / "manifest.json", MAX_JSON)
    if helpers["_sha"](raw) != helpers["_digest"](saved["manifest_sha256"], "manifest SHA"):
        raise ValueError("prepared manifest differs from checkpoint SHA")
    manifest = helpers["_json"](raw)
    if manifest.get("schema") != "uaek.release-inventory-prepared/v1":
        raise ValueError("invalid prepared manifest schema")
    helpers["_path_equal"](manifest.get("prepared_root"), root)
    sources = manifest.get("sources")
    if type(sources) is not list or not sources or any(type(s) is not dict for s in sources):
        raise ValueError("prepared manifest requires original sources")
    if sources[0].get("role") != "config" or sources[0].get("original_path") != saved["config"]:
        raise ValueError("first prepared source must be checkpoint's original config")
    source_paths = set()
    for index, source in enumerate(sources):
        original = _canonical(source["original_path"], helpers)
        snapshot = root / "sources" / f"{index:04d}.bin"
        helpers["_path_equal"](source["snapshot_path"], snapshot)
        digest = helpers["_digest"](source["sha256"], "source SHA")
        size = helpers["_count"](source["size_bytes"], "source size")
        for path in (original, snapshot):
            data = read(path, MAX_SOURCE)
            if len(data) != size or helpers["_sha"](data) != digest:
                raise ValueError(f"original source or snapshot drift: {path}")
        source_paths.add(str(original))
    config_path = _canonical(saved["config"], helpers)
    config = helpers["_json"](read(config_path, MAX_JSON))
    if config.get("schema") != "uaek.release-inventory-config/v1":
        raise ValueError("invalid original config schema")
    for section, fields in (("projects", ("pyproject", "wheel")),
                            ("workflows", ("path",)), ("reviews", ("path",))):
        entries = config.get(section)
        if type(entries) is not list or any(type(entry) is not dict for entry in entries):
            raise ValueError(f"invalid config {section}")
        for entry in entries:
            for field in fields:
                configured = _configured_source(entry[field], config_path, helpers)
                # UAEK deduplicates sources by original path, retaining only
                # the first role when one file serves several config roles.
                if str(configured) not in source_paths:
                    raise ValueError("configured source is absent from pinned manifest")
    items = helpers["_items"](manifest.get("items"))
    for item in items:
        item_id = item["item_id"]
        source = root / "inputs" / (item_id + ".csv")
        helpers["_path_equal"](item.get("source_csv"), source)
        data = read(source, MAX_SOURCE)
        if helpers["_sha"](data) != helpers["_digest"](item["source_csv_sha256"], "CSV SHA"):
            raise ValueError("prepared CSV differs from manifest SHA")
        rows = list(csv.reader(io.StringIO(data.decode("utf-8"), newline=""), strict=True))
        if (not rows or rows[0] != item["header"]
                or len(rows) - 1 != helpers["_count"](item["row_count"], "row count")
                or any(len(row) != len(rows[0]) for row in rows[1:])):
            raise ValueError("prepared CSV header or row count differs from manifest")
        steps = item["steps"]
        if (type(steps) is not list or len(steps) != 2
                or any(type(step) is not dict for step in steps)):
            raise ValueError("prepared item requires two steps")
        execution = {**steps[0]["options"], "input_path": "source.csv",
                     "output_path": "artifact.csv", "encoding": "utf-8", "delimiter": ","}
        request = {"raw": item["title"], "draft": {
            "capability": steps[0]["capability"],
            "constraints": ["preserve_original", "preserve_order"], "execution": execution,
            "requirements": [{"text": item["title"], "quote": None,
                "fields": ["/capability", "/constraints", *["/execution/" + key
                                                          for key in execution]]}],
            "unresolved": []}}
        for field, filename, expected in (
            ("first_request_path", "first-request.json", request),
            ("expected_step_path", "expected-step.json", steps[1]),
            ("response_path", "response.json", {**steps[1], "remaining": ""}),
        ):
            path = root / "tasks" / item_id / filename
            helpers["_path_equal"](item[field], path)
            actual = helpers["_json"](read(path, MAX_JSON))
            matches = (_request_matches(actual, expected) if field == "first_request_path"
                       else actual == expected)
            if not matches:
                raise ValueError("prepared request or step differs from pinned manifest")
    return manifest


def _batch(batch, items, helpers, read):
    # Existence checks only: opening a SQLite database can create journal/lock
    # state. The public gate later checks ledger and Host execution semantics.
    for filename in ("ledger.sqlite", "lock.sqlite"):
        helpers["_plain"](batch / filename)
    completions = helpers["_plain"](batch / "completions", directory=True)
    if {p.name for p in completions.iterdir()} != {name + ".json" for name in ITEMS}:
        raise ValueError("batch must contain the three inventory completion files")
    for item in items:
        item_id = item["item_id"]
        completion = helpers["_json"](read(completions / (item_id + ".json"), MAX_JSON))
        if completion.get("status") != "succeeded":
            raise ValueError("batch completion is not succeeded")
        workspace = _canonical(completion["host_context"]["workspace"], helpers, directory=True)
        if workspace.parent != batch / "items" / item_id:
            raise ValueError("batch workspace differs from canonical item location")
        helpers["_plain"](workspace / "fresh-host.sqlite")
        manifest = helpers["_json"](read(workspace / "manifest.json", MAX_JSON))
        members = manifest.get("members")
        required = {"source.csv", "artifact.csv", "expected-step.json", "response.json",
                    "packet.json", "receipt.json", "snapshot-manifest.json", "snapshot.sqlite"}
        if (manifest.get("schema") != "uaek.rpe-handoff-bundle/v1"
                or type(members) is not dict or set(members) != required):
            raise ValueError("invalid batch bundle manifest or members")
        for name, info in members.items():
            data = read(workspace / name, MAX_SOURCE)
            if (len(data) != helpers["_count"](info["size"], "bundle member size")
                    or helpers["_sha"](data) != helpers["_digest"](info["sha256"], "member SHA")):
                raise ValueError("batch bundle member differs from manifest")
        if read(workspace / "source.csv", MAX_SOURCE) != read(Path(item["source_csv"]), MAX_SOURCE):
            raise ValueError("batch source differs from pinned prepared CSV")
        for filename, expected in (("expected-step.json", item["steps"][1]),
                                   ("response.json", {**item["steps"][1], "remaining": ""})):
            if helpers["_json"](read(workspace / filename, MAX_JSON)) != expected:
                raise ValueError("batch step differs from pinned prepared step")
        artifact = completion["artifact"]
        output = workspace / "continued.csv"
        helpers["_path_equal"](artifact["path"], output)
        if helpers["_sha"](read(output, MAX_SOURCE)) != helpers["_digest"](
                artifact["sha256"], "batch output SHA"):
            raise ValueError("batch output differs from completion digest")


_PROBE = """import importlib.util, importlib.machinery, json, sys
package = importlib.util.find_spec('src')
paths = None if package is None else package.submodule_search_locations
module = None if not paths else importlib.machinery.PathFinder.find_spec('src.cli', paths)
if module is None or not module.origin:
    raise SystemExit('installed src.cli was not found')
print(json.dumps({'module': 'src.cli', 'origin': module.origin,
                  'isolated': bool(sys.flags.isolated),
                  'dont_write_bytecode': bool(sys.dont_write_bytecode)}))
"""


def _probe(tool, timeout, helpers):
    command = [tool, "-I", "-B", "-c", _PROBE]
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=timeout, check=False, shell=False,
                                cwd=str(Path(tool).parent))
    except subprocess.TimeoutExpired as exc:
        raise ValueError("isolated UAEK module probe timed out") from exc
    if result.returncode != 0:
        raise ValueError(f"isolated UAEK module probe failed with exit {result.returncode}")
    if len(result.stdout) > 64 * 1024 or len(result.stderr) > 64 * 1024:
        raise ValueError("isolated UAEK module probe response exceeds size limit")
    module = helpers["_json"](result.stdout)
    if (set(module) != {"module", "origin", "isolated", "dont_write_bytecode"}
            or module["module"] != "src.cli" or module["isolated"] is not True
            or module["dont_write_bytecode"] is not True):
        raise ValueError("invalid isolated UAEK module probe result")
    _canonical(module["origin"], helpers)
    return {"python": tool, **module}


def _runner(helpers):
    """Observe explicit local runner locations; never inspect credentials."""
    result = {"status": "not_observed", "github_actions_context":
              os.environ.get("GITHUB_ACTIONS", "").lower() == "true",
              "github_connection_verified": False, "registered_locally": False}
    candidates = []
    for key in ("RUNNER_TEMP", "RUNNER_WORKSPACE"):
        value = os.environ.get(key)
        if value:
            # GitHub normally places _temp and repository workspaces under
            # <runner>/_work. Also tolerate an explicitly shallow local layout.
            candidates.extend((Path(value).parent, Path(value).parent.parent))
    for root in candidates:
        config = root / ".runner"
        if not config.exists():
            continue
        # The official Actions runner writes its local metadata with a UTF-8 BOM.
        raw = helpers["_read"](config, 64 * 1024)
        saved = helpers["_json"](raw.removeprefix(b"\xef\xbb\xbf"))
        listener = root / "bin" / ("Runner.Listener.exe" if os.name == "nt" else "Runner.Listener")
        helpers["_plain"](listener)
        result.update(status="local_runner_files_observed", root=str(root),
                      registered_locally=bool(saved.get("agentId") and saved.get("agentName")))
        break
    return result


def _options(argv):
    parser = _Parser(description=__doc__)
    parser.add_argument("--enabled", action="store_true")
    parser.add_argument("--from-env", action="store_true")
    for name in ("run", "trusted-run-sha256", "batch", "expected-release-ref"):
        parser.add_argument("--" + name)
    parser.add_argument("--timeout-seconds", type=float, default=20,
                        help="isolated probe timeout, greater than 0 and at most 120 (default: 20)")
    options = parser.parse_args(argv)
    if options.from_env:
        enabled = os.environ.get("RPE_INVENTORY_ENABLED", "false").lower()
        if enabled not in ("true", "false"):
            raise ValueError("RPE_INVENTORY_ENABLED must be true or false")
        options.enabled = options.enabled or enabled == "true"
        for field, suffix in (("run", "RUN"), ("trusted_run_sha256", "RUN_SHA256"),
                              ("batch", "BATCH"), ("expected_release_ref", "EXPECTED_RELEASE_REF")):
            if getattr(options, field) is None:
                setattr(options, field, os.environ.get("RPE_INVENTORY_" + suffix))
    if not math.isfinite(options.timeout_seconds) or not 0 < options.timeout_seconds <= 120:
        raise ValueError("timeout seconds must be finite, greater than 0 and at most 120")
    return options


def main(argv=None) -> int:
    result = {"schema": SCHEMA, "enabled": False, "status": "error", "read_only": True,
              "gate_passed": False, "release_approval": False, "github_connection_verified": False,
              "scope": "local environment and file consistency; business gate still required",
              "error": None}
    code = 1
    try:
        options = _options(argv)
        result["enabled"] = options.enabled
        if not options.enabled:
            result["status"] = "skipped"
            code = 0
        else:
            for field in ("run", "trusted_run_sha256", "batch", "expected_release_ref"):
                if not getattr(options, field):
                    raise ValueError(field.replace("_", " ") + " is required")
            helpers = _helpers()
            trusted = helpers["_digest"](options.trusted_run_sha256, "trusted run SHA")
            ref = helpers["_ref"](options.expected_release_ref)
            run = _canonical(options.run, helpers, directory=True)
            reads = {}

            def read(path, limit):
                raw = helpers["_read"](path, limit)
                if path in reads and reads[path] != helpers["_sha"](raw):
                    raise ValueError("evidence changed during preflight")
                reads[path] = helpers["_sha"](raw)
                return raw

            raw = read(run / "checkpoint.json", 64 * 1024)
            if helpers["_sha"](raw) != trusted:
                raise ValueError("checkpoint differs from caller-pinned trusted run SHA")
            saved = helpers["_json"](raw)
            keys = {"schema", "run_root", "config", "tool_python", "prepared_root",
                    "manifest_sha256", "release_ref", "state"}
            if (set(saved) != keys or saved["schema"] != "rpe.release-inventory-check-run/v1"
                    or saved["state"] != "awaiting_host_completion"):
                raise ValueError("invalid run checkpoint schema or state")
            helpers["_path_equal"](saved["run_root"], run)
            helpers["_path_equal"](saved["prepared_root"], run / "prepared")
            if helpers["_ref"](saved["release_ref"]) != ref:
                raise ValueError("checkpoint release ref differs from expected release ref")
            manifest = _prepared(saved, helpers, read)
            batch = _canonical(options.batch, helpers, directory=True)
            _batch(batch, manifest["items"], helpers, read)
            tool = helpers["_python"](saved["tool_python"])
            helpers["_path_equal"](saved["tool_python"], Path(tool))
            result["tool"] = _probe(tool, options.timeout_seconds, helpers)
            result["runner"] = _runner(helpers)
            for path, digest in list(reads.items()):
                if helpers["_sha"](helpers["_read"](path, MAX_SOURCE)) != digest:
                    raise ValueError("evidence changed during preflight")
            result.update(status="ready", run=str(run), batch=str(batch),
                          checkpoint_sha256=trusted, manifest_sha256=saved["manifest_sha256"],
                          release_ref=ref, checked_files=len(reads))
            code = 0
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, csv.Error) as exc:
        result.update(status="error", error=str(exc))
    if os.environ.get("RPE_INVENTORY_PUBLIC_SUMMARY") == "true":
        # Full errors, runner metadata and tool locations belong on the private host.
        fields = ("status", "read_only", "gate_passed", "release_approval", "checked_files",
                  "checkpoint_sha256", "manifest_sha256", "release_ref")
        public = {key: result[key] for key in fields if key in result}
        if "runner" in result:
            public["registered_locally"] = result["runner"]["registered_locally"]
            public["github_actions_context"] = result["runner"]["github_actions_context"]
        result = public
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
