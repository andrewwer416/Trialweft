"""Self-reported review details stay scoped to one exploratory decision revision."""

from datetime import datetime, timezone
import json

import pytest

from researchflow.decisions import REVIEW_FIELDS
from researchflow.hashing import Store, canonical
from trialweft import KnowledgeGraph, Project, portfolio
from trialweft.cli import main
from trialweft.report import render


def study(path):
    project = Project.init(path)
    path = path.parent / "queries.txt"
    path.write_text("identical bytes")
    dataset = project.datasets.save("queries", path)
    plan = project.experiments.plan("Can reranking improve recall?", metric="recall", inputs={"test": dataset["id"]})
    for arm, score in (("baseline", 0.4), ("candidate", 0.3)):
        with project.experiments.run(plan["id"], arm, seed=1, code_dir=project.path) as run:
            run.log_metric("recall", score)
    return project, plan["id"]


def snapshot(tmp_path, *names):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"schema_version": "trialweft.catalog.v1",
                                   "projects": {name: {"path": name} for name in names}}))
    return KnowledgeGraph.build(catalog)


def test_cli_metadata_and_utc_boundary(tmp_path, monkeypatch, capsys):
    project, plan = study(tmp_path / "text")
    args = ["--project", str(project.path), "decision", "record", plan, "retain",
            "--rationale", "Recall dropped.", "--follow-up", "Retry with hard negatives.",
            "--owner", " Lee ", "--reviewer", "Alex <ops>", "--review-on", "2028-02-29",
            "--trigger", "When the index grows <script>"]
    assert main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["authority"] == "exploratory" and receipt["owner"] == "Lee"
    assert project.decisions.get(receipt["id"]) == receipt
    graph = snapshot(tmp_path, "text")
    digest = graph.digest
    assert {e["relation"] for e in graph.edges} >= {"records_" + key for key in REVIEW_FIELDS}

    class Clock:
        day = "2028-02-28"

        @classmethod
        def now(cls, zone):
            assert zone is timezone.utc
            return datetime.fromisoformat(cls.day).replace(tzinfo=zone)

    monkeypatch.setattr(portfolio, "datetime", Clock)
    before = portfolio.portfolio(graph)
    assert before["as_of_utc"] == Clock.day and before["summary"]["follow_ups"] == 1
    assert before["summary"]["reviews_due"] == 0 and not before["queue"]
    Clock.day = "2028-02-29"
    path = tmp_path / "review.html"
    due = portfolio.portfolio(graph, path)
    entry, = due["queue"]
    assert entry["review_due"] and entry["review_on"] == Clock.day
    assert entry["status"] == "current" and due["summary"]["unresolved_studies"] == 0
    assert entry["follow_up"][0]["text"] == receipt["follow_up"]
    assert due["summary"]["reviews_due"] == 1
    for key in REVIEW_FIELDS:
        assert entry[key] == due["projects"][0]["studies"][0]["active"][key] == receipt[key]
    assert "Review due 2028-02-29" in path.read_text()
    for html in (path.read_text(), render(project).decode()):
        assert "self-reported" in html.lower() and "&lt;script&gt;" in html and "<script>" not in html
        assert "Alex &lt;ops&gt;" in html and "2028-02-29" in html
    Clock.day = "2028-03-01"
    assert portfolio.portfolio(graph)["queue"] == due["queue"]
    assert graph.digest == digest == snapshot(tmp_path, "text").digest
    assert "review_due" not in project.decisions.queue()[0]


