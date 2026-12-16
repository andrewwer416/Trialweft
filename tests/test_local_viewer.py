"""Headless viewer tests use disposable pages, local sockets and temporary certificates."""

from base64 import b64encode
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPSConnection
import json
import shutil
import ssl
import subprocess
from threading import Thread

import pytest

from trialweft import Project
from trialweft.cli import main
from trialweft.library import refresh
from trialweft.viewer import server


@contextmanager
def running(*args, **kwargs):
    with server(*args, **kwargs) as http:
        worker = Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield http
        finally:
            http.shutdown()
            worker.join(2)


def fetch(http, path="/", host=None, auth=None, context=None, method="GET"):
    options = {"timeout": 4}
    if context:
        options["context"] = context
    client = HTTPSConnection if context else HTTPConnection
    conn = client(http.server_address[0], http.server_port, **options)
    try:
        headers = {}
        if host:
            headers["Host"] = host
        if auth:
            headers["Authorization"] = "Basic " + b64encode(auth.encode()).decode()
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        return response.status, response.headers, response.read()
    finally:
        conn.close()


def test_forwarded_port_changes_only_the_browser_authority(tmp_path):
    project = Project.init(tmp_path, name="Remote study")
    with running(project, 0, local_port=17555) as http:
        assert http.server_address[0] == "127.0.0.1"
        for name in ("localhost", "127.0.0.1"):
            status, headers, body = fetch(http, host=f"{name}:17555")
            assert status == 200 and b"Remote study" in body and headers["Cache-Control"] == "no-store"
        for host in ("untrusted.example:17555", "localhost:17556", "127.0.0.1:17555.example"):
            assert fetch(http, host=host)[0] == 421


def test_one_export_only_and_password(tmp_path):
    page = tmp_path / "review.html"
    page.write_bytes(b"Private review")
    password = "temporary-viewer-password"
    with running(None, 0, html=page, password=password) as http:
        page.write_bytes(b"Replaced after startup")
        for auth in (None, "trialweft:wrong", "other:" + password):
            status, headers, body = fetch(http, auth=auth)
            assert status == 401 and "Basic" in headers["WWW-Authenticate"] and not body
        auth = "trialweft:" + password
        status, headers, body = fetch(http, auth=auth)
        assert status == 200 and body == b"Private review"
        assert "script-src 'sha256-" in headers["Content-Security-Policy"]
        assert fetch(http, "/review.json", auth=auth)[0] == 404
        assert fetch(http, auth=auth, method="POST")[0] == 501
    with pytest.raises(ValueError):
        server(None, 0, html=tmp_path / "review.json")
    link = tmp_path / "link.html"
    link.symlink_to(page)
    with pytest.raises(ValueError):
        server(None, 0, html=link)


def test_allowlisted_library_and_changed_receipt(tmp_path):
    Project.init(tmp_path / "one")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"schema_version": "trialweft.catalog.v1", "projects": {"one": {"path": "one"}}}))
    root = tmp_path / "library"
    refresh(catalog, root)
    (root / "private.html").write_text("never serve")
    with running(None, 0, library=root) as http:
        for name in ("index.html", "knowledge.html", "review.html", "receipt.json"):
            status, headers, data = fetch(http, "/" + name)
            assert status == 200 and data == (root / name).read_bytes()
            assert ("application/json" in headers["Content-Type"]) == name.endswith(".json")
        assert fetch(http)[2] == (root / "index.html").read_bytes()
        for path in ("/private.html", "/knowledge.json", "/review.json", "/../catalog.json", "/%2e%2e/catalog.json"):
            assert fetch(http, path)[0] == 404
    (root / "knowledge.html").write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        server(None, 0, library=root)


@pytest.mark.parametrize("options", [
    {"host": "0.0.0.0", "local_port": 15005}, {"host": "https://example.org"},
    {"host": "192.0.2.10", "password": "temporary-viewer-password"},
    {"host": "localhost:9000"}, {"cert": "cert.pem"}, {"key": "key.pem"},
    {"bind": "0.0.0.0"}, {"local_port": 0}, {"local_port": 65536}, {"password": "weak"},
])
def test_invalid_listener_rejected(tmp_path, options):
    with pytest.raises(ValueError):
        server(Project.init(tmp_path), 0, **options)


