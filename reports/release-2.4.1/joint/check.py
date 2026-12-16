"""Run a two-repo review inventory against real changes. No checkout or publication."""
from concurrent.futures import ProcessPoolExecutor
import csv
from hashlib import sha1, sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import perf_counter
import tomllib

DEV = Path(__file__).resolve().parents[3]
ROOT = Path(os.environ.get("RPE_CHECKOUT", DEV)).resolve()
UAEK = Path(os.environ.get("UAEK_CHECKOUT", DEV.parent / "universal-agent-embedding-kit")).resolve()
sys.path[:0] = [str(ROOT / "scripts"), str(UAEK)]

from accept_delivery_stage import deliver, require  # noqa: E402
from rpe_harness import __version__  # noqa: E402
from src.evidence.rpe_csv import verify_customer_workflow  # noqa: E402
from src.workflow.csv_intent_flow import complete_csv_intent, prepare_csv_intent  # noqa: E402
from src.workflow.csv_reuse import prepare_csv_reuse, qualify_csv_reuse  # noqa: E402

REPOS = [
    (ROOT, "v2.3.2", "e8dd019fb16c43fe750ee9ac23054a6cf5650bdc", ["module", "layer", "revision"]),
    (UAEK, "v0.3.0.dev1", "b127819a3ea314f3f3d478fa5ae51138aceeda5b", ["path", "phase", "snapshot"]),
]
VIEWS = {"prior_only": ("prior", "dedup_first"), "prior": ("prior", "filter_first"),
         "current": ("current", "dedup_first")}


def snapshot(repo):
    return {str(p.relative_to(repo)): p.read_bytes() for p in sorted((repo / "src").rglob("*.py"))}


def material(repo, tag, base, fields):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).splitlines()

    files = snapshot(repo)
    key = sha256(json.dumps({k: sha256(v).hexdigest() for k, v in files.items()}).encode()).hexdigest()
    paths = git("diff", "--no-renames", "--name-only", base, "--", "src/*.py")
    extra = git("ls-files", "--others", "--exclude-standard", "--", "src/*.py")
    dirty = set(paths + extra)
    # A file already present in the reference can be untracked on the RC branch.
    for p in set(paths) & set(extra):
        if files[p] == subprocess.check_output(["git", "show", f"{base}:{p}"], cwd=repo):
            dirty.remove(p)
    rows = [[p, "current", key] for p in sorted(dirty)]
    span = f"{tag}..{base}"
    for line in git("log", "--first-parent", "--diff-merges=first-parent", "--format=@%H",
                    "--name-only", "--no-renames", span, "--", "src/*.py"):
        if line.startswith("@"):
            commit = line[1:]
        elif line:
            rows.append([line, "prior", commit])

    # Independent reference: compare actual blob IDs at each adjacent revision.
    def tree(ref):
        return {p: meta.split()[2] for meta, p in (line.split("\t", 1) for line in
                git("ls-tree", "-r", ref, "src") if line.endswith(".py"))}

    def changed(a, b):
        return sorted(p for p in a.keys() | b.keys() if a.get(p) != b.get(p))

    work = {p: sha1(f"blob {len(v)}\0".encode() + v).hexdigest() for p, v in files.items()}
    last = tree(base)
    now = [[p, "current", key] for p in changed(work, last)]
    history, latest = [], {}
    for commit in git("rev-list", "--first-parent", span):
        previous = tree(commit + "^")
        for p in changed(last, previous):
            history.append([p, "prior", commit])
            latest.setdefault(p, [p, "prior", commit])
        last = previous
    require(rows == now + history and last == tree(tag), "Git history and blob audit differ")
    both = sorted(latest.keys() & dirty)
    require(both, "no changes shared by both layers")
    prior = list(latest.values())
    remaining = [row for row in prior if row[0] not in both]
    expected = {"current": (now + remaining, now), "prior": (history, prior),
                "prior_only": (now + remaining, remaining)}
    return dict(tag=tag, tag_commit=git("rev-parse", tag + "^{commit}")[0], base=base,
                source_sha256=key, overlap=both), (fields, rows, expected)


