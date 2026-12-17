"""Use evidence as future inputs only after review, preserving actual bytes."""

import json

import pytest

from trialweft import input_web
from trialweft.recovery import Recovery, RecoveryError
from trialweft.workspace import Workspace


@pytest.fixture
def service(tmp_path):
    folder = tmp_path / "sources" / "model"
    folder.mkdir(parents=True)
    (folder / "labels.csv").write_text("id,label\n1,dog\n")
    (folder / "sweep.csv").write_text("run,reward\nexp,12345\n")
    (folder / "cfg.yaml").write_text("threshold: 0.5\n")
    (folder / "train.py").write_text("raise RuntimeError('never run')\n")
    (folder / "run.txt").write_text("python train.py --config cfg.yaml --labels labels.csv\n")
    (folder / "result.csv").write_text("run,reward\ntrial,17\n")
    return Recovery(Workspace(tmp_path / "workspace"), folder.parent)


def prepare(service, **options):
    body = {"name": "Recover", "sources": ["model"], "trace": True, **options}
    body["selected"] = [r["key"] for r in service.dispatch("scan", body)["rows"]]
    key = service.dispatch("prepare", body)["url"].split("/")[-1]
    root = service.store / key
    report = json.loads((root / "review/review.json").read_bytes())
    choices = json.loads((root / "review/assignments.json").read_bytes())
    by_name = {f["path"]: f for f in choices["files"]}
    for row in choices["files"]:
        row["trajectory"] = "baseline"
    for path, role, name in (("labels.csv", "labels", "map"), ("cfg.yaml", "parameters", "setup"),
                             ("sweep.csv", "parameters", "setup"), ("train.py", "code", "")):
        by_name[path].update(role=role, version=name)
    commands = by_name["run.txt"]
    commands["role"] = "commands"
    refs = next(f for f in report["files"] if f["id"] == commands["id"])["trace"]["links"]
    commands["bindings"] = {str(i): r["candidates"][0] for i, r in enumerate(refs) if r["candidates"]}
    return root, {"id": key, "revision": "", "choices": choices}, by_name


def test_review_to_versioned_inputs(service, tmp_path):
    root, body, choices = prepare(service)
    assert len(choices["run.txt"]["bindings"]) == 3
    draft = service.dispatch("save", body)
    assert b"Run instructions" in service.review(body["id"])[0]
    # Version the captured evidence even if a newer checkout is mounted later.
    (service.parent / "model/sweep.csv").write_text("changed after review")
    identity = service.dispatch("finish", {**body, **draft})["project"]
    project = service.workspace.get(identity)
    assert project.status()["dataset_versions"] == 3
    assert project.status()["runs"] == 0
    versions = {v["name"]: v["id"] for v in project.datasets.list()}
    project.datasets.restore(versions["setup"], tmp_path / "restored")
    assert (tmp_path / "restored/sweep.csv").read_text() == "run,reward\nexp,12345\n"
    assert (tmp_path / "restored/cfg.yaml").is_file()
    project.datasets.restore(versions["legacy-history"], tmp_path / "history")
    data = json.loads((tmp_path / "history/history.json").read_bytes())
    assert [m["value"] for f in data["files"] for m in f["observations"]] == [17]
    graph = json.loads((root / "converted/library/knowledge.json").read_bytes())
    assert len([e for e in graph["edges"] if e["relation"] == "reviewer_link"]) == 3
    assert len([e for e in graph["edges"] if e["relation"] == "preserved_as"]) == 3
    command, = [n for n in graph["nodes"] if n["kind"] == "legacy_command"]
    assert "train.py" in command["text"] and command["status"] == "historical_unverified"
    (service.parent / "model/train.py").write_text("changed launch")
    latest, _, _ = prepare(service, prior=body["id"])
    updated = json.loads((latest / "decisions.json").read_bytes())
    assert "bindings" not in next(f for f in updated["files"] if f["path"] == "run.txt")


def test_refuse_cross_group_links_and_unverified_versions(service):
    root, body, choices = prepare(service)
    choices["cfg.yaml"]["trajectory"] = "other"
    with pytest.raises(RecoveryError, match="both ends"):
        service.dispatch("finish", body)
    choices["cfg.yaml"]["trajectory"] = "baseline"
    choices["labels.csv"]["version"] = "../outside"
    with pytest.raises(RecoveryError):
        service.dispatch("save", body)
    choices["labels.csv"]["version"] = "map"
    report = json.loads((root / "review/review.json").read_bytes())
    digest = next(f for f in report["files"] if f["path"] == "sweep.csv")["digest"]
    (root / "capture/objects" / digest).write_text("tampered")
    with pytest.raises(RecoveryError, match="changed"):
        service.dispatch("finish", body)
    assert service.workspace.list() == [] and not (root / "converted").exists()


def test_pinned_external_collection(service, tmp_path):
    raw, _, _ = prepare(service)
    (raw / "capture").rename(service.parent / "collected")
    root, data, _ = prepare(service, sources=["collected"])
    assert not (root / "capture").exists()
    identity = service.dispatch("finish", data)["project"]
    assert len(service.workspace.get(identity).datasets.list()) == 3


def test_folder_versions(service):
    project = service.workspace.get(service.workspace.create("New idea"))
    data = service.parent / "tiles"
    data.mkdir()
    tile = data / "scene.tif"
    tile.write_bytes(b"sample")
    def request(action, **fields):
        return input_web.dispatch(service, project, {"action": action, "source": "tiles", "role": "data",
                                                     "name": "spectra", **fields})
    stamp = request("scan")["stamp"]
    tile.write_bytes(b"replacement")
    with pytest.raises(input_web.InputError, match="changed"):
        request("save", stamp=stamp)
    first = request("save", stamp=request("scan")["stamp"])["id"]
    tile.write_bytes(b"new content")
    second = request("save", stamp=request("scan")["stamp"], parent=first)["id"]
    assert first != second and project.datasets.get(second)["parents"] == [first]
    (data / ".env").write_text("private")
    with pytest.raises(input_web.InputError, match="regular data files"):
        request("scan")
    with pytest.raises(input_web.InputError):
        request("scan", source="../workspace")
    assert len(project.datasets.list()) == 2
