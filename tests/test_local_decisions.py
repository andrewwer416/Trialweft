import json

import pytest

from researchflow.decisions import Decisions


@pytest.fixture
def study(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    source = tmp_path / "samples.txt"
    source.write_text("fixture")
    decisions = Decisions(root)
    version = decisions.datasets.save("samples", source)

    def plan(direction="maximize", margin=0):
        return decisions.experiments.plan("Can we improve?", inputs={"test": version["id"]},
                                          metric="score", direction=direction, margin=margin)["id"]

    def measure(plan_id, arm, score, seed=1, same_source=False):
        with decisions.experiments.run(plan_id, arm, seed=seed, code_dir=tmp_path) as run:
            if same_source:
                run.bind_mlflow("tracking", "exp1", "shared")
            if score is not None:
                run.log_metric("score", score)
        return run.id

    return decisions, plan, measure


@pytest.mark.parametrize("direction,baseline,candidate,met", [
    ("maximize", 0.7, 0.8, False), ("maximize", 0.7, 0.81, True),
    ("minimize", 0.8, 0.7, False), ("minimize", 0.81, 0.7, True),
    ("minimize", 0.5, 0.7, False),
])
def test_strict_margin(study, direction, baseline, candidate, met):
    decisions, plan, measure = study
    pid = plan(direction, margin=0.1)
    ids = [measure(pid, "baseline", baseline), measure(pid, "candidate", candidate)]
    report = decisions.compare(pid)
    assert report["mean_delta"] == pytest.approx(candidate - baseline)
    assert report["met"] is met
    assert not report["blockers"]
    assert [row["id"] for row in report["evidence"]] == sorted(ids)
    assert all(row["revision"] != row["id"] for row in report["evidence"])
    if not met:
        with pytest.raises(ValueError, match="Cannot advance"):
            decisions.record(pid, disposition="advance", rationale="Test a rejected advancement")
    decision = decisions.record(pid, disposition="advance" if met else "retain", rationale="Observed score")
    assert decision["authority"] == "exploratory"
    assert decisions.get(decision["id"]) == decision
    assert decisions.queue()[0]["status"] == "current"


def test_new_runs_invalidate_but_never_rewrite_decision(study):
    decisions, plan, measure = study
    pid = plan()
    measure(pid, "baseline", 2, seed=9)
    measure(pid, "candidate", 4, seed=9)
    first = decisions.record(pid, disposition="advance", rationale="First pair improved")
    with pytest.raises(ValueError, match=f"supersedes to {first['id']}"):
        decisions.record(pid, disposition="reject", rationale="Unlinked contradictory decision")
    assert decisions.list() == [first]
    measure(pid, "candidate", 1, seed=3)
    row, = decisions.queue()
    assert row["stale"] and "missing baseline" in " ".join(row["reasons"])
    measure(pid, "baseline", 7, seed=3)
    assert decisions.queue()[0]["stale"]
    report = decisions.compare(pid)
    assert [row["seed"] for row in report["pairs"]] == [3, 9]
    assert report["mean_delta"] == -2
    edited = decisions.record(pid, disposition="retain", rationale="Second seed regressed",
                              follow_up="Inspect failures", supersedes=first["id"])
    rows = {row["id"]: row for row in decisions.queue()}
    assert rows[first["id"]]["status"] == "superseded"
    assert rows[first["id"]]["superseded_by"] == edited["id"]
    assert rows[edited["id"]]["status"] == "current"
    assert decisions.get(first["id"]) == first
    with pytest.raises(ValueError, match="already been superseded"):
        decisions.record(pid, disposition="hold", rationale="Conflicting edit", supersedes=first["id"])
    with pytest.raises(ValueError, match="same plan"):
        decisions.record(plan(margin=1), disposition="hold", rationale="Cross plan", supersedes=edited["id"])


def test_missing_failed_duplicate_and_shared_sources(study):
    decisions, plan, measure = study
    pid = plan()
    assert decisions.compare(pid)["blockers"]
    measure(pid, "baseline", 1)
    assert "missing candidate" in decisions.compare(pid)["blockers"][0]
    measure(pid, "candidate", None)
    assert "failed" in decisions.compare(pid)["blockers"][0]
    measure(pid, "candidate", 5)
    report = decisions.compare(pid)
    assert "duplicate" in report["blockers"][0]
    assert not report["met"] and report["mean_delta"] is None and len(report["evidence"]) == 3
    with pytest.raises(ValueError, match="Cannot advance"):
        decisions.record(pid, disposition="advance", rationale="Invalid retry")
    other = plan(margin=1)
    measure(other, "baseline", 1, same_source=True)
    measure(other, "candidate", 3, same_source=True)
    assert "Duplicate MLflow" in decisions.compare(other)["blockers"][0]


def test_in_progress_attempt_revision_changes(study, tmp_path):
    decisions, plan, measure = study
    pid = plan()
    measure(pid, "baseline", 1)
    with decisions.experiments.run(pid, "candidate", seed=1, code_dir=tmp_path) as run:
        held = decisions.record(pid, disposition="hold", rationale="Candidate still running")
        assert decisions.queue()[0]["status"] == "blocked"
        run.log_metric("score", 2)
    assert decisions.queue()[0]["stale"]
    assert decisions.compare(pid)["met"]
    assert decisions.get(held["id"]) == held


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), True, None, -1e308])
def test_invalid_or_overflowing_differences(study, monkeypatch, bad):
    decisions, plan, measure = study
    pid = plan()
    measure(pid, "baseline", 1e308)
    measure(pid, "candidate", 1)
    runs = decisions.experiments.runs(pid)
    runs[1]["metrics"]["score"] = bad
    monkeypatch.setattr(decisions.experiments, "runs", lambda _: runs)
    report = decisions.compare(pid)
    assert not report["met"] and report["blockers"]
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("target", ["inputs", "runs", "decision"])
def test_corruption_and_history(study, tmp_path, target):
    decisions, plan, measure = study
    pid = plan()
    measure(pid, "baseline", 0)
    run = measure(pid, "candidate", 1)
    row = decisions.record(pid, disposition="advance", rationale="Candidate improved")
    root = tmp_path / "project"
    if target == "decision":
        (root / "decisions" / row["id"]).write_bytes(b"tampered")
        with pytest.raises(ValueError, match="SHA-256"):
            decisions.get(row["id"])
        return
    if target == "inputs":
        next((root / "datasets/objects").iterdir()).write_bytes(b"tampered")
        assert not decisions.compare(pid)["met"]
    else:
        (root / "experiments/runs" / run).write_bytes(b"tampered")
    assert decisions.queue()[0]["status"] == "stale"
    assert decisions.get(row["id"]) == row


def test_validate_before_writing(study):
    decisions, plan, _ = study
    for disposition, rationale in [("hold", " "), ("approve", "Manual")]:
        with pytest.raises(ValueError):
            decisions.record(plan(), disposition=disposition, rationale=rationale)
    with pytest.raises(ValueError):
        decisions.get("../fake")
    with pytest.raises(ValueError, match="1 MiB"):
        decisions.record(plan(), disposition="hold", rationale="a" * (1024 * 1024))
    assert decisions.list() == []
