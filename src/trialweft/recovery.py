"""Operator-selected, read-only recovery inputs and private workspace reviews."""

from base64 import b64encode
from hashlib import sha256
from importlib.resources import files
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from researchflow.hashing import canonical, sha

from . import legacy, legacy_intake
from .handoff import handoff
from .project import Project, _name

_ID = re.compile("[a-f0-9]{32}")
_SESSION = "trialweft.recovery.v1"


class RecoveryError(ValueError):
    """An actionable error safe to send to the browser."""


def _require(valid, message):
    if not valid:
        raise RecoveryError(message)


def _asset(name):
    return files("trialweft").joinpath(name).read_text(encoding="utf-8")


def _inspect(alias, root):
    if os.path.lexists(root / "collection.json") and os.path.lexists(root / "objects"):
        _require((root / "collection.json").lstat().st_nlink == 1, "Use a standalone collection inventory.")
        doc, digest = legacy._read(root / "collection.json", legacy.BUNDLE)
        entries = [f for source in doc["sources"].values() for f in source["files"]]
        return {"source": alias, "kind": "collection", "key": digest, "path": "Entire collection",
                "bytes": sum(f["size"] or 0 for f in entries), "count": len(entries)}
    return None


def _survey(sources):
    rows, skipped = [], {}
    for alias, root in sources.items():
        bundle = _inspect(alias, root)
        if bundle:
            rows.append(bundle)
            continue
        found, _, skipped[alias] = legacy_intake.scan(root)
        for item in found:
            if "excluded" not in item:
                rows.append({"source": alias, "key": sha(canonical([alias, item])), "count": 1,
                             "path": item["path"], "kind": item["kind"], "bytes": item["bytes"]})
        _require(len(rows) <= 50000, "Scan fewer folders together or use legacy survey for large inventories.")
    result = {"rows": rows, "skipped": skipped}
    _require(len(canonical(result)) <= legacy.MAX_JSON, "Scan a smaller group of folders.")
    return result


