"""History inventory and independent code areas from a disposable two-line project."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from trialweft import trajectory


pytestmark = pytest.mark.skipif(not (shutil.which("git") and shutil.which("prlimit")),
                                reason="Requires local Git and Linux prlimit")


def git(repo, *args):
    env = {"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    return subprocess.check_output(["git", "-C", str(repo), "-c", "user.name=Tester",
                                    "-c", "user.email=fixture@example.invalid", *args],
                                   env=env, text=True, stderr=subprocess.STDOUT).strip()


def save(repo, name, body):
    dest = repo / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(body)
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "detector"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    base = save(repo, "pipeline/common.py", "shared\n")
    git(repo, "switch", "-qc", "dogs")
    dog = save(repo, "dogs.py", "dog\n")
    git(repo, "switch", "-qc", "cats", "main")
    cat = save(repo, "cats.py", "cat\n")
    return repo, base, dog, cat


def command(*args):
    parser = argparse.ArgumentParser()
    trajectory.register(parser.add_subparsers(dest="command", required=True))
    return trajectory.execute(parser.parse_args(["trajectory", *map(str, args)]))


def test_merge_parentage_and_current_membership(source):
    repo, base, dog, cat = source
    original = command("history", repo)
    assert original["issues"] == [] and original["dirty"] is False
    assert original["heads"] == {"dogs": dog, "cats": cat, "main": base}
    commits = {row["id"]: row for row in original["commits"]}
    assert commits[base]["branches"] == ["cats", "dogs", "main"]
    assert commits[dog]["branches"] == ["dogs"] and commits[cat]["branches"] == ["cats"]
    git(repo, "merge", "--no-ff", "-qm", "Share detection layers", "dogs")
    result = trajectory.history(repo)
    commits = {row["id"]: row for row in result["commits"]}
    assert commits[result["heads"]["cats"]]["parents"] == [cat, dog]
    assert commits[dog]["branches"] == ["cats", "dogs"]
    assert commits[cat]["branches"] == ["cats"]


def fingerprint(path):
    return {str(p.relative_to(path)): (sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in path.rglob("*") if p.is_file()}


def test_concurrent_code_isolation_and_dirty_source(source, tmp_path):
    repo, _, dog, cat = source
    (repo / "pipeline/common.py").write_text("dirty")
    (repo / "new.file").write_text("untracked")
    original = fingerprint(repo)
    state = trajectory.history(repo)
    assert state["dirty"] is True and state["issues"]
    def prepare(name, commit):
        out = tmp_path / name
        receipt = command("isolate", repo, commit, out)
        assert receipt["commit"] == git(out, "rev-parse", "HEAD") == commit
        assert receipt["tree"] == git(out, "rev-parse", "HEAD^{tree}")
        assert receipt["history_depth"] == 1 and git(out, "rev-list", "--count", "HEAD") == "1"
        assert not git(out, "remote") and not git(out, "status", "--porcelain")
        assert not (out / ".git/objects/info/alternates").exists()
        assert not (out / "new.file").exists()
        assert (out / "pipeline/common.py").read_text() == "shared\n"
        assert all(p.stat().st_nlink == 1 for p in out.rglob("*") if p.is_file())
        save(out, "pipeline/common.py", name)
        git(out, "fsck", "--full")
        return out

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(prepare, "dogs", dog)
        b = pool.submit(prepare, "cats", cat)
        dogs, cats = a.result(), b.result()
    assert not (dogs / "cats.py").exists() and not (cats / "dogs.py").exists()
    assert (dogs / "pipeline/common.py").read_text() == "dogs"
    assert (cats / "pipeline/common.py").read_text() == "cats"
    assert fingerprint(repo) == original
    assert "Shallow" in trajectory.history(dogs)["issues"][0]


def test_configured_hooks_and_filters_are_not_invoked(source, tmp_path, monkeypatch):
    repo, _, _, _ = source
    save(repo, ".gitattributes", "*.py filter=example\n")
    marker = tmp_path / "unexpected"
    hook = repo / ".git/hooks/post-checkout"
    hook.write_text("#!/bin/sh\ntouch " + str(marker) + "\n")
    hook.chmod(0o755)
    git(repo, "config", "filter.example.clean", f"touch {marker} && cat")
    git(repo, "config", "filter.example.smudge", f"touch {marker} && cat")
    git(repo, "config", "core.fsmonitor", str(hook))
    git(repo, "config", "remote.origin.url", "https://example.invalid/private")
    head = git(repo, "rev-parse", "HEAD")
    (repo / "cats.py").write_text("updated")
    monkeypatch.setenv("GIT_DIR", "/missing")
    monkeypatch.setenv("GIT_WORK_TREE", "/missing")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(hook))
    original = fingerprint(repo)
    result = trajectory.history(repo)
    assert result["dirty"] is None and result["heads"]["cats"] == head
    assert any("filters" in issue for issue in result["issues"])
    out = tmp_path / "task"
    trajectory.isolate(repo, head, out)
    assert (out / "cats.py").read_text() == "cat\n"
    assert not (out / ".git/hooks/post-checkout").exists()
    assert not marker.exists()
    assert original == fingerprint(repo)


def test_absent_and_empty_repos_and_truncation(source, tmp_path, monkeypatch):
    repo, _, _, _ = source
    for path in (tmp_path / "missing", tmp_path, repo / "pipeline"):
        state = trajectory.history(path)
        assert not state["commits"] and not state["heads"] and state["issues"] and state["dirty"] is None
    empty = tmp_path / "new"
    empty.mkdir()
    git(empty, "init", "-q")
    assert trajectory.history(empty)["issues"]
    monkeypatch.setattr(trajectory, "_COMMITS", 1)
    state = trajectory.history(repo)
    assert len(state["commits"]) == 1 and "truncated" in state["issues"][0]
    monkeypatch.setattr(trajectory, "_BRANCHES", 1)
    state = trajectory.history(repo)
    assert not state["commits"] and not state["heads"] and state["issues"]


def test_failures_preserve_source_and_existing_output(source, tmp_path, monkeypatch):
    repo, _, dog, cat = source
    git(repo, "tag", "-a", "v1", "-m", "Tag")
    tag = git(repo, "rev-parse", "v1")
    blob = git(repo, "rev-parse", "HEAD:cats.py")
    out = tmp_path / "new"
    names = set(tmp_path.iterdir())
    original = fingerprint(repo)
    for rev in ("dogs", dog[:12], "--help", cat.upper(), "f" * 40, blob, tag):
        with pytest.raises(ValueError):
            trajectory.isolate(repo, rev, out)
    for dest in (repo, tmp_path, repo / "new", tmp_path / "missing/child"):
        with pytest.raises(ValueError):
            trajectory.isolate(repo, cat, dest)
    monkeypatch.setattr(trajectory, "_BYTES", 1)
    with pytest.raises(ValueError):
        trajectory.isolate(repo, cat, out)
    assert original == fingerprint(repo) and set(tmp_path.iterdir()) == names


@pytest.mark.parametrize("kind", ["link", "metadata", "submodule", "lfs"])
def test_unsafe_trees_and_incomplete_inputs(source, tmp_path, kind):
    repo, base, _, _ = source
    if kind == "link":
        (repo / "escape").symlink_to(tmp_path)
        git(repo, "add", "escape")
        git(repo, "commit", "-qm", "link")
    elif kind == "metadata":
        save(repo, ".trialweft/project.json", "{}")
    elif kind == "submodule":
        git(repo, "update-index", "--add", "--cacheinfo", f"160000,{base},nested")
        git(repo, "commit", "-qm", "submodule")
    else:
        save(repo, "weights", "version https://git-lfs.github.com/spec/v1\n")
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError):
        trajectory.isolate(repo, head, tmp_path / "blocked")
    assert list(tmp_path.iterdir()) == [repo]


@pytest.mark.parametrize("algorithm", ["sha1", "sha256"])
def test_root_commit_and_packed_storage(tmp_path, algorithm):
    repo = tmp_path / "bare-name"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main", "--object-format=" + algorithm)
    script = repo / "sample script"
    script.write_bytes(b"\0\xff")
    script.chmod(0o755)
    git(repo, "add", script.name)
    rev = save(repo, "empty", "")
    git(repo, "gc", "--quiet")
    target = tmp_path / "new"
    receipt = trajectory.isolate(repo, rev, target)
    assert receipt["bytes"] == 2 and receipt["files"] == 2
    assert (target / script.name).read_bytes() == script.read_bytes()
    assert os.access(target / script.name, os.X_OK)
    assert not (target / ".git/shallow").exists()
    assert trajectory.history(target)["heads"] == {"trajectory": rev}
    git(target, "fsck", "--full")


def test_detached_head_and_nested_origin(source, tmp_path):
    repo, _, dog, cat = source
    git(repo, "switch", "-q", "--detach", cat)
    orphan = save(repo, "notes.txt", "detached observation")
    state = trajectory.history(repo)
    assert state["heads"]["cats"] == cat
    assert "outside" in " ".join(state["issues"])
    commits = {row["id"]: row for row in state["commits"]}
    assert commits[orphan] == {"id": orphan, "parents": [cat], "branches": []}
    assert commits[dog]["branches"] == ["dogs"]
    out = tmp_path / "copy"
    trajectory.isolate(repo, orphan, out)
    assert (out / "notes.txt").read_text() == "detached observation"


def test_linked_worktree_no_shared_metadata(source, tmp_path):
    repo, _, dog, _ = source
    sibling = tmp_path / "sibling"
    git(repo, "worktree", "add", "-q", str(sibling), "dogs")
    state = trajectory.history(sibling)
    assert state["heads"]["dogs"] == dog and state["dirty"] is False
    out = tmp_path / "independent"
    trajectory.isolate(sibling, dog, out)
    save(out, "dogs.py", "updated")
    assert git(repo, "rev-parse", "dogs") == dog and (sibling / "dogs.py").read_text() == "dog\n"
    assert (out / ".git").is_dir() and (sibling / ".git").is_file()


def test_reject_symlink_and_partial_clone(source, tmp_path):
    repo, _, dog, _ = source
    link = tmp_path / "pointer"
    link.symlink_to(repo)
    assert not trajectory.history(link)["commits"]
    with pytest.raises(ValueError):
        trajectory.isolate(link, dog, tmp_path / "copy")
    with pytest.raises(ValueError):
        trajectory.isolate(repo, dog, link / "copy")
    git(repo, "config", "remote.origin.promisor", "true")
    assert "partial clone" in " ".join(trajectory.history(repo)["issues"])
    with pytest.raises(ValueError, match="partial clone"):
        trajectory.isolate(repo, dog, tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_source_tips_changed_during_inventory(source, monkeypatch):
    repo, _, _, _ = source
    heads = trajectory._heads
    observations = iter([heads(repo), ({}, "")])
    monkeypatch.setattr(trajectory, "_heads", lambda _: next(observations))
    result = trajectory.history(repo)
    assert not result["commits"] and "tips changed" in " ".join(result["issues"])
