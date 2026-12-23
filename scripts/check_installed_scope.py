"""Exercise the desktop JSON contract in the clean artifact venv, outside the checkout."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import rpe_harness
from rpe_harness.host_api import HostAPI, TrustedHostAction

OWNER = "desktop-test"
RAW = '{"label":"测试","value":42}'


def snapshot(files):
    return {file.name: file.read_bytes() for file in files.iterdir()}


def request(files, db, scope, tool, wrong, valid):
    messages = [
        ("initialize", {"protocolVersion": "2024-11-05"}),
        ("tools/list", {}),
        ("tools/call", {"name": tool, "arguments": wrong}),
        ("tools/call", {"name": tool, "arguments": valid}),
    ]
    lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
             for i, (method, params) in enumerate(messages)]
    lines.insert(1, json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
    process = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-m", "rpe_harness", "mcp",
         "--db", str(db), "--workspace", str(files), "--owner", OWNER, "--proposal-scope", scope],
        input="\n".join(lines) + "\n", encoding="utf-8", stdout=subprocess.PIPE, check=True, timeout=30,
    )
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    assert [reply["id"] for reply in replies] == list(range(4))
    _, listed, rejected, accepted = (reply["result"] for reply in replies)
    assert [t["name"] for t in listed["tools"]] == [tool]
    assert rejected["isError"] and rejected["structuredContent"]["status"] == "outside_scope"
    assert not accepted["isError"]
    return accepted["structuredContent"]


def check(root, decision):
    files = root / "workspace"
    files.mkdir()
    db = root / "ledger.sqlite"
    source, target = "input.json", "output.json"
    (files / source).write_bytes(RAW.encode())
    (files / "other.json").write_bytes(b"{}")
    original = snapshot(files)
    if decision == "preview":
        scope = "read-" + hashlib.sha256(source.encode()).hexdigest()
        body = request(files, db, scope, "rpe_preview_json",
                       {"input_path": "other.json"}, {"input_path": source})
        assert body == {"untrusted_json": RAW}
        assert snapshot(files) == original and set(root.iterdir()) == {files}
        return

    task = "将 input.json 格式化另存为 output.json"
    fields = {"input_path": source, "output_path": target, "style": "pretty"}
    payload = json.dumps([task, source, target, "pretty"], ensure_ascii=False, separators=(",", ":"))
    scope = "copy-" + hashlib.sha256(payload.encode()).hexdigest()
    args = {"task": task, **fields}
    body = request(files, db, scope, "rpe_start_task", {**args, "output_path": "other-copy.json"}, args)
    assert body["status"] == "awaiting_confirmation" and body["executed"] is False
    api = HostAPI(db)
    op = body["operation_id"]
    view = api.show_task(op, OWNER)
    assert not view["run_id"] and view["draft"]["execution"] == fields
    assert view["proposal"]["input_sha256"] == hashlib.sha256(original[source]).hexdigest()
    assert snapshot(files) == original
    action = TrustedHostAction(owner=OWNER, actor=OWNER, operation_id=op,
                               generation=view["generation"], digest=view["digest"])
    if decision == "withdraw":
        assert api.cancel_task(op, view["generation"], owner=OWNER)["status"] == "cancelled"
        assert api.confirm_task(op, view["digest"], action)["status"] != "confirmed"
        assert not api.show_task(op, OWNER)["run_id"] and snapshot(files) == original
        return

    receipt = api.confirm_task(op, view["digest"], action)
    assert receipt["status"] == "confirmed" and snapshot(files) == original
    token = receipt["confirmation_id"]
    execution = api.execute_task(op, OWNER, confirmation_id=token)
    assert execution["status"] == "succeeded", execution
    result = snapshot(files)
    output = result[target]
    assert result == {**original, target: output}
    assert json.loads(output) == json.loads(RAW) and b"\n  " in output
    run = api.show_task(op, OWNER)["run_id"]
    assert run
    stamp = (files / target).stat().st_mtime_ns
    api.execute_task(op, OWNER, confirmation_id=token)
    assert api.show_task(op, OWNER)["run_id"] == run
    assert snapshot(files) == result and (files / target).stat().st_mtime_ns == stamp


if __name__ == "__main__":
    assert Path(rpe_harness.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    for scenario in ("preview", "withdraw", "execute"):
        with tempfile.TemporaryDirectory() as directory:
            check(Path(directory).resolve(), scenario)
