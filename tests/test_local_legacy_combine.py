"""Combine existing captures without changing their identities or choosing trajectories."""

import argparse
import json
import shutil
import subprocess

import pytest

from trialweft import legacy, legacy_code, trajectory
from trialweft.legacy_revisit import revisit


def read(path):
    return json.loads(path.read_bytes())


def capture(root, name, aliases=("lab",)):
    folder = root / name
    folder.mkdir()
    (folder / "results.csv").write_text(f"run,reward\nr1,{len(name)}\n")
    (folder / "notes.md").write_text("Shared detector")
    catalog = root / f"{name}.json"
    catalog.write_text(json.dumps({"schema_version": legacy.SOURCES, "sources": {
        alias: {"path": name, "files": ["results.csv", "notes.md"]} for alias in aliases}}))
    bundle = root / f"{name}-capture"
    receipt = legacy.collect(catalog, bundle, git=False)
    return bundle, receipt["sha256"]


def test_repeat_aliases_restore_and_revisit(tmp_path):
    a, first = capture(tmp_path, "cats")
    b, second = capture(tmp_path, "birds")
    c, third = capture(tmp_path, "dogs", ("other",))
    previous, current = tmp_path / "previous", tmp_path / "current"
    with pytest.raises(ValueError, match="legacy combine"):
        legacy.review([a, b], previous)
    result = legacy.combine([a, b, c], previous, expected=[first, second, third])
    report = read(previous / "review.json")
    assert result["origins"] == report["origins"] == {
        "lab-" + first[:12]: {"source": "lab", "collection": first},
        "lab-" + second[:12]: {"source": "lab", "collection": second},
        "other": {"source": "other", "collection": third},
    }
    assert len({f["id"] for f in report["files"]}) == 6
    assert result["observation_issues"]["run label reused across sources"] == 3
    assert result["file_issues"]["identical bytes elsewhere, possible duplicate"] == 5
    assert all("preview" not in f for f in report["files"])
    choices = read(previous / "assignments.json")
    assert all(not entry["trajectory"] for entry in choices["files"])
    choices["files"][0]["trajectory"] = "reviewed"
    decisions = tmp_path / "choices.json"
    decisions.write_text(json.dumps(choices))
    pin = legacy.combine([c, b, a], current)["sha256"]
    assert pin == result["sha256"]
    draft = tmp_path / "draft.json"
    revisit(previous, decisions, current, draft, prior=pin, expected=pin)
    assert read(draft) == choices
    origin = report["origins"]["lab-" + first[:12]]
    legacy.restore(a, origin["source"], "results.csv", tmp_path / "copy", expected=origin["collection"])
    assert (tmp_path / "copy").read_bytes() == (tmp_path / "cats/results.csv").read_bytes()


def test_cli_single_and_multi_source_labels(tmp_path):
    a, first = capture(tmp_path, "local", ("detector", "pipeline"))
    b, second = capture(tmp_path, "remote")
    output = tmp_path / "out"
    parser = argparse.ArgumentParser()
    legacy.register(parser.add_subparsers())
    args = parser.parse_args(["legacy", "combine", str(output), str(a), str(b), "--previews",
                             "--expected", first, "--expected", second, "--label", "north", "--label", "south"])
    receipt = legacy.execute(args)
    assert set(receipt["origins"]) == {"north-detector", "north-pipeline", "south"}
    doc = read(output / "review.json")
    assert doc["collections"] == {"north-detector": first, "north-pipeline": first, "south": second}
    assert all(f["collection_source"] == receipt["origins"][f["source"]]["source"] for f in doc["files"])
    assert any(f.get("preview") == "Shared detector" for f in doc["files"])
    answers = read(output / "assignments.json")
    result = next(f for f in doc["files"] if f["source"] == "south" and f["observations"])
    evidence = next(f for f in doc["files"] if f["source"] == "north-pipeline" and f["path"] == "notes.md")
    answer = next(f for f in answers["files"] if f["id"] == result["id"])
    annotation = {"note": "Same detector", "support": evidence["id"]}
    answer.update(trajectory="cats", annotations={result["observations"][0]["id"]: annotation})
    groups, _ = legacy._allocate(doc, answers, receipt["sha256"])
    reference = groups["cats"][0]["observations"][0]["annotation"]["reference"]
    assert reference["collection_source"] == "pipeline" and reference["collection"] == first


