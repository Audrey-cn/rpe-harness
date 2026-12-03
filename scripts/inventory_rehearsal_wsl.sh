#!/usr/bin/env bash
# Run "start NAME" and "finish NAME" as the same WSL user and Docker context.
# A private journal reserves the pinned image until finish, even across SSH sessions.
set -eu
exec python3 -I -B - "$@" <<'PY'
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time


IMAGE = "ghcr.io/actions/actions-runner@sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300"
LABEL = "io.rpe-harness.inventory-instance"
ROOT = Path(f"/tmp/rpe-inventory-rehearsal-{os.getuid()}")
DONE = "/tmp/rpe-runner.done"


def docker(*args, timeout=30):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def ids(*args):
    return sorted(set(docker(*args).splitlines()))


def image_info():
    result = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True,
                            text=True, timeout=30)
    if result.returncode:
        if "No such image" in result.stderr or "not found" in result.stderr.lower():
            return None
        raise RuntimeError(result.stderr.strip())
    return json.loads(result.stdout)[0]


def stocks():
    image_ids = ids("image", "ls", "-aq", "--no-trunc")
    return ({
        "containers": len(ids("container", "ls", "-aq", "--no-trunc")),
        "images": len(image_ids),
        "volumes": len(ids("volume", "ls", "-q")),
        "networks": len(ids("network", "ls", "-q")),
    }, image_ids)


def owned(state):
    return ids("container", "ls", "-aq", "--no-trunc", "--filter",
               f"label={LABEL}={state['owner']}")


def save(path, state):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state))
    os.replace(temp, path)


def events(state, cid):
    raw = docker("events", "--since", str(state["since"]), "--until", str(int(time.time()) + 1),
                 "--filter", "type=container", "--filter", f"container={cid}",
                 "--format", "{{json .}}", timeout=10)
    captured = list(state.get("docker_events", []))
    for line in raw.splitlines():
        item = json.loads(line)
        actor = item["Actor"]
        if actor["ID"] != cid or item["Action"] not in {"create", "start", "die", "destroy"}:
            continue
        row = {"action": item["Action"], "container_id": cid, "time_nano": item["timeNano"]}
        if row["action"] == "die":
            row["exit_code"] = int(actor["Attributes"]["exitCode"])
        if row not in captured:
            captured.append(row)
    return sorted(captured, key=lambda row: row["time_nano"])


PROBE = """
import json, os, platform, shutil, sqlite3, ssl, stat, subprocess, tempfile, venv
from pathlib import Path
directory = Path("/work/inventory")
assert os.getuid() == os.getgid() == 1001 and stat.S_IMODE(directory.stat().st_mode) == 0o700
assert not any(directory.iterdir()) and not Path("/var/run/docker.sock").exists()
assert not Path("/mnt/c").exists()
tools = ["git", "bash", "tar", "curl"]
assert all(shutil.which(tool) for tool in tools)
with tempfile.TemporaryDirectory(dir=directory) as tmp:
    venv.EnvBuilder(with_pip=False).create(tmp)
    subprocess.run([str(Path(tmp, "bin/python")), "-I", "-c", "import sqlite3, ssl"], check=True)
version = "2.338.2"
output = subprocess.check_output(["/home/runner/bin/Runner.Listener", "--version"], text=True)
assert version in output.splitlines()
print(json.dumps({"uid": os.getuid(), "gid": os.getgid(), "runner_version": version,
                  "machine": platform.machine(), "python": platform.python_version(),
                  "private_tmpfs": True, "venv_without_pip": True, "docker_socket": False}))
"""


def start(name, path):
    reservations = sorted(p.stem for p in ROOT.glob("*.json"))
    if reservations:
        raise ValueError("finish the existing rehearsal first: " + ", ".join(reservations))
    if ids("container", "ls", "-aq", "--filter", f"name=^/{re.escape(name)}$"):
        raise ValueError("Docker already has this container name")
    before, image_ids = stocks()
    state = {"name": name, "owner": secrets.token_hex(16), "daemon": docker("info", "-f", "{{.ID}}"),
             "since": int(time.time()) - 2, "before": before, "initial_image_ids": image_ids,
             "pin_preexisting": image_info() is not None, "image": IMAGE, "forced_remove": False}
    state["owned_before"] = owned(state)
    save(path, state)
    if not state["pin_preexisting"]:
        docker("pull", "--platform", "linux/amd64", IMAGE, timeout=1800)
    image = image_info()
    if not image or (image["Os"], image["Architecture"]) != ("linux", "amd64"):
        raise ValueError("the pinned image must resolve to linux/amd64")
    state["image_id"] = image["Id"]
    save(path, state)
    cid = docker("run", "--detach", "--rm", "--pull=never", "--platform", "linux/amd64",
                 "--name", name, "--label", f"{LABEL}={state['owner']}", "--user", "1001:1001",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                 "--network", "bridge", "--workdir", "/home/runner",
                 "--tmpfs", "/work/inventory:rw,exec,nosuid,nodev,size=1536m,uid=1001,gid=1001,mode=0700",
                 "--entrypoint", "/bin/bash", IMAGE, "-c",
                 'deadline=$((SECONDS+1200)); while [[ ! -f /tmp/rpe-runner.done ]]; do '
                 '(( SECONDS < deadline )) || exit 124; sleep 1; done')
    state["id"] = cid
    save(path, state)
    actual = json.loads(docker("inspect", cid))[0]
    host = actual["HostConfig"]
    state["auto_remove"] = host["AutoRemove"]
    if (actual["Name"] != "/" + name or owned(state) != [cid]
            or not host["AutoRemove"] or host["Privileged"] or host["Binds"]
            or actual["Config"]["User"] != "1001:1001" or host["CapDrop"] != ["ALL"]
            or host["NetworkMode"] != "bridge" or set(host["Tmpfs"]) != {"/work/inventory"}
            or "no-new-privileges" not in host["SecurityOpt"]
            or any(m["Type"] != "tmpfs" for m in actual["Mounts"])):
        raise ValueError("created container does not match isolation requirements")
    state["docker_events"] = events(state, cid)
    save(path, state)
    runtime = json.loads(docker("exec", cid, "python3", "-I", "-B", "-c", PROBE))
    return {"id": cid, "name": name, "auto_remove": True, "image": IMAGE, "runtime": runtime,
            "before": before, "owned_before": state["owned_before"], "docker_events": state["docker_events"]}


