"""Local-only historical matching against deliberately ambiguous working copies."""

from copy import deepcopy
import json
import os
import shutil
import subprocess

import pytest

from researchflow.hashing import sha
from trialweft import legacy_code as code
from trialweft.legacy import _capture
from trialweft.trajectory import history


def git(repo, *args):
    env = {"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_COMMITTER_DATE": "2020-01-02T05:06:07-0700"}
    return subprocess.check_output(["git", "-C", str(repo), "-c", "user.name=Tester",
                                    "-c", "user.email=fixture@example.invalid", *args],
                                   env=env, text=True, stderr=subprocess.STDOUT).strip()


def commit(repo):
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    if not shutil.which("git") or not shutil.which("prlimit"):
        pytest.skip("Git and prlimit required")
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    return root


def collect(root, *paths):
    objects = root.parent / "objects"
    objects.mkdir(exist_ok=True)
    tree = history(root)
    files = [_capture(root, p, objects) for p in paths]
    data = json.loads(json.dumps(code.inventory(root, tree, files)))
    code.validate(data, tree, files)
    return data, tree, files


def test_mixed_trajectory_and_untracked_script(repo):
    (repo / "src").mkdir()
    common = repo / "src/train.py"
    common.write_bytes(b"# initial\r\n")
    (repo / "start.sh").write_text("exit 12\n")
    base = commit(repo)
    git(repo, "switch", "-qc", "cats")
    (repo / "cats.yaml").write_text("cats: true\n")
    cats = commit(repo)
    git(repo, "switch", "-qc", "dogs", "main")
    common.write_text("# new\n")
    dogs = commit(repo)
    git(repo, "merge", "--no-ff", "-qm", "shared work", "cats")
    merged = git(repo, "rev-parse", "HEAD")
    common.write_bytes(b"# initial\r\n")
    (repo / "private.sh").write_text("exit 12\n")
    (repo / "metrics.csv").write_text("reward\n")
    data, tree, files = collect(repo, "src/train.py", "start.sh", "cats.yaml", "private.sh",
                                "metrics.csv", "missing.py")
    assert data["head"] == merged
    commits = {c["id"]: c for c in data["commits"]}
    assert commits[merged]["parents"] == [dogs, cats]
    assert commits[merged]["committed_at"] == "2020-01-02T12:06:07Z"
    assert commits[base]["files"]["src/train.py"] == sha(b"# initial\r\n")
    assert commits[dogs]["files"]["src/train.py"] == sha(b"# new\n")
    rows = {f["path"]: f for f in data["files"]}
    assert "metrics.csv" not in rows
    assert rows["src/train.py"]["status"] == "elsewhere"
    assert rows["src/train.py"]["matches"] == [cats, base]
    assert rows["start.sh"]["status"] == "head"
    assert set(rows["start.sh"]["matches"]) == {base, cats, dogs, merged}
    assert rows["cats.yaml"]["matches"] == [merged, cats]
    assert rows["private.sh"]["status"] == "no_match"
    assert rows["missing.py"]["status"] == "unavailable"
    assert "initial" not in json.dumps(data)
    common.write_bytes(b"# initial\n")
    assert code.inventory(repo, tree, files) == data
    assert collect(repo, "src/train.py")[0]["files"][0]["status"] == "no_match"