def test_long_similar_source_names_keep_distinct_identities(tmp_path):
    aliases = ["shared-" * 9 + suffix for suffix in ("a", "b")]
    a, first = capture(tmp_path, "north", aliases)
    b, second = capture(tmp_path, "west", aliases)
    result = legacy.combine([a, b], tmp_path / "out")
    origins = result["origins"]
    assert len(origins) == 4 and all(len(alias) == 64 for alias in origins)
    assert {(o["source"], o["collection"]) for o in origins.values()} == {
        (name, pin) for name in aliases for pin in (first, second)}


def test_reject_ambiguous_or_untrusted_combinations_atomically(tmp_path, monkeypatch):
    a, first = capture(tmp_path, "first")
    b, second = capture(tmp_path, "second")
    repeat = shutil.copytree(a, tmp_path / "copy")
    output = tmp_path / "out"
    for labels in (["one"], ["one", "one"], ["one", "../two"]):
        with pytest.raises(ValueError, match="label"):
            legacy.combine([a, b], output, labels=labels)
    with pytest.raises(ValueError, match="Duplicate collection"):
        legacy.combine([a, repeat], output, labels=["first", "copy"])
    with pytest.raises(ValueError, match="Unexpected digest"):
        legacy.combine([a, b], output, expected=[second, first])
    with pytest.raises(ValueError, match="1–64"):
        legacy.combine([a] * 65, output)
    next((repeat / "objects").iterdir()).write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest mismatch"):
        legacy.combine([a, repeat], output)
    monkeypatch.setattr(legacy, "MAX_FILES", 3)
    with pytest.raises(ValueError, match="selected files"):
        legacy.combine([a, b], output)
    assert not output.exists()


def test_web_collection_never_inspects_git(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Git inspection disabled")

    monkeypatch.setattr(trajectory, "history", forbidden)
    monkeypatch.setattr(legacy_code, "inventory", forbidden)
    bundle, pin = capture(tmp_path, "project")
    sources, _ = legacy._bundle(bundle, pin)
    assert "code" not in sources["lab"]
    assert sources["lab"]["history"] == {
        "heads": {}, "commits": [], "dirty": None, "issues": ["Git inspection disabled for web capture"]}
    for option in ("code", "reflog"):
        with pytest.raises(ValueError, match="require Git"):
            legacy.collect(tmp_path / "project.json", tmp_path / "out", git=False, **{option: True})


def test_code_recovery_uses_review_alias(tmp_path):
    if not shutil.which("git") or not shutil.which("prlimit"):
        pytest.skip("Git and prlimit required")
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=Tester", "-c", "user.email=fixture@example.invalid"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    (repo / "detect.py").write_text("# captured\n")
    subprocess.run([*git, "add", "detect.py"], check=True)
    subprocess.run([*git, "commit", "-qm", "initial"], check=True)
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    legacy.discover(repo, "lab", tmp_path / "catalog")
    legacy.collect(tmp_path / "catalog", tmp_path / "bundle", code=True)
    other, _ = capture(tmp_path, "results")
    out = tmp_path / "out"
    pin = legacy.combine([other, tmp_path / "bundle"], out, labels=["observations", "backbone"])["sha256"]
    legacy_code.recover(out, "backbone", repo, commit, "detect.py", tmp_path / "copy", expected=pin)
    assert (tmp_path / "copy").read_bytes() == (repo / "detect.py").read_bytes()