def test_review_is_revision_and_project_scoped(tmp_path):
    alpha, plan = study(tmp_path / "alpha")
    beta, other = study(tmp_path / "beta")
    assert plan == other
    old = alpha.decisions.record(plan, disposition="retain", rationale="Original", review_on="2000-01-01",
                                 owner="Previous owner", follow_up="Initial work")
    before = (alpha.root / "decisions" / old["id"]).read_bytes()
    replacement = alpha.decisions.record(plan, disposition="retain", rationale="Revisited", supersedes=old["id"])
    assert not set(replacement) & REVIEW_FIELDS.keys()
    assert before == (alpha.root / "decisions" / old["id"]).read_bytes()
    assert alpha.decisions.get(old["id"]) == old
    beta.decisions.record(plan, disposition="retain", rationale="Independent", review_on="2000-01-01",
                          owner="Restricted name", trigger="Bearer secret-token")
    graph = snapshot(tmp_path, "alpha", "beta")
    report = portfolio.portfolio(graph)
    assert "secret-token" not in json.dumps(graph.payload())
    assert report["summary"]["reviews_due"] == 1 and report["summary"]["follow_ups"] == 0
    assert report["queue"][0]["owner"] == "Restricted name"
    assert report["queue"][0]["trigger"] == "[sensitive content withheld]"
    selected = portfolio.portfolio(graph.scope(["alpha"]))
    assert not selected["queue"] and "Restricted name" not in json.dumps(selected)
    row = selected["projects"][0]["studies"][0]
    assert not set(row["active"]) & REVIEW_FIELDS.keys() and not row["review_due"]
    assert row["superseded"][0]["owner"] == "Previous owner"
    assert "review_on" not in alpha.decisions.get(replacement["id"])


def test_invalid_metadata_rejected_on_write_and_read(tmp_path):
    project = Project.init(tmp_path / "checks")
    for key, values in {
        "review_on": ["", False, "2027-02-29", "2027-04-31", "20280101", "2028-W02-3", "2028-01-01T00:00:00"],
        "owner": [" ", "Line\nbreak", "x" * 121, []],
        "reviewer": [True, "Name\0", "x" * 121],
        "trigger": ["", "x" * 513, "new\tdata"],
    }.items():
        for bad in values:
            with pytest.raises(ValueError, match=key):
                project.decisions.record("0" * 64, disposition="hold", rationale="Test", **{key: bad})
    assert not project.decisions.list()
    source, plan = study(tmp_path / "source")
    legacy = source.decisions.record(plan, disposition="hold", rationale="No review metadata")
    assert source.decisions.get(legacy["id"]) == legacy
    legacy.pop("id")
    for bad in ["2028-11-42", None]:
        digest = Store(project.root / "decisions").put(canonical({**legacy, "review_on": bad}))
        with pytest.raises(ValueError, match="review_on"):
            project.decisions.get(digest)


def test_metadata_cannot_override_rule_or_infer_date_from_text(tmp_path):
    project, plan = study(tmp_path / "trial")
    with pytest.raises(ValueError, match="Cannot advance"):
        project.decisions.record(plan, disposition="advance", rationale="Manual",
                                 owner="Alex", reviewer="Alex", review_on="2000-01-01")
    project.decisions.record(plan, disposition="retain", rationale="Review on 2000-01-01",
                             trigger="review_on=2000-01-01")
    graph = snapshot(tmp_path, "trial")
    assert not portfolio.portfolio(graph)["queue"]


def test_duplicate_and_invalid_review_dates_fail_closed(tmp_path):
    project, plan = study(tmp_path / "trial")
    project.decisions.record(plan, disposition="retain", rationale="Recall dropped", review_on="2028-01-01")
    graph = snapshot(tmp_path, "trial")
    edge, = [e for e in graph.edges if e["relation"] == "records_review_on"]
    date_node = graph.nodes[edge["target"]]
    other = {**date_node, "id": "trial:review_on:other", "text": "2028-01-02"}
    duplicate = KnowledgeGraph([*graph.nodes.values(), other], [*graph.edges, {**edge, "target": other["id"]}])
    with pytest.raises(ValueError, match="Ambiguous review_on"):
        portfolio.portfolio(duplicate)
    bad = [{**n, "text": "2028-02-31"} if n == date_node else n for n in graph.nodes.values()]
    with pytest.raises(ValueError, match="review_on"):
        portfolio.portfolio(KnowledgeGraph(bad, graph.edges))
