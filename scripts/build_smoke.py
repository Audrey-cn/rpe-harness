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
import ast
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import venv
import zipfile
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


# Existing external references to the private experiments subpackage allowed in
# the 2.6 wheel (D5-05 / C-03). New references fail the wheel boundary check;
# this map may only shrink as 2.7/3.0 removes experiments.
WHEEL_EXPERIMENTS_BASELINE = {
    "rpe_harness/cli.py": {"rpe_harness.experiments.basic_validation"},
}


def _experiments_imports(module_path: str, source: str) -> set[str]:
    """Return rpe_harness.experiments modules imported by one module source."""
    tree = ast.parse(source, filename=module_path)
    parts = module_path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    package = parts[:-1]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "rpe_harness.experiments" or alias.name.startswith("rpe_harness.experiments."):
                    found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level - 1 > len(package):
                    continue
                base = package[:len(package) - (node.level - 1)]
                module = ".".join(base + (node.module.split(".") if node.module else []))
            else:
                module = node.module or ""
            if module == "rpe_harness.experiments" or module.startswith("rpe_harness.experiments."):
                found.add(module)
            elif module == "rpe_harness":
                for alias in node.names:
                    if alias.name == "experiments":
                        found.add("rpe_harness.experiments")
    return found


def check_wheel_boundary(wheel: Path) -> dict:
    """Assert the 2.6 wheel boundary: private experiments retained, no new refs."""
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        if "rpe_harness/experiments/__init__.py" not in names:
            raise SystemExit(
                f"wheel {wheel.name} must keep the private experiments subpackage in 2.6"
            )
        for forbidden in ("experiments/__init__.py", "rpe_harness/experiments.py"):
            if forbidden in names:
                raise SystemExit(
                    f"wheel {wheel.name} must not expose a public experiments API: {forbidden}"
                )
        for required in ("rpe_harness/contract_sdk.py", "rpe_harness/contract_testing.py"):
            if required not in names:
                raise SystemExit(f"wheel {wheel.name} is missing {required}")
        if "experiments" in archive.read("rpe_harness/__init__.py").decode("utf-8"):
            raise SystemExit(f"wheel {wheel.name}: rpe_harness/__init__.py must not expose experiments")
        notice = archive.read("rpe_harness/experiments/__init__.py").decode("utf-8")
        if "private" not in notice.lower() or "deprecat" not in notice.lower() or "2.7" not in notice:
            raise SystemExit(f"wheel {wheel.name}: experiments/__init__.py lacks the deprecation notice")
        notice_tree = ast.parse(notice, filename="rpe_harness/experiments/__init__.py")
        public = [
            node for node in notice_tree.body
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str))
        ]
        if public:
            raise SystemExit(
                f"wheel {wheel.name}: experiments/__init__.py must not define a public API"
            )
        observed: dict[str, set[str]] = {}
        for name in sorted(names):
            if (not name.startswith("rpe_harness/") or not name.endswith(".py")
                    or name.startswith("rpe_harness/experiments/")
                    or name == "rpe_harness/__init__.py"):
                continue
            found = _experiments_imports(name, archive.read(name).decode("utf-8"))
            if found:
                observed[name] = found
        added = {
            name: sorted(modules - WHEEL_EXPERIMENTS_BASELINE.get(name, set()))
            for name, modules in observed.items()
            if modules - WHEEL_EXPERIMENTS_BASELINE.get(name, set())
        }
        if added:
            raise SystemExit(f"wheel {wheel.name} adds external experiments references: {added}")
    return {"wheel": wheel.name,
            "experiments_refs": {name: sorted(modules) for name, modules in sorted(observed.items())}}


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
from rpe_harness.host_api import HostAPI, TrustedHostAction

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
assert capabilities["contract_readiness"]["json.normalize"] == {"status": "ready"}
metadata = capabilities["contract_metadata"]["json.normalize"]
assert metadata["required_execution"] == ["input_path", "output_path", "style"]
assert capabilities["contract_schemas"]["json.normalize"]["properties"]["style"]["enum"] == ["minify", "pretty"]
assert isinstance(capabilities["plugin_load_errors"], list)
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
action = TrustedHostAction(owner="smoke", operation_id=operation["operation_id"],
                           generation=operation["generation"], digest=operation["digest"],
                           actor="smoke")
receipt = api.confirm_task(operation["operation_id"], operation["digest"], action)
assert receipt["status"] == "confirmed", receipt
executed = api.execute_task(operation["operation_id"], "smoke",
                            confirmation_id=receipt["confirmation_id"])
assert executed["status"] == "succeeded", executed.get("execution_result")
assert (workspace / "out.json").read_text(encoding="utf-8") == '{"name":[1,2]}\n'
print(json.dumps({"version": version, "schema_version": capabilities["schema_version"],
                  "operation_status": operation["status"], "quickstart_status": executed["status"]}))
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

        if caps.get("scoped_json_v1") is not True:
            raise SystemExit("installed host does not advertise scoped JSON")
        subprocess.run(
            [str(python), "-I", "-B", str(REPO / "scripts" / "check_installed_scope.py")],
            cwd=workdir, env=env, timeout=120, check=True,
        )

        messages = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "rpe_capabilities", "arguments": {}}}),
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
        start_tool = next(tool for tool in listed["tools"] if tool["name"] == "rpe_start_task")
        if not start_tool["inputSchema"]["properties"]["draft"].get("oneOf"):
            raise SystemExit("rpe_start_task draft schema is missing per-capability oneOf")
        mcp_caps = by_id.get(3, {}).get("result", {})
        if mcp_caps.get("isError") is not False:
            raise SystemExit(f"rpe_capabilities failed over MCP: {mcp_caps}")
        payload = mcp_caps.get("structuredContent", {})
        if (payload.get("contract_readiness", {}).get("json.normalize") != {"status": "ready"}
                or "json.normalize" not in payload.get("contract_metadata", {})
                or payload.get("contract_schemas", {}).get("json.normalize") is None
                or not isinstance(payload.get("plugin_load_errors"), list)):
            raise SystemExit(f"unexpected MCP capabilities metadata: {payload}")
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
    boundary = check_wheel_boundary(wheel)
    results = [smoke_artifact(artifact, version) for artifact in (wheel, sdist)]
    print(json.dumps({"version": version, "sha256sums_verified": checksummed,
                      "wheel_boundary": boundary, "artifacts": results},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
