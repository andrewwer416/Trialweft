"""Local, immutable dataset versions in a private project directory (Linux).

Only file bytes and relative names are versioned. Empty directories, permission
bits and timestamps are not part of the dataset. Parents are explicit, so
independent updates to one dataset need not invent a linear revision history.
"""

import ctypes
import hashlib
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .hashing import DIGEST, SEGMENT, canonical, read_file, read_json, sha

_SCHEMA = "researchflow.local-dataset.v1"
_MAX_MANIFEST = 32 * 1024 * 1024
_CHUNK = 1024 * 1024


def _identity(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("Expected a full dataset SHA-256 identity")
    return value


def _name(value):
    if not isinstance(value, str) or not SEGMENT.fullmatch(value):
        raise ValueError("Invalid dataset name")


def _path(value):
    if (not isinstance(value, str) or not value.isprintable() or "\\" in value
            or any(not part or part.startswith(".") for part in value.split("/"))):
        raise ValueError("Dataset paths must be relative without hidden names or traversal")


def _validate(manifest):
    if (not isinstance(manifest, dict) or set(manifest) !=
            {"schema_version", "name", "parents", "message", "metadata", "files"}
            or manifest["schema_version"] != _SCHEMA
            or not isinstance(manifest["message"], str)
            or not isinstance(manifest["metadata"], dict)
            or not isinstance(manifest["parents"], list)
            or not isinstance(manifest["files"], list) or not manifest["files"]):
        raise ValueError("Invalid or empty dataset manifest")
    _name(manifest["name"])
    parents = [_identity(parent) for parent in manifest["parents"]]
    if len(set(parents)) != len(parents):
        raise ValueError("Duplicate dataset parent")
    seen = set()
    previous = ""
    for entry in manifest["files"]:
        if (not isinstance(entry, dict) or set(entry) != {"path", "sha256", "size"}
                or type(entry["size"]) is not int or entry["size"] < 0):
            raise ValueError("Invalid dataset file entry")
        _identity(entry["sha256"])
        _path(entry["path"])
        if entry["path"] <= previous:
            raise ValueError("Duplicate or unordered file paths")
        if any(str(parent) in seen for parent in Path(entry["path"]).parents):
            raise ValueError("Dataset path crosses a file")
        seen.add(entry["path"])
        previous = entry["path"]


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns)


