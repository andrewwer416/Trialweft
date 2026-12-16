"""Per-project, read-only MLflow history. The fake speaks the REST payload format."""

from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from trialweft import Project
from trialweft.handoff import handoff, verify
from trialweft.mlflow_client import Profile, profiles
from trialweft.project_tracking import ProjectTracking
from trialweft.workspace import Workspace

_FIRST = "a" * 32
_SECOND = "b" * 32
_SELECTION = {"id": "lab", "experiment": "1"}
_SAVE = {"id": "lab", "experiments": ["1"]}


@pytest.fixture
def space(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path / "workspace")
    project = workspace.get(workspace.create("Autonomy"))
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "auth").write_text("private-token")
    (profiles / "lab.json").write_text(json.dumps({
        "uri": "https://lab.example/", "token_file": "auth", "param_keys": ["seed"]}))
    (profiles / "team.json").write_text('{"uri":"https://team.example"}')
    metrics = [{"key": "reward", "value": 4.5}]

    def request(self, route, body=None):
        if route == "experiments/search":
            token = body.get("page_token")
            return {"experiments": [{"experiment_id": "2" if token else "1", "name": "Policy",
                                      "lifecycle_stage": "active"}], "next_page_token": None if token else "more"}
        info = {"experiment_id": "1", "run_id": _FIRST, "status": "FINISHED",
                "lifecycle_stage": "active", "start_time": 12, "end_time": 34}
        if route == "runs/search":
            assert body["experiment_ids"] == ["1"]
            if body.get("page_token") == "later":
                return {}
            return {"runs": [{"info": info}, {"info": {**info, "run_id": _SECOND, "status": "RUNNING"}}],
                    "next_page_token": "later"}
        assert route.startswith("runs/get?run_id=")
        return {"run": {"info": info, "data": {"metrics": metrics, "params": [
            {"key": "seed", "value": "42"}, {"key": "other", "value": "private-result"}]}}}

    monkeypatch.setattr(Profile, "_request", request)
    return workspace, project, ProjectTracking(workspace.root, profiles), metrics


def test_bindings_are_private_and_project_scoped(space):
    workspace, project, tracking, _ = space
    other = workspace.get(workspace.create(project.name))
    call = tracking.dispatch
    assert call(project, "experiments", {"id": "lab", "token": "more"})["items"][0]["id"] == "2"
    with pytest.raises(ValueError):
        call(project, "runs", _SELECTION)
    call(project, "save", {"id": "team", "experiments": ["1", "2"]})
    settings = call(project, "save", _SAVE)
    assert settings["connections"] == [{**_SAVE, "available": True},
                                       {"id": "team", "experiments": ["1", "2"], "available": True}]
    assert call(other, "settings", {})["connections"] == []
    with pytest.raises(ValueError):
        call(other, "sync", _SELECTION)
    reopened = ProjectTracking(workspace.root, tracking.profiles_dir)
    assert reopened.dispatch(project, "settings", {}) == settings
    saved = workspace.root / ".connections" / (project.path.name + ".json")
    assert saved.stat().st_mode & 0o077 == 0
    assert "private-token" not in saved.read_text() + str(settings)
    assert "lab.example" not in saved.read_text()
    assert call(project, "runs", _SELECTION)["items"][0]["id"] == _FIRST
    assert call(project, "sync", _SELECTION)["imported"] == 1
    assert call(project, "sync", {**_SELECTION, "id": "team"})["imported"] == 1


def test_reconfigured_or_removed_server_cannot_redirect_saved_projects(space):
    _, project, tracking, _ = space
    call = tracking.dispatch
    call(project, "save", _SAVE)
    path = tracking.profiles_dir / "lab.json"
    path.write_text('{"uri":"https://lab.example", "experiment_ids":["2"]}')
    assert not call(project, "settings", {})["connections"][0]["available"]
    with pytest.raises(ValueError):
        call(project, "sync", _SELECTION)
    path.write_text('{"uri":"https://another.example"}')
    with pytest.raises(ValueError, match="Endpoint changed"):
        call(project, "save", _SAVE)
    with pytest.raises(ValueError):
        call(project, "import", {**_SELECTION, "runs": [_FIRST]})
    path.unlink()
    assert call(project, "remove", {"id": "lab"})["connections"] == []


