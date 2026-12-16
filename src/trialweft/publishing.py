"""Workspace publications. Only a reviewed, immutable render can become a release."""

from datetime import datetime, timezone
from io import BytesIO
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock, Thread
import time
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from researchflow.hashing import canonical, read_file, read_json, sha

from . import pages_gitlab, publication_content

_SLUG = r"[a-z][a-z0-9-]{0,47}"
_REV = r"[0-9a-f]{32}"
_MAX_OUTPUT = 16 * 1024 * 1024
_PREVIEW = re.compile(rf"/publishing/preview/({_SLUG})/({_REV})/(.*)")
_DOWNLOAD = re.compile(rf"/publishing/archive/({_SLUG})/({_REV})\.zip")
_SITE = re.compile(rf"/sites/({_SLUG})/(.*)")
_TYPES = {".html": "text/html", ".js": "text/javascript", ".json": "application/json",
          ".css": "text/css", ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf",
          ".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml", ".txt": "text/plain"}
_FIELDS = {"state": {"site"}, "check": {"site", "destination"}, "save": {"site", "config", "destination", "expected"},
           "build": {"site", "expected"}, "status": {"site", "revision"},
           "publish": {"site", "revision", "sha256", "confirm", "previous"}}


class PublicationError(ValueError):
    """Safe for display to the workspace operator."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _directory(path, create=False):
    if path.is_symlink():
        raise PublicationError("The publication store cannot contain directory links.")
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    return path


def _write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _read(path, default=None):
    try:
        return read_json(read_file(path))
    except FileNotFoundError:
        return default


def _check(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise PublicationError("Invalid publication identifier.")
    return value


def _request(root, base_path):
    data = BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("base.txt", base_path)
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise PublicationError("Unexpected link in generated pages.")
            if path.is_file():
                archive.write(path, path.relative_to(root).as_posix())
        if len(archive.filelist) > 4096 or sum(item.file_size for item in archive.filelist) > 16 * 1024 * 1024:
            raise PublicationError("The selection is too large. Choose fewer records.")
    if data.tell() > 8 * 1024 * 1024:
        raise PublicationError("Select fewer records for this build.")
    return data.getvalue()


def _render(queue, revision, request):
    req, result, error = (queue / f"{revision}.{ext}" for ext in ("request", "result", "error"))
    try:
        _write(req, request)
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            if error.exists():
                raise PublicationError("MndSite could not render these pages. Check the renderer logs.")
            if result.exists():
                data = read_file(result, limit=_MAX_OUTPUT)
                pages_gitlab.validate_archive(data)
                return data
            time.sleep(.5)
        raise PublicationError("Render timed out. Check that the MndSite worker is running and retry.")
    finally:
        for path in (req, result, error):
            path.unlink(missing_ok=True)


def _summary(edition):
    return {key: value for key, value in edition.items() if key != "config"}


def _preview(html, base, route):
    # Preserve static layout and links without running client scripts or rebuilding
    # an edition for a different URL. Production archives retain the original JS.
    html = re.sub(rb"<script\b[^>]*>.*?</script>", b"", html, flags=re.S | re.I)
    pattern = rb'((?:href|src)=")' + re.escape(base.encode()) + rb'(?=/)'
    return re.sub(pattern, lambda m: m[1] + route.encode(), html)


class Publications:
    def __init__(self, workspace, queue=None, profiles=None, *, authenticated=False):
        self.workspace = workspace
        self.root = workspace.root / ".publications"
        self.queue = Path(queue) if queue else None
        self.profiles = Path(profiles) if profiles else None
        self.authenticated = authenticated
        self.lock = Lock()
        self.building = None
        self.failed = {}

    def _available(self):
        return bool(self.queue and not self.queue.is_symlink() and self.queue.is_dir()
                    and os.access(self.queue, os.R_OK | os.X_OK | os.W_OK))

    def _targets(self):
        return pages_gitlab.targets(self.profiles) if self.profiles and self.authenticated else {}

    def _destinations(self, site):
        result = [{"id": "local", "base_path": "/sites/" + site},
                  {"id": "archive", "base_path": ""}]
        for key, target in self._targets().items():
            result.append({**target.public(), "id": "gitlab:" + key})
        return result

    def _site(self, site, create=False):
        _check(site, _SLUG)
        _directory(self.root, create)
        return _directory(self.root / site, create)

    def _edition(self, path, revision):
        _check(revision, _REV)
        data = _read(path / (revision + ".json"))
        if not data or data.get("revision") != revision:
            raise PublicationError("Preview unavailable. Build a new edition.")
        return data

    def _state(self, site):
        path = self._site(site)
        names = sorted(p.name for p in self.root.iterdir()
                       if re.fullmatch(_SLUG, p.name) and not p.is_symlink() and p.is_dir()
                       and (p / "draft.json").is_file()) if self.root.is_dir() else []
        editions = [_summary(self._edition(path, p.stem)) for p in path.glob("*.json")
                    if re.fullmatch(_REV, p.stem)]
        draft = _read(path / "draft.json")
        return {"sites": names, "site": site, "draft": draft,
                "expected": sha(canonical(draft)) if draft else "",
                "inventory": publication_content.inventory(self.workspace),
                "editions": sorted(editions, key=lambda e: e["created"], reverse=True),
                "releases": _read(path / "releases.json", []),
                "destinations": self._destinations(site), "renderer": self._available(),
                "writable": self.workspace.writable, "authenticated": self.authenticated,
                "building": self.building}

    def dispatch(self, action, data):
        if action not in _FIELDS or not isinstance(data, dict) or set(data) != _FIELDS[action]:
            raise PublicationError("Invalid publication request.")
        site = _check(data["site"], _SLUG)
        path = self._site(site)
        if action == "state":
            return self._state(site)
        if action == "check":
            key = data["destination"]
            target = self._targets().get(key[7:]) if isinstance(key, str) and key.startswith("gitlab:") else None
            if not target:
                raise PublicationError("Choose an available GitLab target.")
            try:
                return target.check()
            except ValueError as exc:
                raise PublicationError(str(exc)) from None
        if action == "status":
            revision = _check(data["revision"], _REV)
            if self.building == {"site": site, "revision": revision}:
                return {"pending": True}
            if revision in self.failed:
                raise PublicationError(self.failed[revision])
            return {"edition": _summary(self._edition(path, revision))}
        if not self.workspace.writable:
            raise PublicationError("Workspace is read-only.")
        with self.lock:
            if action == "publish":
                return self._publish(path, data)
            draft = _read(path / "draft.json")
            if data["expected"] != (sha(canonical(draft)) if draft else ""):
                raise PublicationError("The draft changed in another tab. Reload before continuing.")
            if action == "save":
                config = data["config"]
                try:
                    publication_content.validate(config)
                except ValueError as exc:
                    raise PublicationError(str(exc)) from None
                dest = next((item for item in self._destinations(site) if item["id"] == data["destination"]), None)
                if not dest:
                    raise PublicationError("Choose an available publishing destination.")
                draft = {"config": config, "destination": dest}
                raw = canonical(draft)
                _write(self._site(site, True) / "draft.json", raw)
                return {"expected": sha(raw)}
            if not draft or draft["destination"] not in self._destinations(site):
                raise PublicationError("Check the destination and save your draft first.")
            if not self._available():
                raise PublicationError("Enable the MndSite worker before building a preview.")
            if self.building:
                raise PublicationError("Another site is building. Wait for it to finish.")
            revision = uuid4().hex
            self.building = {"site": site, "revision": revision}
            Thread(target=self._build, args=(path, revision, draft), daemon=True).start()
            return {"revision": revision}

    def _build(self, path, revision, draft):
        try:
            base = draft["destination"]["base_path"]
            with TemporaryDirectory(dir=path) as scratch:
                root = Path(scratch)
                try:
                    counts = publication_content.generate(self.workspace, draft["config"], root, base)
                except ValueError as exc:
                    raise PublicationError(str(exc)) from None
                request = _request(root, base)
            raw = _render(self.queue, revision, request)
            edition = {**draft, "revision": revision, "title": draft["config"]["title"],
                       "created": _now(), "sha256": sha(raw), "counts": counts,
                       "source_sha256": sha(request), "draft_sha256": sha(canonical(draft))}
            _write(path / (revision + ".zip"), raw)
            _write(path / (revision + ".json"), canonical(edition))
        except Exception as exc:
            message = str(exc) if isinstance(exc, PublicationError) else (
                "Could not build the publication. Check selections, storage and renderer permissions.")
            if len(self.failed) >= 32:
                self.failed.pop(next(iter(self.failed)))
            self.failed[revision] = message[:240]
        finally:
            self.building = None

    def _archive(self, path, edition):
        raw = read_file(path / (edition["revision"] + ".zip"), limit=_MAX_OUTPUT)
        if sha(raw) != edition["sha256"]:
            raise PublicationError("The stored preview changed. Build again.")
        return raw

    def _publish(self, path, data):
        edition = self._edition(path, data["revision"])
        dest = edition["destination"]
        key = dest["id"]
        if data["confirm"] is not True or data["sha256"] != edition["sha256"]:
            raise PublicationError("Review and confirm the exact preview before publishing.")
        releases = _read(path / "releases.json", [])
        if data["previous"] != (releases[0]["id"] if releases else ""):
            raise PublicationError("A newer publication exists. Reload and review the release history.")
        raw = self._archive(path, edition)
        receipt = {"id": uuid4().hex, "revision": edition["revision"], "destination": key,
                   "sha256": edition["sha256"], "created": _now()}
        if key.startswith("gitlab:"):
            target = self._targets().get(key[7:])
            if not target or {**target.public(), "id": key} != dest:
                raise PublicationError("GitLab target unavailable or changed. Check login and rebuild.")
            try:
                receipt.update(target.publish(raw, edition["revision"]))
            except ValueError as exc:
                raise PublicationError(str(exc)) from None
        elif key == "local":
            receipt["url"] = "/sites/" + path.name + "/"
        elif key == "archive":
            receipt["url"] = f'/publishing/archive/{path.name}/{edition["revision"]}.zip'
        else:
            raise PublicationError("Invalid publishing destination.")
        _write(path / "releases.json", canonical([receipt] + releases))
        return receipt

    def asset(self, request):
        """Resolve only exact archive members. Never extract renderer output."""
        route = request.partition("?")[0]
        preview, download, live = _PREVIEW.fullmatch(route), _DOWNLOAD.fullmatch(route), _SITE.fullmatch(route)
        if preview or download:
            match = preview or download
            path = self._site(match[1])
            edition = self._edition(path, match[2])
            if download:
                return self._archive(path, edition), "application/zip", "download"
            name = preview[3]
        elif live:
            path = self._site(live[1])
            release = next((r for r in _read(path / "releases.json", []) if r["destination"] == "local"), None)
            if not release:
                raise KeyError
            edition = self._edition(path, release["revision"])
            if edition["destination"]["id"] != "local" or release["sha256"] != edition["sha256"]:
                raise KeyError
            name = live[2]
        else:
            raise KeyError
        if not name or name.endswith("/"):
            name += "index.html"
        if any(part in ("", ".", "..") for part in name.split("/")):
            raise KeyError
        kind = _TYPES[Path(name).suffix]
        with ZipFile(BytesIO(self._archive(path, edition))) as archive:
            raw = archive.read(name)
        if preview and kind == "text/html":
            raw = _preview(raw, edition["destination"]["base_path"], f"/publishing/preview/{path.name}/{preview[2]}")
        return raw, kind, "preview" if preview else "live"