def test_without_git_or_with_no_selected_scripts(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    (root / "analysis.py").write_text("print('test')\n")
    data, _, _ = collect(root, "analysis.py")
    assert data["head"] == "" and not data["commits"] and data["issues"]
    assert data["files"][0]["digest"] and data["files"][0]["status"] == "unavailable"
    assert not collect(root, "results.csv")[0]["files"]


def test_literal_path_filter_and_historical_symlink(repo, tmp_path, monkeypatch):
    marker = tmp_path / "unexpected"
    (repo / "*.py").write_text(f"open({str(marker)!r}, 'w')\n")
    (repo / "secret.py").write_text("excluded")
    (repo / ".gitattributes").write_text("*.py filter=fixture\n")
    (repo / "link.sh").symlink_to("secret.py")
    commit(repo)
    git(repo, "config", "filter.fixture.clean", f"touch {marker} && cat")
    git(repo, "config", "filter.fixture.smudge", f"touch {marker} && cat")
    git(repo, "config", "remote.origin.url", "https://example.invalid")
    monkeypatch.setenv("GIT_DIR", "/nonexistent")
    monkeypatch.setenv("GIT_WORK_TREE", "/nonexistent")
    data, _, _ = collect(repo, "*.py", "link.sh")
    assert data["issues"] and data["files"][0]["status"] == "head"
    assert list(data["commits"][0]["files"]) == ["*.py"]
    assert not marker.exists()


def test_bounds_and_detached_head(repo, monkeypatch):
    (repo / "a.py").write_text("tiny")
    (repo / "z.json").write_text("{}")
    base = commit(repo)
    (repo / "a.py").write_text("large version")
    tip = commit(repo)
    git(repo, "switch", "--detach", base)
    monkeypatch.setattr(code, "_PATHS", 1)
    monkeypatch.setattr(code, "_COMMITS", 1)
    data, _, _ = collect(repo, "a.py", "z.json")
    assert data["head"] == base and len(data["issues"]) == 2
    assert [c["id"] for c in data["commits"]] == [base]
    assert data["files"][0]["matches"] == [base]
    monkeypatch.setattr(code, "_COMMITS", 2)
    monkeypatch.setattr(code, "_BLOB", 4)
    data, _, _ = collect(repo, "a.py")
    assert data["commits"][0]["id"] == tip and not data["commits"][0]["files"]
    assert data["issues"] and data["files"][0]["matches"] == [base]


def test_failed_read_retains_current_digests(repo, monkeypatch):
    (repo / "a.sh").write_text("exit 0")
    tip = commit(repo)
    def unavailable(*args, **kwargs):
        raise ValueError("raw Git error")
    monkeypatch.setattr(code, "_git", unavailable)
    data, _, _ = collect(repo, "a.sh")
    assert data["head"] == tip and data["issues"] and not data["commits"]
    assert data["files"][0]["digest"] and data["files"][0]["status"] == "unavailable"


def test_validate_rejects_tampering(repo):
    (repo / "a.py").write_text("x")
    commit(repo)
    data, tree, files = collect(repo, "a.py")
    for change in (
        lambda d: d.update(head="f" * 40),
        lambda d: d.update(issues=[{}]),
        lambda d: d.update(commits=[]),
        lambda d: d["commits"][0].update(parents=[d["head"]]),
        lambda d: d["commits"][0].update(committed_at="yesterday"),
        lambda d: d["commits"][0]["files"].update({"other.py": sha(b"x")}),
        lambda d: d["commits"][0]["files"].update({"a.py": "bad"}),
        lambda d: d["files"][0].update(matches=[]),
        lambda d: d["files"][0].update(digest=sha(b"other")),
        lambda d: d["files"][0].update(status="elsewhere"),
        lambda d: d.update(extra="unexpected"),
    ):
        invalid = deepcopy(data)
        change(invalid)
        with pytest.raises(ValueError, match="historical code"):
            code.validate(invalid, tree, files)


def test_recover_pinned_git_version_and_restore_working_bytes(repo, tmp_path):
    from trialweft import legacy

    script = repo / "train.py"
    script.write_bytes(b"old\r\n")
    old = commit(repo)
    script.write_text("latest")
    commit(repo)
    script.write_text("local only")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"schema_version": legacy.SOURCES, "sources": {
        "cluster": {"path": str(repo), "files": ["train.py"]}}}))
    bundle = tmp_path / "bundle"
    receipt = legacy.collect(catalog, bundle, code=True)
    review = tmp_path / "review"
    pin = legacy.review([bundle], review, expected=[receipt["sha256"]])["sha256"]
    recovered = tmp_path / "old.py"
    working = tmp_path / "working.py"
    script.write_text("changed again")
    legacy.restore(bundle, "cluster", "train.py", working, expected=receipt["sha256"])
    result = code.recover(review, "cluster", repo, old, "train.py", recovered, expected=pin)
    assert recovered.read_bytes() == b"old\r\n"
    assert working.read_bytes() == b"local only"
    assert result["sha256"] == sha(b"old\r\n") and result["bytes"] == 5
    assert not recovered.stat().st_mode & 0o177
    assert script.read_text() == "changed again"
    for dest in (recovered, repo / "copy.py", review / "copy.py", repo / ".git" / "copy.py"):
        with pytest.raises(ValueError):
            code.recover(review, "cluster", repo, old, "train.py", dest, expected=pin)
    assert recovered.read_bytes() == b"old\r\n"