def test_sync_immutable_history_and_handoff_without_authority(space, tmp_path):
    workspace, project, tracking, metrics = space
    call = tracking.dispatch
    call(project, "save", _SAVE)
    with pytest.raises(ValueError, match="page changed"):
        call(project, "sync", {**_SELECTION, "page": [_FIRST]})
    assert not project.datasets.list()
    assert call(project, "sync", {**_SELECTION, "page": [_FIRST, _SECOND]}) == {
        "imported": 1, "reused": 0, "skipped": 1, "changed": 0, "next": "later"}
    assert call(project, "sync", {**_SELECTION, "token": "later"}) == {
        "imported": 0, "reused": 0, "changed": 0, "skipped": 0, "next": None}
    assert project.status() == {"name": project.name, "dataset_versions": 1, "plans": 0, "runs": 0, "decisions": 0}
    row, = project.datasets.list("mlflow-history")
    assert row["metadata"]["status"] == "historical_unverified"
    project.datasets.restore(row["id"], tmp_path / "restored")
    data = (tmp_path / "restored/snapshot.json").read_text()
    assert json.loads(data)["params"] == {"seed": "42"}
    assert all(secret not in data for secret in ["private-result", "private-token", "lab.example", str(tmp_path)])
    receipt = handoff(project, tmp_path / "transfer")
    copied = workspace.get(workspace.import_project(Project(tmp_path / "transfer")))
    assert verify(copied, receipt["sha256"]) == receipt
    assert call(copied, "settings", {})["connections"] == []
    (tracking.profiles_dir / "lab.json").rename(tracking.profiles_dir / "alias.json")
    call(copied, "save", {**_SAVE, "id": "alias"})
    request = {**_SELECTION, "id": "alias", "runs": [_FIRST]}
    assert call(copied, "import", request)["reused"] == 1
    metrics[0]["value"] = 999
    assert call(copied, "import", request)["changed"] == 1
    assert verify(copied, receipt["sha256"]) == receipt


def test_concurrent_imports_and_failed_batch(space):
    _, project, tracking, _ = space
    call = tracking.dispatch
    call(project, "save", _SAVE)
    with pytest.raises(ValueError):
        call(project, "import", {**_SELECTION, "runs": [_FIRST, _SECOND]})
    assert project.datasets.list() == []
    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(pool.map(lambda _: call(project, "sync", _SELECTION), range(4)))
    assert sum(item["imported"] for item in reports) == 1
    assert sum(item["reused"] for item in reports) == 3


@pytest.mark.parametrize(("action", "payload"), [
    ("save", {"id": "../server", "experiments": ["1"]}), ("save", {"id": "lab", "experiments": ["9"]}),
    ("save", {**_SAVE, "uri": "https://other.example"}), ("runs", {**_SELECTION, "experiment": "2"}),
    ("sync", {**_SELECTION, "token": 42}), ("import", {**_SELECTION, "runs": [_FIRST, _FIRST]}),
    ("import", {**_SELECTION, "runs": [f"{index:032x}" for index in range(11)]}),
])
def test_reject_out_of_scope_or_unbounded_requests(space, action, payload):
    _, project, tracking, _ = space
    original = tracking.dispatch(project, "save", _SAVE)
    with pytest.raises(ValueError):
        tracking.dispatch(project, action, payload)
    assert tracking.dispatch(project, "settings", {}) == original
    assert project.datasets.list() == []


def test_refuse_paths_outside_workspace_and_links(space, tmp_path):
    workspace, project, tracking, _ = space
    assert ProjectTracking(workspace.root, None).dispatch(project, "settings", {}) == {
        "profiles": [], "connections": []}
    for path in (tmp_path / ("d" * 32), workspace.root / "demo"):
        with pytest.raises(ValueError):
            tracking.dispatch(Project.init(path), "save", _SAVE)
    (workspace.root / ".connections").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        tracking.dispatch(project, "save", _SAVE)


def test_disconnect_while_fetching_drops_pending_import(space, monkeypatch):
    _, project, tracking, _ = space
    call = tracking.dispatch
    call(project, "save", _SAVE)
    original = Profile.snapshot

    def disconnect(profile, experiment, run):
        call(project, "remove", {"id": "lab"})
        return original(profile, experiment, run)

    monkeypatch.setattr(Profile, "snapshot", disconnect)
    with pytest.raises(ValueError, match="saved experiment"):
        call(project, "sync", _SELECTION)
    assert project.datasets.list() == []


def test_imported_history_must_match_its_manifest(space, tmp_path):
    _, project, tracking, _ = space
    call = tracking.dispatch
    call(project, "save", _SAVE)
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text("{}")

    item = profiles(tracking.profiles_dir)["lab"].snapshot("1", _FIRST)
    project.datasets.save("mlflow-history", snapshot, metadata={
        **item, "snapshot_sha256": "a" * 64, "status": "historical_unverified"})
    with pytest.raises(ValueError, match="Invalid MLflow history snapshot"):
        call(project, "sync", _SELECTION)


def test_experiment_selection_search_stops_after_ten_pages(space, monkeypatch):
    _, project, tracking, _ = space
    visited = []

    def endless(profile, token):
        visited.append(token)
        return {"items": [], "next": str(len(visited))}

    monkeypatch.setattr(Profile, "experiments", endless)
    with pytest.raises(ValueError, match="500"):
        tracking.dispatch(project, "save", _SAVE)
    assert len(visited) == 10
    assert tracking.dispatch(project, "settings", {})["connections"] == []
