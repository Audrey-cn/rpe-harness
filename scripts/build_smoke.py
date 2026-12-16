#!/usr/bin/env python3
"""Smoke-test built sdist and wheel in clean virtual environments (D6a-02 / D3-06).

Usage:
    python -m build
    python scripts/build_smoke.py --dist dist

The script uses only the standard library. Each artifact is installed into its
own fresh venv; inside that venv it checks the version metadata, the installed
``rpe-harness host capabilities`` command, MCP initialize/tools/list over stdio,
and a minimal HostAPI proposal flow. It never imports from the source checkout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import venv
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PACKAGE = "rpe-harness"
DIST_NAME = "rpe_harness"
EXPECTED_MCP_TOOLS = {
    "rpe_capabilities",
    "rpe_start_task",
    "rpe_show_task",
    "rpe_reconcile_task",
}


def expected_version(repo: Path = REPO) -> str:
    config = (repo / "pyproject.toml").read_text(encoding="utf-8")
    return tomllib.loads(config)["project"]["version"]


def discover_artifacts(dist_dir: Path, version: str) -> tuple[Path, Path]:
    wheels = sorted(dist_dir.glob(f"{DIST_NAME}-{version}-*.whl"))
    sdists = sorted(dist_dir.glob(f"{DIST_NAME}-{version}.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise SystemExit(
            f"expected exactly one wheel and one sdist for {version} in {dist_dir}; "
            f"found wheels={[p.name for p in wheels]} sdists={[p.name for p in sdists]}"
        )
    return wheels[0], sdists[0]


def verify_sha256sums(dist_dir: Path) -> bool:
    checksum_file = dist_dir / "SHA256SUMS"
    if not checksum_file.is_file():
        return False
    files = {
        path.name: path
        for path in dist_dir.iterdir()
        if path.is_file() and (path.name.endswith(".whl") or path.name.endswith(".tar.gz"))
    }
    entries = {}
    for line in checksum_file.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise SystemExit(f"malformed SHA256SUMS line: {line!r}")
        digest, name = parts
        entries[name.lstrip("*")] = digest.lower()
    if set(entries) != set(files):
        raise SystemExit(
            f"SHA256SUMS entries {sorted(entries)} do not match artifacts {sorted(files)}"
        )
    for name, digest in entries.items():
        actual = hashlib.sha256(files[name].read_bytes()).hexdigest()
        if actual != digest:
            raise SystemExit(f"SHA256 mismatch for {name}: expected {digest}, got {actual}")
    return True


def clean_environment(venv_root: Path) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV"}
    }
    env["VIRTUAL_ENV"] = str(venv_root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    return env


def venv_paths(venv_root: Path) -> tuple[Path, Path]:
    if os.name == "nt":
        return venv_root / "Scripts" / "python.exe", venv_root / "Scripts" / "rpe-harness.exe"
    return venv_root / "bin" / "python", venv_root / "bin" / "rpe-harness"


HOSTAPI_PROGRAM = r"""
import json
import sys
from pathlib import Path
import importlib.metadata
import rpe_harness
from rpe_harness.host_api import HostAPI

version = sys.argv[1]
root = Path(sys.argv[2]).resolve()
assert rpe_harness.__version__ == version, (rpe_harness.__version__, version)
assert importlib.metadata.version("rpe-harness") == version
workspace = root / "workspace"
workspace.mkdir()
(workspace / "input.json").write_text('{ "name" : [1, 2] }', encoding="utf-8")
capabilities = HostAPI.capabilities()
assert capabilities["schema_version"] == "rpe.host/v1"
assert capabilities["version"] == version
assert capabilities["mcp_stdio"] is True
api = HostAPI(root / "runs.sqlite")
raw = "Normalize input.json to out.json, minify and preserve all values."
draft = {
    "capability": "json.normalize",
    "constraints": [],
    "execution": {"input_path": "input.json", "output_path": "out.json", "style": "minify"},
    "requirements": [
        {"text": "Normalize JSON", "quote": "Normalize", "fields": ["/capability"]},
        {"text": "Read input.json", "quote": "input.json", "fields": ["/execution/input_path"]},
        {"text": "Write out.json", "quote": "out.json", "fields": ["/execution/output_path"]},
        {"text": "Minify", "quote": "minify", "fields": ["/execution/style"]},
        {"text": "No extra constraints", "quote": None, "fields": ["/constraints"]},
    ],
    "unresolved": [],
}
operation = api.start_task(
    {"raw": raw, "draft": draft},
    {"owner": "smoke", "session_id": "smoke", "workspace": str(workspace)},
)
assert operation["status"] == "awaiting_confirmation", operation
shown = api.show_task(operation["operation_id"], "smoke")
assert shown["operation_id"] == operation["operation_id"]
print(json.dumps({"version": version, "schema_version": capabilities["schema_version"],
                  "operation_status": operation["status"]}))
