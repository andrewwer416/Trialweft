"""Offline integration of local experiment capture with real versioned inputs."""

import subprocess

import pytest

from researchflow.datasets import Datasets
from researchflow.experiments import Experiments


@pytest.fixture
def study(tmp_path):
    root = tmp_path / "private"
    root.mkdir()
    source = tmp_path / "cases.txt"
    source.write_text("case 1")
    dataset = Datasets(root).save("cases", source)
    return Experiments(root), dataset


def test_protocol_identity_and_recheck(study):
    exp, dataset = study
    options = {"inputs": {"test": dataset["id"]}, "metric": "Recall@20", "settings": {"k": [20]}}
    first = exp.plan("Better retrieval?", **options)
    assert exp.plan("Better retrieval?", **options) == first
    options["settings"]["k"].append(10)
    second = exp.plan("Better retrieval?", **options)
    assert first["settings"]["k"] == [20]
    assert {p["id"] for p in exp.plans()} == {first["id"], second["id"]}
    assert first["id"] != second["id"]
    blob = exp.root / "datasets" / "objects" / dataset["files"][0]["sha256"]
    blob.write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        exp.plan("One more?", **options)
    with pytest.raises(ValueError):
        with exp.run(first["id"], "candidate", seed=2):
            pytest.fail("corrupt input")
    assert exp.runs() == []
    assert exp.get_plan(first["id"]) == first  # Historical records survive data loss.


def test_run_lifecycle(study, tmp_path, monkeypatch):
    exp, dataset = study
    plan = exp.plan("Faster?", inputs={"eval": dataset["id"]}, metric="latency", direction="minimize")
    monkeypatch.setenv("MLFLOW_TRACKING_PASSWORD", "sensitive")
    with exp.run(plan["id"], "candidate", seed=11, code_dir=tmp_path, parameters={"k": 5}) as run:
        row = exp.get_run(run.id)
        assert row["status"] == "running" and row["revision"] == run.id
        assert row["environment"]["python"] and "sensitive" not in str(row)
        run.log_metric("latency", 1.5)
        run.bind_mlflow("lab", "123", "abc")
        with pytest.raises(ValueError):
            run.log_metric("latency", 0.3)
    with pytest.raises(ValueError):
        run.log_metric("another", 1)
    row = exp.get_run(run.id)
    assert row["revision"] != run.id
    assert row["metrics"] == {"latency": 1.5} and row["mlflow"]["run_id"] == "abc"
    assert row["parameters"] == {"k": 5} and row["seed"] == 11
    assert row["status"] == "completed" and row["finished_at"] and row["plan_id"] == plan["id"]
    assert Experiments(exp.root).runs(plan["id"]) == [row]
    assert row["code"] == {"sha": None, "dirty": None}
    with exp.run(plan["id"], "candidate", seed=11, code_dir=tmp_path) as retry:
        pass
    assert run.id != retry.id
    assert exp.get_run(retry.id)["failure_type"] == "MissingPrimaryMetric"


def test_failed_run_propagates_and_stores_only_type(study, tmp_path):
    exp, dataset = study
    plan = exp.plan("Question?", inputs={"eval": dataset["id"]}, metric="score")
    with pytest.raises(RuntimeError, match="private details"):
        with exp.run(plan["id"], "baseline", seed=5, code_dir=tmp_path) as run:
            run.log_metric("score", 0.1)
            raise RuntimeError("private details")
    row = exp.get_run(run.id)
    assert row["status"] == "failed" and row["failure_type"] == "RuntimeError"
    assert "private details" not in str(row)
    with pytest.raises(ValueError):
        with exp.run(plan["id"], "candidate", seed=5, code_dir=tmp_path) as invalid:
            invalid.log_metric("score", float("nan"))
    assert exp.get_run(invalid.id)["status"] == "failed"


def test_invalid_metadata_and_missing_versions(study):
    exp, dataset = study
    kwargs = {"metric": "score", "inputs": {"eval": dataset["id"]}}
    for changes in ({"settings": {"config": [{"api_key": "hidden"}]}}, {"metric": ""},
                    {"margin": float("inf")}, {"margin": -1}, {"direction": "higher"},
                    {"inputs": {"eval": "1" * 64}}, {"inputs": {}}):
        with pytest.raises(ValueError):
            exp.plan("Question?", **(kwargs | changes))
    assert exp.plans() == []


def test_corrupt_outcome_and_start_and_plan(study, tmp_path):
    exp, dataset = study
    plan = exp.plan("Question?", inputs={"eval": dataset["id"]}, metric="score")
    with exp.run(plan["id"], "baseline", seed=4, code_dir=tmp_path) as run:
        run.log_metric("score", 2)
    root = exp.root / "experiments"
    revision = exp.get_run(run.id)["revision"]
    for location in [root / "outcomes" / run.id / revision, root / "runs" / run.id]:
        location.write_text("{}")
        with pytest.raises(ValueError, match="SHA-256"):
            exp.get_run(run.id)
    (root / "plans" / plan["id"]).write_text("{}")
    with pytest.raises(ValueError, match="SHA-256"):
        exp.plans()


def test_git_capture_without_index_writes(study, tmp_path):
    exp, dataset = study
    plan = exp.plan("Question?", inputs={"eval": dataset["id"]}, metric="score")
    repo = tmp_path / "code"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    (repo / "train.py").write_text("pass")
    git("add", "train.py")
    git("-c", "user.name=Test", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "initial")
    head = git("rev-parse", "HEAD")
    index = repo / ".git" / "index"
    before = index.stat().st_mtime_ns
    for arm, dirty in (("baseline", False), ("candidate", True)):
        if dirty:
            (repo / "train.py").write_text("pass\n")
        with exp.run(plan["id"], arm, seed=42, code_dir=repo) as run:
            run.log_metric("score", 2)
        assert exp.get_run(run.id)["code"] == {"sha": head, "dirty": dirty}
    assert index.stat().st_mtime_ns == before


def test_relative_root_and_independent_reviews(study, tmp_path, monkeypatch):
    original, dataset = study
    monkeypatch.chdir(tmp_path)
    exp = Experiments(original.root.name)
    options = {"metric": "score", "inputs": {"eval": dataset["id"]}}
    first = exp.plan("Question?", **options)
    assert first == exp.plan("Question?", margin=0, **options)
    second = exp.plan("Another?", **options)
    with exp.run(first["id"], "baseline", seed=1) as run:
        monkeypatch.chdir(exp.root)
        run.log_metric("score", 1.0)
    row = exp.get_run(run.id)
    assert row["status"] == "completed"
    (exp.root / "experiments" / "outcomes" / run.id / row["revision"]).write_text("{}")
    assert exp.runs(second["id"]) == []
    with pytest.raises(ValueError, match="SHA-256"):
        exp.runs(first["id"])
