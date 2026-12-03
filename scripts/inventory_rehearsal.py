"""Run and audit a one-job inventory rehearsal on a Windows/WSL Docker host."""

import argparse
import base64
from contextlib import contextmanager, redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
REPO = "Audrey-cn/rpe-harness"
WORKFLOW = "inventory-rehearsal.yml"
WORKFLOW_PATH = ".github/workflows/" + WORKFLOW
ROOT = "/work/inventory"
PYTHON = ROOT + "/venv/bin/python"
WINDOW = "Cancellation observation window"
LABEL = "rpe-inventory-rehearsal"
TERMINAL = {"preflight-failure": "failure", "cancel": "cancelled", "success": "success", "in-flight": "success"}
SESSION = r"/tmp/rpe-inventory\.[A-Za-z0-9]{8}"
SHA256 = r"[a-f0-9]{64}"
RESUME_SCHEMA = "rpe.inventory-rehearsal-resume/v1"

# Only emit process identities. The worker's arguments/environment may contain
# private job information. Linux start ticks disambiguate reuse of a PID.
RUNNER_PROCESSES = """
import json, os
from pathlib import Path
executables = {Path("/home/runner/bin", "Runner." + role.title()).resolve(): role
               for role in ("listener", "worker")}
processes = {}
for directory in Path("/proc").glob("[0-9]*"):
    try:
        role = executables.get((directory / "exe").readlink())
        if role is None or directory.stat().st_uid != os.getuid():
            continue
        fields = (directory / "stat").read_text().rsplit(") ", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        continue
    if role in processes:
        raise RuntimeError("multiple runner processes for " + role)
    processes[role] = {"pid": int(directory.name), "start_ticks": int(fields[19])}
print(json.dumps(processes))
"""


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(argv, *, data=None, timeout=90):
    proc = subprocess.run(argv, input=data, capture_output=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} exited {proc.returncode}: "
                           + proc.stderr.decode(errors="replace")[-800:].strip())
    return proc.stdout


def gh(path, *args):
    return run(["gh", "api", *args, "repos/" + REPO + path])


def get(path):
    return json.loads(gh(path))


def pages(path):
    # tojson emits one compact JSON document per page on both old and new gh clients.
    raw = gh(path, "--paginate", "--jq", "tojson")
    require(raw.strip(), "GitHub returned no pagination data")
    return [json.loads(line) for line in raw.splitlines()]


def runners():
    return [r for page in pages("/actions/runners?per_page=100") for r in page["runners"]]


def release_state():
    refs = [r for page in pages("/git/matching-refs/tags?per_page=100") for r in page]
    releases = [r for page in pages("/releases?per_page=100") for r in page]
    return {"tags": {r["ref"]: r["object"]["sha"] for r in refs},
            "releases": {str(r["id"]): [r["tag_name"], r["draft"], r["published_at"],
                                        sorted(a["id"] for a in r["assets"])] for r in releases}}


def wait(check, *, timeout, description):
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise TimeoutError(description)
        time.sleep(2)


def save(path, obj):
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with tmp:
            json.dump(obj, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    if os.name == "nt":
        return  # Opening a directory handle for fsync is a POSIX operation.
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class ReceiptBusyError(RuntimeError):
    """Another coordinator has already acquired this evidence directory's lock."""


@contextmanager
def receipt_lock(path):
    # Every receipt replacement changes inode. Keep a stable lock for this directory.
    fd = os.open(path.parent / ".coordinator.lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            # Nonblocking flock reports EWOULDBLOCK; the Windows CRT uses EACCES.
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK) or (os.name == "nt" and exc.errno == errno.EACCES):
                raise ReceiptBusyError("another coordinator holds this evidence directory") from exc
            raise
        yield
    finally:
        os.close(fd)


class WSL:
    def __init__(self, host, distro):
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host), "invalid SSH alias")
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", distro), "invalid WSL distribution")
        self.host = host
        self.distro = distro
        self.ssh = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host]
        self.wsl = f"wsl.exe -d {distro} --exec "

    def shell(self, text, timeout=180):
        return run([*self.ssh, self.wsl + "/bin/bash -s"],
                   data=("set -euo pipefail\n" + text + "\n").encode(), timeout=timeout)

    def pipe(self, content, command):
        encoded = base64.encodebytes(content).decode("ascii")
        return self.shell("base64 -d <<'RPE_PAYLOAD' | " + command + "\n" + encoded + "RPE_PAYLOAD")

    def register(self, name):
        # The account credential stays on the controller. Only the short-lived runner
        # registration token travels over SSH stdin, never in argv, files or receipts.
        script = f"""set -eu
umask 077
cd /home/runner
IFS= read -r ACTIONS_RUNNER_INPUT_TOKEN
export ACTIONS_RUNNER_INPUT_TOKEN
./config.sh --unattended --ephemeral --disableupdate --no-default-labels --labels {LABEL} \\
  --runnergroup Default --url https://github.com/{REPO} --work _work --name {name} >/tmp/register.log 2>&1
"""
        self.pipe(script.encode(), f"docker exec -i {name} sh -c 'cat > /tmp/register'")
        token = gh("/actions/runners/registration-token", "--method", "POST", "--jq", ".token").strip()
        require(token and b"\n" not in token, "invalid registration response")
        # The listener's first service-discovery request can itself take 100s
        # before it retries. Let the SDK finish that retry before reclaiming it.
        run([*self.ssh, self.wsl + f"docker exec -i {name} bash /tmp/register"],
            data=token + b"\n", timeout=300)


LOG_PENDING = "completed job log is not available yet"


def public_log(run_id, job_id):
    def available():
        for source, path in (("run_archive", f"/actions/runs/{run_id}/logs"),
                             ("job_log", f"/actions/jobs/{job_id}/logs")):
            try:
                raw = gh(path)
            except RuntimeError as exc:
                if "HTTP 404" in str(exc):
                    continue
                raise
            if not raw:
                continue
            if source == "run_archive" or raw.startswith(b"PK"):
                with ZipFile(io.BytesIO(raw)) as archive:
                    files = [n for n in archive.namelist() if "/" not in n and n.endswith(".txt")]
                    if not files:
                        continue
                    require(len(files) == 1, "ambiguous completed job log")
                    content = archive.read(files[0])
            else:
                content = raw
            if content.strip():
                return content.decode("utf-8-sig").splitlines(), hashlib.sha256(raw).hexdigest(), source
    lines, digest, source = wait(available, timeout=90, description=LOG_PENDING)
    summaries = []
    for line in lines:
        _, sep, tail = line.partition(" {")
        if sep:
            try:
                obj = json.loads("{" + tail)
            except ValueError:
                continue
            if isinstance(obj, dict) and "release_approval" in obj:
                summaries.append(obj)
    warnings = [line for line in lines if node_warning(line)]
    return {"summaries": summaries, "node_compatibility_warnings": len(warnings),
            "log_sha256": digest, "source": source}


