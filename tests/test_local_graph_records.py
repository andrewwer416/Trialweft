"""Verify local graph citations, provenance, freshness and opt-in file previews."""

import json

import pytest

from trialweft import Project
from trialweft.graph_records import records


def test_records_and_limits(tmp_path):
    project = Project.init(tmp_path / "research")
    path = tmp_path / "cases.txt"
    path.write_text("unindexed labels")
    old = project.datasets.save("cases", path)
    revision = project.datasets.save("cases", path, parents=(old["id"],), metadata={"unknown": "hidden"})
    plan = project.experiments.plan(
        "Is the new ranking better?", inputs={"eval": revision["id"]}, metric="recall",
        candidate_limits={"latency": 1.5}, settings={"note": "hidden"}, seeds=[12])
    for arm, score in [("baseline", 0.5), ("candidate", 0.7)]:
        with project.experiments.run(plan["id"], arm, seed=12, parameters={"note": "hidden"}) as run:
            run.log_metric("recall", score)
            run.log_metric("latency", 2)
    project.decisions.record(plan["id"], disposition="retain", rationale="Too slow", follow_up="Cache the index")
    nodes, edges = records("rag", project)
    assert records("rag", project) == (nodes, edges)
    assert all(set(n) == {"id", "project", "kind", "title", "text", "source", "digest", "status"} for n in nodes)
    ids = {n["id"] for n in nodes}
    assert len(nodes) == len(ids) == 15
    assert "rag:project:root" in ids
    assert all(e["source"] in ids and e["target"] in ids for e in edges)
    assert {e["relation"] for e in edges} == {
        "contains", "contains_file", "derived_from", "uses", "reports", "attempts", "evaluates", "cites",
        "records_follow_up", "reports_violation"}
    files = [n for n in nodes if n["kind"] == "artifact"]
    assert len(files) == 2 and files[0]["digest"] == files[1]["digest"] == old["files"][0]["sha256"]
    decision, = [n for n in nodes if n["kind"] == "decision"]
    assert decision["status"] == "current"
    for term in ("Too slow", "Cache the index", "latency", "2 exceeded 1.5", "Exploratory", "0.2"):
        assert term in decision["text"]
    assert all("recall" in n["text"] for n in nodes if n["kind"] == "run")
    assert "hidden" not in json.dumps(nodes) and "unindexed labels" not in json.dumps(nodes)


def test_historical_decisions(tmp_path):
    project = Project.init(tmp_path / "history")
    path = tmp_path / "events.json"
    path.write_text("[]")
    dataset = project.datasets.save("events", path)
    plan = project.experiments.plan("Try new controller?", inputs={"eval": dataset["id"]}, metric="error")
    with project.experiments.run(plan["id"], "baseline", seed=0) as run:
        original = project.decisions.record(plan["id"], disposition="hold", rationale="Ongoing")
        nodes, _ = records("sim", project)
        assert {n["status"] for n in nodes} >= {"blocked", "running"}
        run.log_metric("error", 1)
    nodes, edges = records("sim", project)
    assert any(n["status"] == "stale" for n in nodes)
    assert any(e["relation"] == "cites_start" for e in edges)
    with project.experiments.run(plan["id"], "candidate", seed=0):
        pass
    project.decisions.record(plan["id"], disposition="hold", rationale="Incomplete", supersedes=original["id"])
    nodes, edges = records("sim", project)
    assert any(e["relation"] == "supersedes" for e in edges)
    assert {n["status"] for n in nodes} >= {"superseded", "blocked", "failed"}
    assert any("MissingPrimaryMetric" in n["text"] for n in nodes)


def test_verified_previews(tmp_path):
    project = Project.init(tmp_path / "previews")
    source = tmp_path / "data"
    source.mkdir()
    for name, body in [
        ("example.md", b"public phrase " + b"a" * 5000),
        ("unsafe.json", b'{"api_key":"hidden"}'),
        ("credentials.json", b"hidden"), ("binary.txt", b"hidden\x00"), ("binary.csv", b"hidden\xff"),
        ("large.txt", b"hidden" * 50000), ("other.bin", b"hidden"),
    ]:
        (source / name).write_bytes(body)
    version = project.datasets.save("notes", source)
    assert "public phrase" not in json.dumps(records("notes", project))
    nodes, _ = records("notes", project, include_text=True)
    body = json.dumps(nodes)
    assert "hidden" not in body and "public phrase" in body
    assert "[truncated]" in body and "preview omitted" in body
    blob = project.root / "datasets" / "objects" / version["files"][0]["sha256"]
    blob.write_text("corrupted")
    with pytest.raises(ValueError):
        records("notes", project, include_text=True)
