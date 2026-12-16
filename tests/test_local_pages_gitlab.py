"""Pages delivery with an isolated HTTPS GitLab double and a local CI extraction check."""

from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import shutil
import ssl
import stat
import subprocess
import sys
from textwrap import dedent
from threading import Thread
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from researchflow.hashing import canonical, sha
from trialweft.pages_gitlab import targets, validate_archive

_SITE = "https://pages.invalid/research/site"
_REV = "c" * 32
_SECRET = "mock-auth-value"
_CONFIG = {"uri": "https://gitlab.invalid/company/", "pages_url": _SITE + "/", "branch": "web/release",
           "project_id": "15", "token_file": "publish.token"}


def build(index="demo", path="_next/static/[id]/license.txt"):
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("index.html", index)
        bundle.writestr(path, "license")
    return output.getvalue()


def profile(root, **options):
    (root / "lab.json").write_text(json.dumps({**_CONFIG, **options}))
    return targets(root).get("lab")


def test_profiles_are_local_and_reloadable(tmp_path):
    root = tmp_path / "operators"
    assert targets(root) == targets(None) == {}
    root.mkdir()
    (root / "publish.token").write_text(_SECRET + "\n")
    (root / "link").symlink_to(root / "publish.token")
    (root / "link.json").symlink_to(root / "lab.json")
    (root / "bad.name.json").write_text(json.dumps(_CONFIG))
    (root / "malformed.json").write_text('{"branch":"a","branch":"b"}')
    (tmp_path / "alias").symlink_to(root)
    for invalid in ({"token": "inline"}, {"uri": "http://host"}, {"uri": "https://user:pass@host"},
                    {"pages_url": "https://pages.invalid/name?secret"}, {"pages_url": "https://host/../name"},
                    {"project_id": "team/repo"}, {"project_id": 0}, {"branch": "main~2"}, {"branch": "../main"},
                    {"branch": "refs/heads/bad.lock"}, {"ca_file": "link"}, {"token_file": "link"},
                    {"token_file": "lab.json"}, {"token_file": "../other"}, {"token_file": "/tmp/token"}):
        assert profile(root, **invalid) is None
    current = profile(root)
    assert targets(tmp_path / "alias") == {}
    assert list(targets(root)) == ["lab"]
    assert _SECRET not in repr(current)
    public = {"id": "lab", "uri": "https://gitlab.invalid/company", "project_id": "15", "branch": "web/release",
              "pages_url": _SITE, "base_path": "/research/site"}
    assert current.public() == {**public, "fingerprint": sha(canonical(public))}
    (root / "publish.token").write_text("rotated")
    assert targets(root)["lab"].public() == current.public()
    changed = profile(root, project_id=15, pages_url="https://pages.invalid/").public()
    assert changed["base_path"] == "" and changed["fingerprint"] != current.public()["fingerprint"]
    (root / "publish.token").unlink()
    assert targets(root) == {}


class GitLab(BaseHTTPRequestHandler):
    def handle_request(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, self.headers.get("PRIVATE-TOKEN"), json.loads(body or b"{}")))
        status, reply = self.server.queue.pop(0)
        self.send_response(status)
        self.send_header("Location", "/untrusted")
        if self.command == "HEAD":
            for k, v in reply.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(json.dumps(reply).encode())

    do_GET = do_HEAD = do_POST = handle_request

    def log_message(self, *args):
        pass