class Recovery:
    def __init__(self, workspace, parent):
        self.workspace = workspace
        self.store = workspace.root / ".recovery"
        self.parent = Path(parent) if parent else None
        script = _asset("recovery.js")
        self.page = (_asset("recovery.html").replace("/*STYLE*/", _asset("report.css")).replace("/*SCRIPT*/", script)).encode()
        self.digest = b64encode(sha256(script.encode()).digest()).decode()

    def _sources(self):
        if not self.parent:
            return {}
        parent = legacy._path(self.parent)
        _require(not self.workspace.root.is_relative_to(parent) and not parent.is_relative_to(self.workspace.root),
                 "Keep recovery inputs separate from the workspace.")
        return legacy_intake.roots(parent, limit=2000)

    def _session(self, key):
        _require(isinstance(key, str) and _ID.fullmatch(key), "Unknown review.")
        root = legacy._path(self.store / key)
        manifest, _ = legacy._read(root / "session.json", _SESSION)
        _require(_ID.fullmatch(manifest["project"]), "Invalid project identifier.")
        return root, manifest

    def _state(self):
        sessions = []
        if legacy._path(self.store).is_dir():
            for path in self.store.iterdir():
                if not _ID.fullmatch(path.name):
                    continue
                try:
                    root, doc = self._session(path.name)
                    project = self.workspace.root / doc["project"]
                    sessions.append({"id": path.name, "name": doc["name"], "files": doc["files"],
                                     "observations": doc["observations"], "time": root.stat().st_mtime,
                                     "saved": (root / "decisions.json").is_file(),
                                     "project": doc["project"] if project.is_dir() else ""})
                except (OSError, ValueError, TypeError, KeyError):
                    continue
        sources, warning = {}, ""
        try:
            sources = {alias: root.name for alias, root in self._sources().items()}
        except (ValueError, OSError):
            warning = "Check TRIALWEFT_RECOVERY permissions and mount up to 2,000 separate folders outside the workspace."
        return {"sources": sources, "warning": warning, "sessions": sorted(sessions, key=lambda s: -s["time"])}

    def _prepare(self, sources, data):
        keys = data["selected"]
        _require(isinstance(keys, list) and 1 <= len(keys) <= legacy.MAX_FILES and len(set(keys)) == len(keys),
                 "Choose up to 512 distinct items. Include each collection only once.")
        selected = set(keys)
        raw, bundles, pins, folders = {}, [], [], {}
        count = 0
        for item in _survey(sources)["rows"]:
            if item["key"] not in selected:
                continue
            selected.remove(item["key"])
            count += item["count"]
            alias = item["source"]
            if item["kind"] == "collection":
                bundles.append(sources[alias])
                pins.append(item["key"])
                folders[item["key"]] = sources[alias].name
            else:
                raw.setdefault(alias, {"path": str(sources[alias]), "files": []})["files"].append(item["path"])
        _require(not selected, "Selected files changed or disappeared. Scan the folders again.")
        _require(count <= legacy.MAX_FILES, "Choose up to 512 paths including all collection entries.")
        key = uuid4().hex
        name = _name(data["name"])
        legacy._path(self.store).mkdir(mode=0o700, exist_ok=True)
        with legacy._stage(self.store / key) as stage:
            if raw:
                catalog = stage / "sources.json"
                legacy._write(catalog, {"schema_version": legacy.SOURCES, "sources": raw})
                capture = stage / "capture"
                receipt = legacy.collect(catalog, capture, git=False)
                bundles.append(capture)
                pins.append(receipt["sha256"])
            try:
                result = legacy.combine(bundles, stage / "review", expected=pins, trace=data.get("trace") is True)
            except ValueError as exc:
                if str(exc).startswith(("Review at most", "Duplicate collection", "Choose 1–64", "Review aliases")):
                    raise RecoveryError(str(exc)) from None
                raise RecoveryError("Check each collection with legacy verify. Try fewer files or smaller exports.") from None
            if data.get("prior"):
                from .legacy_revisit import revisit
                previous, doc = self._session(data["prior"])
                changes = revisit(previous / "review", previous / "decisions.json", stage / "review",
                                  stage / "decisions.json", prior=doc["sha256"], expected=result["sha256"])
                legacy._write(stage / "changes.json", {"schema_version": "trialweft.changes.v1", **changes})
            legacy._write(stage / "session.json", {"schema_version": _SESSION, "name": name,
                          "project": key, "files": count, "observations": result["observations"],
                          "folders": folders, "sha256": result["sha256"]})
        return {"url": "/recovery/" + key}

    @staticmethod
    def _draft(root, report, digest):
        path = root / "decisions.json"
        if path.exists():
            return legacy._read(path, legacy.DECISIONS)
        return legacy._template(report, digest), ""

    def review(self, key):
        from .legacy_view import render, script_hash
        root, doc = self._session(key)
        report, digest = legacy._read(root / "review/review.json", legacy.REVIEW, doc["sha256"])
        choices, revision = self._draft(root, report, digest)
        completed = (self.workspace.root / doc["project"]).is_dir()
        state = {"id": key, "name": doc["name"], "revision": revision, "folders": doc.get("folders", {}),
                 "project": doc["project"] if completed else ""}
        if (root / "changes.json").exists():
            state["changes"], _ = legacy._read(root / "changes.json", "trialweft.changes.v1")
        return render(report, choices, managed=state), script_hash(True)

    def summary(self, key):
        from .legacy_summary import render
        root, doc = self._session(key)
        report, digest = legacy._read(root / "review/review.json", legacy.REVIEW, doc["sha256"])
        receipt, _ = legacy._read(root / "converted/migration.json", "trialweft.migration.v1")
        choices, _ = legacy._read(root / "decisions.json", legacy.DECISIONS, receipt["assignments_sha256"])
        groups, _ = legacy._allocate(report, choices, digest)
        return render(receipt, groups, workspace=True)

    def _bundles(self, root, doc, report, choices):
        requested = {report["collections"][f["source"]] for f in choices["files"] if f.get("version")}
        archives = []
        mounted = None
        for digest in requested:
            if digest in doc["folders"]:
                if mounted is None:
                    mounted = {p.name: p for p in self._sources().values()}
                path = mounted.get(doc["folders"][digest])
                _require(path is not None, "Remount the original collection to copy its selected inputs.")
            else:
                path = root / "capture"
            legacy._read(path / "collection.json", legacy.BUNDLE, digest)
            archives.append(path)
        return archives

    def _record(self, data, finish):
        root, doc = self._session(data["id"])
        report, digest = legacy._read(root / "review/review.json", legacy.REVIEW, doc["sha256"])
        current, revision = self._draft(root, report, digest)
        choices = data["choices"]
        target = self.workspace.root / doc["project"]
        if target.exists():
            _require(finish and current == choices, "This project already exists. Download your edits or reload.")
            return {"project": doc["project"]}
        _require(data["revision"] == revision or choices == current, "Draft changed in another tab. Download your choices before reloading.")
        _require(choices["schema_version"] == legacy.DECISIONS, "Use assignments from this review.")
        _require([row["id"] for row in choices["files"]] == [row["id"] for row in report["files"]],
                 "Use the original order of files in this review.")
        try:
            legacy._allocate(report, choices, digest, allow_empty=not finish)
        except ValueError as exc:
            if str(exc).startswith(("Choose a short, safe", "Assign a trajectory", "Assign both ends", "Clear row edits")):
                raise RecoveryError(str(exc)) from None
            raise RecoveryError("Check trajectories, notes and overrides. Assign at least one captured item before creating a project."
                                if finish else "Check the review, trajectory names, overrides and notes.") from exc
        converted = root / "converted"
        destination = root / "decisions.json"
        _require(not converted.exists() or choices == current, "Retry project creation with the saved decisions.")
        with TemporaryDirectory(dir=root) as tmp:
            staging = Path(tmp) / "decisions.json"
            revision = legacy._write(staging, choices)
            os.replace(staging, destination)
        if not finish:
            return {"revision": revision}
        # A stable destination lets an interrupted handoff resume without creating a second project.
        if not converted.exists():
            try:
                legacy.apply(root / "review", destination, converted, expected=digest, project_name=doc["name"],
                             collections=self._bundles(root, doc, report, choices))
            except ValueError as exc:
                if str(exc).startswith(("Use one source", "Use at most 64 input", "Input object changed")):
                    raise RecoveryError(str(exc)) from None
                raise
        receipt, _ = legacy._read(converted / "migration.json", "trialweft.migration.v1")
        _require(receipt["assignments_sha256"] == revision and receipt["review_sha256"] == digest,
                 "Conversion differs from this review.")
        handoff(Project(converted / "project"), target)
        return {"project": doc["project"]}

    def dispatch(self, action, data):
        if action == "state":
            return self._state()
        if action in ("save", "finish"):
            return self._record(data, action == "finish")
        aliases = data["sources"]
        available = self._sources()
        _require(isinstance(aliases, list) and 1 <= len(aliases) <= 64 and set(aliases) <= available.keys(),
                 "Choose available source folders and scan again.")
        sources = {a: available[a] for a in sorted(set(aliases))}
        return _survey(sources) if action == "scan" else self._prepare(sources, data)
