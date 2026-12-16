"""Publication sources must only cover explicitly selected records."""

import json
import re

import pytest

from trialweft import Project
from trialweft.demo import demo
from trialweft.publication_content import generate, inventory, validate
from trialweft.workspace import Workspace


@pytest.fixture
def workspace(tmp_path):
    space = Workspace(tmp_path / "workspace")
    demo(tmp_path / "source")
    space.import_project(Project(tmp_path / "source"))
    return space


def publication(space):
    return {"title": "Research portfolio", "theme": "light", "description": "Our findings",
            "projects": [{"id": p["id"], "program": "Research", "summary": "Reviewed project summary",
                          "records": [r["id"] for r in p["records"]]} for p in inventory(space)]}


def sources(path):
    return {p.relative_to(path).as_posix(): p.read_text() for p in path.rglob("*") if p.is_file()}


def test_programs_links_and_stable_navigation(workspace, tmp_path):
    workspace.create("Power budget")
    workspace.create("Power budget")
    config = publication(workspace)
    config["projects"][0]["program"] = "Retrieval & RAG"
    config["theme"] = "neo"
    root = tmp_path / "one"
    assert generate(workspace, config, root, "/group/sub-project") == {
        "programs": 2, "projects": 3, "records": 4, "base_path": "/group/sub-project"}
    generated = sources(root)
    settings = json.loads(generated["mndsite.yaml"])
    assert settings["theme"]["default"] == "neo" and settings["search"] is False
    assert settings["nav_order"][""][-1] == "decisions"
    assert "<Programs />" in generated["pages/index.mdx"]
    assert "Power budget" in generated["components/Programs.jsx"]
    assert len(list((root / "pages").glob("*/project-*/index.md"))) == 3
    for page in generated:
        if not page.endswith((".md", ".mdx")):
            continue
        for link in re.findall(r"\]\((/[^)]*)/\)", generated[page]):
            assert f"pages{link}.md" in generated or f"pages{link}/index.md" in generated
    result = next(text for key, text in generated.items() if "/decision-" in key)
    assert "Exploratory decision" in result and "Retain baseline" in result
    assert "| 4 | 0.75 | 0.5 | -0.25 |" in result
    assert "/study-" in result and "/dataset-" in result
    generate(workspace, config, tmp_path / "two", "/different")
    assert generated == sources(tmp_path / "two")


def test_selected_decision_never_follows_private_references(workspace, tmp_path):
    config = publication(workspace)
    project, = config["projects"]
    private = workspace.get(project["id"])
    decision, = private.decisions.list()
    project["records"] = ["decision:" + decision["id"]]
    workspace.create("Unselected project")
    root = tmp_path / "site"
    generate(workspace, config, root, "")
    all_text = "\n".join(sources(root).values())
    assert "Retain baseline" in all_text
    for secret in [decision["rationale"], decision["follow_up"], decision["plan_id"][:12],
                   "Unselected project", "rankings", "Initial three queries", "pool_coverage", str(tmp_path),
                   project["id"], "/study-", "/dataset-"]:
        assert secret not in all_text


def test_historical_data_inventory_and_publication_exclude_private_metadata(workspace, tmp_path):
    space = workspace
    project = space.get(space.create("Historical analysis"))
    raw = tmp_path / "private-file.csv"
    raw.write_text("confidential-raw-data")
    version = project.datasets.save("mlflow-history", raw, message="internal-note",
                                    metadata={"schema_version": "trialweft.mlflow-history.v1",
                                              "source": {"id": "server-profile"}, "tags": {"owner": "private-user"}})
    plan = project.experiments.plan("A new study?", inputs={"audit": version["id"]}, metric="loss",
                                    settings={"description": "private-setting"})
    config = publication(space)
    config["projects"] = [item for item in config["projects"] if item["id"] == project.path.name]
    root = tmp_path / "site"
    generate(space, config, root, "")
    generated = sources(root)
    assert "pages/decisions.md" not in generated
    text = "\n".join(generated.values())
    assert "MLflow evidence · unverified" in text
    assert "Comparison blocked" in text and version["id"] in text
    for secret in [raw.name, raw.read_text(), "internal-note", "private-user", "server-profile", "private-setting"]:
        assert secret not in text and secret not in str(inventory(space))
    assert "study:" + plan["id"] in config["projects"][0]["records"]


def test_mdx_yaml_and_component_injection_are_inert(workspace, tmp_path):
    title = 'Résumé </script> ${alert(1)} [a](javascript:x) $&'
    summary = "import fs from 'fs'\n---\n{process.exit(1)}\n![image](/_assets/a.svg)"
    project = workspace.get(workspace.create(title))
    config = publication(workspace)
    item = next(item for item in config["projects"] if item["id"] == project.path.name)
    item.update(program=title, summary=summary)
    config.update(title=title, description=summary, projects=[item])
    generate(workspace, config, tmp_path / "site", "")
    generated = sources(tmp_path / "site")
    assert json.loads(generated["mndsite.yaml"])["title"] == title
    for path, source in generated.items():
        assert path.isascii()
        assert "</script>" not in source and "${alert" not in source
        if path.startswith("pages/"):
            assert "import fs" not in source and "{process" not in source
            assert "](/_assets" not in source and "](javascript" not in source
            assert source.count("\n---\n") == 1
    assert "&#105;mport fs" in generated["pages/index.mdx"]
    assert "&#123;process" in generated["pages/index.mdx"]


def test_drafts_allow_empty_selection_but_builds_require_real_records(workspace, tmp_path):
    config = publication(workspace)
    blank = {**config, "projects": []}
    assert validate(blank) == blank
    with pytest.raises(ValueError):
        generate(workspace, blank, tmp_path / "blank", "")
    workspace.create("Second project")
    second = publication(workspace)["projects"][1]
    second["records"] = config["projects"][0]["records"]
    with pytest.raises(ValueError):
        generate(workspace, {**config, "projects": [second]}, tmp_path / "stale", "")
    with pytest.raises(ValueError):
        generate(workspace, config, tmp_path / "unsafe", "/group/../path")


def test_reject_invalid_config(workspace):
    config = publication(workspace)
    item, = config["projects"]
    for changes in ({"title": ""}, {"title": "t" * 101}, {"theme": "custom"}, {"assets": "../private"},
                    {"description": "authorization: Bearer private"}, {"projects": [item] * 2},
                    {"projects": [{**item, "summary": "x" * 1201}]}, {"projects": [{**item, "id": "../bad"}]},
                    {"projects": [{**item, "records": ["study:../../private"]}]},
                    {"projects": [{**item, "records": item["records"] * 2}]}):
        with pytest.raises(ValueError):
            validate({**config, **changes})
