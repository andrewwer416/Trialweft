"""A fresh comparison can reuse reviewed files without importing historical outcomes."""

from base64 import b64encode
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
import re
from threading import Thread
from zipfile import ZipFile

import pytest

from trialweft.study_web import StudyError, create, page
from trialweft.viewer import server
from trialweft.workspace import Workspace


@pytest.fixture
def study(tmp_path):
    workspace = Workspace(tmp_path / "workspace")
    project = workspace.get(workspace.create("Animals </title><script>alert(1)</script>"))
    label_map = tmp_path / "labels.csv"
    label_map.write_text("id,label\n1,dog\n")
    labels = project.datasets.save("classes", label_map, message="</details><script>bad()</script>",
        metadata={"recovered_role": "labels", "source": "server <1>"})
    parameters = tmp_path / "sweep.yaml"
    parameters.write_text("threshold: [0.5, 0.6]\n")
    params = project.datasets.save("sweep", parameters, metadata={"recovered_role": "parameters"})
    data = {"question": "Does tiling improve accuracy?", "metric": "accuracy", "direction": "maximize",
            "margin": 0.01, "seeds": ["31", "9007199254740993", -21],
            "inputs": {"labels": labels["id"], "settings": params["id"]}}
    return project, data


def test_private_page_and_export_links(study):
    project, data = study
    url = "/projects/" + project.path.name
    raw, digest = page(project, project.path.name)
    html = raw.decode()
    assert html.count("<script>") == 1
    script = re.search(r"<script>(.*?)</script>", html, re.S)[1]
    assert b64encode(sha256(script.encode()).digest()).decode() == digest
    assert f"script-src 'sha256-{digest}'" in html and "connect-src 'self'" in html
    assert "&lt;script&gt;bad()" in html and "server &lt;1&gt;" in html
    assert f'href="{url}/inputs"' in html
    for version in data["inputs"].values():
        assert f'href="{url}/datasets/{version}/dvc.zip"' in html
    for role in ("labels", "parameters"):
        assert f'value="{role}"' in html
    with pytest.raises(StudyError):
        page(project, "../other")


def test_new_plan_pins_verified_inputs_and_exact_seeds(study, tmp_path):
    project, data = study
    receipt = create(project, data)
    assert receipt["url"] == "/projects/" + project.path.name + "#plan-" + receipt["id"]
    assert create(project, data) == receipt
    labels = tmp_path / "labels.csv"
    labels.write_text("id,label\n1,cat\n")
    new = project.datasets.save("classes", labels)
    plan, = project.experiments.plans()
    assert plan["inputs"] == data["inputs"]
    assert new["id"] not in plan["inputs"].values()
    assert plan["seeds"] == [-21, 31, 9007199254740993]
    assert plan["direction"] == "maximize" and plan["margin"] == 0.01
    assert not project.experiments.runs() and not project.decisions.list()


@pytest.mark.parametrize("change", [
    {"inputs": {}}, {"inputs": {"labels": "f" * 64}}, {"inputs": {"labels": ["x"]}},
    {"inputs": {"bad": "../other"}}, {"seeds": []}, {"seeds": [True]},
    {"seeds": ["1", 1]}, {"seeds": [2**63]}, {"seeds": ["1.5"]}, {"direction": "highest"},
    {"margin": float("inf")}, {"margin": -1}, {"metric": "*"}, {"question": "token=private"},
    {"question": ""}, {"settings": {}}, {"previous_plan": "a" * 64}
])
def test_invalid_plan_leaves_no_attempt(study, change):
    project, data = study
    with pytest.raises(StudyError):
        create(project, {**data, **change})
    assert not project.experiments.plans()


@pytest.mark.parametrize("name", ["legacy-history", "mlflow-history"])
def test_history_download_only(tmp_path, name):
    workspace = Workspace(tmp_path / "workspace")
    project = workspace.get(workspace.create("Earlier work"))
    history = tmp_path / "history.json"
    history.write_text("{}")
    version = project.datasets.save(name, history)["id"]
    html = page(project, project.path.name)[0].decode()
    assert "No reusable inputs yet" in html and 'type="checkbox"' not in html
    assert f"/datasets/{version}/dvc.zip" in html
    with pytest.raises(StudyError, match="unverified"):
        create(project, {"question": "Which?", "metric": "error", "direction": "minimize",
                         "margin": 0, "inputs": {"images": version}, "seeds": [11, 22]})


def test_changed_input_blocks_creation(study):
    project, data = study
    entry, = project.datasets.get(data["inputs"]["labels"])["files"]
    (project.root / "datasets" / "objects" / entry["sha256"]).write_text("changed")
    with pytest.raises(StudyError):
        create(project, data)
    assert not project.experiments.plans()


def test_workspace_plan_and_dvc_download(study):
    project, data = study
    base = "/projects/" + project.path.name
    root = project.path.parent
    other = "/projects/" + Workspace(root).create("Other")
    version = data["inputs"]["labels"]
    download = f"/datasets/{version}/dvc.zip"
    with server(None, 0, workspace=root) as http:
        worker = Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        worker.start()

        def request(path, payload=None, origin=True):
            conn = HTTPConnection(*http.server_address, timeout=5)
            try:
                headers = {"X-Trialweft": "workspace", "Content-Type": "application/json"}
                if origin:
                    headers["Origin"] = f"http://127.0.0.1:{http.server_port}"
                if payload is None:
                    conn.request("GET", path)
                else:
                    conn.request("POST", path, json.dumps(payload), headers)
                response = conn.getresponse()
                return response.status, response.headers, response.read()
            finally:
                conn.close()

        try:
            assert (base + "/study").encode() in request(base)[2]
            status, headers, body = request(base + "/study")
            assert status == 200 and (base + download).encode() in body
            assert "connect-src 'self'" in headers["Content-Security-Policy"]
            assert request(base + "/study", data, origin=False)[0] == 403
            assert request(other + "/study", data)[0] == 400
            assert request(other + download)[0] >= 400
            assert not project.experiments.plans()
            status, _, body = request(base + "/study", data)
            assert status == 200
            plan, = project.experiments.plans()
            assert json.loads(body)["url"] == base + "#plan-" + plan["id"]
            assert plan["inputs"] == data["inputs"]
            path = f"/studies/{plan['id']}/inputs.zip"
            assert (base + path).encode() in request(base)[2]
            status, _, bundle = request(base + path)
            assert status == 200
            with ZipFile(BytesIO(bundle)) as archive:
                index = json.loads(archive.read("study.json"))
                assert index["plan"] == plan
                for role, entry in index["inputs"].items():
                    assert plan["inputs"][role] == entry["id"]
                    assert sha256(archive.read(entry["pointer"])).hexdigest() == entry["pointer_sha256"]
                assert archive.read("data/labels/labels.csv") == b"id,label\n1,dog\n"
            status, headers, data = request(base + download)
            assert status == 200 and headers["Content-Type"] == "application/zip"
            assert headers["Content-Disposition"].startswith("attachment;")
            assert headers["Cache-Control"] == "no-store"
            with ZipFile(BytesIO(data)) as archive:
                assert set(archive.namelist()) == {"data/.gitignore", "data/classes.dvc", "data/classes/labels.csv"}
                assert archive.read("data/classes/labels.csv") == b"id,label\n1,dog\n"
                assert b"  path: classes\n" in archive.read("data/classes.dvc")
        finally:
            http.shutdown()
            worker.join(2)
