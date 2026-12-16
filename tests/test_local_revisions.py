import json

import pytest

from trialweft import Project, KnowledgeGraph
from trialweft.cli import main
from trialweft.demo import demo
from trialweft.handoff import handoff, verify


def test_replicate_revise_and_restore(tmp_path):
    root = tmp_path / "demo"
    original = demo(root)["plan_id"]
    project = Project(root)
    studies = project.experiments
    second = studies.revise(original, changes={"seeds": [22, 11], "settings": {"k": 4}}, reason="New depth")
    assert second["id"] != original and second["seeds"] == [11, 22]
    assert studies.get_plan(original)["settings"]["k"] == 2
    assert studies.runs(second["id"]) == []
    replica = studies.revise(second["id"], changes={}, reason="Independent replication")
    history = studies.history(replica["id"])
    assert [r["id"] for r in history] == [replica["id"], second["id"], original]
    assert studies.diff(second["id"], replica["id"])["changes"] == {}
    comparison = studies.diff(original, second["id"])
    assert comparison["direct_revision"] and set(comparison["changes"]) == {"settings", "seeds"}
    for patch in ({"id": "old"}, {"previous_plan": original}, {"inputs": {}}, {"metric": None}):
        with pytest.raises(ValueError):
            studies.revise(original, changes=patch, reason="Invalid")
    assert len(studies.plans()) == 3
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"schema_version": "trialweft.catalog.v1", "projects": {"a": {"path": "demo"}}}))
    graph = KnowledgeGraph.build(catalog)
    assert graph.stats()["relations"]["revises"] == 2
    assert graph.search("Independent replication", kind="plan")["hits"][0]["digest"] == replica["id"]
    target = tmp_path / "restored"
    receipt = handoff(project, target)
    assert verify(Project(target), receipt["sha256"])["plans"] == 3
    assert Project(target).experiments.history(replica["id"]) == history


def test_revision_cli_and_missing_parent(tmp_path, capsys):
    root = tmp_path / "demo"
    original = demo(root)["plan_id"]
    def command(*args):
        assert main(["--project", str(root), "study", *args]) == 0
        return json.loads(capsys.readouterr().out)
    config = tmp_path / "changes.json"
    config.write_text('{"margin": 0.15}')
    new = command("revise", original, "--changes", str(config), "--reason", "Raise margin")
    assert command("history", new["id"])[1]["id"] == original
    assert command("show", new["id"]) == new
    assert command("diff", original, new["id"])["changes"]["margin"]["after"] == 0.15
    (Project(root).root / "experiments" / "plans" / original).unlink()
    with pytest.raises(ValueError, match="Missing previous"):
        handoff(Project(root), tmp_path / "copy")
