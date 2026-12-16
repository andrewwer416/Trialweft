"""Verified bytes plus a separate reviewer interpretation, without invented job metadata."""

import json
from pathlib import Path
import sqlite3

import pytest

from researchflow.hashing import canonical, sha
from trialweft import KnowledgeGraph, Project, legacy


def read(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def unknown(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "unknown.txt").write_text("1.234\n\n3.456\nnot measured\n")
    (raw / "raw.csv").write_text("job number,scalar,tick\nx21,3.45,29\nx22,no,30\n")
    (raw / "raw.tsv").write_text("job number\tscalar\ttick\nx21\t3.45\t29\n")
    (raw / "journal.jsonl").write_text('{"job number":"x21","scalar":3.45,"tick":29}\n{"cut off"\n')
    (raw / "automatic.csv").write_text("run,reward\nx21,1.2\n")
    db = sqlite3.connect(raw / "q.sqlite")
    try:
        db.executescript("create table training (job TEXT, scalar REAL, tick INTEGER);"
                         "insert into training values ('x21',3.45,29);"
                         "create view calculated as select * from training;")
        db.commit()
    finally:
        db.close()
    catalog, bundle, review = tmp_path / "sources", tmp_path / "bundle", tmp_path / "first"
    legacy.discover(raw, "lab", catalog)
    legacy.collect(catalog, bundle)
    receipt = legacy.review([bundle], review)
    assert receipt["observations"] == 1
    template = read(review / "mapping-template.json")
    assert len(template["files"]) == 5
    for spec in template["files"]:
        fmt = Path(spec["path"]).suffix[1:]
        spec.update(format="numbers" if fmt == "txt" else fmt, metric="episode_return", units="unknown",
                    basis="The operator identified the scalar column in notebook p. 14.", reviewer="A. Reviewer")
        if fmt != "txt":
            spec["columns"] = {"value": "scalar", "step": "tick", "run": "job" if fmt=="sqlite" else "job number"}
        if fmt == "sqlite":
            spec["table"] = "training"
    rules = tmp_path / "mapping"
    rules.write_bytes(canonical(template))
    return template


def test_mapping_keeps_unknowns_locators_and_graph_context(tmp_path, unknown):
    output = tmp_path / "review"
    pin = legacy.review([tmp_path / "bundle"], output, mappings=tmp_path / "mapping")
    assert pin["observations"] == 7
    docs = {f["path"]: f for f in read(output / "review.json")["files"]}
    numbers = docs["unknown.txt"]["observations"]
    assert [r["value"] for r in numbers] == [1.234,3.456]
    assert numbers[1]["locator"] == "line-3/measurement-1"
    assert not any(r["run"] or r["commit"] or r["seed"] is not None or r["step"] is not None for r in numbers)
    for name in ("q.sqlite", "raw.tsv", "raw.csv", "journal.jsonl"):
        row, = docs[name]["observations"]
        assert row["run"] == "x21" and row["value"] == 3.45 and row["step"] == 29
        assert row["mapping_sha256"] == sha(canonical(docs[name]["interpretation"]))
    assert any("Invalid JSON" in i for i in docs["journal.jsonl"]["issues"])
    choices = read(output / "assignments.json")
    for item in choices["files"]:
        if item["path"] == "q.sqlite":
            item["trajectory"] = "learner"
    assignment = tmp_path / "decisions"
    assignment.write_bytes(canonical(choices))
    legacy.apply(output, assignment, tmp_path / "out", expected=pin["sha256"])
    graph = KnowledgeGraph.load(tmp_path / "out/library/knowledge.json")
    result, = graph.search("notebook", kind="legacy_observation")["hits"]
    assert result["status"] == "historical_unverified" and "Reviewer" in result["excerpt"]
    assert not Project(tmp_path / "out/trajectories/learner").experiments.runs()


@pytest.mark.parametrize("patch",[
    {"basis":""},{"metric":"*"},{"reviewer":"password=fake"},{"format":"shell"},
    {"digest":"0"*64},{"source":"another"},{"table":"calculated"},
    {"table":"unknown"},{"table":"training where 1"},
    {"columns":{"value":"missing"}},{"columns":{"value":"scalar","step":"scalar"}},
    {"columns":{"value":"scalar","run":"job","unsupported":"other"}},
])
def test_mapping_is_declarative_and_pinned(tmp_path, unknown, patch):
    db = next(f for f in unknown["files"] if f["format"]=="sqlite")
    db.update(patch)
    (tmp_path / "mapping").write_bytes(canonical(unknown))
    with pytest.raises(ValueError):
        legacy.review([tmp_path / "bundle"], tmp_path / "review", mappings=tmp_path / "mapping")
    assert not (tmp_path / "review").exists()


def test_no_relabelling_existing_measurements(tmp_path, unknown):
    csv = next(f for f in unknown["files"] if f["format"] == "csv")
    path = tmp_path / "raw/automatic.csv"
    csv.update(path=path.name, digest=sha(path.read_bytes()), columns={"value":"reward"})
    (tmp_path / "mapping").write_bytes(canonical(unknown))
    with pytest.raises(ValueError,match="overwrite"):
        legacy.review([tmp_path / "bundle"], tmp_path / "review", mappings=tmp_path / "mapping")


def test_misnamed_key_value_log_preserves_hash_and_rejects_uncertain_lines(tmp_path):
    data = tmp_path / "logs"
    data.mkdir()
    digest = sha(b"print(4)")
    (data / "agent.py").write_bytes(b"print(4)")
    (data / "misnamed.csv").write_text(
        f"job=q5 scalar=4 source={digest}\njob=q6 scalar=5 scalar=8\n"
        "job=q7 scalar=4 job=q8\njob=invalid scalar=9 random text\n"
        'job=quoted scalar="4"\njob=no_scalar tick=2\n')
    legacy.discover(data, "m", tmp_path / "sources")
    bundle = tmp_path / "bundle"
    legacy.collect(tmp_path / "sources", bundle, code=True)
    legacy.review([bundle], tmp_path / "first")
    rules = read(tmp_path / "first/mapping-template.json")
    spec, = rules["files"]
    spec.update(format="pairs", metric="score", units="unknown", basis="A job receipt identifies scalar.",
                columns={"value": "scalar", "run": "job", "script_sha256": "source"})
    (tmp_path / "rules").write_bytes(canonical(rules))
    legacy.review([bundle], tmp_path / "after", mappings=tmp_path / "rules")
    items = read(tmp_path / "after/review.json")["files"]
    log = next(item for item in items if item["path"] == "misnamed.csv")
    row, = log["observations"]
    assert row["run"] == "q5" and row["value"] == 4 and row["script_sha256"] == digest
    assert list(row["reconstruction"]["candidates"]) == [digest]
    assert len(log["issues"]) >= 5
