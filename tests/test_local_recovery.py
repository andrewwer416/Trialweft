"""Recovery uses only configured inputs, saves drafts and creates verified project copies."""

from http.client import HTTPConnection
import json
from threading import Thread

import pytest

from trialweft import legacy
from trialweft.handoff import verify
from trialweft.recovery import Recovery, RecoveryError
from trialweft.viewer import server
from trialweft.workspace import Workspace


@pytest.fixture
def service(tmp_path):
    inputs = tmp_path / "sources"
    for i, name in enumerate(["desk", "worker"]):
        folder = inputs / name
        folder.mkdir(parents=True)
        (folder / "report.csv").write_text(f"run,accuracy,command\nr{i},0.8,python detect.py --data v{i}\n")
        (folder / "common.py").write_text("raise Exception('must never run')")
        (folder / ".env").write_text("excluded")
    return Recovery(Workspace(tmp_path / "workspace"), inputs)


def choose(service):
    data = {"sources": list(service.dispatch("state", {})["sources"]), "name": "Detector </script>"}
    rows = service.dispatch("scan", data)["rows"]
    data["selected"] = [r["key"] for r in rows]
    return data


def begin(service, **kwargs):
    data = service.dispatch("prepare", {**choose(service), **kwargs})
    key = data["url"].split("/")[-1]
    root = service.store / key
    assignment = root / "review/assignments.json"
    return root, {"id": key, "revision": "", "choices": json.loads(assignment.read_bytes())}


def test_recover_and_revisit(service):
    root, body = begin(service)
    html, digest = service.review(body["id"])
    assert digest.encode() in html and b"recovery-actions" in html and b"Detector </script>" not in html
    offline = (root / "review/review.html").read_bytes()
    assert b'connect-src' not in offline and b'/recovery/finish' not in offline
    with pytest.raises(RecoveryError):
        service.dispatch("finish", body)
    choices = body["choices"]["files"]
    assert len(choices) == 4
    for f in choices:
        if f["path"] == "report.csv":
            f["trajectory"] = "tiles" if f["source"] == "desk" else "full"
    version = service.dispatch("save", body)
    choices[0]["note"] = "checked"
    with pytest.raises(RecoveryError, match="another tab"):
        service.dispatch("save", body)
    service = Recovery(Workspace(service.workspace.root), service.parent)
    receipt = service.dispatch("finish", {**body, **version})
    assert service.dispatch("finish", body) == receipt
    assert len(service.workspace.list()) == 1
    project = service.workspace.get(receipt["project"])
    assert project.status()["runs"] == project.status()["decisions"] == 0
    datasets = project.datasets.list()
    assert {d["metadata"]["trajectory"] for d in datasets} == {"tiles", "full"}
    assert not any(d["parents"] for d in datasets)
    converted = root / "converted"
    result = json.loads((converted / "migration.json").read_bytes())
    assert len(result["deferred"]) == 2
    assert len({entry["project_sha256"] for entry in result["projects"].values()}) == 1
    verify(project, result["projects"]["tiles"]["project_sha256"])
    assert b"Trajectory tiles" in (converted / "library/knowledge.json").read_bytes()
    assert b"Detector &lt;/script&gt;" in service.summary(body["id"])
    (service.parent / "worker/report.csv").write_text("run,accuracy\nr1,0.99\n")
    (service.parent / "worker/new.log").write_text("reward=12")
    later, _ = begin(service, prior=body["id"])
    new = json.loads((later / "decisions.json").read_bytes())
    assert [f["trajectory"] for f in new["files"] if f["trajectory"]] == ["tiles"]
    assert len(json.loads((later / "changes.json").read_bytes())["needs_review"]) == 2
    assert len(service.workspace.list()) == 1