"""


def smoke_artifact(artifact: Path, version: str) -> dict:
    root = Path(tempfile.mkdtemp(prefix="rpe-build-smoke-")).resolve()
    try:
        venv_root = root / "venv"
        installer = venv.EnvBuilder(with_pip=True, symlinks=os.name != "nt", clear=True)
        installer.create(venv_root)
        python, cli = venv_paths(venv_root)
        if not python.is_file():
            raise SystemExit(f"clean venv is missing python: {python}")
        env = clean_environment(venv_root)
        install = subprocess.run(
            [str(python), "-m", "pip", "install", "--no-cache-dir", "--quiet", str(artifact)],
            cwd=root, env=env, text=True, capture_output=True, timeout=600,
        )
        if install.returncode != 0:
            raise SystemExit(
                f"pip install {artifact.name} failed:\n{install.stdout}\n{install.stderr}"
            )
        if not cli.is_file():
            raise SystemExit(f"clean venv is missing console script: {cli}")

        workdir = root / "work"
        workdir.mkdir()
        host = subprocess.run(
            [str(python), "-I", "-B", "-c", HOSTAPI_PROGRAM, version, str(workdir)],
            cwd=workdir, env=env, text=True, capture_output=True, timeout=120,
        )
        if host.returncode != 0:
            raise SystemExit(
                f"HostAPI/version smoke failed for {artifact.name}:\n{host.stdout}\n{host.stderr}"
            )
        host_result = json.loads(host.stdout.strip().splitlines()[-1])

        capabilities = subprocess.run(
            [str(cli), "host", "capabilities"],
            cwd=workdir, env=env, text=True, capture_output=True, timeout=120,
        )
        if capabilities.returncode != 0:
            raise SystemExit(
                f"host capabilities failed for {artifact.name}:\n{capabilities.stderr}"
            )
        caps = json.loads(capabilities.stdout)
        if caps.get("schema_version") != "rpe.host/v1" or caps.get("version") != version:
            raise SystemExit(f"unexpected host capabilities payload: {caps}")

        messages = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]) + "\n"
        mcp = subprocess.run(
            [str(cli), "mcp", "--db", str(workdir / "mcp.sqlite"), "--workspace", str(workdir)],
            cwd=workdir, env=env, input=messages, text=True, capture_output=True, timeout=120,
        )
        if mcp.returncode != 0:
            raise SystemExit(f"MCP stdio smoke failed for {artifact.name}:\n{mcp.stderr}")
        responses = [json.loads(line) for line in mcp.stdout.splitlines() if line.strip()]
        by_id = {row.get("id"): row for row in responses if "id" in row}
        init = by_id.get(1, {}).get("result", {})
        listed = by_id.get(2, {}).get("result", {})
        if init.get("serverInfo") != {"name": "rpe-harness", "version": version}:
            raise SystemExit(f"unexpected MCP initialize result: {init}")
        if init.get("capabilities") != {"tools": {}}:
            raise SystemExit(f"unexpected MCP capabilities: {init}")
        names = {tool["name"] for tool in listed.get("tools", [])}
        if names != EXPECTED_MCP_TOOLS:
            raise SystemExit(f"unexpected MCP tool surface: {sorted(names)}")
        return {"artifact": artifact.name, **host_result, "mcp_tools": sorted(names)}
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dist", default="dist", type=Path, help="directory containing built artifacts"
    )
    parser.add_argument(
        "--version", default=None, help="expected version (default: pyproject.toml)"
    )
    args = parser.parse_args(argv)
    version = args.version or expected_version()
    dist_dir = args.dist.resolve()
    if not dist_dir.is_dir():
        raise SystemExit(f"distribution directory not found: {dist_dir}; run python -m build first")
    wheel, sdist = discover_artifacts(dist_dir, version)
    checksummed = verify_sha256sums(dist_dir)
    results = [smoke_artifact(artifact, version) for artifact in (wheel, sdist)]
    print(json.dumps({"version": version, "sha256sums_verified": checksummed, "artifacts": results},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