@pytest.mark.skipif(not shutil.which("openssl"), reason="TLS test requires openssl")
def test_tls_requires_password_and_checks_host(tmp_path):
    cert, key = tmp_path / "certificate.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.2,DNS:lab.example.org",
                    "-keyout", key, "-out", cert], check=True, capture_output=True)
    project = Project.init(tmp_path / "project")
    options = {"cert": cert, "key": key, "host": "127.0.0.2"}
    with pytest.raises(ValueError, match="password"):
        server(project, 0, **options)
    context = ssl.create_default_context(cafile=str(cert))
    with running(project, 0, password="temporary-viewer-password", **options) as http:
        assert fetch(http, context=context)[0] == 401
        assert fetch(http, host=f"other.example:{http.server_port}", context=context)[0] == 421
        auth = "trialweft:temporary-viewer-password"
        assert fetch(http, context=context, auth=auth)[0] == 200
    options.update(host="lab.example.org", bind="127.0.0.2")
    with running(project, 0, password="temporary-viewer-password", **options) as http:
        name = f"lab.example.org:{http.server_port}"
        assert fetch(http, context=context, auth=auth)[0] == 421
        assert fetch(http, context=context, host=name)[0] == 401
        assert fetch(http, context=context, host=name, auth=auth)[0] == 200


def test_cli_prints_ssh_command_and_never_prints_password(tmp_path, monkeypatch, capsys):
    Project.init(tmp_path)
    monkeypatch.setattr("trialweft.viewer._Viewer.serve_forever", lambda self: None)
    monkeypatch.setenv("TRIALWEFT_VIEWER_PASSWORD", "temporary-viewer-password")
    assert main(["--project", str(tmp_path), "serve", "--port", "0", "--local-port", "17777"]) == 0
    out = capsys.readouterr()
    assert "-L 127.0.0.1:17777:127.0.0.1:" in out.out and "http://127.0.0.1:17777/" in out.out
    assert "temporary-viewer-password" not in out.out + out.err
    assert main(["--project", str(tmp_path), "serve", "--html", "review.html"]) == 2
    assert main(["--project", str(tmp_path), "serve", "--host", "0.0.0.0"]) == 2


def test_service_password_file(tmp_path, monkeypatch, capsys):
    Project.init(tmp_path)
    seen = []
    monkeypatch.setattr("trialweft.viewer._Viewer.serve_forever", lambda self: seen.append(self.authorization))
    path = tmp_path / "viewer-password"
    path.write_text("temporary-viewer-password\n")
    args = ["--project", str(tmp_path), "serve", "--port", "0", "--password-file", str(path)]
    path.chmod(0o644)
    assert main(args) == 2 and not seen
    path.chmod(0o600)
    assert main(args) == 0
    assert seen == [b"Basic " + b64encode(b"trialweft:temporary-viewer-password")]
    output = capsys.readouterr()
    assert "temporary-viewer-password" not in output.out + output.err
    path.write_text("short")
    assert main(args) == 2 and len(seen) == 1


def test_http_container_accepts_lan_names_and_checks_the_port(tmp_path):
    project = Project.init(tmp_path, name="LAN study")
    with running(project, 0, host="0.0.0.0", bind="127.0.0.1") as http:
        port = http.server_port
        for name in ("myserver", "lab-server", "MyServer.local", "localhost", "192.168.1.20"):
            status, headers, body = fetch(http, host=f"{name}:{port}")
            assert status == 200 and b"LAN study" in body
            assert "WWW-Authenticate" not in headers
        for name in ("bad.example.org", "user@host", "host:80", "bad.local.example", "256.1.1.1", "host/"):
            assert fetch(http, host=f"{name}:{port}")[0] == 421
        assert fetch(http, host=f"myserver:{port + 1}")[0] == 421
        assert fetch(http, "/.trialweft/project.json", host=f"myserver:{port}")[0] == 404


def test_explicit_http_hostname_and_cli_warning(tmp_path, monkeypatch, capsys):
    project = Project.init(tmp_path)
    with running(project, 0, host="lab.example.org", bind="127.0.0.1") as http:
        assert fetch(http, host=f"lab.example.org:{http.server_port}")[0] == 200
        assert fetch(http, host=f"other:{http.server_port}")[0] == 421
    monkeypatch.delenv("TRIALWEFT_VIEWER_PASSWORD", raising=False)
    monkeypatch.setattr("trialweft.viewer._Viewer.serve_forever", lambda self: None)
    args = ["--project", str(tmp_path), "serve", "--host", "0.0.0.0", "--bind", "127.0.0.1", "--port", "0"]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "http://" in out and "no encryption or login" in out
    assert main([*args, "--require-password"]) == 2


