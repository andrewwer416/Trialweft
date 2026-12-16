"""Reproducible cross-project retrieval, scoping, rollback and offline export."""

from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

from trialweft import KnowledgeGraph
from trialweft.cli import main
from trialweft.demo import demo
from trialweft.graph_view import render


@pytest.fixture
def library(tmp_path):
    catalog = {"schema_version": "trialweft.catalog.v1", "projects": {},
               "concepts": {"Paired observations": ["paired", "pairs"], "Rare": ["crosscheck"]}}
    for alias in ("alpha", "beta", "gamma"):
        path = tmp_path / alias
        path.mkdir()
        (path / "plan.md").write_text("# Method\nStudy paired observations.\n")
        (path / "notes.md").write_text(f"# {alias}\nA crosscheck for {alias}. See [plan](plan.md).")
        catalog["projects"][alias] = {"path": alias, "type": "documents", "documents": ["plan.md", "notes.md"]}
    file = tmp_path / "catalog.json"
    file.write_text(json.dumps(catalog))
    return file


def pick(graph, project, kind, title=""):
    return next(n for n in graph.nodes.values()
                if n["project"] == project and n["kind"] == kind and title in n["title"])


def test_stable_scope_rebuilds_duplicate_file_paths(library, tmp_path):
    graph = KnowledgeGraph.build(library)
    dest = tmp_path / "g.json"
    stats = graph.save(dest)
    assert dest.stat().st_mode & 0o077 == 0
    assert graph.digest == KnowledgeGraph.load(dest, expected=stats["sha256"]).digest
    assert graph.digest == KnowledgeGraph.build(library).digest
    with pytest.raises(FileExistsError):
        graph.save(dest)
    with pytest.raises(ValueError, match="digest"):
        KnowledgeGraph.load(dest, expected="0" * 64)
    aliases = ["gamma", "beta"]
    selected = graph.scope(aliases)
    assert selected.digest == KnowledgeGraph.build(library, projects=aliases).digest
    assert "alpha" not in json.dumps(selected.payload())
    a, b = (pick(selected, alias, "document", "plan.md") for alias in aliases)
    assert [e["relation"] for e in selected.path(a["id"], b["id"])["edges"]] == ["same_bytes"]
    assert selected.path(a["id"], b["id"], depth=0)["found"] is False
    assert selected.neighbors(a["id"], limit=1)["truncated"]
    assert len(selected.neighbors(a["id"], depth=0)["nodes"]) == 1
    assert not selected.neighbors(a["id"], depth=0)["truncated"]
    assert len(selected.search(a["digest"])["hits"]) >= 2
    assert selected.search(a["id"])["hits"][0]["id"] == a["id"]
    assert graph.search("crosscheck", kind="passage", limit=1)["next_offset"] == 1
    assert graph.search("crosscheck", kind="passage", offset=2)["next_offset"] is None
    assert graph.search("crosscheck")["hits"][0]["kind"] == "passage"
    assert graph.search("notinindex")["hits"] == []
    assert set(e["relation"] for e in selected.edges) >= {"references", "same_concept", "mentions"}
    for args in ({"limit": 0}, {"offset": 2**80}, {"projects": ["absent"]}, {"kind": "bad#"}):
        with pytest.raises(ValueError):
            graph.search("paired", **args)


def test_changes_and_untrusted_text(library, tmp_path, capsys):
    graph = KnowledgeGraph.build(library)
    file = tmp_path / "g.json"
    graph.save(file)
    assert main(["graph", "check", str(file), str(library)]) == 0
    capsys.readouterr()
    payload = "</script><script>throw Error(1)</script>&"
    (tmp_path / "alpha/notes.md").write_text(payload)
    assert main(["graph", "check", str(file), str(library)]) == 2
    assert "changed" in capsys.readouterr().err
    new = KnowledgeGraph.build(library)
    diff = graph.changes(new)
    assert diff["added"] and diff["removed"] and diff["lost_edges"]
    assert all(n["id"].startswith("alpha:") for n in diff["removed"])
    assert graph.changes(graph)["added"] == []
    html = render(new).decode()
    assert payload not in html and "default-src 'none'" in html and "innerHTML" not in html
    doc = json.loads(re.search('id="payload" type="application/json">(.*?)</script>', html, re.S)[1])
    assert doc["sha256"] == new.digest and payload in json.dumps(doc)
    script = re.search(r"<script>(.*?)</script>", html, re.S)[1]
    assert b64encode(sha256(script.encode()).digest()).decode() in html
    assert payload not in json.dumps(new.scope(["beta"]).payload())