def node_warning(message):
    return bool(re.search(r"node(?:\.js)?\s*20", message, re.I)
                and re.search(r"deprecat|forc(?:e|ing)|no longer supported", message, re.I))


class Rehearsal:
    def __init__(self, wsl, session, case, target, evidence, *, instance=None):
        self.host = wsl
        self.instance = instance or uuid.uuid4().hex[:16]
        self.name = "rpe-inventory-rehearsal-" + self.instance
        self.title = "Inventory rehearsal " + self.instance
        self.helper = session + "/wsl.sh"
        self.case = case
        self.target = target
        self.path = evidence / (case + ".json")
        self.record = {"version": 2, "case": case, "target": target, "name": self.name,
                       "runner_instance": self.instance}
        self.run_id = None
        self.runner_id = None
        self.start_attempted = self.registration_attempted = self.dispatch_attempted = False
        self.recovery_start = None
        self.terminal_owner_confirmed = False

    @classmethod
    def from_receipt(cls, path):
        require(not path.is_symlink(), "expected the original receipt")
        record = json.loads(path.read_bytes())
        case, instance, target = (record[k] for k in ("case", "runner_instance", "target"))
        require(record.get("version") == 2 and case in TERMINAL and path.name == case + ".json"
                and re.fullmatch(r"[0-9a-f]{16}", instance) and re.fullmatch(r"[0-9a-f]{40}", target),
                "invalid rehearsal receipt")
        target_record = json.loads((path.parent / "target.json").read_bytes())
        context = {k: record[k] for k in ("host", "distro", "remote_helper", "helper_sha256")}
        require(target_record["target"] == target
                and target_record["coordinator"] == dict(context, evidence=str(path.parent.resolve())),
                "receipt differs from original coordinator or target")
        require(re.fullmatch(SESSION + r"/wsl\.sh", context["remote_helper"])
                and re.fullmatch(SHA256, context["helper_sha256"]), "invalid remote helper identity")
        host = WSL(context["host"], context["distro"])
        item = cls(host, context["remote_helper"].removesuffix("/wsl.sh"), case, target, path.parent,
                   instance=instance)
        require(record["name"] == item.name and item.helper == record["remote_helper"], "invalid runner name")
        item.record = record
        if record["status"] == "passed" and record.get("cleanup_complete") is True:
            return item
        verified = "verified_result" in record
        log_only = (record["status"] == "failed" and record.get("cleanup_complete") is True
                    and record.get("error") in (LOG_PENDING, "expected one complete job log")
                    and TERMINAL[case] == "success" and (
                        "collected_material_sha256" in record or ("active_job" in record and "adopted_check_sha256" in record))
                    and not any(k in record for k in ("verified_result", "log", "dispatch_evidence")))
        require(log_only or (record["status"] == "started" and (verified or not any(
            k in record for k in ("cleanup_complete", "container_cleanup", "runner_cleanup")))),
            "receipt is outside a recoverable checkpoint")
        container, runner = record["container"], record["runner"]
        require(re.fullmatch(SHA256, container["id"]) and container["name"] == item.name
                and container["auto_remove"] is True
                and re.fullmatch(r"ghcr\.io/actions/actions-runner@sha256:" + SHA256, container["image"])
                and runner["name"] == item.name and type(runner["id"]) is int and runner["id"] > 0
                and runner["ephemeral"] is True and isinstance(record["release_before"], dict),
                "invalid saved container or runner")
        item.runner_id = runner["id"]
        expected = item.inputs()
        require(record.get("dispatch_inputs", expected) == expected, "saved dispatch inputs do not match")
        if "dispatch_intent" in record:
            intent = record["dispatch_intent"]
            require(type(intent["attempt"]) is int and intent["attempt"] == 1
                    and intent["inputs"] == expected and record.get("dispatch_inputs") == expected
                    and type(intent["created_unix"]) in (int, float), "invalid dispatch intent")
        item.start_attempted = item.registration_attempted = True
        item.dispatch_attempted = "dispatch_intent" in record
        if "active_job" in record:
            active = record["active_job"]
            item.run_id = record["run_id"]
            require(TERMINAL[case] == "success" and item.dispatch_attempted
                    and type(item.run_id) is int and item.run_id > 0 and active["run_id"] == item.run_id
                    and active["run_attempt"] == 1 and type(active["job_id"]) is int and active["job_id"] > 0
                    and active["runner_id"] == item.runner_id and active["container_id"] == container["id"]
                    and record["listener_intent"] == {"run_id": item.run_id, "runner_id": item.runner_id}
                    and active["status"] == "in_progress", "invalid active job checkpoint")
            processes = active["processes"]
            require(processes.keys() == {"listener", "worker"} and all(
                type(row[k]) is int and row[k] > 0 for row in processes.values() for k in ("pid", "start_ticks"))
                and processes["listener"]["pid"] != processes["worker"]["pid"], "invalid saved runner processes")
        elif not verified and not log_only:
            require(not any(k in record for k in ("run_id", "listener_intent", "run", "job")),
                    "resume needs a registered, unbound dispatch, or observed active job checkpoint")
        if verified or log_only:
            item.run_id = record["run_id"]
            require(TERMINAL[case] == "success" and item.dispatch_attempted
                    and record["listener_intent"] == {"run_id": item.run_id, "runner_id": item.runner_id},
                    "invalid verified result identity")
        if verified:
            require(record["verified_result"] == item.result_checkpoint(), "invalid verified result checkpoint")
        return item

    def remember(self, key, value):
        self.record[key] = value
        save(self.path, self.record)
        return value

    def inside(self, *argv):
        return self.host.shell("docker exec " + self.record["container"]["id"] + " " + shlex.join(argv))

    def capture(self):
        return json.loads(self.inside(PYTHON, "-I", "-B", ROOT + "/inventory_rehearsal_material.py",
                                      "capture", "--root", ROOT, "--target", self.target))

    def find_run(self, *, require_target=True):
        # No branch/status filter: a matching instance on a different ref must fail closed.
        page, matches = 1, set()
        while True:
            results = get(f"/actions/workflows/{WORKFLOW}/runs?per_page=100&page={page}")
            rows = results["workflow_runs"]
            for r in rows:
                if r["display_title"] == self.title:
                    require(self.matches_run(r, require_target), "workflow identity mismatch")
                    matches.add(r["id"])
            require(len(matches) <= 1, "ambiguous workflow dispatch")
            if len(rows) < 100:
                return next(iter(matches), None)
            page += 1

    def matches_run(self, r, require_target=True):
        return (r["display_title"] == self.title and (not require_target or r["head_sha"] == self.target)
                and type(r["id"]) is int and r["id"] > 0 and r["run_attempt"] == 1
                and r["path"] == WORKFLOW_PATH and r["event"] == "workflow_dispatch" and r["head_branch"] == "main")

    def workflow_run(self, *, require_target=True):
        def identified():
            try:
                r = get(f"/actions/runs/{self.run_id}")
            except RuntimeError as exc:
                if re.search(r"\bHTTP 404\b", str(exc)):
                    return None
                raise
            belongs = r["id"] == self.run_id and self.matches_run(r, require_target)
            if not belongs:
                self.remember("pending_run_identity", {key: r.get(key) for key in
                              ("id", "display_title", "head_sha", "run_attempt", "path", "event", "head_branch")})
                # GitHub can briefly use the workflow name as the run title.
                # A different run ID, ref, attempt or resolved instance is final.
                require(r["id"] == self.run_id and self.matches_run({**r, "display_title": self.title}, require_target)
                        and r["display_title"] in ("", r.get("name", "Inventory Rehearsal (No Publish)")),
                        "workflow identity mismatch")
            return r if belongs else None
        # workflow_dispatch may acknowledge the run before GitHub resolves run-name.
        try:
            return wait(identified, timeout=35, description="workflow identity mismatch")
        except TimeoutError as exc:
            raise RuntimeError("workflow identity mismatch") from exc

    def job(self):
        jobs = get(f"/actions/runs/{self.run_id}/jobs")["jobs"]
        if not jobs:
            return None
        require(len(jobs) == 1 and jobs[0]["labels"] == [LABEL], "unexpected job/runner label")
        job = jobs[0]
        if job["runner_id"]:
            require(job["runner_id"] == self.runner_id and job["runner_name"] == self.name,
                    "job assigned to a different runner")
        return job

    def check_lane(self):
        registrations = runners()
        if self.runner_id is not None:
            ours = [r for r in registrations if r["name"] == self.name or r["id"] == self.runner_id]
            require(len(ours) == 1, "original registration not uniquely present")
            self.verify_registry_row(ours[0])
        foreign = [r["name"] for r in registrations if r["name"] != self.name
                   and any(label["name"] == LABEL for label in r["labels"])]
        require(not foreign, "another runner holds the rehearsal label")
        for status in ("queued", "in_progress", "waiting", "requested", "pending"):
            active = get(f"/actions/workflows/{WORKFLOW}/runs?status={status}&per_page=100")
            require(all(r["id"] == self.run_id for r in active["workflow_runs"]),
                    "another rehearsal is already active")

    def active_window(self):
        job = self.job()
        if not job:
            return None
        require(job["status"] != "completed", "job ended before the observation window")
        steps = {s["name"]: s for s in job["steps"]}
        if (job["status"] == "in_progress" and job["runner_id"] == self.runner_id
                and steps.get("Read-only preflight", {}).get("conclusion") == "success"
                and steps.get(WINDOW, {}).get("status") == "in_progress"):
            return {"job_id": job["id"], "runner_id": job["runner_id"], "status": job["status"],
                    "preflight": "success", "window": steps[WINDOW], "observed_unix": time.time()}

    def inputs(self):
        before = self.record["material_before"]
        require(before["release_ref"] == self.target and before["unique_succeeded_host_runs"] == 6
                and before["check_records"] == 0, "unexpected starting inventory")
        pin = before["checkpoint_sha256"]
        require(re.fullmatch(SHA256, pin), "invalid prepared checkpoint SHA")
        if self.case == "preflight-failure":
            pin = ("0" if pin[0] != "0" else "1") + pin[1:]
        return {"inventory_run_sha256": pin, "runner_instance": self.instance,
                "cancellation_probe": "true" if self.case in ("cancel", "in-flight") else "false"}

    def prime_checkout(self):
        """Seed Git's init template inside this one container, pinned to the remote target."""
        started = time.monotonic()
        ref = "refs/remotes/origin/main"
        repo = HERE.parent.resolve()
        tree = run(["git", "-C", str(repo), "rev-parse", self.target + "^{tree}"]).decode().strip()
        with tempfile.TemporaryDirectory(prefix="rpe-checkout-") as tmp:
            seed = Path(tmp) / "seed.git"
            run(["git", "init", "--bare", "--template=", str(seed)])
            git = ["git", "-C", str(seed)]
            run([*git, "fetch", "--quiet", "--no-tags", "--depth=1", repo.as_uri(), self.target + ":" + ref])
            run([*git, "fsck", "--strict", "--no-dangling", self.target])
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                for key in ("objects", "refs", "shallow"):
                    if (seed / key).exists():
                        archive.add(seed / key, arcname=key)
        packed = time.monotonic()
        data = buffer.getvalue()
        directory = "/tmp/rpe-git-template"
        probe = "/tmp/rpe-template-check"
        cid = self.record["container"]["id"]
        self.inside("mkdir", "-m", "0700", directory)
        self.host.pipe(data, f"docker exec -i {cid} tar --no-same-owner -xzf - -C {directory}")
        transferred = time.monotonic()
        self.inside("git", "init", "--quiet", "--template=" + directory, probe)
        actual = self.inside("git", "-C", probe, "rev-parse", ref, ref + "^{tree}").decode().splitlines()
        require(actual == [self.target, tree], "checkout template commit or tree mismatch")
        self.inside("git", "-C", probe, "fsck", "--strict", "--no-dangling", self.target)
        self.inside("git", "config", "--global", "init.templateDir", directory)
        finished = time.monotonic()
        self.remember("checkout_cache", {"prepared": True, "target": self.target, "tree": tree, "container_id": cid,
                      "archive_bytes": len(data), "archive_sha256": hashlib.sha256(data).hexdigest(),
                      "build_seconds": packed - started, "transfer_seconds": transferred - packed,
                      "verify_install_seconds": finished - transferred, "elapsed_seconds": finished - started})

    def prepare_and_register(self, archive):
        self.remember("release_before", release_state())
        self.start_attempted = True
        self.remember("container", json.loads(self.host.shell(f"bash {self.helper} start {self.name}", timeout=1860)))
        if self.record.get("checkout_cache_requested"):
            self.prime_checkout()
        self.host.pipe(archive.read_bytes(), f"docker exec -i {self.name} tar --no-same-owner -xzf - -C {ROOT}")
        self.inside("python3", "-I", "-B", ROOT + "/bootstrap.py", self.target)
        self.remember("material_before", self.capture())
        self.inputs()
        require(not any(r["name"] == self.name for r in runners()), "runner name already registered")
        self.check_lane()
        self.registration_attempted = True
        self.host.register(self.name)
        registered = wait(lambda: next((r for r in runners() if r["name"] == self.name), None),
                          timeout=30, description="registered runner not visible")
        self.runner_id = registered["id"]
        self.verify_registration(registered)
        self.remember("runner", {"id": self.runner_id, "name": self.name, "ephemeral": True})

    def verify_registry_row(self, row):
        require(row["id"] == self.runner_id and row["name"] == self.name and row["busy"] is False
                and row["status"] == "offline" and [label["name"] for label in row["labels"]] == [LABEL],
                "runner does not match the original offline registration")

    def verify_registration(self, registered):
        self.verify_registry_row(registered)
        config = json.loads(self.inside("cat", "/home/runner/.runner").decode("utf-8-sig"))
        require(config["ephemeral"] is True and config["agentId"] == self.runner_id
                and config["agentName"] == self.name, "runner identity mismatch")

    def revalidate_helper(self):
        helper = self.host.shell("sha256sum " + self.helper).decode().split()
        require(helper == [self.record["helper_sha256"], self.helper], "WSL helper changed")

    def revalidate_container(self):
        self.revalidate_helper()
        container = self.record["container"]
        actual = json.loads(self.host.shell("docker inspect --type container --format '{{json .}}' " + container["id"]))
        require(actual["Id"] == container["id"] and actual["Name"] == "/" + self.name
                and actual["State"]["Running"] is True and actual["HostConfig"]["AutoRemove"] is True
                and actual["Config"]["Image"] == container["image"], "original container identity mismatch")

    def revalidate_receiver(self):
        self.revalidate_container()
        rows = [r for r in runners() if r["id"] == self.runner_id or r["name"] == self.name]
        require(len(rows) == 1, "original registration not uniquely present")
        self.verify_registration(rows[0])
        require(self.capture() == self.record["material_before"], "original prepared inventory changed")
        self.recovery_time("reattached", container_id=self.record["container"]["id"], runner_id=self.runner_id,
                           checkpoint_sha256=self.record["material_before"]["checkpoint_sha256"])

    def recovery_time(self, event, **fields):
        if self.recovery_start is not None:
            self.remember("recovery", {**self.record["recovery"], **fields, event + "_unix": time.time(),
                                       event + "_elapsed_seconds": time.monotonic() - self.recovery_start})

    def dispatch_and_bind(self):
        inputs = self.inputs()
        adopting = "dispatch_intent" in self.record
        if not adopting:
            self.check_lane()
            require(not self.find_run(), "instance already has a dispatch without a local intent")
            require(get("/commits/main")["sha"] == self.target, "main changed after material preparation")
            self.remember("dispatch_inputs", inputs)
            # A crash anywhere from this durable write through binding is ambiguous.
            # Resume observes GitHub. It can never submit a second request.
            self.remember("dispatch_intent", {"attempt": 1, "inputs": inputs, "created_unix": time.time()})
            self.dispatch_attempted = True
            url = run(["gh", "workflow", "run", WORKFLOW, "-R", REPO, "--ref", "main", "--json"],
                      data=json.dumps(inputs).encode()).decode().strip()
            match = re.fullmatch(r"https://github.com/" + REPO + r"/actions/runs/(\d+)", url)
            if match:
                self.run_id = int(match[1])
        else:
            require(self.record["dispatch_intent"]["inputs"] == inputs, "dispatch intent changed")
        if not self.run_id:
            self.run_id = wait(self.find_run, timeout=60, description="dispatch not visible; original intent retained")
        identified = self.workflow_run()
        require(identified["status"] in {"queued", "requested", "pending", "waiting"},
                "run is outside the pre-listener recovery checkpoint")
        job = wait(self.job, timeout=35, description="original job not visible before listener activation")
        require(job["status"] == "queued" and not job["runner_id"],
                "job is outside the pre-listener recovery checkpoint")
        self.check_lane()
        self.remember("run_id", self.run_id)
        self.recovery_time("bound", binding="adopted_existing" if adopting else "first_submission",
                           run_id=self.run_id)

    def activate_and_verify(self):
        cid = self.record["container"]["id"]
        self.remember("listener_intent", {"run_id": self.run_id, "runner_id": self.runner_id})
        # The inventory parser needs a literal runs-on label. Pin the allowed job
        # before connecting so that a concurrent dispatch cannot use this fixture.
        hook = f'test "$GITHUB_RUN_ID" = "{self.run_id}" && test "$GITHUB_RUN_ATTEMPT" = "1"\n'
        self.host.pipe(hook.encode(), f"docker exec -i {cid} sh -c "
                       "'cat > /tmp/rpe-job-identity.sh && chmod 700 /tmp/rpe-job-identity.sh'")
        listener = ("cd /home/runner && export PATH=/work/inventory/venv/bin:/usr/local/bin:/usr/bin:/bin "
                    "ACTIONS_RUNNER_HOOK_JOB_STARTED=/tmp/rpe-job-identity.sh "
                    "RPE_INVENTORY_RUN=/work/inventory/state/check-run "
                    "RPE_INVENTORY_BATCH=/work/inventory/state/private-batch && exec ./run.sh >/tmp/listener.log 2>&1")
        self.host.shell("docker exec -d " + cid + " bash -c " + shlex.quote(listener))
        print(f"{self.case}: https://github.com/{REPO}/actions/runs/{self.run_id}", flush=True)
        if self.case == "cancel":
            observation = wait(self.active_window, timeout=180, description="running cancellation step not observed")
            self.remember("before_cancel", observation)
            gh(f"/actions/runs/{self.run_id}/cancel", "--method", "POST")
            self.remember("cancel_requested_unix", time.time())
        if self.case == "in-flight":
            observation = wait(self.active_window, timeout=480, description="running observation step not seen")
            require(self.checkpoint_active_job(observation), "runner processes disappeared before the checkpoint")
        self.collect_result()

    def runner_processes(self):
        return json.loads(self.inside("python3", "-I", "-B", "-c", RUNNER_PROCESSES))

    def checkpoint_active_job(self, observation):
        processes = self.runner_processes()
        if processes.keys() != {"listener", "worker"}:
            return False
        self.remember("active_job", {**observation, "run_id": self.run_id, "run_attempt": 1,
                                    "container_id": self.record["container"]["id"], "processes": processes})
        return True

    def original_job(self):
        job = self.job()
        saved = self.record["active_job"]
        require(job and job["id"] == saved["job_id"] and job["run_id"] == self.run_id
                and job["runner_id"] == self.runner_id and job.get("run_attempt", 1) == saved["run_attempt"]
                and job["status"] in {"in_progress", "completed"}, "original job identity mismatch")
        return job

    def reattach_active_job(self):
        self.revalidate_container()
        before = self.record["material_before"]
        material = self.capture()
        require(all(before[k] == material[k] for k in ("release_ref", "checkpoint_sha256", "protected_sha256",
                                                       "host_evidence")), "original job materials changed")
        active = self.record["active_job"]
        require(self.find_run() == self.run_id and self.workflow_run()["status"] in {"in_progress", "completed"},
                "original active workflow identity mismatch")
        job = self.original_job()
        processes = self.runner_processes()
        require(all(active["processes"].get(role) == row for role, row in processes.items()),
                "original listener or worker was replaced")
        rows = [r for r in runners() if r["id"] == self.runner_id or r["name"] == self.name]
        require(len(rows) <= 1 and all(r["id"] == self.runner_id and r["name"] == self.name
                and [label["name"] for label in r["labels"]] == [LABEL] for r in rows),
                "original active registration was replaced")
        live = processes == active["processes"] and rows and rows[0]["busy"] and rows[0]["status"] == "online"
        if job["status"] != "completed" and not live:
            # The worker and ephemeral registration can retire before GitHub exposes
            # the terminal state. Only that same assigned job can settle this race.
            job = wait(lambda: (j if (j := self.original_job())["status"] == "completed" else None),
                       timeout=25, description="original job has no matching live listener and worker")
        self.recovery_time("reattached", container_id=active["container_id"], runner_id=self.runner_id,
                           checkpoint_sha256=before["checkpoint_sha256"], processes=processes)
        evidence = {}
        if material["attempts"] == material["check_records"] == 1:
            original, = material["records"]
            require(original["checkpoint_sha256"] == before["checkpoint_sha256"] and original["gate_passed"]
                    and re.fullmatch(SHA256, original["sha256"]), "success evidence mismatch at reconnection")
            evidence["check_record_sha256"] = original["sha256"]
            pinned = self.record.get("adopted_check_sha256")
            if pinned is None:
                self.remember("adopted_check_sha256", original["sha256"])
            else:
                require(pinned == original["sha256"], "original verification record changed")
        self.recovery_time("bound", binding="adopted_active_job", run_id=self.run_id,
                           job_id=job["id"], job_status=job["status"], **evidence)

    def collect_result(self):
        def completed():
            run = self.workflow_run()
            if run["status"] == "in_progress" and self.case == "success" and "active_job" not in self.record:
                job = self.job()
                if job and job["status"] == "in_progress" and job["runner_id"] == self.runner_id:
                    self.checkpoint_active_job({"job_id": job["id"], "runner_id": self.runner_id,
                                                "status": "in_progress", "observed_unix": time.time()})
            return run if run["status"] == "completed" else None

        final = wait(completed, timeout=370, description="workflow did not finish")
        def completed_job():
            job = self.original_job() if "active_job" in self.record else self.job()
            return job if job and job["status"] == "completed" else None

        job = wait(completed_job, timeout=25, description="original job has no terminal result")
        require(job["runner_id"] == self.runner_id, "missing final job owner")
        self.terminal_owner_confirmed = True
        self.remember("run", {k: final[k] for k in ("id", "head_sha", "display_title", "run_attempt", "conclusion",
                                                     "created_at", "updated_at", "html_url")})
        self.remember("material_after", self.capture())
        self.remember("job", {k: job[k] for k in ("id", "runner_name", "runner_id", "started_at", "completed_at",
                                                  "status", "conclusion", "labels", "steps")})
        self.remember("uploaded_artifacts", get(f"/actions/runs/{self.run_id}/artifacts")["total_count"])
        annotations = [a for page in pages(f"/check-runs/{job['id']}/annotations?per_page=100") for a in page]
        self.remember("node_warning_annotations", sum(node_warning(a["message"]) for a in annotations))
        if final["conclusion"] == job["conclusion"] == TERMINAL[self.case] == "success":
            self.remember("collected_material_sha256", self.material_digest())
        log = self.remember("log", public_log(self.run_id, job["id"]))
        self.validate_collected_result(final, job, log)
        save(self.path, self.record)

    def validate_collected_result(self, final, job, log):
        before, after = self.record["material_before"], self.record["material_after"]
        pin = self.inputs()["inventory_run_sha256"]
        steps = {s["name"]: s["conclusion"] for s in job["steps"]}
        require(final["conclusion"] == job["conclusion"] == TERMINAL[self.case], "unexpected run or job conclusion")
        checkout, = [s for s in steps if s.startswith("Run actions/checkout@")]
        require(steps["Confirm runner assignment"] == steps[checkout] == "success" and self.record["uploaded_artifacts"] == 0,
                "runner assignment, checkout or artifact check failed")
        require(not self.record["node_warning_annotations"] and not log["node_compatibility_warnings"],
                "Node 20 compatibility warning remains")
        verify = TERMINAL[self.case] == "success"
        expected = "error" if self.case == "preflight-failure" else "ready"
        summaries = log["summaries"]
        require(len(summaries) == (2 if verify else 1) and summaries[0]["status"] == expected
                and summaries[0]["read_only"] and all(s["release_approval"] is False for s in summaries),
                "unexpected public workflow summaries")
        if expected == "ready":
            require(summaries[0]["checkpoint_sha256"] == pin and summaries[0]["release_ref"] == self.target
                    and summaries[0]["registered_locally"] and summaries[0]["github_actions_context"],
                    "preflight did not validate the pinned materials on the registered runner")
        window = {"cancel": "cancelled", "in-flight": "success"}.get(self.case, "skipped")
        require(steps["Read-only preflight"] == ("failure" if expected == "error" else "success")
                and steps[WINDOW] == window
                and steps["Verify inventory"] == ("success" if verify else "skipped"),
                "expected workflow steps did not execute")
        if verify:
            require(summaries[-1]["gate_passed"] and before["attempts"] == 0
                    and after["attempts"] == after["check_records"] == 1
                    and sum(s["name"] == "Verify inventory" for s in job["steps"]) == 1
                    and after["records"][0]["checkpoint_sha256"] == pin and after["records"][0]["gate_passed"]
                    and before["protected_sha256"] == after["protected_sha256"]
                    and before["host_evidence"] == after["host_evidence"], "success evidence mismatch")
        else:
            require(before == after, "material changed during the negative rehearsal")
        require(self.find_run() == self.run_id, "finished run is not the unique dispatch for this instance")
        self.record["log"] = log
        self.record["dispatch_evidence"] = {"submission_intents": self.record["dispatch_intent"]["attempt"],
                                           "matching_github_run_ids": [self.run_id], "run_attempt": final["run_attempt"]}
        if verify:
            checkpoint = self.result_checkpoint()
            adopted = self.record.get("adopted_check_sha256")
            require(adopted is None or adopted == checkpoint["check_record_sha256"], "original verification record changed")
            self.record["verified_result"] = checkpoint

    def material_digest(self):
        return hashlib.sha256(json.dumps(self.record["material_after"], sort_keys=True).encode()).hexdigest()

    def reconcile_delayed_log(self):
        started, clock = time.time(), time.monotonic()
        record = self.record
        run = get(f"/actions/runs/{self.run_id}")
        job = self.original_job() if "active_job" in record else self.job()
        require(self.matches_run(run) and run["id"] == self.run_id and job and job["run_id"] == self.run_id
                and job.get("run_attempt", 1) == 1 and run["status"] == job["status"] == "completed"
                and all(run[k] == v for k, v in record["run"].items()) and all(job[k] == v for k, v in record["job"].items())
                and job["runner_name"] == self.name and get(f"/actions/runs/{self.run_id}/artifacts")["total_count"] == 0,
                "reclaimed job differs from saved result")
        log = public_log(self.run_id, job["id"])
        check, = record["material_after"]["records"]
        require(check["status"] == "passed" and check["release_approval"] is False and check["gate_passed"],
                "invalid original check receipt")
        if "collected_material_sha256" in record:
            require(self.material_digest() == record["collected_material_sha256"], "original collected material changed")
        if "adopted_check_sha256" in record:
            require(check["sha256"] == record["adopted_check_sha256"] == record["recovery"]["check_record_sha256"]
                    and record["recovery"]["job_id"] == job["id"] and record["recovery"]["run_id"] == self.run_id,
                    "original check receipt differs from the adopted one")
        annotations = [a for page in pages(f"/check-runs/{job['id']}/annotations?per_page=100") for a in page]
        require(not any(node_warning(a["message"]) for a in annotations), "unexpected Node warning")
        self.validate_collected_result(run, job, log)
        require(log["summaries"][-1].get("checkpoint_sha256") == check["checkpoint_sha256"],
                "public verification does not identify the original check")
        cleaned = record["container_cleanup"]
        raw = (json.dumps(cleaned, sort_keys=True) + "\n").encode()
        require(hashlib.sha256(raw).hexdigest() == record["cleanup_receipt_sha256"], "original cleanup receipt changed")
        self.validate_destroyed_container(cleaned)
        require(record["release_before"] == record["release_after"] == release_state()
                and record["runner_cleanup"]["owned_remaining"] == 0
                and not any(r["name"] == self.name or r["id"] == self.runner_id for r in runners()),
                "reclaimed runner or release state changed")
        record["log_reconciliation"] = {"prior_status": "failed", "prior_error": record.pop("error"),
                                        "started_unix": started, "completed_unix": time.time(),
                                        "elapsed_seconds": time.monotonic() - clock}
        self.remember("status", "passed")

    def result_checkpoint(self):
        record = self.record
        result, = record["material_after"]["records"]
        require(re.fullmatch(SHA256, result["sha256"]) and result["gate_passed"] is True
                and result["checkpoint_sha256"] == record["material_before"]["checkpoint_sha256"],
                "invalid original verification record")
        keys = ("case", "runner_instance", "target", "container", "runner", "dispatch_intent", "dispatch_evidence",
                "run_id", "run", "job", "material_before", "material_after", "uploaded_artifacts", "log",
                "node_warning_annotations", "release_before")
        data = json.dumps({k: record[k] for k in keys}, sort_keys=True, separators=(",", ":")).encode()
        return {"run_id": self.run_id, "job_id": record["job"]["id"], "runner_id": self.runner_id,
                "container_id": record["container"]["id"], "check_record_sha256": result["sha256"],
                "evidence_sha256": hashlib.sha256(data).hexdigest()}

    def reattach_verified_result(self):
        record = self.record
        proof = record["verified_result"]
        require(self.find_run() == self.run_id, "verified run is not the unique original dispatch")
        run, job = self.workflow_run(), self.job()
        require(run["status"] == "completed" and run["conclusion"] == "success"
                and job and job["run_id"] == self.run_id and job.get("run_attempt", 1) == 1
                and job["id"] == proof["job_id"] and job["runner_id"] == self.runner_id
                and all(job[k] == v for k, v in record["job"].items())
                and get(f"/actions/runs/{self.run_id}/artifacts")["total_count"] == 0
                and public_log(self.run_id, job["id"])["summaries"] == record["log"]["summaries"],
                "original verified GitHub job or evidence changed")
        cid = proof["container_id"]
        self.recovery_time("reattached", run_id=self.run_id, job_id=job["id"], runner_id=self.runner_id,
                           container_id=cid, check_record_sha256=proof["check_record_sha256"])
        # Read under the same lock as the remote finish transaction. If its SSH
        # reply was lost, its original bytes can already outlive the container.
        path = f"{self.helper}.{self.instance}.json"
        check = f"if test -f {path}; then cat {path}; fi"
        session = self.helper.removesuffix("/wsl.sh")
        raw = self.host.shell(f"if test -d {session}; then "
                              f'test "$(sha256sum {self.helper})" = "{record["helper_sha256"]}  {self.helper}"; '
                              f"flock -s -w 130 {path}.lock bash -c " + shlex.quote(check) + "; fi", timeout=135)
        details = {}
        received = record.get("container_cleanup")
        if raw:
            remote = json.loads(raw)
            require(received is None or received == remote, "stored and remote cleanup receipts differ")
            received = remote
            details["cleanup_receipt_sha256"] = hashlib.sha256(raw).hexdigest()
            require(record.get("cleanup_receipt_sha256", details["cleanup_receipt_sha256"]) == details["cleanup_receipt_sha256"],
                    "raw cleanup receipt changed")
        elif received is not None:
            require(record.get("cleanup_complete") is True, "remote cleanup receipt missing before local completion")
            details["cleanup_receipt_sha256"] = record["cleanup_receipt_sha256"]
        if received is not None:
            self.validate_destroyed_container(received)
            record["cleanup_receipt_sha256"] = details["cleanup_receipt_sha256"]
            self.remember("container_cleanup", received)
        else:
            # The remote helper also retains a per-container reservation while
            # gathering Docker events. Its checked finish can resume that
            # transaction if the container has already stopped.
            self.revalidate_helper()
            if self.host.shell(f"docker ps -aq --no-trunc --filter id={cid}").strip():
                self.revalidate_container()
                require(self.capture() == record["material_after"], "verified inventory changed before cleanup")
        self.recovery_time("bound", binding="adopted_verified_result", **details)

    def validate_destroyed_container(self, received):
        cid = self.record["container"]["id"]
        events = received["docker_events"]
        require(received["id"] == cid and received["name"] == self.name
                and received["image"] == self.record["container"]["image"] and received["auto_remove"]
                and received["natural_exit"] and received["auto_destroy"] and not received["forced_remove"]
                and received["owned_after"] == [] and received["containers_remaining"] == 0
                and [e["action"] for e in events] == ["create", "start", "die", "destroy"]
                and events[2]["exit_code"] == 0 and all(e["container_id"] == cid for e in events),
                "original remote cleanup receipt is incomplete or belongs to another receiver")
        remaining = self.host.shell(f"docker ps -aq --no-trunc --filter id={cid}\n"
                                    f"docker ps -aq --no-trunc --filter name=^/{self.name}$")
        require(not remaining.strip(), "recovered container or reused name is still present")

    def execute(self, archive):
        self.prepare_and_register(archive)
        self.dispatch_and_bind()
        self.activate_and_verify()

    def stop_workflow(self):
        strict = "dispatch_intent" in self.record
        if not self.run_id and self.dispatch_attempted:
            try:
                self.run_id = wait(lambda: self.find_run(require_target=strict), timeout=25,
                                   description="looking for unacknowledged dispatch")
            except TimeoutError:
                return
            self.remember("run_id", self.run_id)
        if self.run_id and self.workflow_run(require_target=strict)["status"] != "completed":
            try:
                gh(f"/actions/runs/{self.run_id}/cancel", "--method", "POST")
            except RuntimeError:
                if self.workflow_run(require_target=strict)["status"] != "completed":
                    raise
            wait(lambda: self.workflow_run(require_target=strict)["status"] == "completed",
                 timeout=110, description="cancel not settled")

    def remove_runner(self):
        def owned():
            return next((r for r in runners() if r["name"] == self.name
                         and (self.runner_id is None or r["id"] == self.runner_id)), None)
        fallback = self.record.get("runner_cleanup", {}).get("manual_fallback", False)
        row = owned()
        if not row and self.runner_id is None and self.registration_attempted:
            try:
                row = wait(owned, timeout=15, description="looking for unacknowledged registration")
            except TimeoutError:
                pass
        if row:
            require([label["name"] for label in row["labels"]] == [LABEL] and not row["busy"],
                    "cannot remove a busy runner or a mismatched registration")
            try:
                gh(f"/actions/runners/{row['id']}", "--method", "DELETE")
                fallback = True
            except RuntimeError:
                if owned():
                    raise
        remaining = runners()
        require(not any(r["name"] == self.name or r["id"] == self.runner_id for r in remaining),
                "runner still registered")
        self.remember("runner_cleanup", {"manual_fallback": fallback, "owned_remaining": 0,
                                        "repo_runner_count": len(remaining)})

    def cleanup(self):
        errors = []
        def perform(label, fn):
            try:
                fn()
            except Exception as exc:
                errors.append(f"{label}: {exc}")
        if self.dispatch_attempted and "run" not in self.record:
            perform("workflow", self.stop_workflow)
        if self.runner_id and "job" in self.record:
            # Give the live listener time to finish its own one-job deregistration.
            try:
                wait(lambda: not any(r["id"] == self.runner_id for r in runners()), timeout=25,
                     description="waiting for automatic deregistration")
            except (TimeoutError, RuntimeError, subprocess.TimeoutExpired):
                # A GitHub outage must not skip WSL teardown. remove_runner()
                # checks GitHub again after Docker has stopped the listener.
                pass
        if self.start_attempted and "container_cleanup" not in self.record:
            def finish():
                # Persist the remote receipt before returning it over SSH. A lost response
                # can be read again after the underlying container and image have gone.
                receipt = f"{self.helper}.{self.instance}.json"
                finish_command = f"bash {self.helper} finish {self.name}"
                expected_id = self.record.get("container", {}).get("id")
                if expected_id is not None:
                    require(re.fullmatch(SHA256, expected_id), "invalid saved container ID")
                    finish_command = f"RPE_INVENTORY_EXPECTED_CONTAINER_ID={expected_id} " + finish_command
                transaction = (f"set -e; if ! test -s {receipt}; then {finish_command} "
                               f"> {receipt}.tmp; mv {receipt}.tmp {receipt}; fi; cat {receipt}")
                command = f"flock -w 130 {receipt}.lock bash -c " + shlex.quote(transaction)
                deadline = time.monotonic() + 340
                while True:
                    try:
                        raw = self.host.shell(command, timeout=135)
                        result = json.loads(raw)
                        break
                    except (RuntimeError, subprocess.TimeoutExpired) as exc:
                        transient = isinstance(exc, subprocess.TimeoutExpired) or any(
                            s in str(exc) for s in ("temporarily unavailable", "Connection", "timed out"))
                        if not transient or time.monotonic() >= deadline:
                            raise
                        time.sleep(3)
                require(expected_id is None or result.get("id") == expected_id,
                        "cleanup receipt differs from the expected container ID")
                require(result["containers_remaining"] == 0, "owned container still exists")
                self.record["cleanup_receipt_sha256"] = hashlib.sha256(raw).hexdigest()
                self.remember("container_cleanup", result)
            perform("container", finish)
        if self.registration_attempted:
            perform("runner", self.remove_runner)
        if "release_before" in self.record:
            def compare():
                require(self.remember("release_after", release_state()) == self.record["release_before"],
                        "repository release or tag state changed")
            perform("release", compare)
        self.remember("cleanup_complete", not errors)
        require(not errors, "cleanup incomplete: " + " | ".join(errors))


