"""Publication drafts, queue handoff, preview isolation and exact-version release."""

from io import BytesIO
import json
import time
from zipfile import ZipFile

import pytest

from researchflow.hashing import sha
from trialweft.pages_gitlab import Target
from trialweft.publishing import PublicationError, Publications, _render
from trialweft.workspace import Workspace


@pytest.fixture
def service(tmp_path):
    queue = tmp_path / "queue"
    queue.mkdir()
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "lab.json").write_text(json.dumps({
        "uri": "https://lab.example.org/prefix", "project_id": 16, "branch": "pages",
        "pages_url": "https://sites.example.org/team/studies", "token_file": "secret"}))
    (profiles / "secret").write_text("test-only-credential")
    space = Workspace(tmp_path / "workspace")
    space.create("Synthetic project")
    return Publications(space, queue, profiles, authenticated=True)


def _save(service, title="Research", dest="local"):
    state = service.dispatch("state", {"site": "lab"})
    item, = state["inventory"]
    config = {"title": title, "description": "New results", "theme": "light",
              "projects": [{"id": item["id"], "program": "Methods", "summary": "", "records": []}]}
    return service.dispatch("save", {"site": "lab", "expected": state["expected"],
                                     "config": config, "destination": dest})


def _site(base, title):
    raw = BytesIO()
    with ZipFile(raw, "w") as archive:
        archive.writestr("index.html", f'<a href="{base}/article/">{title}</a><script src="{base}/a.js"></script>')
        archive.writestr("article/index.html", "Discussion")
        archive.writestr("a.js", "void 0")
    return raw.getvalue()


def _build(service, dest="local", title="Research"):
    saved = _save(service, title, dest)
    job = service.dispatch("build", {"site": "lab", **saved})
    req = service.queue / (job["revision"] + ".request")
    deadline = time.monotonic() + 6
    while not req.exists() and time.monotonic() < deadline:
        time.sleep(.01)
    with ZipFile(req) as source:
        base = source.read("base.txt").decode()
        assert "pages/index.mdx" in source.namelist()
        assert b"test-only-credential" not in source.read("mndsite.yaml")
    with pytest.raises(PublicationError, match="Another"):
        service.dispatch("build", {"site": "lab", **saved})
    raw = _site(base, title)
    temp = req.with_suffix(".pending")
    temp.write_bytes(raw)
    temp.replace(req.with_suffix(".result"))
    while service.building and time.monotonic() < deadline:
        time.sleep(.02)
    edition = service.dispatch("status", {"site": "lab", **job})["edition"]
    assert edition["sha256"] == sha(raw)
    assert not list(service.queue.iterdir())
    releases = service.dispatch("state", {"site": "lab"})["releases"]
    return {"site": "lab", **job, "sha256": sha(raw), "confirm": True,
            "previous": releases[0]["id"] if releases else ""}


def test_review_publish_and_rollback(service):
    first = _build(service)
    preview = "/publishing/preview/lab/" + first["revision"] + "/"
    html, kind, mode = service.asset(preview)
    assert (kind, mode) == ("text/html", "preview")
    assert (preview + "article/").encode() in html and b"<script" not in html
    assert service.asset(preview + "article/")[0] == b"Discussion"
    for route in ("/sites/lab/", preview + "../draft.json", preview + "missing", preview + "%2e%2e/"):
        with pytest.raises(KeyError):
            service.asset(route)
    for change in ({"confirm": False}, {"sha256": "f" * 64}, {"site": "another"}, {"previous": "stale"}):
        with pytest.raises(PublicationError):
            service.dispatch("publish", {**first, **change})
    service.dispatch("publish", first)
    second = _build(service, title="New results")
    receipt = service.dispatch("publish", second)
    assert b"New results" in service.asset("/sites/lab/?q=test")[0]
    assert service.asset("/sites/lab/a.js")[1:] == ("text/javascript", "live")
    with pytest.raises(PublicationError, match="newer"):
        service.dispatch("publish", first)
    reopened = Publications(service.workspace)
    reopened.dispatch("publish", {**first, "previous": receipt["id"]})
    assert b"Research" in reopened.asset("/sites/lab/")[0]
    assert len(reopened.dispatch("state", {"site":"lab"})["releases"]) == 3


def test_gitlab_delivery_and_rebinding(service, monkeypatch):
    calls = []
    monkeypatch.setattr(Target, "publish", lambda self, data, rev: calls.append((sha(data), rev)) or
                        {"commit": "e" * 40, "url": self.pages_url})
    first = _build(service, "gitlab:lab")
    state = service.dispatch("state", {"site": "lab"})
    assert "test-only-credential" not in str(state)
    assert state["editions"][0]["destination"]["base_path"] == "/team/studies"
    guest = Publications(service.workspace, service.queue, service.profiles, authenticated=False)
    assert len(guest.dispatch("state", {"site": "lab"})["destinations"]) == 2
    with pytest.raises(PublicationError):
        guest.dispatch("publish", first)
    with pytest.raises(PublicationError):
        guest.dispatch("check", {"site":"lab", "destination":"gitlab:lab"})
    path = service.profiles / "lab.json"
    old = path.read_text()
    path.write_text(old.replace("16", "17"))
    with pytest.raises(PublicationError, match="changed"):
        service.dispatch("publish", first)
    assert not calls
    path.write_text(old)
    assert service.dispatch("publish", first)["commit"] == "e" * 40
    assert calls == [(first["sha256"], first["revision"])]


def test_download_does_not_publish_and_storage_damage_blocks_release(service):
    first = _build(service, "archive")
    route = "/publishing/archive/lab/" + first["revision"] + ".zip"
    assert sha(service.asset(route)[0]) == first["sha256"]
    assert not service.dispatch("state", {"site":"lab"})["releases"]
    (service.root / "lab" / (first["revision"] + ".zip")).write_bytes(b"changed")
    with pytest.raises(PublicationError, match="changed"):
        service.dispatch("publish", first)
    with pytest.raises(PublicationError):
        service.asset(route)


def test_settings_reject_paths_stale_writes_and_unknown_destinations(service, tmp_path):
    for site in ["..", "a/b", "a.b", "", "A", ["lab"], "../projects"]:
        with pytest.raises(PublicationError):
            service.dispatch("state", {"site": site})
    with pytest.raises(PublicationError, match="destination"):
        _save(service, dest="https://other.invalid/")
    old = _save(service)
    _save(service, "Changed")
    with pytest.raises(PublicationError, match="changed"):
        service.dispatch("build", {"site":"lab", **old})
    (service.root / "bad").symlink_to(tmp_path)
    with pytest.raises(PublicationError):
        service.dispatch("state", {"site": "bad"})
    current = _save(service)
    with pytest.raises(PublicationError, match="worker"):
        Publications(service.workspace).dispatch("build", {"site":"lab", **current})


def test_renderer_failure_is_sanitized(service):
    revision = "f" * 32
    (service.queue / (revision + ".error")).write_text("PRIVATE")
    with pytest.raises(PublicationError, match="could not render") as error:
        _render(service.queue, revision, b"test")
    assert "PRIVATE" not in str(error.value) and not list(service.queue.iterdir())
