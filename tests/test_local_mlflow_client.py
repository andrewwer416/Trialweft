"""The web client must work with only the base install and trusted profile files."""

from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import shutil
import ssl
import subprocess
from threading import Thread

import pytest

from researchflow.hashing import sha
from trialweft.mlflow_client import profiles


RUN_ID = "b" * 32
INFO = {"run_id": RUN_ID, "experiment_id": "12", "status": "FINISHED", "run_name": "baseline",
        "start_time": "100", "end_time": 200, "lifecycle_stage": "active"}


class Tracker(BaseHTTPRequestHandler):
    def handle_request(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, self.headers.get("Authorization"), json.loads(body or b"{}")))
        self.send_response(self.server.status)
        self.send_header("Location", "/outside")
        self.end_headers()
        reply = self.server.reply
        self.wfile.write(reply if isinstance(reply, bytes) else json.dumps(reply).encode())

    do_POST = do_GET = handle_request

    def log_message(self, *args):
        pass


@pytest.fixture
def tracker():
    with ThreadingHTTPServer(("127.0.0.1", 0), Tracker) as server:
        server.calls = []
        server.status = 200
        server.reply = {}
        server.host = f"127.0.0.1:{server.server_port}/prefix"
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def configure(root, **config):
    (root / "lab.json").write_text(json.dumps(config))
    return profiles(root).get("lab")


@pytest.fixture
def client(tracker, tmp_path):
    return configure(tmp_path, uri="http://" + tracker.host + "/", allow_http=True,
                     experiment_ids=["12"], param_keys=["seed", "api_key"], tag_keys=["version"])


def test_profiles_are_strict_local_and_reloaded(tmp_path):
    root = tmp_path / "profiles"
    assert profiles(None) == profiles(root) == {}
    root.mkdir()
    uri = "https://tracking.invalid"
    (root / "other.json").write_text(json.dumps({"uri": uri}))
    (root / "Upper.json").write_text(json.dumps({"uri": uri}))
    (root / "broken.json").write_text('{"uri":"https://a","uri":"https://b"}')
    (root / "link.json").symlink_to(root / "other.json")
    (root / "token").write_text("auth-value\n")
    (root / "symlink").symlink_to(root / "token")
    (tmp_path / "alias").symlink_to(root)
    assert profiles(tmp_path / "alias") == {}
    for bad in ({"uri": "https://name:pass@server"}, {"uri": uri + "?key=123"}, {"uri": "file:///tmp"},
                {"uri": "http://server"}, {"uri": "http://server", "allow_http": True, "token_file": "token"},
                {"uri": "http://server", "allow_http": "true"}, {"token": "inline"}, {"token_file": "/tmp/key"},
                {"token_file": "../token"}, {"token_file": "symlink"}, {"token_file": "other.json"},
                {"token_file": "token", "basic_file": "token"}, {"experiment_ids": []},
                {"experiment_ids": [1]}, {"experiment_ids": ["1", "1"]}, {"ca_file": "token"}):
        assert configure(root, **{"uri": uri, **bad}) is None
        assert list(profiles(root)) == ["other"]
    profile = configure(root, uri=uri, token_file="token")
    assert profile.id == "lab" and "auth-value" not in repr(profile)
    assert list(profiles(root)) == ["lab", "other"]
    (root / "token").unlink()
    assert list(profiles(root)) == ["other"]


def test_scoped_pages(client, tracker, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_TOKEN", "ambient")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    tracker.reply = {"experiments": [{"experiment_id": key, "lifecycle_stage": "active", "name": "demo"}
                                     for key in ("12", "13")], "next_page_token": "cursor=="}
    assert client.experiments() == {"items": [{"id": "12", "name": "demo"}], "next": "cursor=="}
    tracker.reply = {"runs": [{"info": INFO}]}
    assert client.runs("12", "a+b") == {"items": [{"id": RUN_ID, "name": "baseline",
                                                    "status": "FINISHED", "start_ms": 100}], "next": None}
    assert tracker.calls == [
        ("POST", "/prefix/api/2.0/mlflow/experiments/search", None, {"max_results": 50}),
        ("POST", "/prefix/api/2.0/mlflow/runs/search", None,
         {"max_results": 10, "experiment_ids": ["12"], "page_token": "a+b"})]
    with pytest.raises(ValueError):
        client.snapshot("13", RUN_ID)
    with pytest.raises(ValueError):
        client.snapshot("12", RUN_ID + "&run_id=other")
    with pytest.raises(ValueError):
        client.runs("13")
    with pytest.raises(ValueError):
        client.experiments("x" * 2049)
    assert len(tracker.calls) == 2
    for reply in ({"runs": [{"info": dict(INFO, experiment_id="13")}]}, {"runs": [{"info": INFO}] * 11},
                  {"next_page_token": "cursor"}):
        tracker.reply = reply
        with pytest.raises(ValueError):
            client.runs("12", "cursor")