def remove_session(host, session):
    require(re.fullmatch(SESSION, session), "invalid remote session")
    host.shell(f"rm -f {session}/wsl.sh {session}/wsl.sh.*.json {session}/wsl.sh.*.json.tmp "
               f"{session}/wsl.sh.*.json.lock && {{ test ! -d {session} || rmdir {session}; }}")


def run_case(item, *, archive=None, last=True):
    session = item.helper.removesuffix("/wsl.sh")
    resuming_active = archive is None and "active_job" in item.record
    resuming_verified = archive is None and "verified_result" in item.record
    try:
        if archive is not None:
            item.execute(archive)
        elif resuming_verified:
            item.reattach_verified_result()
        elif resuming_active:
            item.reattach_active_job()
            item.collect_result()
        else:
            item.revalidate_receiver()
            item.dispatch_and_bind()
            item.activate_and_verify()
    except BaseException as exc:
        # Resume never tears down unvalidated resources. A submitted or ambiguous
        # original request must also stay observable. Earlier launch errors clean up.
        preserve = archive is None or "dispatch_intent" in item.record
        if (resuming_verified or (preserve and "listener_intent" not in item.record)
                or (resuming_active and not item.terminal_owner_confirmed)):
            item.remember("checkpoint_error", str(exc))
            raise
        try:
            item.cleanup()
            remove_session(item.host, session)
        finally:
            item.remember("error", str(exc))
            item.remember("status", "failed")
        raise
    try:
        item.cleanup()
        result = item.record["container_cleanup"]
        reclaimed = (result["id"] == item.record["container"]["id"] and result["auto_destroy"]
                     and result["natural_exit"] and not result["forced_remove"])
        if last or not reclaimed:
            remove_session(item.host, session)
        require(reclaimed, "container required fallback cleanup")
    except BaseException as exc:
        if "verified_result" in item.record and not (
                item.record.get("container_cleanup", {}).get("forced_remove") or str(exc) == "container required fallback cleanup"):
            item.remember("checkpoint_error", str(exc))
        else:
            item.remember("error", str(exc))
            item.remember("status", "failed")
        raise
    item.recovery_time("completed")
    item.remember("status", "passed")
    print(f"{item.case}: accepted ({item.path})", flush=True)