def test_selection_requires_approved_snapshot(service, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (service.parent / "linked").symlink_to(outside)
    (service.parent / "worker/shortcut").symlink_to(outside)
    data = choose(service)
    assert set(data["sources"]) == {"desk", "worker"}
    assert len(data["selected"]) == 4
    for bad in ({"sources": ["../outside"]}, {"selected": ["../outside"]}):
        with pytest.raises(RecoveryError):
            service.dispatch("prepare", {**data, **bad})
    (service.parent / "worker/report.csv").write_text("changed")
    with pytest.raises(RecoveryError, match="changed"):
        service.dispatch("prepare", data)
    assert not service.store.exists()
    with pytest.raises(RecoveryError):
        service.review("../outside")


def test_web_combines_matching_aliases_and_detects_tampering(service, tmp_path):
    for alias in ("desk", "worker"):
        path = tmp_path / (alias + ".json")
        legacy._write(path, {"schema_version": legacy.SOURCES, "sources": {
            "same": {"path": str(service.parent / alias), "files": ["report.csv"]}}})
        legacy.collect(path, service.parent / (alias + "-bundle"), git=False)
    data = {"sources": ["desk-bundle", "worker-bundle"], "name": "Historical data"}
    data["selected"] = [row["key"] for row in service.dispatch("scan", data)["rows"]]
    key = service.dispatch("prepare", data)["url"].split("/")[-1]
    folder = service.store / key
    report = json.loads((folder / "review/review.json").read_bytes())
    assert len(report["origins"]) == 2 and all(k.startswith("same-") for k in report["origins"])
    assert not (folder / "capture").exists()
    next((service.parent / "desk-bundle/objects").iterdir()).write_text("changed")
    with pytest.raises(RecoveryError):
        service.dispatch("prepare", data)
    assert len(list(service.store.iterdir())) == 1


def test_workspace_routes(service, monkeypatch):
    monkeypatch.setenv("TRIALWEFT_RECOVERY", str(service.parent))
    with server(None, 0, workspace=service.workspace.root) as http:
        worker = Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        def request(path, data=None, *, origin=True):
            conn = HTTPConnection(*http.server_address, timeout=5)
            try:
                headers = {"X-Trialweft": "workspace", "Content-Type": "application/json"}
                if origin:
                    headers["Origin"] = "http://127.0.0.1:" + str(http.server_port)
                conn.request("GET" if data is None else "POST", path, json.dumps(data) if data is not None else None, headers)
                response = conn.getresponse()
                return response.status, response.read(), response.headers
            finally:
                conn.close()
        try:
            assert b'href="/recovery"' in request("/")[1]
            assert "connect-src 'self'" in request("/recovery")[2]["Content-Security-Policy"]
            assert request("/recovery/state", {}, origin=False)[0] == 403
            assert request("/recovery/state", {})[0] == 200
            result = request("/recovery/prepare", choose(service))
            url = json.loads(result[1])["url"]
            assert request(url)[0] == 200
            assert request(url + "/review.json")[0] == 404
            assert request(url + "/knowledge")[0] == 404
            key = url.split("/")[-1]
            choices = json.loads((service.store / key / "review/assignments.json").read_bytes())
            choices["files"][0]["trajectory"] = "detector"
            assert request("/recovery/finish", {"id": key, "revision": "", "choices": choices})[0] == 200
            assert request(url + "/summary")[0] == request(url + "/knowledge")[0] == 200
            graph = service.store / key / "converted/library/knowledge.html"
            graph.write_text("unexpected")
            assert request(url + "/knowledge")[0] == 404
        finally:
            http.shutdown()
            worker.join(2)


def test_large_archive_can_be_scanned_in_subsets(service):
    for n in range(70):
        (service.parent / f"archive-{n}").mkdir()
    state = service.dispatch("state", {})
    assert len(state["sources"]) == 72
    with pytest.raises(RecoveryError):
        service.dispatch("scan", {"sources": list(state["sources"])})
    assert len(service.dispatch("scan", {"sources": ["desk"]})["rows"]) == 2