def test_recover_rejects_mismatches_and_links(repo, tmp_path):
    from trialweft import legacy

    (repo / "a.sh").write_text("exit 0")
    (repo / "link.sh").symlink_to("a.sh")
    tip = commit(repo)
    inventory, _, _ = collect(repo, "a.sh")
    review = tmp_path / "review"
    review.mkdir()
    dest = tmp_path / "output"
    report = {"schema_version": legacy.REVIEW, "code": {"cluster": inventory}}
    pin = legacy._write(review / "review.json", report)
    for alias, oid, path, expected in (
        ("elsewhere", tip, "a.sh", pin),
        ("cluster", tip, "a.sh", "0" * 64),
        ("cluster", tip, "a.sh", None),
        ("cluster", tip[:7], "a.sh", pin),
        ("cluster", "0" * 40, "a.sh", pin),
        ("cluster", tip, "../a.sh", pin),
        ("cluster", tip, "other.sh", pin),
    ):
        with pytest.raises(ValueError):
            code.recover(review, alias, repo, oid, path, dest, expected=expected)
    inventory["commits"][0]["files"] = {"a.sh": sha(b"wrong"), "link.sh": sha(b"a.sh")}
    altered = tmp_path / "altered"
    altered.mkdir()
    replacement = legacy._write(altered / "review.json", report)
    for path in ("a.sh", "link.sh"):
        with pytest.raises(ValueError):
            code.recover(altered, "cluster", repo, tip, path, dest, expected=replacement)
    assert not dest.exists()


def test_opt_in_local_history_recovers_detached_work_and_stash_layers(repo, tmp_path):
    from trialweft import legacy
    script = repo / "train.py"
    script.write_bytes(b"# tracked")
    base = commit(repo)
    git(repo, "switch", "--detach", "-q")
    script.write_bytes(b"# orphan")
    orphan = commit(repo)
    git(repo, "switch", "-q", "main")
    script.write_bytes(b"# staged")
    git(repo, "add", "train.py")
    script.write_bytes(b"# unstaged")
    (repo / "retry.py").write_bytes(b"# untracked")
    git(repo, "stash", "push", "-u", "-m", "private-stash-comment")
    stash = git(repo, "rev-parse", "refs/stash")
    staged = git(repo, "rev-parse", "refs/stash^2")
    untracked = git(repo, "rev-parse", "refs/stash^3")
    catalog = tmp_path / "catalog"
    catalog.write_text(json.dumps({"schema_version": legacy.SOURCES, "sources": {"lab": {
        "path": "project", "files": ["train.py", "retry.py", "scores.csv"]}}}))
    (repo / "scores.csv").write_text(f"run,reward,commit,command\nq,4,{orphan},python train.py\n")
    default = tmp_path / "ordinary"
    legacy.collect(catalog, default, code=True)
    assert orphan.encode() not in (default / "collection.json").read_bytes()
    bundle = tmp_path / "local"
    legacy.collect(catalog, bundle, reflog=True)
    payload = (bundle / "collection.json").read_bytes()
    assert b"private-stash-comment" not in payload
    review = tmp_path / "review"
    pin = legacy.review([bundle], review)["sha256"]
    report = json.loads((review / "review.json").read_bytes())
    assert report["history"]["lab"]["heads"] == {"main": base}
    obs, = next(f for f in report["files"] if f["path"] == "scores.csv")["observations"]
    assert not obs["reachable_from"]
    assert "commit found in local records outside the captured branch history" in obs["issues"]
    assert sha(b"# orphan") in obs["reconstruction"]["candidates"]
    expected = [(orphan, "train.py", b"# orphan", "HEAD reflog"),
                (staged, "train.py", b"# staged", "stash parent 2"),
                (stash, "train.py", b"# unstaged", "stash"),
                (untracked, "retry.py", b"# untracked", "stash parent 3")]
    for oid, path, data, origin in expected:
        item, = report["versions"][sha(data)]
        assert item["local_origin"] == origin
        code.recover(review, "lab", repo, oid, path, tmp_path / oid, expected=pin)
        assert (tmp_path / oid).read_bytes() == data
    assert git(repo, "rev-parse", "HEAD") == base and script.read_bytes() == b"# tracked"
    assert git(repo, "rev-parse", "refs/stash") == stash and not (repo / "retry.py").exists()
    src = json.loads(payload)["sources"]["lab"]
    src["code"]["local_history"]["commits"][0]["origin"] = "trusted"
    with pytest.raises(ValueError):
        code.validate(src["code"], src["history"], src["files"])
