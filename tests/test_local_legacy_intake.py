"""Synthetic versioned folders and loose results remain separate in a single catalog."""

import json
import os
from pathlib import Path

import pytest

from trialweft import legacy_intake as intake
from trialweft.cli import main
from trialweft.knowledge import ALIAS
from trialweft.legacy import MAX_FILE, _safe_path, _selected, collect


def test_plan_collect_separate_sources_and_stable_aliases(tmp_path, capsys):
    parent, loose = tmp_path / "checkouts", tmp_path / "loose=results"
    first = parent / "pipeline A"
    first.mkdir(parents=True)
    alias = next(iter(intake.roots(parent)))
    others = ["pipeline+A", "pipeline-A", "太陽", "v" * 75]
    for folder in others:
        (parent / folder).mkdir()
    folders = intake.roots(parent)
    assert len(folders) == len(others) + 1 and folders[alias] == first
    assert folders["pipeline-A"] == parent / "pipeline-A"
    assert all(ALIAS.fullmatch(a) and _safe_path(a) for a in folders)
    for folder in folders.values():
        (folder / "detect.py").write_text("raise Exception('never run')")
        (folder / "config.yaml").write_text("dataset: " + folder.name)
    loose.mkdir()
    (loose / "metrics.csv").write_text("run,reward\none,5\n")
    dest = tmp_path / "sources.json"
    assert main(["legacy", "plan", str(dest), "--parent", str(parent), "--source", f"runs={loose}"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["proposed"] == 11
    assert report["sources"][alias]["kinds"] == {"code and configuration": 2}
    assert report["sources"]["runs"]["kinds"] == {"possible measurements": 1}
    assert "legacy collect" in report["next"]
    assert _selected(dest, None) == {**{a: (p, ["config.yaml", "detect.py"]) for a, p in folders.items()},
                                     "runs": (loose, ["metrics.csv"])}
    again = tmp_path / "again.json"
    intake.plan(again, parent=parent, source=[f"runs={loose}"])
    assert dest.read_bytes() == again.read_bytes()
    assert collect(dest, tmp_path / "collection", code=True)["captured"] == 11


def test_metadata_and_filtering(tmp_path, monkeypatch):
    parent = tmp_path / "archive"
    folder = parent / "detector"
    (folder / "old").mkdir(parents=True)
    for name in ["README.md", "old/run.csv", "old/noise.csv", "raw.fits", ".env", "api key.txt", "x.db", "x.db-wal"]:
        (folder / name).write_text("private bytes")
    with (folder / "big.csv").open("wb") as stream:
        stream.truncate(MAX_FILE + 1)
    (folder / "alias.csv").symlink_to(folder / "old/run.csv")
    os.link(folder / "old/noise.csv", folder / "hard.csv")
    (parent / "credentials").mkdir()
    (parent / ".archive").mkdir()
    (parent / "linked").symlink_to(folder)
    (parent / "top-level.csv").touch()
    dest = tmp_path / "plan.json"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", lambda *args, **kwargs: pytest.fail("unexpected file access"))
        report = intake.plan(dest, parent=parent)
    assert sum(report["parent_skipped"].values()) == 4
    assert report["sources"]["detector"]["skipped"] == {
        "symbolic link": 1, "hard link": 2, "excluded name or path": 2, "database with sidecars": 1,
        "database sidecar": 1, "over 128 MiB": 1, "other files": 1}
    assert _selected(dest, None) == {"detector": (folder, ["README.md", "old/run.csv"])}
    assert "private bytes" not in dest.read_text()
    filtered = tmp_path / "filtered.json"
    report = intake.plan(filtered, parent=parent, include=["*.csv", "*.fits"], exclude=["old/*"])
    assert _selected(filtered, None) == {"detector": (folder, ["raw.fits"])}
    skipped = report["sources"]["detector"]["skipped"]
    assert skipped["excluded by pattern"] == 1 and skipped["outside include patterns"] == 1
    rows, _, _ = intake.scan(folder)
    assert [row["path"] for row in rows if "excluded" in row] == ["big.csv"]


def test_none_oversized_and_empty_aliases(tmp_path):
    parent, dest = tmp_path / "parent", tmp_path / "plan.json"
    (parent / "empty").mkdir(parents=True)
    with pytest.raises(ValueError, match="No eligible files"):
        intake.plan(dest, parent=parent)
    full = parent / "full"
    full.mkdir()
    for i in range(513):
        (full / f"{i}.csv").touch()
    with pytest.raises(ValueError, match=r"513.*512.*full.*--include.*legacy survey"):
        intake.plan(dest, parent=parent)
    assert not dest.exists()
    report = intake.plan(dest, parent=parent, exclude=["0.csv"])
    assert report["sources"]["empty"]["proposed"] == 0
    assert set(_selected(dest, None)) == {"full"} and report["proposed"] == 512


def test_fail_closed_on_conflicts_and_unsafe_paths(tmp_path):
    parent, dest = tmp_path / "folders", tmp_path / "plan.json"
    a = parent / "a"
    (a / "child").mkdir(parents=True)
    (a / "script.py").touch()
    linked = tmp_path / "link"
    linked.symlink_to(a)
    for bad in [[], ["invalid"], [f"tokens={a}"], [f"name={linked}"], [f"../bad={a}"],
                [f"a={a}", f"a={a}"], [f"a={a}", f"b={a}"], [f"a={a}", f"b={a / 'child'}"]]:
        with pytest.raises(ValueError):
            intake.plan(dest, source=bad)
    assert not dest.exists()
    for path in [Path("/"), Path.home(), linked, parent / ".hidden"]:
        with pytest.raises(ValueError):
            intake.roots(path)
    with pytest.raises(ValueError):
        intake.plan(a / "nested.json", source=[f"a={a}"])
    with pytest.raises(ValueError):
        intake.plan(parent / "nested.json", parent=parent)
    with pytest.raises(ValueError):
        intake.plan(dest, parent=parent, source=[f"a={a}"])
    dest.write_text("keep")
    with pytest.raises(ValueError):
        intake.plan(dest, parent=parent)
    assert dest.read_text() == "keep"
    for i in range(64):
        (parent / f"run-{i}").mkdir()
    with pytest.raises(ValueError, match="64"):
        intake.roots(parent)


def test_generated_alias_is_checked_after_normalization(tmp_path):
    (tmp_path / "ghp_short+sample").mkdir()
    alias, = intake.roots(tmp_path)
    assert _safe_path(alias) and ALIAS.fullmatch(alias)
