"""Exercise installed host wheels offline against disposable, shared SQLite files."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
REVISIONS = {
    "v2.3.2": "863f57b2388a74fec8dd398f6412e17d7708bddc",
    "embedded": "e8dd019fb16c43fe750ee9ac23054a6cf5650bdc",
}
TOOLS = ["rpe_capabilities", "rpe_reconcile_task", "rpe_show_task", "rpe_start_task"]
OFFLINE = ["--offline", "--no-python-downloads"]
OWNER = "fixture"
VERSION = "2.4.1"


def check(ok, label):
    if not ok:
        raise RuntimeError(label)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def call(cmd, cwd, *, env=None, data=None, probe=False):
    proc = subprocess.run(
        cmd, cwd=cwd, env=env, input=data, capture_output=True, text=True, timeout=90
    )
    if probe:
        return proc.returncode, json.loads(proc.stdout)
    if proc.returncode:
        raise RuntimeError(
            f"{Path(cmd[0]).name} {cmd[1]} exited {proc.returncode}: "
            f"{proc.stderr[:300]} {proc.stdout[:300]}"
        )
    return proc.stdout.strip()


def old_wheel(folder, rev):
    folder.mkdir()
    call(
        [
            "git",
            "archive",
            "-o",
            folder / "src.tar",
            rev,
            "src/rpe_harness",
            "pyproject.toml",
            "README.md",
            "LICENSE",
        ],
        ROOT,
    )
    call(["tar", "-xf", "src.tar"], folder)
    call(["uv", "build", *OFFLINE, "--wheel", "--python", sys.executable], folder)
    return folder / "dist/rpe_harness-2.3.2-py3-none-any.whl"


def install(root, name, source, wheel):
    env = root / f"env-{name}"
    python = env / "bin/python"
    files = {
        str(p.relative_to(source / "src")): sha(p.read_bytes())
        for p in sorted((source / "src/rpe_harness").rglob("*.py"))
    }
    with zipfile.ZipFile(wheel) as archive:
        packaged = {p: sha(archive.read(p)) for p in archive.namelist() if p.endswith(".py")}
    check(files and files == packaged, f"wheel vs source mismatch for {name}")
    call(["uv", "venv", *OFFLINE, "--python", sys.executable, env], root)
    call(["uv", "pip", "install", *OFFLINE, "--python", python, wheel], root)
    call(["uv", "pip", "check", *OFFLINE, "--python", python], root)
    (pkg,) = env.glob("lib/python*/site-packages/rpe_harness")
    installed = {str(p.relative_to(pkg.parent)): sha(p.read_bytes()) for p in pkg.rglob("*.py")}
    check(installed == files, f"installed package mismatch for {name}")
    deps = json.loads(
        call(["uv", "pip", "list", *OFFLINE, "--python", python, "--format", "json"], root)
    )
    return env / "bin/rpe-harness", {
        "source_commit": REVISIONS.get(name),
        "wheel": wheel.name,
        "wheel_sha256": sha(wheel.read_bytes()),
        "verified_modules": len(files),
        "package_sha256": sha(json.dumps(files, sort_keys=True).encode()),
        "installed": {d["name"]: d["version"] for d in deps},
    }


def run(cli, folder, *args, data=None, probe=False):
    return call(
        [cli, *args],
        folder,
        env={
            "HOME": str(folder),
            "PATH": os.defpath,
            "TMPDIR": str(folder),
            "RPE_STATE_DIR": str(folder),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        data=data,
        probe=probe,
    )


def surface(cli, name, folder):
    folder.mkdir()
    db = folder / "host.sqlite"
    version = VERSION if name == "candidate" else "2.3.2"
    options = [] if name == "v2.3.2" else ["--db", db]
    caps = json.loads(run(cli, folder, "host", "capabilities", *options))
    check(
        caps["schema_version"] == "rpe.host/v1"
        and caps["version"] == version
        and caps["mcp_stdio"]
        and caps["trusted_confirmation_required"]
        and not caps["automatic_confirmation"]
        and not caps["automatic_execution"],
        f"host contract drift for {name}",
    )
    readiness = caps.get("contract_readiness")
    if name != "v2.3.2":
        check(
            set(readiness) == set(caps["contracts"])
            and all(
                readiness[key]["status"] == "ready"
                for key in ("json.normalize", "tabular.deduplicate")
            ),
            f"readiness for {name}",
        )
    protocol = "2024-11-05"
    messages = [
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": protocol,
                "clientInfo": {"name": "fixture", "version": "1"},
                "capabilities": {},
            },
        },
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "tools/call", "params": {"name": "rpe_capabilities", "arguments": {}}},
    ]
    stream = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
    output = run(
        cli,
        folder,
        "mcp",
        "--owner",
        OWNER,
        "--session-id",
        "local",
        "--workspace",
        folder,
        "--db",
        db,
        data=stream,
    )
    replies = [json.loads(line) for line in output.splitlines()]
    check(
        [m["id"] for m in replies] == [1, 2, 3] and all(m["jsonrpc"] == "2.0" for m in replies),
        "MCP message framing",
    )
    init, listing, called = [m["result"] for m in replies]
    tools = sorted(m["name"] for m in listing["tools"])
    check(
        init["serverInfo"] == {"name": "rpe-harness", "version": version}
        and init["protocolVersion"] == protocol
        and tools == TOOLS
        and called["isError"] is False
        and called["structuredContent"] == caps,
        f"MCP handshake or capabilities for {name}",
    )
    return dict(
        version=version,
        host=caps["schema_version"],
        contract_readiness=readiness,
        mcp_protocol=protocol,
        tools=tools,
        mcp_matches_cli=True,
    )


def request():
    return {
        "raw": "Normalize input.json to out.json, minify and preserve all values.",
        "draft": {
            "capability": "json.normalize",
            "constraints": [],
            "unresolved": [],
            "execution": {"input_path": "input.json", "output_path": "out.json", "style": "minify"},
            "requirements": [
                {"text": text, "quote": quote, "fields": [field]}
                for text, quote, field in [
                    ("Normalize JSON", "Normalize", "/capability"),
                    ("Read input", "input.json", "/execution/input_path"),
                    ("Write output", "out.json", "/execution/output_path"),
                    ("Minify", "minify", "/execution/style"),
                    ("No extra constraints", None, "/constraints"),
                ]
            ],
        },
    }


def database(db, links, approved=0):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        check(
            conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            and not conn.execute("PRAGMA foreign_key_check").fetchall(),
            "database integrity",
        )
        for table, count in (
            ("runs", len(links)),
            ("rpe_proposal_executions", len(links)),
            ("rpe_confirmations", len(links) + approved),
        ):
            check(
                conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (count,),
                f"unexpected {table} count",
            )
        rows = conn.execute("""
            SELECT o.operation_id,o.proposal_id,o.confirmation_id,o.run_id
            FROM rpe_operations o JOIN rpe_confirmations c USING(proposal_id,confirmation_id)
            JOIN rpe_proposal_executions x USING(confirmation_id) JOIN events e USING(event_id)
            JOIN runs r ON e.id=r.event_fk AND r.run_id=o.run_id
            WHERE r.status='succeeded' AND r.verification_ok=1 AND x.result IS NOT NULL
        """).fetchall()
        check(sorted(rows) == sorted(links), "operation/confirmation/event/run mismatch")
        schema = conn.execute(
            "SELECT type,name,sql FROM sqlite_master ORDER BY type,name"
        ).fetchall()
        return sha(json.dumps(schema).encode())


def roundtrip(root, name, clis):
    root.mkdir()
    db = root / "host.sqlite"
    schemas, receipts, links, material = [], [], [], []
    keys = ("operation_id", "digest", "confirmation_id", "run_id")

    def host(*args, data=None):
        return json.loads(
            run(clis[writer], folder, "host", *args, "--db", db, "--owner", OWNER, data=data)
        )

    def inspect(index, reader):
        receipt, link = receipts[index], links[index]
        src, body, dst, output = material[index]
        code, view = run(
            clis[reader],
            src.parent,
            "host",
            "show",
            link[0],
            "--db",
            db,
            "--owner",
            OWNER,
            probe=True,
        )
        check(src.read_bytes() == body and dst.read_bytes() == output, "file change on read")
        schemas.append(database(db, links))
        reading = dict(build=reader, exit=code, status=view["status"])
        receipt["readers"].append(reading)
        if code:
            check(
                code == 2
                and view.get("error_code") == "invalid_request"
                and view.get("error") == "proposal source or summary integrity failed",
                f"unexpected read failure for {reader}",
            )
            reading.update(error=view["error"], error_code=view["error_code"])
            return
        check(
            view["status"] == "succeeded"
            and tuple(view[k] for k in keys) == link
            and view["artifact"]["sha256"] == sha(output)
            and view["proposal"]["input_sha256"] == sha(body),
            "cross-read",
        )
        verdict = view.get("delivery_verdict")
        if reader == "candidate" and receipt["task"] != "draft":
            check(verdict and verdict["passed"], "live audit after rollback")
        reading.update(audit=verdict and verdict["passed"])

    for index, (writer, kind) in enumerate(
        (
            (name, "draft"),
            ("candidate", "draft"),
            ("candidate", "json"),
            ("candidate", "csv"),
            (name, "draft"),
        )
    ):
        if index == 1:
            inspect(0, "candidate")
        if index == 4:
            for previous in range(1, 4):
                inspect(previous, name)
        folder = root / str(index)
        folder.mkdir()
        suffix = "csv" if kind == "csv" else "json"
        src, dst = folder / f"input.{suffix}", folder / f"out.{suffix}"
        if kind == "csv":
            body = "编号,城市,金额\n001,杭,08\n001,苏,06\n001,杭,09\n".encode("utf-8-sig")
            expected = "编号,城市,金额\n001,杭,08\n001,苏,06\n".encode("utf-8-sig")
            task = "按「编号」「城市」去重，保留首条，另存为 out.csv"
        elif kind == "json":
            body, expected = b' { "price": 1.00e+2 } ', b'{"price":1.00e+2}\n'
            task = "Minify input.json into out.json."
        else:
            body, expected = f' {{ "row": {index} }} '.encode(), f'{{"row":{index}}}\n'.encode()
        src.write_bytes(body)
        start = ["start", "--workspace", folder, "--session-id", str(index)]
        if kind == "draft":
            op = host(*start, "--request", "-", data=json.dumps(request()))
        else:
            op = host(
                *start, "--text", task, "--attachment", src.name, "--attachment-sha256", sha(body)
            )
            check(op["delivery_preview"] and op["source"]["raw"] == task, "preview")
        check(
            op["status"] == "awaiting_confirmation"
            and not op["confirmation_id"]
            and op["proposal"]["input_sha256"] == sha(body)
            and not dst.exists(),
            "start",
        )
        oid = op["operation_id"]
        confirm = ["confirm", oid, "--generation", str(op["generation"]), "--digest", op["digest"]]
        check(host(*confirm)["status"] == "forbidden", "untrusted approval")
        check(
            host("execute", oid, "--confirmation-id", "unapproved")["status"] == "forbidden"
            and not dst.exists(),
            "premature execution",
        )
        database(db, links)
        approval = host(*confirm, "--trusted-action", "--actor", "simulated-reviewer")
        check(approval["status"] == "confirmed" and not dst.exists(), "approval side effect")
        database(db, links, approved=1)
        done = host("execute", oid, "--confirmation-id", approval["confirmation_id"])
        link = (oid, op["digest"], approval["confirmation_id"], done["run_id"])
        check(
            all(link)
            and done["status"] == "succeeded"
            and done["run"]["verification"]["passed"]
            and tuple(done[k] for k in keys) == link,
            "execution receipt",
        )
        if kind != "draft":
            check(done["delivery_verdict"]["passed"], "execution audit")
        links.append(link)
        schemas.append(database(db, links))
        output = dst.read_bytes()
        check(
            src.read_bytes() == body
            and output.replace(b"\r\n", b"\n") == expected
            and done["artifact"]["sha256"] == sha(output),
            "artifact",
        )
        receipt = dict(
            writer=writer,
            task=kind,
            input_sha256=sha(body),
            output_sha256=sha(output),
            linkage_sha256=sha(json.dumps(link).encode()),
            readers=[],
        )
        material.append((src, body, dst, output))
        receipts.append(receipt)
    for index in range(len(links)):
        inspect(index, "candidate")
    readable = all(reading["exit"] == 0 for row in receipts for reading in row["readers"])
    if name == "embedded":
        # Control to see whether any older rollback gap predates this candidate.
        inspect(0, "v2.3.2")
        control = receipts[0]["readers"].pop()
    else:
        control = None
    check(len(set(schemas)) == 1, "schema changed")
    check(all(len(set(column)) == len(links) for column in zip(*links)), "duplicate identity")
    return dict(
        baseline=name,
        bidirectional_show=readable,
        records=receipts,
        historical_control=control,
        schema_sha256=schemas[0],
        schema_checks=len(schemas),
        integrity="ok",
        foreign_key_violations=0,
        untrusted_confirm_denied=len(links),
        premature_execute_denied=len(links),
        approvals_without_execution=len(links),
        distinct_runs=len(links),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel", type=Path)
    parser.add_argument("candidate_source", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    wheel = args.wheel.resolve()
    check(sha(wheel.read_bytes()) == args.sha256, "unexpected candidate digest")
    check(
        call(["git", "rev-parse", "v2.3.2^{commit}"], ROOT) == REVISIONS["v2.3.2"],
        "historical tag changed",
    )
    with tempfile.TemporaryDirectory(prefix="rpe-wheel-compat-") as tmp:
        root = Path(tmp).resolve()
        clis, builds = {}, {}
        for name in [*REVISIONS, "candidate"]:
            source = args.candidate_source.resolve() if name == "candidate" else root / name
            package = wheel if name == "candidate" else old_wheel(source, REVISIONS[name])
            clis[name], builds[name] = install(root, name, source, package)
            builds[name]["surface"] = surface(clis[name], name, root / f"probe-{name}")
        cases = [roundtrip(root / f"test-{n}", n, clis) for n in REVISIONS]
        check(sha(wheel.read_bytes()) == args.sha256, "wheel changed")
        result = dict(
            scope="Local rebuilds of two revisions vs supplied wheel. Synthetic data.",
            script_sha256=sha(Path(__file__).read_bytes()),
            python=platform.python_version(),
            system=platform.system(),
            uv=call(["uv", "--version"], root),
            builds=builds,
            pairs=cases,
            all_pairs_bidirectional=all(p["bidirectional_show"] for p in cases),
        )
    print(json.dumps(result, indent=2))
    if not result["all_pairs_bidirectional"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
