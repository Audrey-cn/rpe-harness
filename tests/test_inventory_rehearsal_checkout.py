"""Exercise the opt-in runner template with real Git repositories and a local receiver."""
import importlib.util
import io
from pathlib import Path
import subprocess
import tarfile

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "inventory_rehearsal.py"
spec = importlib.util.spec_from_file_location("checkout_operator", SCRIPT)
operator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(operator)


@pytest.mark.parametrize("root_only,wrong_ref", [(True, False), (False, False), (False, True)])
def test_cache_pins_only_the_release_and_verifies_before_activation(tmp_path, monkeypatch, root_only, wrong_ref):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "runner.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(operator, "HERE", repo / "scripts")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args]).decode().strip()

    git("init", "--quiet")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "test")
    git("commit", "--quiet", "--allow-empty", "-m", "root")
    if not root_only:
        (repo / "public").write_text("released")
        git("add", "public")
        git("commit", "--quiet", "-m", "release")
    target = git("rev-parse", "HEAD")
    git("commit", "--quiet", "--allow-empty", "-m", "subsequent commit")
    later = git("rev-parse", "HEAD")
    (repo / "private.local").write_text("private-worktree-value")
    cid = "c" * 64
    seed = tmp_path / "seed"
    paths = {"/tmp/rpe-git-template": str(seed), "/tmp/rpe-template-check": str(tmp_path / "probe")}

    class Receiver:
        def pipe(self, data, command):
            assert cid in command
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                assert all(p.split("/")[0] in {"objects", "refs", "shallow"} for p in archive.getnames())
                archive.extractall(seed, filter="data")
            if wrong_ref:
                (seed / "refs/remotes/origin/main").write_text(later + "\n")

    item = operator.Rehearsal(Receiver(), "/unused", "success", target, tmp_path)
    item.record["container"] = {"id": cid}

    def inside(*args):
        mapped = [a.replace("--template=/tmp/rpe-git-template", "--template=" + str(seed)) for a in args]
        return subprocess.check_output([paths.get(a, a) for a in mapped])

    monkeypatch.setattr(item, "inside", inside)
    if wrong_ref:
        with pytest.raises((subprocess.CalledProcessError, RuntimeError)):
            item.prime_checkout()
        assert not (tmp_path / "runner.gitconfig").exists()
        assert "checkout_cache" not in item.record
        return
    item.prime_checkout()
    proof = item.record["checkout_cache"]
    assert proof["prepared"] and proof["target"] == target and proof["tree"] == git("rev-parse", target + "^{tree}")
    assert proof["elapsed_seconds"] >= proof["transfer_seconds"] > 0
    assert git("config", "--global", "init.templateDir") == str(seed)
    assert subprocess.run(["git", "-C", str(tmp_path / "probe"), "cat-file", "-e", later], capture_output=True).returncode != 0