@contextmanager
def _open(path: Path):
    """Open each component without following links, including during traversal."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _inventory(source: Path):
    files = {}

    def visit(path, relative):
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) and not stat.S_ISDIR(mode):
            raise ValueError("Expected regular files or directories without symlinks")
        with _open(path) as fd:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode):
                key = relative or path.name
                _path(key)
                files[key] = (path, _stamp(info))
            elif stat.S_ISDIR(info.st_mode):
                for child in os.listdir(fd):
                    _path(child)
                    visit(path / child, f"{relative}/{child}" if relative else child)
            else:
                raise ValueError("Dataset inputs must be regular files or directories")

    visit(source, "")
    if not files:
        raise ValueError("Cannot version an empty dataset")
    return files


def _transfer(path, target=None, expected=None):
    digest = hashlib.sha256()
    size = 0
    with _open(path) as fd:
        info = os.fstat(fd)
        before = _stamp(info)
        if not stat.S_ISREG(info.st_mode) or (expected is not None and before != expected):
            raise ValueError("Dataset file changed during capture")
        while chunk := os.read(fd, _CHUNK):
            digest.update(chunk)
            size += len(chunk)
            if size > info.st_size:
                raise ValueError("Dataset file grew during capture")
            if target is not None:
                target.write(chunk)
        if size != info.st_size or before != _stamp(os.fstat(fd)):
            raise ValueError("Dataset file changed during capture")
    return {"sha256": digest.hexdigest(), "size": size}


def _publish(temporary, destination: Path):
    """Publish complete bytes once. A concurrent winner must have identical bytes."""
    temporary.flush()
    os.fsync(temporary.fileno())
    try:
        os.link(temporary.name, destination)
    except FileExistsError:
        if _transfer(destination)["sha256"] != destination.name:
            raise ValueError("Existing dataset object failed SHA-256 verification")
    with _open(destination.parent) as directory:
        os.fsync(directory)


def _rename_new(source: str, destination: Path):
    # os.rename may silently replace another process's empty directory on Linux.
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError:
        raise ValueError("Atomic dataset restore requires Linux renameat2 support") from None
    at_fdcwd, noreplace = -100, 1
    if rename(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), noreplace):
        raise ValueError("Could not publish dataset into a new destination directory")


class Datasets:
    """Stream snapshots to a content-addressed store under a private metadata root."""

    def __init__(self, root: Path):
        if root.is_symlink() or not root.is_dir():
            raise ValueError("Expected an initialized project metadata directory")
        self._root = root.resolve()
        self._versions = self._root / "datasets" / "versions"
        self._objects = self._root / "datasets" / "objects"

    def _check(self, *, create=False):
        for path in (self._root / "datasets", self._versions, self._objects):
            if path.is_symlink():
                raise ValueError("Dataset store cannot contain symlinked directories")
            if create:
                path.mkdir(mode=0o700, exist_ok=True)

    def _external(self, path):
        path = Path(path).absolute()
        if any(part.is_symlink() for part in (*path.parents, path)):
            raise ValueError("Dataset paths cannot contain symlinks")
        path = path.resolve()
        if path.is_relative_to(self._root) or self._root.is_relative_to(path):
            raise ValueError("Dataset paths cannot overlap project metadata")
        return path

    def save(self, name: str, source: Path, *, message: str = "", parents: tuple[str, ...] = (),
             metadata: dict | None = None, expected_inventory=None) -> dict:
        """Save a file or tree. Repeating identical input and annotations reuses the ID."""
        _name(name)
        source = self._external(source)
        if not isinstance(parents, (list, tuple)) or not isinstance(message, str):
            raise ValueError("Expected a sequence of parent IDs and a text message")
        parents = [_identity(parent) for parent in parents]
        if len(set(parents)) != len(parents):
            raise ValueError("Duplicate dataset parent")
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict) or read_json(canonical(metadata)) != metadata:
            raise ValueError("Dataset metadata must be a JSON object")
        try:
            for parent in parents:
                self.get(parent)
            files = _inventory(source)
            if expected_inventory is not None and files != expected_inventory:
                raise ValueError("Dataset changed since inspection")
            self._check(create=True)
            entries = []
            for key, (path, stamp) in sorted(files.items()):
                with NamedTemporaryFile(dir=self._objects) as temporary:
                    content = _transfer(path, temporary, stamp)
                    _publish(temporary, self._objects / content["sha256"])
                entries.append({"path": key, **content})
            if _inventory(source) != files:
                raise ValueError("Dataset inventory changed during capture")
            manifest = {"schema_version": _SCHEMA, "name": name, "parents": parents,
                        "message": message, "metadata": metadata, "files": entries}
            _validate(manifest)
            data = canonical(manifest)
            if len(data) > _MAX_MANIFEST:
                raise ValueError("Dataset manifest exceeds 32 MiB")
            key = sha(data)
            with NamedTemporaryFile(dir=self._versions) as temporary:
                temporary.write(data)
                _publish(temporary, self._versions / key)
            return {"id": key, **read_json(data)}
        except OSError as exc:
            raise ValueError("Cannot capture dataset. Check file permissions, paths and symlinks") from exc

    def get(self, id: str) -> dict:
        """Validate a version's manifest without reading its data files."""
        self._check()
        try:
            data = read_file(self._versions / _identity(id), limit=_MAX_MANIFEST)
        except OSError as exc:
            raise ValueError("Unknown or inaccessible dataset version") from exc
        if sha(data) != id:
            raise ValueError("Dataset manifest failed SHA-256 verification")
        manifest = read_json(data)
        _validate(manifest)
        return {"id": id, **manifest}

    def list(self, name: str | None = None) -> list[dict]:
        """Return lightweight version descriptors in stable ID order."""
        if name is not None:
            _name(name)
        self._check()
        rows = []
        if self._versions.exists():
            for path in sorted(self._versions.iterdir()):
                if DIGEST.fullmatch(path.name):
                    manifest = self.get(path.name)
                    if name is None or manifest["name"] == name:
                        files = manifest.pop("files")
                        rows.append({**manifest, "file_count": len(files),
                                     "size": sum(item["size"] for item in files)})
        return rows

    def _materialize(self, id, directory=None):
        entries = self.get(id)["files"]
        try:
            for item in entries:
                blob = self._objects / item["sha256"]
                if directory is None:
                    content = _transfer(blob)
                else:
                    path = directory / item["path"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as target:
                        content = _transfer(blob, target)
                if {"path": item["path"], **content} != item:
                    raise ValueError("Dataset file failed SHA-256 or size verification")
        except OSError as exc:
            raise ValueError("Dataset object missing or file inaccessible") from exc
        return {"id": id, "verified": True, "file_count": len(entries),
                "size": sum(item["size"] for item in entries)}

    def verify(self, id: str) -> dict:
        """Check every stored file against this version's immutable manifest."""
        return self._materialize(id)

    def restore(self, id: str, dest: Path) -> dict:
        """Restore a complete verified copy to a new directory under an existing parent."""
        destination = self._external(dest)
        if destination.exists() or not destination.parent.is_dir():
            raise ValueError("Restore requires a new directory under an existing parent")
        with TemporaryDirectory(dir=destination.parent) as temporary:
            report = self._materialize(id, Path(temporary))
            _rename_new(temporary, destination)
        return {**report, "destination": str(destination)}

    def diff(self, left_id: str, right_id: str) -> dict:
        """Compare the recorded versions without needing the original data."""
        left, right = self.get(left_id), self.get(right_id)
        before, after = ({item["path"]: item["sha256"] for item in version["files"]}
                         for version in (left, right))
        return {"left": left_id, "right": right_id,
                "added": sorted(after.keys() - before.keys()),
                "removed": sorted(before.keys() - after.keys()),
                "changed": sorted(key for key in before.keys() & after.keys() if before[key] != after[key]),
                "metadata_changed": canonical(left["metadata"]) != canonical(right["metadata"])}
