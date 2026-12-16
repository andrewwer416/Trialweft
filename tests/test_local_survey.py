"""Exercise metadata-only archive triage and the generated selection catalogs."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from trialweft import legacy_survey as survey
from trialweft.legacy import MAX_FILE, _selected, collect, review


def test_thousands_of_explicit_selections(tmp_path):
    root = tmp_path / "old"
    root.mkdir()
    for i in range(1003):
        (root / f"run {i:04d}.fits").write_bytes(b"xyz")
    parser = argparse.ArgumentParser()
    survey.register(parser.add_subparsers(dest="action"))
    dest = tmp_path / "inventory"
    args = parser.parse_args(["survey", str(root), str(dest), "--alias", "scope"])
    receipt = survey.execute(args)
    assert receipt["catalogs"] == 6 and receipt["proposed"] == 1003 and receipt["bytes"] == 3009
    data = Path(receipt["survey"]).read_bytes()
    assert sha256(data).hexdigest() == receipt["sha256"]
    report = json.loads(data)
    assert report["kinds"] == {"other files": 1003}
    assert [b["files"] for b in report["batches"]] == [200] * 5 + [3]
    chosen = []
    for i, batch in enumerate(report["batches"], 1):
        catalog = dest / batch["catalog"]
        alias = f"scope-{i:04d}"
        assert batch["alias"] == alias
        base, paths = _selected(catalog, None)[alias]
        assert base == root and batch["bytes"] == 3 * len(paths)
        chosen.extend(paths)
    assert chosen == sorted(p.name for p in root.iterdir())
    another = survey.survey(root, tmp_path / "again", alias="scope")
    assert another["sha256"] == receipt["sha256"]


def test_content_free_and_safe_omissions(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    for name in ("metrics.dat", "api key.txt", "private-key.pem", ".config", "run.sqlite",
                 "run.sqlite-wal", "hard.bin"):
        (root / name).write_text("do not inspect this content")
    (root / "credentials").mkdir()
    (root / "credentials/data.csv").touch()
    (root / "loop").symlink_to(root)
    (root / "alias.csv").symlink_to(root / "metrics.dat")
    os.link(root / "hard.bin", root / "twin.bin")
    os.mkfifo(root / "pipe")
    with (root / "large.h5").open("wb") as f:
        f.truncate(MAX_FILE + 1)
    opened = os.open
    def reject_content(path, flags, *args, **kwargs):
        assert Path(path).name not in {"metrics.dat", "run.sqlite", "hard.bin", "pipe", "large.h5"}
        return opened(path, flags, *args, **kwargs)

    dest = tmp_path / "inventory"
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", reject_content)
        patch.setattr(Path, "open", lambda *args, **kwargs: pytest.fail("unexpected file read"))
        receipt = survey.survey(root, dest, alias="lab")
    assert receipt["proposed"] == 1
    assert receipt["skipped"] == {"hard link": 2, "symbolic link": 2, "special file": 1,
                                  "database sidecar": 1, "database with sidecars": 1,
                                  "over 128 MiB": 1, "excluded name or path": 4}
    data = (dest / "survey.json").read_text()
    assert [r["path"] for r in json.loads(data)["files"]] == ["large.h5", "metrics.dat"]
    assert "do not inspect" not in data and "credentials" not in data
    assert _selected(dest / "lab-0001/sources.json", None)["lab-0001"] == (root, ["metrics.dat"])


def test_duplicate_looking_names_keep_independent_evidence(tmp_path):
    root, dest = tmp_path / "project", tmp_path / "survey"
    for folder, name, score in (("a", "Same.log", 1), ("b", "same.log", 2)):
        (root / folder).mkdir(parents=True)
        (root / folder / name).write_text(f"run_id=one seed=1 step=2 reward={score}\n")
        (root / folder / "<script>.md").write_text("review")
    survey.survey(root, dest, alias="lab", batch_size=2)
    html = (dest / "index.html").read_text()
    assert "<script>" not in html and "&lt;script&gt;" in html
    report = json.loads((dest / "survey.json").read_text())
    assert [r["same_name_count"] for r in report["files"]] == [2] * 4
    bundles = []
    for batch in report["batches"]:
        bundle = tmp_path / batch["alias"]
        assert collect(dest / batch["catalog"], bundle)["captured"] == 2
        bundles.append(bundle)
    result = review(bundles, tmp_path / "review")
    assert result["observations"] == 2
    assert result["observation_issues"]["conflicting measurements for the same reported labels"] == 2


def test_fail_closed_and_skip_empty_batches(tmp_path, monkeypatch):
    root, dest = tmp_path / "project", tmp_path / "inventory"
    root.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(root)
    for bad in [Path("/"), Path.home(), linked]:
        with pytest.raises(ValueError):
            survey.survey(bad, dest, alias="a")
    for bad in ["../west", "a" * 60, "", "secret"]:
        with pytest.raises(ValueError):
            survey.survey(root, dest, alias=bad)
    for size in (0, 513):
        with pytest.raises(ValueError):
            survey.survey(root, dest, alias="a", batch_size=size)
    for wrong in (root / "dest", root):
        with pytest.raises(ValueError):
            survey.survey(root, wrong, alias="a")
    (root / "one").touch()
    with monkeypatch.context() as patch:
        patch.setattr(survey, "_MAX_ENTRIES", 0)
        with pytest.raises(ValueError, match="narrower"):
            survey.survey(root, dest, alias="a")
    assert not dest.exists()
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / ".env").touch()
    result = survey.survey(empty, dest, alias="a")
    assert result["catalogs"] == 0 and not list(dest.glob("*/sources.json"))
    with pytest.raises(ValueError):
        survey.survey(root, dest, alias="a")