def post(http, path, body, **override):
    headers = {"Origin": f"http://127.0.0.1:{http.server_port}", "X-Trialweft": "workspace",
               "Content-Type": "application/zip" if path.endswith("/upload") else "application/json"}
    headers.update(override)
    conn = HTTPConnection(*http.server_address, timeout=5)
    try:
        conn.request("POST", path, body, headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def test_switch_projects_by_url_and_keep_mounted_project(tmp_path):
    root = tmp_path / "workspace"
    home = Project.init(tmp_path / "home", name="Original")
    with running(home, 0, workspace=root) as http:
        status, headers, page = fetch(http)
        assert status == 200 and b"Import project" in page and b"New project" in page
        assert "connect-src 'self'" in headers["Content-Security-Policy"]
        created, data = post(http, "/projects", b'{"name":"A <new> study"}')
        assert created == 201
        url = json.loads(data)["url"]
        assert b"<h1>A &lt;new&gt; study</h1>" in fetch(http, url)[2]
        assert b"<h1>Original</h1>" in fetch(http)[2]
        assert fetch(http, url + "/.trialweft/project.json")[0] == 404
        assert fetch(http, "/projects/" + "0" * 32)[0] == 404
        assert fetch(http, "/projects/../home")[0] == 404
    with running(None, 0, workspace=root) as http:
        assert b"Your projects" in fetch(http)[2]
        assert url.encode() in fetch(http)[2] and fetch(http, url)[0] == 200
    with running(home, 0) as http:
        assert b"New project" not in fetch(http)[2]
        assert post(http, "/projects", b'{"name":"hidden"}')[0] == 501


def test_copy_from_inventory_or_browser_upload(tmp_path):
    from io import BytesIO
    from zipfile import ZipFile
    source = tmp_path / "sources"
    original = Project.init(source / "one", name="Server study")
    archive = BytesIO()
    with ZipFile(archive, "w") as output:
        for path in original.root.iterdir():
            output.write(path, path.relative_to(original.path))
    with running(None, 0, workspace=tmp_path / "workspace", imports=source) as http:
        page = fetch(http)[2]
        assert b"Server study" in page
        source_id = next(iter(http.web.sources()))[0]
        assert source_id.encode() in page
        assert post(http, "/projects/copy", b'{"source":"../sources/one"}')[0] == 400
        payload = json.dumps({"source": source_id})
        code, data = post(http, "/projects/copy", payload)
        assert code == 201
        url = json.loads(data)["url"]
        original.path.rename(tmp_path / "moved")
        assert b"<h1>Server study</h1>" in fetch(http, url)[2]
        assert post(http, "/projects/copy", payload)[0] == 400
        path = "/projects/upload"
        assert post(http, path, b"broken")[0] == 400
        assert post(http, path, archive.getvalue(), **{"X-Handoff-SHA256": "0" * 64})[0] == 400
        code, data = post(http, path, archive.getvalue())
        assert code == 201 and json.loads(data)["url"] != url
        assert len(http.web.workspace.list()) == 2


def test_write_auth_origin_and_limits(tmp_path, monkeypatch):
    monkeypatch.setattr("trialweft.workspace.MAX_UPLOAD", 4)
    body = b'{"name":"New"}'
    with running(None, 0, workspace=tmp_path / "space", password="viewer-test-password") as http:
        assert post(http, "/projects", body)[0] == 401
        login = "Basic " + b64encode(b"trialweft:viewer-test-password").decode()
        for headers, status in [({"Origin": "http://other.example"}, 403), ({"Host": "invalid"}, 421),
                                ({"X-Trialweft": ""}, 403), ({"Content-Type": "text/plain"}, 400)]:
            assert post(http, "/projects", body, Authorization=login, **headers)[0] == status
        assert post(http, "/projects/upload", b"12345", Authorization=login)[0] == 413
        assert post(http, "/projects", b'{"name":"X","path":"y"}', Authorization=login)[0] == 400
        assert http.web.workspace.list() == []
        assert post(http, "/projects", body, Authorization=login)[0] == 201


def test_mount_warnings_are_recoverable(tmp_path, monkeypatch, caplog):
    from trialweft.workspace import Workspace

    sources = tmp_path / "private-lab"
    project = Project.init(tmp_path / "report", name="Mounted study")
    with running(project, 0, workspace=tmp_path / "area", imports=sources) as http:
        status, _, page = fetch(http)
        assert status == 200 and b"Mounted study" in page and b"TRIALWEFT_IMPORTS" in page
        assert str(sources) not in caplog.text
        status, result = post(http, "/projects", b'{"name":"Available"}')
        assert status == 201
        url = json.loads(result)["url"]
        Project.init(sources / "one", name="Recovered source")
        page = fetch(http)[2]
        assert b"TRIALWEFT_IMPORTS" not in page and b"Recovered source" in page
        monkeypatch.setattr(Workspace, "writable", property(lambda self: False))
        status, _, page = fetch(http, url)
        assert status == 200 and b"TRIALWEFT_WORKSPACE" in page and b"Available" in page
        assert post(http, "/projects", b'{"name":"Denied"}')[0] == 403
        assert post(http, url + "/mlflow/save", b"{}")[0] == 403
        assert post(http, url + "/mlflow/settings", b"{}")[0] == 200


def test_tracking_workspace_api(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    with pytest.raises(ValueError, match="workspace"):
        server(None, 0, mlflow_profiles=profiles)
    with running(None, 0, workspace=tmp_path / "area", mlflow_profiles=profiles) as http:
        def create():
            status, data = post(http, "/projects", b'{"name":"Notebook"}')
            assert status == 201
            return json.loads(data)["url"]

        first, other = create(), create()
        route = first + "/mlflow/"
        assert b"Project settings" in fetch(http, first)[2]
        assert json.loads(post(http, route + "settings", b"{}")[1])["profiles"] == []
        (profiles / "lab.json").write_text('{"uri":"https://example.invalid","token_file":"auth"}')
        (profiles / "auth").write_text("private-value")
        status, data = post(http, route + "settings", b"{}")
        assert status == 200 and b"private-value" not in data
        assert json.loads(data)["profiles"] == [{"id": "lab", "uri": "https://example.invalid"}]
        assert post(http, route + "settings", b"{}", Origin="http://another.example")[0] == 403
        assert post(http, route + "settings", b"{}", **{"X-Trialweft": ""})[0] == 403
        assert post(http, route + "settings", b"x" * 4097)[0] == 413
        assert post(http, route + "settings", b"[]")[0] == 400
        assert post(http, route + "experiments", b'{"id":"lab","uri":"https://other.invalid"}')[0] == 400
        assert post(http, "/projects/" + "0" * 32 + "/mlflow/settings", b"{}")[0] == 404
        assert post(http, "/mlflow/settings", b"{}")[0] == 404
        assert fetch(http, route + "settings")[0] == 404

        def request(self, route, body=None):
            if route == "experiments/search":
                return {"experiments": [{"experiment_id": "1", "lifecycle_stage": "active"}]}
            run = {"info": {"run_id": "a" * 32, "experiment_id": "1", "run_name": "<test>",
                            "lifecycle_stage": "active", "status": "FINISHED", "start_time": 1, "end_time": 2},
                   "data": {"metrics": [{"key": "reward", "value": 5.1}]}}
            return {"runs": [run]} if route == "runs/search" else {"run": run}

        monkeypatch.setattr("trialweft.mlflow_client.Profile._request", request)
        assert post(http, route + "save", b'{"id":"lab","experiments":["1"]}')[0] == 200
        payload = b'{"id":"lab","experiment":"1"}'
        assert post(http, other + "/mlflow/sync", payload)[0] == 400
        assert json.loads(post(http, route + "sync", payload)[1])["imported"] == 1
        page = fetch(http, first)[2]
        assert b"&lt;test&gt;" in page and b"reward 5.1" in page and b"Historical, unverified" in page
        assert b"private-value" not in page and b"Historical, unverified" not in fetch(http, other)[2]


def test_publishing_access_and_origin(tmp_path):
    with running(None, 0, workspace=tmp_path / "area", password="viewer-test-password") as http:
        login = "Basic " + b64encode(b"trialweft:viewer-test-password").decode()
        body = b'{"site":"research"}'
        for path in ("/publishing", "/sites/lab/", "/publishing/preview/lab/" + "a" * 32 + "/"):
            assert fetch(http, path)[0] == 401
        status, headers, html = fetch(http, "/publishing", auth="trialweft:viewer-test-password")
        assert status == 200 and b"Build preview" in html and "frame-src 'self'" in headers["Content-Security-Policy"]
        assert post(http, "/publishing/state", body)[0] == 401
        assert post(http, "/publishing/publish", body, Authorization=login, Origin="https://other.invalid")[0] == 403
        assert post(http, "/publishing/save", body, Authorization=login, **{"X-Trialweft": ""})[0] == 403
        assert post(http, "/publishing/save", b"x" * 400000, Authorization=login)[0] == 413
        assert post(http, "/publishing/save", b"[]", Authorization=login)[0] == 400
        status, data = post(http, "/publishing/state", body, Authorization=login)
        assert status == 200 and json.loads(data)["site"] == "research"
    with running(Project.init(tmp_path / "project"), 0) as http:
        assert fetch(http, "/publishing")[0] == 404
        assert post(http, "/publishing/publish", body)[0] == 501
