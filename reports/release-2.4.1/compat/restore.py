"""Verify a snapshot-only downgrade without replacing the upgraded database."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check import (  # noqa: E402
    OWNER,
    REVISIONS,
    check,
    database,
    install,
    old_wheel,
    request,
    run,
    sha,
)


def backup(source, target):
    check(not target.exists(), "destination exists")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader:
        with closing(sqlite3.connect(target)) as writer:
            reader.backup(writer)


def contents(db, refs):
    schema = database(db, refs)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        ids = [r[0] for r in conn.execute("SELECT operation_id FROM rpe_operations")]
        check(sorted(ids) == sorted(r[0] for r in refs), "unexpected operation")
    return schema


def host(cli, db, folder, *args, data=None):
    return json.loads(run(cli, folder, "host", *args, "--db", db, "--owner", OWNER, data=data))


def write(cli, db, folder, selected):
    folder.mkdir()
    source = folder / "input.json"
    output = folder / "out.json"
    value = 2 if selected else 1
    raw = (' { "sequence" : %d } ' % value).encode()
    source.write_bytes(raw)
    args = ["start", "--workspace", folder, "--session-id", str(value)]
    if selected:
        op = host(
            cli,
            db,
            folder,
            *args,
            "--text",
            "Minify input.json into out.json.",
            "--attachment",
            source.name,
            "--attachment-sha256",
            sha(raw),
        )
    else:
        op = host(cli, db, folder, *args, "--request", "-", data=json.dumps(request()))
    check(op["status"] == "awaiting_confirmation" and not output.exists(), "start")
    approval = host(
        cli,
        db,
        folder,
        "confirm",
        op["operation_id"],
        "--generation",
        str(op["generation"]),
        "--digest",
        op["digest"],
        "--trusted-action",
        "--actor",
        "simulated-reviewer",
    )
    check(approval["status"] == "confirmed" and not output.exists(), "approval")
    done = host(
        cli,
        db,
        folder,
        "execute",
        op["operation_id"],
        "--confirmation-id",
        approval["confirmation_id"],
    )
    check(
        done["status"] == "succeeded"
        and source.read_bytes() == raw
        and output.read_bytes() == ('{"sequence":%d}\n' % value).encode(),
        "artifact",
    )
    return op["operation_id"], op["digest"], approval["confirmation_id"], done["run_id"]


def show(cli, db, folder, ref):
    task = host(cli, db, folder, "show", ref[0])
    check(
        task["status"] == "succeeded"
        and task["run"]["verification"]["passed"]
        and tuple(task[k] for k in ("operation_id", "digest", "confirmation_id", "run_id")) == ref
        and task["artifact"]["sha256"] == sha((folder / "out.json").read_bytes())
        and task["proposal"]["input_sha256"] == sha((folder / "input.json").read_bytes()),
        "receipt mismatch",
    )
    return task


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel", type=Path)
    parser.add_argument("candidate_source", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    wheel = args.wheel.resolve()
    check(sha(wheel.read_bytes()) == args.sha256, "unexpected candidate digest")
    with tempfile.TemporaryDirectory(prefix="rpe-snapshot-only-") as tmp:
        root = Path(tmp).resolve()
        src = root / "tag"
        tag = "v2.3.2"
        old, original = install(root, tag, src, old_wheel(src, REVISIONS[tag]))
        new, candidate = install(root, "candidate", args.candidate_source.resolve(), wheel)
        live, saved, restored = [root / f"{key}.sqlite" for key in ("live", "snapshot", "restored")]
        prior, later = root / "prior", root / "later"
        first = write(old, live, prior, False)
        schema = contents(live, [first])
        backup(live, saved)
        snapshot_hash = sha(saved.read_bytes())
        check(contents(saved, [first]) == schema, "snapshot")
        show(new, live, prior, first)
        second = write(new, live, later, True)
        check(contents(live, [first, second]) == schema, "after upgrade")
        backup(saved, restored)
        show(old, restored, prior, first)
        absent = host(old, restored, prior, "show", second[0])
        check(
            absent["status"] == "forbidden" and contents(restored, [first]) == schema,
            "snapshot operation scope",
        )
        show(new, live, prior, first)
        check(
            show(new, live, later, second)["delivery_verdict"]["passed"] is True
            and contents(live, [first, second]) == schema,
            "candidate after independent restore",
        )
        check(sha(saved.read_bytes()) == snapshot_hash, "snapshot modified")
        result = dict(
            scope="SQLite backup of idle tag database. Original workspace files retained.",
            script_sha256=sha(Path(__file__).read_bytes()),
            helper_sha256=sha((HERE / "check.py").read_bytes()),
            old_commit=original["source_commit"],
            old_wheel_sha256=original["wheel_sha256"],
            candidate_wheel_sha256=candidate["wheel_sha256"],
            schema_sha256=schema,
            snapshot_sha256=snapshot_hash,
            snapshot_unchanged=True,
            restored_on_separate_path=True,
            snapshot_operations=1,
            restored_operations=1,
            old_operation_on_restore="succeeded",
            post_upgrade_on_restore=absent["status"],
            post_upgrade_row_present_on_restore=False,
            retained_candidate_operations=2,
            candidate_show_succeeded=2,
            candidate_delivery_audit=True,
            integrity="ok",
            foreign_key_violations=0,
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
