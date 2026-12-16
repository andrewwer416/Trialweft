"""Offline review across separate studies and missing or historical evidence."""

import json
import re

import pytest

from trialweft import Project
from trialweft.cli import main
from trialweft.knowledge import KnowledgeGraph
from trialweft.portfolio import portfolio


def study(tmp_path, name):
    project = Project.init(tmp_path / name)
    path = tmp_path / "samples.txt"
    path.write_text("identical bytes")
    dataset = project.datasets.save("samples", path)
    plan = project.experiments.plan("Is <script> a better method?", metric="recall", inputs={"test": dataset["id"]},
                                    candidate_limits={"cost": 1})
    return project, plan


def pair(project, plan, seed, cost):
    for arm, score in (("baseline", 0.4), ("candidate", 0.6)):
        with project.experiments.run(plan["id"], arm, seed=seed, code_dir=project.path) as run:
            run.log_metric("recall", score)
            run.log_metric("cost", cost)


def snapshot(tmp_path, *names):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"schema_version": "trialweft.catalog.v1",
                                   "projects": {name: {"path": name} for name in names},
                                   "concepts": {"Topic": ["recall"]}}))
    return KnowledgeGraph.build(catalog)


def test_same_plan_digest_separate_projects_and_history(tmp_path):
    a, plan = study(tmp_path, "alpha")
    b, duplicate = study(tmp_path, "beta")
    assert plan["id"] == duplicate["id"]
    pair(a, plan, 5, 2)
    old = a.decisions.record(plan["id"], disposition="hold", rationale="review")
    a.decisions.record(plan["id"], disposition="retain", rationale="too expensive",
                       follow_up="Recheck the work budget", supersedes=old["id"])
    pair(b, duplicate, 5, 0.5)
    graph = snapshot(tmp_path, "alpha", "beta")
    result = portfolio(graph)
    counts = result["summary"]
    assert counts["studies"] == 2 and counts["violations"] == 1
    assert counts["active_decisions"] == counts["superseded_decisions"] == counts["unresolved_studies"] == 1
    assert [r["status"] for r in result["queue"]] == ["undecided", "current"]
    first, second = [p["studies"][0] for p in result["projects"]]
    assert first["active"]["follow_up"][0]["text"] == "Recheck the work budget"
    assert "cost" in first["violations"][0]["text"]
    assert first["inputs"][0]["digest"] == plan["inputs"]["test"]
    assert first["superseded"][0]["digest"] == old["id"]
    assert second["active"] is None and second["violations"] == []
    assert portfolio(graph.scope(["beta"]))["summary"]["active_decisions"] == 0


def test_stale_decision_separate_from_new_violations(tmp_path):
    project, plan = study(tmp_path, "example")
    project.decisions.record(plan["id"], disposition="hold",
                             rationale="Wait for execution. Candidate limit violations: fictional")
    graph = snapshot(tmp_path, "example")
    pair(project, plan, 1, 8)
    blocked = portfolio(graph)
    assert blocked["summary"]["status_counts"]["blocked"] == 1
    assert blocked["summary"]["violations"] == 0
    after = portfolio(snapshot(tmp_path, "example"))
    current = after["projects"][0]["studies"][0]
    assert current["status"] == "stale"
    assert current["active"]["violations"] == []
    assert any("changed" in row["text"] for row in current["active"]["limitations"])
    assert current["assessment"] == "unreviewed"
    assert len(current["violations"]) == 1 and current["runs"] == {"completed": 2}
    assert portfolio(graph) == blocked


def test_html_export_and_verified_cli_scope(tmp_path, capsys):
    project, plan = study(tmp_path, "chosen")
    pair(project, plan, 3, 0)
    project.decisions.record(plan["id"], disposition="hold", rationale="manual",
                             follow_up='Verify <img src="https://example.invalid">')
    study(tmp_path, "excluded")
    graph = snapshot(tmp_path, "chosen", "excluded")
    path, output = tmp_path / "graph.json", tmp_path / "review.html"
    graph.save(path)
    args = ["graph", "review", str(path), "--only", "chosen", "--output", str(output), "--expected"]
    assert main([*args, "0" * 64]) == 2
    assert not output.exists()
    assert main([*args, graph.digest]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["snapshot_sha256"] == graph.scope(["chosen"]).digest
    assert receipt["queue"][0]["status"] == "hold"
    page = output.read_text()
    assert "&lt;script&gt;" in page and "&lt;img" in page
    assert "<script" not in page and "<img" not in page and "excluded" not in page
    assert "default-src 'none'" in page and "Recorded next step" in page
    assert all(f'id="{anchor}"' in page for anchor in re.findall('href="#([^"]+)"', page))
    assert not output.stat().st_mode & 0o077
    with pytest.raises(FileExistsError):
        portfolio(graph, output)
    assert page == output.read_text()


def test_no_inference_from_native_plans_or_document_text():
    def node(project, kind, key):
        return {"id": f"{project}:{kind}:{key}", "kind": kind, "project": project, "title": "Record",
                "source": "Fixture", "digest": "", "status": "draft", "text": "Candidate limit violations: 3"}
    graph = KnowledgeGraph([node("native", "project", "root"), node("native", "research_plan", "plan"),
                            node("docs", "project", "root"), node("docs", "document", "record")], [])
    report = portfolio(graph)
    assert not report["queue"] and report["summary"]["studies"] == 0 and report["summary"]["violations"] == 0
    docs, native = report["projects"]
    assert docs["documents"] == 1 and native["native_plans"][0]["status"] == "draft"


def test_unlinked_decision_fails_closed(tmp_path):
    project, plan = study(tmp_path, "missing")
    project.decisions.record(plan["id"], disposition="hold", rationale="review")
    graph = snapshot(tmp_path, "missing")
    partial = KnowledgeGraph(list(graph.nodes.values()), [e for e in graph.edges if e["relation"] != "evaluates"])
    with pytest.raises(ValueError, match="missing its study"):
        portfolio(partial, tmp_path / "out.html")
    assert not (tmp_path / "out.html").exists()


def test_duplicate_candidate_breaches_preserved_when_blocked(tmp_path):
    project, plan = study(tmp_path, "dup")
    pair(project, plan, 1, 3)
    pair(project, plan, 1, 3)
    project.decisions.record(plan["id"], disposition="hold", rationale="Resolve duplicate attempts")
    report = portfolio(snapshot(tmp_path, "dup"))
    assert report["queue"][0]["status"] == "blocked"
    study_row = report["projects"][0]["studies"][0]
    assert any("duplicate candidate" in detail["text"] for detail in study_row["limitations"])
    assert len({v["id"] for v in study_row["violations"]}) == report["summary"]["violations"] == 2