def test_integrity_and_explicit_selection(library, tmp_path):
    d = json.loads(library.read_text())
    d["projects"]["private"] = {"path": "absent"}
    library.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="private"):
        KnowledgeGraph.build(library)
    graph = KnowledgeGraph.build(library, projects=["alpha"])
    file = tmp_path / "g.json"
    graph.save(file)
    doc = json.loads(file.read_text())
    doc["nodes"][0]["title"] = "changed"
    file.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="digest"):
        KnowledgeGraph.load(file)
    with pytest.raises(ValueError, match="Duplicate"):
        KnowledgeGraph(doc["nodes"] * 2, [])
    with pytest.raises(ValueError, match="endpoint"):
        KnowledgeGraph(doc["nodes"], [{"relation": "contains", "source": "x", "target": "y"}])
    d["concepts"]["x"] = [""]
    library.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="concept"):
        KnowledgeGraph.build(library, projects=["alpha"])


def test_decision_ranking_and_impact(tmp_path):
    summary = demo(tmp_path / "study")
    (tmp_path / "copies").mkdir()
    from trialweft import Project
    store = Project(tmp_path / "study").datasets
    first = next(d for d in store.list() if not d["parents"])
    store.restore(first["id"], tmp_path / "copies" / "data")
    catalog = tmp_path / "lib.json"
    catalog.write_text(json.dumps({"schema_version": "trialweft.catalog.v1", "projects": {
        "study": {"path": "study"}, "copy": {"type": "documents", "path": "copies", "documents": ["data"]}},
        "concepts": {"Baseline retention": ["retain", "baseline"]}}))
    graph = KnowledgeGraph.build(catalog)
    result = graph.search("why retain the baseline")["hits"][0]
    assert result["id"] == "study:decision:" + summary["decision_id"]
    source = pick(graph, "copy", "document")["id"]
    assert not graph.impact(source)["dependents"]
    report = graph.impact(source, copies=True)
    assert report["counts"]["decision"] == 1 and report["counts"]["dataset"] == 2
    assert report["counts"]["run"] == 8 and "concept" not in report["counts"]
    assert not graph.impact(result["id"])["dependents"]
    assert not graph.path("copy:project:root", result["id"])["found"]
    assert graph.path("copy:project:root", result["id"], membership=True)["found"]


def test_example_end_to_end(tmp_path):
    root = tmp_path / "research"
    root.mkdir()
    projects = {}
    for alias in ("alpha", "beta", "gamma"):
        demo(root / alias)
        projects[alias] = {"path": alias}
    catalog = root / "catalog.json"
    catalog.write_text(json.dumps({"schema_version": "trialweft.catalog.v1", "projects": projects}))
    graph = KnowledgeGraph.build(catalog)
    assert len([node for node in graph.nodes.values() if node["kind"] == "decision"]) == 3
    graph.save(root / "knowledge.json")
    def cli(*args):
        return json.loads(subprocess.check_output([sys.executable, "-m", "trialweft", "graph", *args]))
    graph = root / "knowledge.json"
    assert cli("changes", graph, graph)["new_edges"] == []
    question = cli("ask", graph, "Why retain the baseline?", "--only", "alpha", "--only", "beta")
    assert {r["project"] for r in question["evidence"]} == {"alpha", "beta"}
    assert question["model_status"] == "not_requested"
    item = cli("search", graph, "recall", "--kind", "decision")["hits"][0]
    assert cli("show", graph, item["id"])["kind"] == "decision"
    assert cli("neighbors", graph, item["id"])["edges"]
    assert cli("impact", graph, item["id"])["start"] == item["id"]
    assert cli("path", graph, item["id"], item["id"])["found"]
    assert cli("view", graph, root / "small.html", "--only", "gamma")["projects"] == ["gamma"]


def test_catalog_links_are_scoped_and_cannot_create_lineage(library):
    before = KnowledgeGraph.build(library)
    note = pick(before, "alpha", "document", "notes.md")
    plan = pick(before, "beta", "document", "plan.md")
    catalog = json.loads(library.read_text())
    link = {"source": note["id"], "relation": "discusses", "target": plan["id"]}
    catalog["links"] = [link]
    library.write_text(json.dumps(catalog))
    after = KnowledgeGraph.build(library)
    assert before.changes(after)["new_edges"] == [{**link, "relation": "catalog_discusses"}]
    assert before.scope(["beta"]).digest == KnowledgeGraph.build(library, projects=["beta"]).digest
    assert after.impact(plan["id"])["counts"] == {}
    link["relation"] = "derived_from"
    library.write_text(json.dumps(catalog))
    with pytest.raises(ValueError, match="catalog link"):
        KnowledgeGraph.build(library)
    link["relation"] = "discusses"
    link["source"] += "broken"
    library.write_text(json.dumps(catalog))
    with pytest.raises(ValueError, match="missing or revised"):
        KnowledgeGraph.build(library)