@pytest.fixture
def gitlab(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("OpenSSL required to generate a local test certificate")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", "local.key", "-out", "ca.pem"], cwd=tmp_path, check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "ca.pem", tmp_path / "local.key")
    (tmp_path / "publish.token").write_text(_SECRET)
    with ThreadingHTTPServer(("127.0.0.1", 0), GitLab) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.calls, server.queue = [], []
        server.uri = f"https://127.0.0.1:{server.server_port}/prefix"
        server.target = profile(tmp_path, uri=server.uri, ca_file="ca.pem")
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


_BRANCH = (200, {"name": "web/release"})
_LAST = "d" * 40


def existing(site):
    return [_BRANCH, (200, {"X-Gitlab-Last-Commit-Id": _LAST, "X-Gitlab-Content-Sha256": sha(site),
                            "X-Gitlab-File-Path": "trialweft-pages.zip"}),
            (200, {"id": _LAST, "message": f"Trialweft Pages {_REV}\n\nArchive-SHA256: {sha(site)}\n"})]


def test_create_retry_update(gitlab, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    target = gitlab.target
    site = build()
    gitlab.queue = [_BRANCH, (404, {}), (201, {"id": _LAST, "web_url": "https://untrusted.invalid"})]
    assert target.publish(site, _REV) == {"commit": _LAST, "url": _SITE}
    prefix = "/prefix/api/v4/projects/15/repository/"
    action = {"action": "create", "file_path": "trialweft-pages.zip", "encoding": "base64",
              "content": b64encode(site).decode()}
    assert gitlab.calls == [
        ("GET", prefix + "branches/web%2Frelease", _SECRET, {}),
        ("HEAD", prefix + "files/trialweft-pages.zip?ref=web%2Frelease", _SECRET, {}),
        ("POST", prefix + "commits", _SECRET, {"branch": "web/release", "actions": [action],
                                              "commit_message": f"Trialweft Pages {_REV}\n\nArchive-SHA256: {sha(site)}"})]
    gitlab.queue = existing(site)
    assert target.publish(site, _REV) == {"commit": _LAST, "url": _SITE}
    assert gitlab.calls[-1] == ("GET", prefix + "commits/" + _LAST, _SECRET, {})
    changed = build("changed")
    gitlab.queue = existing(site) + [(201, {"id": "f" * 64})]
    assert target.publish(changed, _REV)["commit"] == "f" * 64
    assert gitlab.calls[-1][3]["actions"] == [
        {**action, "action": "update", "last_commit_id": _LAST, "content": b64encode(changed).decode()}]


def test_no_overwrite_redirect_or_secret_disclosure(gitlab, tmp_path):
    site = build()
    with pytest.raises(ValueError, match="TLS"):
        profile(tmp_path, uri=gitlab.uri).publish(site, _REV)
    with pytest.raises(ValueError):
        gitlab.target.publish(site, "bad\ncommit")
    with pytest.raises(ValueError):
        gitlab.target.publish(b"bad", _REV)
    assert not gitlab.calls
    bad = {"message": _SECRET}
    mismatch = existing(site)
    mismatch[1][1]["X-Gitlab-Content-Sha256"] = "0" * 64
    for replies in ([(302, bad)], [(403, bad)], [(200, bad)], [_BRANCH, (200, {})],
                    existing(site)[:2] + [(200, {"id": _LAST, **bad})], mismatch,
                    existing(site) + [(400, bad)], [_BRANCH, (404, {}), (201, {"id": _SECRET})]):
        gitlab.queue = replies.copy()
        gitlab.calls.clear()
        with pytest.raises(ValueError) as error:
            gitlab.target.publish(build("new"), _REV)
        assert _SECRET not in str(error.value) and gitlab.uri not in str(error.value)
        assert len(gitlab.calls) == len(replies)


def test_archive_and_ci_guards(tmp_path):
    yaml = Path(__file__).resolve().parents[1] / "docs" / "gitlab-pages-ci.yml"
    script = dedent(yaml.read_text().split("<<'PY'\n")[1].split("\n      PY\n")[0])
    link = ZipInfo("assets")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    for i, bundle in enumerate([build(), build(""), build(path="../escape"), build(path="/absolute"),
                                build(path="a/./b"), build(path="index.html/assets"), build(path=link)]):
        root = tmp_path / str(i)
        root.mkdir()
        (root / "trialweft-pages.zip").write_bytes(bundle)
        result = subprocess.run([sys.executable, "-I", "-"], cwd=root, input=script, text=True, capture_output=True)
        if i == 0:
            validate_archive(bundle)
            assert result.returncode == 0, result.stderr
            assert (root / "trialweft-public/_next/static/[id]/license.txt").read_text() == "license"
        else:
            with pytest.raises(ValueError):
                validate_archive(bundle)
            assert result.returncode and not (root / "escape").exists()


def test_read_only_check_binds_project_and_origin(gitlab):
    project = {"id": 15, "path_with_namespace": "lab/team/site", "web_url": gitlab.uri + "/lab/team/site"}
    gitlab.queue = [_BRANCH, (200, project)]
    assert gitlab.target.check() == {"branch": "web/release", "url": project["web_url"]}
    assert gitlab.calls == [
        ("GET", "/prefix/api/v4/projects/15/repository/branches/web%2Frelease", _SECRET, {}),
        ("GET", "/prefix/api/v4/projects/15", _SECRET, {})]
    for change in ({"id": 16}, {"web_url": "https://other.invalid/lab/team/site"},
                   {"path_with_namespace": "lab/../site", "web_url": gitlab.uri + "/lab/../site"},
                   {"web_url": project["web_url"] + "?token=" + _SECRET},
                   {"path_with_namespace": "lab/" + _SECRET, "web_url": gitlab.uri + "/lab/" + _SECRET}):
        gitlab.queue = [_BRANCH, (200, {**project, **change})]
        with pytest.raises(ValueError) as error:
            gitlab.target.check()
        assert _SECRET not in str(error.value)
    gitlab.queue = [(404, {})]
    with pytest.raises(ValueError, match="404"):
        gitlab.target.check()
    assert all(call[0] == "GET" for call in gitlab.calls)