def cleanup_image(state):
    image = image_info()
    if not image:
        return "not_present"
    if state["pin_preexisting"] or image["Id"] in state["initial_image_ids"]:
        return "retained_preexisting"
    if state.get("image_id", image["Id"]) != image["Id"]:
        raise ValueError("pinned image identity changed")
    if ids("container", "ls", "-aq", "--filter", "ancestor=" + image["Id"]):
        return "retained_in_use"
    refs = set(image.get("RepoTags") or []) | set(image.get("RepoDigests") or [])
    if refs - {IMAGE}:
        return "retained_shared_reference"
    docker("image", "rm", IMAGE, timeout=90)
    if image_info() or image["Id"] in ids("image", "ls", "-aq", "--no-trunc"):
        raise ValueError("Docker still lists the staged image after removal")
    return "removed"


def finish(name, path):
    expected = os.environ.get("RPE_INVENTORY_EXPECTED_CONTAINER_ID")
    if expected is not None and not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("invalid expected container ID")
    if not path.exists():
        if expected is not None:
            raise ValueError("missing original container reservation")
        # A start rejected before reserving this name never pulled an image.
        # Never act on an unjournaled, pre-existing container of the same name.
        if ids("container", "ls", "-aq", "--filter", f"name=^/{re.escape(name)}$"):
            raise ValueError("container with this name has no matching reservation")
        return {"name": name, "id": None, "containers_remaining": 0,
                "image_cleanup": "no_reservation", "auto_remove": False,
                "natural_exit": False, "auto_destroy": False, "forced_remove": False}
    state = json.loads(path.read_text())
    if expected is not None and state.get("id") != expected:
        raise ValueError("reservation differs from the expected container ID")
    if state["name"] != name or state["daemon"] != docker("info", "-f", "{{.ID}}"):
        raise ValueError("reservation does not match this Docker daemon and name")
    matches = owned(state)
    cid = state.get("id") or next(iter(matches), None)
    if matches:
        if matches != [cid]:
            raise ValueError("container ownership is ambiguous")
        actual = json.loads(docker("inspect", cid))[0]
        if actual["Name"] != "/" + name or actual["Config"]["Labels"].get(LABEL) != state["owner"]:
            raise ValueError("container identity mismatch")
        state.update(id=cid, auto_remove=actual["HostConfig"]["AutoRemove"])
        if actual["State"]["Running"]:
            try:
                docker("exec", cid, "touch", DONE)
            except RuntimeError:
                state["marker_sent"] = False  # Already exiting, paused, or otherwise unavailable.
            else:
                state["marker_sent"] = True
        save(path, state)
        deadline = time.monotonic() + 20
        while owned(state) and time.monotonic() < deadline:
            time.sleep(0.3)
        if owned(state) == [cid]:
            state["forced_remove"] = True
            save(path, state)
            docker("container", "rm", "-f", cid)
    log = events(state, cid) if cid else []
    state["docker_events"] = log
    save(path, state)
    remaining = owned(state)
    if remaining:
        raise ValueError("owned containers remain")
    cleanup = cleanup_image(state)
    after, _ = stocks()
    result = {"name": name, "id": cid, "image": IMAGE, "auto_remove": state.get("auto_remove", False),
              "marker_sent": state.get("marker_sent", False), "forced_remove": state["forced_remove"],
              "natural_exit": not state["forced_remove"] and any(row.get("exit_code") == 0 for row in log),
              "auto_destroy": bool(state.get("auto_remove")) and not state["forced_remove"]
                              and any(row["action"] == "destroy" for row in log),
              "docker_events": log, "containers_remaining": len(remaining), "owned_after": remaining,
              "owned_before": state["owned_before"], "image_cleanup": cleanup,
              "before": state["before"], "after": after}
    path.unlink()
    path.with_suffix(".tmp").unlink(missing_ok=True)
    return result


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in {"start", "finish"}:
        raise ValueError("usage: bash inventory_rehearsal_wsl.sh {start|finish} NAME")
    action, name = sys.argv[1:]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", name):
        raise ValueError("invalid rehearsal container name")
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = os.fstat(fd)
        if mode.st_uid != os.getuid() or stat.S_IMODE(mode.st_mode) != 0o700:
            raise PermissionError("expected a private state directory owned by this user")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = ROOT / (name + ".json")
        data = start(name, path) if action == "start" else finish(name, path)
        print(json.dumps(data, sort_keys=True), flush=True)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
PY
