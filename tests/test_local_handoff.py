"""A copy must stand alone, and a receipt must detect loss or corruption."""

from pathlib import Path

import pytest

from researchflow.hashing import sha
from trialweft import Project
from trialweft.handoff import handoff, verify


@pytest.fixture
def study(tmp_path):
    project = Project.init(tmp_path / "source")
    data = tmp_path / "spectrum"
    data.write_bytes(b"abc" * 500000)
    first = project.datasets.save("measurements", data)["id"]
    version = project.datasets.save("calibrated", data, parents=(first,))["id"]
    plan = project.experiments.plan("Does calibration help?", metric="score", inputs={"test": version})
    for arm, score in (("baseline", 1), ("candidate", 2)):
        with project.experiments.run(plan["id"], arm, seed=11, code_dir=tmp_path) as run:
            run.log_metric("score", score)
    initial = project.decisions.record(plan["id"], disposition="hold", rationale="Check calibration")
    project.decisions.record(plan["id"], disposition="advance", rationale="Improves score",
                             supersedes=initial["id"])
    return project


def _snapshot(root):
    return {path: (path.stat().st_mtime_ns, path.stat().st_size)
            for path in root.rglob("*")}


def test_handoff_is_independent_and_excludes_unrelated_files(study, tmp_path):
    (study.path / ".env").write_text("private")
    (study.root / "debug.log").write_text("private")
    (study.root / "alias").symlink_to(study.path / ".env")
    orphan = study.root / "datasets/objects" / sha(b"orphan")
    orphan.write_bytes(b"orphan")
    before = _snapshot(study.path)
    dest = tmp_path / "copy"
    receipt = handoff(study, dest)
    assert receipt["verified"] and receipt["bytes"] > 1500000
    assert {k: receipt[k] for k in study.status()} == study.status()
    assert receipt["files"] == 12  # header and ignore, two versions, one blob, plan, 2x2 run files, decisions
    assert verify(study, receipt["sha256"]) == receipt
    assert _snapshot(study.path) == before
    assert not any(p.name in {".env", "debug.log", "alias", orphan.name} for p in dest.rglob("*"))
    copied = Project(dest)
    assert copied.decisions.queue() == study.decisions.queue()
    study.path.rename(tmp_path / "offline")
    assert verify(copied, receipt["sha256"]) == receipt
    version = copied.datasets.list("calibrated")[0]["id"]
    copied.datasets.restore(version, tmp_path / "restored")
    assert (tmp_path / "restored/spectrum").read_bytes() == b"abc" * 500000
    with pytest.raises(ValueError, match="inventory"):
        verify(copied, "f" * 64)
    copied.datasets.save("later", tmp_path / "spectrum")
    with pytest.raises(ValueError, match="inventory"):
        verify(copied, receipt["sha256"])


@pytest.mark.parametrize("failure", ["symlink", "tamper", "parent", "run", "outcome", "decision", "plan", "header"])
def test_handoff_and_verify_reject_damaged_sources(study, tmp_path, failure):
    receipt = handoff(study, tmp_path / "backup")
    root = study.root
    blob = next((root / "datasets/objects").iterdir())
    if failure == "symlink":
        blob.unlink()
        blob.symlink_to(tmp_path / "spectrum")
    elif failure == "tamper":
        blob.write_bytes(b"bad" * 500000)
    elif failure == "header":
        (root / "project.json").write_text("{}")
    elif failure == "parent":
        parent = study.datasets.list("measurements")[0]["id"]
        (root / "datasets/versions" / parent).unlink()
    elif failure == "run":
        next((root / "experiments/runs").iterdir()).unlink()
    elif failure == "plan":
        next((root / "experiments/plans").iterdir()).unlink()
    elif failure == "outcome":
        next((root / "experiments/outcomes").glob("*/*")).unlink()
    elif failure == "decision":
        (root / "decisions" / study.decisions.list()[0]["supersedes"]).unlink()
    with pytest.raises(ValueError):
        verify(study, receipt["sha256"])
    with pytest.raises(ValueError):
        handoff(study, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()


def test_handoff_rejects_existing_nested_and_symlinked_destinations(tmp_path):
    empty = Project.init(tmp_path / "empty")
    receipt = handoff(empty, tmp_path / "copy")
    assert receipt["files"] == 2
    (tmp_path / "alias").symlink_to(tmp_path)
    for dest in (tmp_path / "copy", empty.path / "copy", tmp_path / "alias/other"):
        with pytest.raises(ValueError):
            handoff(empty, dest)


def test_handoff_rejects_edits_during_copy(tmp_path, study, monkeypatch):
    import trialweft.handoff as module

    original = module._transfer

    def change(path: Path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path == study.root / "project.json":
            study.datasets.save("concurrent", tmp_path / "spectrum")
        return result

    monkeypatch.setattr(module, "_transfer", change)
    with pytest.raises(ValueError, match="changed"):
        handoff(study, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_explicit_unfinished_snapshot_remains_incomplete(study, tmp_path):
    pid = study.experiments.plans()[0]["id"]
    dest = tmp_path / "partial"
    with study.experiments.run(pid, "baseline", seed=86) as attempt:
        with pytest.raises(ValueError, match="Unfinished"):
            handoff(study, dest)
        receipt = handoff(study, dest, include_unfinished=True)
        assert receipt["unfinished"] == 1
        attempt.log_metric("score", 8)
    copied = Project(dest)
    assert copied.experiments.get_run(attempt.id)["status"] == "running"
    assert copied.decisions.queue()[0]["stale"]
    assert verify(copied, receipt["sha256"]) == receipt
    with pytest.raises(ValueError, match="differs"):
        verify(study, receipt["sha256"])
