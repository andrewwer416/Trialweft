"""Only a pinned catalog determines model identities. The browser cannot supply an endpoint."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from threading import Thread
import pytest

from trialweft import model_picker as picker
from trialweft.cli import main
from trialweft.model_catalog import selected
from researchflow.hashing import sha

SAMPLE = Path(__file__).resolve().parents[1] / "examples/model-catalog.json"


def test_default_never_reads_catalog(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(picker, "_load", lambda _: pytest.fail("unexpected request"))
    assert main(["models", "setup"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "default"
    assert main(["models", "setup", "--catalog", "https://example.invalid/"]) != 0


def test_round_trip_private_profile(tmp_path, monkeypatch):
    setup = tmp_path / "setup"
    secret = "UNUSED_PRIVATE_TEST_VALUE"
    monkeypatch.setenv("LAB_MODEL_API_KEY", secret)
    pin = picker.setup(str(SAMPLE), setup)["sha256"]
    assert pin == sha((setup / "catalog.json").read_bytes())
    assert secret not in (setup / "index.html").read_text()
    choices = {"schema_version": picker.CHOICES, "catalog_sha256": pin, "selections": {
        "legacy": {"index": 0, "variant": "quick"}, "graph": {"index": 1, "variant": "deep"},
        "historical": None, "narrative": None}}
    path = tmp_path / "choices.json"
    path.write_text(json.dumps(choices))
    target = tmp_path / "profile.json"
    result = picker.configure(setup, path, target, pin)
    assert target.stat().st_mode & 0o777 == 0o600
    assert secret not in target.read_text() and result["sha256"] == sha(target.read_bytes())
    monkeypatch.setenv("TRIALWEFT_MODEL_PROFILE", str(target))
    assert selected("historical") is None
    assert selected("legacy")[3] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert selected("graph")[1:] == ("lab/reasoner", "LAB_MODEL_API_KEY", {"reasoning_effort": "high"})
    with pytest.raises(FileExistsError):
        picker.configure(setup, path, target, pin)
    with pytest.raises(ValueError):
        picker.configure(setup, path, tmp_path / "other", "0"*64)
    for change in ({"index": 1, "variant": "deep"}, {"index": True, "variant": "deep"},
                   {"index": 0, "variant": "quick", "base_url": "https://example.org"}):
        choices["selections"]["legacy"] = change
        path.write_text(json.dumps(choices))
        with pytest.raises(ValueError):
            picker.configure(setup, path, tmp_path / "other", pin)
        assert not (tmp_path / "other").exists()


def test_catalog_loopback_download_and_no_redirect(tmp_path, monkeypatch):
    events = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            events.append((self.path, self.headers.get("Authorization")))
            if self.path == "/direct":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(SAMPLE.read_bytes())
            else:
                self.send_response(301)
                self.send_header("Location", "/direct")
                self.end_headers()
        def log_message(self, *args):
            pass
    monkeypatch.setenv("TRIALWEFT_CATALOG_TOKEN", "catalog-test")
    monkeypatch.setenv("RESEARCHFLOW_LLM_API_KEY", "unrelated")
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            assert picker.setup(base+"/direct", tmp_path / "ok", auth=True)["models"] == 2
            with pytest.raises(ValueError):
                picker.setup(base+"/redirect", tmp_path / "bad")
            assert events == [("/direct", "Bearer catalog-test"), ("/redirect", None)]
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("url", ["http://remote.invalid/models", "https://user:private@x/",
                                 "https://x/?credential=hidden", "file:///tmp/other"])
def test_forbid_unapproved_catalog_urls(tmp_path, url):
    with pytest.raises(ValueError, match="Cannot fetch"):
        picker.setup(url, tmp_path / "models")
    assert not (tmp_path / "models").exists()


def test_discovery_adapter_preserves_only_ids_and_binds_operator_endpoint(tmp_path):
    response = tmp_path / "discovery"
    response.write_text(json.dumps({"object":"list","data":[
        {"id":"trial-a","root":"private-path","name":"private-name",
         "endpoint":"https://unrelated.example/v1","key_env":"UNRELATED_API_KEY","variants":{"bad":{}}},
        {"id":"trial-b"}]}))
    with pytest.raises(ValueError, match="api-base"):
        picker.setup(str(response),tmp_path/"missing")
    setup = tmp_path/"models"
    receipt=picker.setup(str(response),setup,api_base="http://127.0.0.1:18008/v1",key_env="LAB_MODEL_API_KEY")
    assert receipt["models"]==2
    data = (setup/"catalog.json").read_text()
    assert "unrelated" not in data and "UNRELATED" not in data and "private" not in data
    assert all(m["base_url"]=="http://127.0.0.1:18008/v1" and m["variants"]=={"default":{}}
               for m in json.loads(data)["models"])


def test_provider_credentials_cannot_follow_an_unrelated_model_endpoint():
    from trialweft.model_catalog import normalize
    doc = {"provider":{"lab":{"options":{"apiKey":"{env:LAB_API_KEY}","baseURL":"https://one.example/v1"},
                            "models":{"override":{"modelEndpoint":"https://other.example/v1"}}}}}
    with pytest.raises(ValueError,match="explicit model key"):
        normalize(json.dumps(doc).encode())
    doc["provider"]["lab"]["models"]["override"]["key_env"]=""
    row,=normalize(json.dumps(doc).encode())["models"]
    assert not row["key_env"]


def test_inspect_profile_without_resolving_keys(tmp_path,monkeypatch,capsys):
    from trialweft.model_catalog import normalize
    profile=tmp_path/"profile"
    profile.write_text(json.dumps({"schema_version":picker.PROFILE,"catalog":normalize(SAMPLE.read_bytes()),
                                   "selections":{"graph":{"index":1,"variant":"deep"}}}))
    profile.chmod(0o600)
    monkeypatch.setenv("LAB_MODEL_API_KEY","private-value")
    monkeypatch.setenv("TRIALWEFT_MODEL_PROFILE",str(profile))
    assert main(["models","show"])==0
    data=capsys.readouterr().out
    assert "private-value" not in data
    routes=json.loads(data)["components"]
    assert routes["legacy"] is None and routes["graph"]["options"]=={"reasoning_effort":"high"}


def test_picker_and_profile_share_literal_endpoint_rules(tmp_path):
    import re
    catalog = tmp_path / "catalog"
    urls = ["http://localhost:9090", "https://localhost", "https://127.1",
            "http://[::1]:8000/v1", "https://127.0.0.1"]
    catalog.write_text(json.dumps([{"id": "same", "base_url": url} for url in urls]))
    directory = tmp_path / "setup"
    pin = picker.setup(str(catalog), directory)["sha256"]
    page = (directory / "index.html").read_text()
    data = re.search(r'<script[^>]*id="data"[^>]*>(.*?)</script>', page).group(1)
    models, digest, flags = json.loads(data)
    assert digest == pin and len(models["models"]) == 5
    assert flags == [True, False, False, True, True]