def test_snapshot_minimizes_and_validates(client, tracker):
    data = {"metrics": [{"key": "loss", "value": 0.5}, {"key": "invalid", "value": "NaN"},
                        {"key": "tokens_per_second", "value": 20}],
            "params": [{"key": "seed", "value": "11"}, {"key": "api_key", "value": "private"}],
            "tags": [{"key": "version", "value": "https://private"}, {"key": "unlisted", "value": "private"}]}
    tracker.reply = {"run": {"info": INFO, "data": data}}
    assert client.snapshot("12", RUN_ID) == {
        "schema_version": "trialweft.mlflow-history.v1",
        "source": {"id": "lab", "run_id": RUN_ID, "experiment_id": "12",
                   "endpoint_sha256": sha(("http://" + tracker.host).encode())},
        "name": "baseline", "status": "FINISHED", "start_ms": 100, "end_ms": 200,
        "metrics": {"loss": 0.5, "tokens_per_second": 20}, "params": {"seed": "11"}, "tags": {"version": "[redacted]"}}
    assert tracker.calls == [("GET", "/prefix/api/2.0/mlflow/runs/get?run_id=" + RUN_ID, None, {})]
    for change in ({"experiment_id": "13"}, {"run_id": "a" * 32}, {"status": "RUNNING"},
                   {"lifecycle_stage": "deleted"}, {"end_time": 1}, {"start_time": None}):
        tracker.reply = {"run": {"info": dict(INFO, **change)}}
        with pytest.raises(ValueError):
            client.snapshot("12", RUN_ID)
    for rows in ([{"key": "foo", "value": 1}] * 2, [{"key": "foo", "value": True}],
                 [{"key": "foo", "value": 10**500}]):
        tracker.reply = {"run": {"info": INFO, "data": {"metrics": rows}}}
        with pytest.raises(ValueError):
            client.snapshot("12", RUN_ID)


def test_bounded_errors_without_redirects(client, tracker):
    for status, body in [(302, b"private"), (403, b"private"), (200, b"private"),
                         (200, b" " * (4 * 1024 * 1024) + b"{}")]:
        tracker.status, tracker.reply = status, body
        with pytest.raises(ValueError) as error:
            client.experiments()
        assert tracker.host not in str(error.value) and "private" not in str(error.value)
    assert len(tracker.calls) == 4


@pytest.mark.skipif(not shutil.which("openssl"), reason="Local test certificate requires OpenSSL")
def test_https_and_rotating_credentials(tmp_path, tracker):
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", "local.key", "-out", "ca.pem"], cwd=tmp_path, check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "ca.pem", tmp_path / "local.key")
    tracker.socket = context.wrap_socket(tracker.socket, server_side=True)
    uri = "https://" + tracker.host
    with pytest.raises(ValueError, match="TLS"):
        configure(tmp_path, uri=uri).experiments()
    for key, contents, header in (("token_file", "first", "Bearer first"), ("token_file", "second", "Bearer second"),
                                  ("basic_file", "user:second", "Basic " + b64encode(b"user:second").decode())):
        (tmp_path / "auth").write_text(contents + "\n")
        client = configure(tmp_path, uri=uri, ca_file="ca.pem", **{key: "auth"})
        tracker.reply = {"experiments": [{"experiment_id": "1", "name": contents, "lifecycle_stage": "active"}]}
        assert client.experiments()["items"][0]["name"] == "[redacted]"
        assert tracker.calls[-1][2] == header