def resume_receipt(path, started_unix, started, *, include_digest=False):
    with receipt_lock(path):
        item = Rehearsal.from_receipt(path)
        status = "accepted"
        if item.record["status"] == "passed":
            status = "already_accepted"
            print(f"{item.case}: already accepted ({item.path})", flush=True)
        elif item.record["status"] == "failed":
            item.reconcile_delayed_log()
            print(f"{item.case}: accepted after receiving delayed job log ({item.path})", flush=True)
        else:
            item.recovery_start = started
            checkpoint = "dispatch_intent" if item.dispatch_attempted else "registered"
            if "active_job" in item.record:
                checkpoint = "active_job"
            if "verified_result" in item.record:
                checkpoint = "verified_result"
            item.remember("recovery", {"checkpoint": checkpoint,
                                       "started_unix": started_unix, "started_elapsed_seconds": 0.0})
            run_case(item)
        if include_digest:
            return {"status": status, "receipt_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def main():
    started_unix, started = time.time(), time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume", type=Path, metavar="RECEIPT",
                        help="reattach after registration, dispatch, job execution or verified result cleanup")
    parser.add_argument("--resume-json", action="store_true",
                        help="with --resume, write one JSON result; exit 75 when another coordinator holds the lock")
    parser.add_argument("--case", choices=["both", *TERMINAL], help="default: both negative cases")
    parser.add_argument("--host", help="SSH alias (default: windows-runner)")
    parser.add_argument("--distro", help="WSL distribution (default: Ubuntu-24.04)")
    parser.add_argument("--payload", type=Path)
    parser.add_argument("--checkout-cache", action="store_true",
                        help="seed this runner with verified Git objects at the target SHA before registration")
    parser.add_argument("--output", type=Path, help="new evidence directory (default: new directory under current working directory)")
    args = parser.parse_args()
    if args.resume_json and not args.resume:
        parser.error("--resume-json requires --resume RECEIPT")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("terminated"))
    os.umask(0o077)
    if args.resume:
        if args.checkout_cache or any(value is not None for value in (args.case, args.host, args.distro, args.payload, args.output)):
            parser.error("--resume uses the original case, host, distro, payload and output")
        if not args.resume_json:
            return resume_receipt(args.resume, started_unix, started)
        try:
            with redirect_stdout(sys.stderr):
                result = resume_receipt(args.resume, started_unix, started, include_digest=True)
            code = 0
        except ReceiptBusyError as exc:
            result, code = {"status": "busy", "message": str(exc)}, 75
        except Exception as exc:
            result, code = {"status": "error", "message": str(exc)}, 1
        print(json.dumps({"schema": RESUME_SCHEMA, **result}), flush=True)
        return code
    target = get("/commits/main")["sha"]
    repo = HERE.parent
    if subprocess.run(["git", "-C", str(repo), "cat-file", "-e", target + "^{commit}"], capture_output=True).returncode:
        run(["git", "-C", str(repo), "fetch", "--quiet", f"https://github.com/{REPO}.git", target])
    require(run(["git", "-C", str(repo), "show", target + ":" + WORKFLOW_PATH]) == (repo/WORKFLOW_PATH).read_bytes(),
            "local rehearsal workflow differs from remote target")
    evidence = args.output or Path("inventory-rehearsal-" + uuid.uuid4().hex[:12])
    evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
    host = WSL(args.host or "windows-runner", args.distro or "Ubuntu-24.04")
    payload = args.payload or Path.home()/".cache/rpe-harness/inventory-rehearsal/online-fixed.tar.gz"
    with tempfile.TemporaryDirectory(prefix="rpe-inventory-") as tmp:
        archive = Path(tmp) / "target.tar.gz"
        material = run([sys.executable, str(HERE/"inventory_rehearsal_material.py"), "build", "--repo", str(repo),
                        "--target", target, "--payload", str(payload.resolve()), "--output", str(archive)])
        session = host.shell("umask 077; mktemp -d /tmp/rpe-inventory.XXXXXXXX").decode().strip()
        require(re.fullmatch(SESSION, session), "unexpected remote directory")
        helper = (HERE/"inventory_rehearsal_wsl.sh").read_bytes()
        context = {"host": host.host, "distro": host.distro, "remote_helper": session + "/wsl.sh",
                   "helper_sha256": hashlib.sha256(helper).hexdigest()}
        try:
            save(evidence/"target.json", {**json.loads(material),
                                         "coordinator": dict(context, evidence=str(evidence.resolve()))})
            host.pipe(helper, "cat > " + context["remote_helper"])
        except BaseException:
            remove_session(host, session)
            raise
        cases = ("preflight-failure", "cancel") if args.case in (None, "both") else [args.case]
        for case in cases:
            item = Rehearsal(host, session, case, target, evidence)
            with receipt_lock(item.path):
                item.record.update(context)
                if args.checkout_cache:
                    item.record["checkout_cache_requested"] = True
                item.remember("status", "started")
                run_case(item, archive=archive, last=case == cases[-1])
    print("Evidence:", evidence.resolve())


if __name__ == "__main__":
    sys.exit(main())