def run(directory, name, view, material, recipe=None, pin=None):
    started = perf_counter()
    work = directory / name
    work.mkdir()
    fields, rows, expected = material
    src = work / "changes.csv"
    with src.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([fields, *rows])
    original = src.read_bytes()
    value, order = VIEWS[view]
    params = dict(key=fields[0], region_column=fields[1], region=value, order=order)
    operations = [f"keep first per {fields[0]}", f"filter {fields[1]} equal to {value}"]
    goal = ", then ".join(operations if order == "dedup_first" else reversed(operations))
    if recipe is None:
        model = dict(provider="fixture", model="fixed-parameters", version="1")
        cold = prepare_csv_intent(goal, fields, source=src, model_key=model, cache_dir=work / "cache")
        ready = complete_csv_intent(cold["prepared"], json.dumps(params), model_key=model,
                                    request_sha256=cold["prepared"]["request_sha256"])
    else:
        args = dict(trusted_recipe_sha256=pin, source=src, goal=goal, columns=fields,
                    column_map={"module": fields[0], "layer": fields[1]}, region=value, order=order)
        for bad in [dict(trusted_recipe_sha256="0"*64), dict(column_map={"module": fields[0]})]:
            try:
                prepare_csv_reuse(recipe, **{**args, **bad})
            except ValueError:
                continue
            raise RuntimeError("invalid mapping or digest accepted")
        ready = prepare_csv_reuse(recipe, **args)
        require(not ready["local_model_invoked"] and not ready["planning_required"], name)
    evidence = deliver(work, src, goal, ready)
    proof = verify_customer_workflow(workflow_id=name, **evidence, **params)
    require(proof["passed"] and proof["verified_handoff"] and original == src.read_bytes(), name)
    intermediate, output = expected[view]
    for kind, golden in [("intermediate", intermediate), ("artifact", output)]:
        with evidence[kind].open(encoding="utf-8-sig", newline="") as f:
            observed = list(csv.reader(f, strict=True))
            require(observed == [fields, *golden], name + "/" + kind)
    if recipe is None:
        recipe = qualify_csv_reuse(ready, request=cold["request"], columns=fields,
                                   expected=params, **evidence)
    result = dict(case=name, counts=[len(rows), len(intermediate), len(output)],
                  modules=[row[0] for row in observed[1:]],
                  digests=proof["files_sha256"], seconds=round(perf_counter()-started, 5),
                  runs=[s["run_id"] for s in proof["steps"]],
                  confirmations=[s["confirmation_id"] for s in proof["steps"]])
    return recipe, result


def main(directory):
    require(__version__ == tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
            == json.loads((ROOT / "integrations/dsh/package.json").read_text())["version"]
            == "2.4.1", "wrong release candidate")
    snapshots, datasets = zip(*(material(*entry) for entry in REPOS))
    jobs = [(directory, f"{name}-{view}", view, data)
            for name, data in zip(("rpe", "uaek"), datasets) for view in VIEWS]
    recipe, first = run(*jobs[0])
    pin = recipe["recipe_sha256"]
    with ProcessPoolExecutor(max_workers=5) as pool:
        tasks = [pool.submit(run, *job, recipe, pin) for job in jobs[1:]]
        results = [first, *(task.result()[1] for task in tasks)]
    for key in ["runs", "confirmations"]:
        require(len({item for row in results for item in row[key]}) == 12, "repeated " + key)
    for repo, start in zip(snapshots, [0, 3]):
        exclusive, prior, current = [set(row["modules"]) for row in results[start:start+3]]
        require(exclusive == prior - current and sorted(prior & current) == repo["overlap"], "scope")
    require(snapshots == tuple(material(*entry)[0] for entry in REPOS), "source changed")
    return dict(rpe_version=__version__, sources=snapshots, script_sha256=sha256(
        Path(__file__).read_bytes()).hexdigest(), helper_sha256=sha256(
        (ROOT / "scripts/accept_delivery_stage.py").read_bytes()).hexdigest(),
        recipe_sha256=pin, simulated_approvals=True, product_model_calls=0, reused=5,
        rejected_migrations=10, cases=results)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="rpe-joint-") as temp:
        print(json.dumps(main(Path(temp).resolve()), indent=2))
