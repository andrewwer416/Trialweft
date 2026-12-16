"""A server-owned directory of independent Trialweft projects."""

import os
from pathlib import Path
import re
import shutil
import stat
import struct
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from researchflow.datasets import _rename_new
from researchflow.hashing import DIGEST

from .archive import _RECORD
from .handoff import handoff
from .project import Project

MAX_UPLOAD = 128 * 1024 * 1024
_MAX_EXPANDED = 256 * 1024 * 1024
_MAX_ENTRIES = 8192
_ID = re.compile(r"[0-9a-f]{32}")


class _ZipReader:
    """Bound the ZIP directory allocation before ZipFile builds its entry list."""

    def __init__(self, stream):
        self.seek = stream.seek
        self.seekable = stream.seekable
        self.tell = stream.tell
        self._read = stream.read
        self.seek(0, 2)
        if not 0 < self.tell() <= MAX_UPLOAD:
            raise ValueError("Choose a nonempty ZIP of at most 128 MiB")
        self.seek(0)

    def read(self, size=-1):
        # ZipFile reads the entire central directory at once. Member data is streamed.
        limit = 2 * 1024 * 1024
        data = self._read(limit + 1 if size < 0 else min(size, limit + 1))
        if len(data) > limit:
            raise ValueError("ZIP directory exceeds 2 MiB")
        return data


def _records(archive):
    entries = archive.infolist()
    if len(entries) > _MAX_ENTRIES or sum(e.file_size for e in entries) > _MAX_EXPANDED:
        raise ValueError("ZIP exceeds 8,192 entries or 256 MiB expanded")
    seen = set()
    prefix = None
    records = {}
    for entry in entries:
        name = entry.filename.removesuffix("/")
        parts = name.split("/")
        if (name.casefold() in seen or len(name) > 512 or not name.isprintable()
                or entry.orig_filename != entry.filename or "\\" in name or ":" in name
                or any(part in ("", ".", "..") for part in parts)):
            raise ValueError("ZIP contains duplicate or unsafe names")
        seen.add(name.casefold())
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if (kind not in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG)
                or entry.flag_bits & 1 or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
            raise ValueError("ZIP must contain regular, unencrypted files using store or deflate")
        if ".trialweft" not in parts:
            continue
        index = parts.index(".trialweft")
        if (index > 1 or parts.count(".trialweft") != 1
                or prefix is not None and prefix != parts[:index]):
            raise ValueError("Place one .trialweft directory at the ZIP root or one folder below")
        prefix = parts[:index]
        if entry.is_dir():
            continue
        relative = "/".join(parts[index + 1:])
        if relative in ("project.json", ".gitignore") or _RECORD.fullmatch(relative):
            records[relative] = entry
        elif relative != "decisions/.lock" and relative.startswith(("datasets/", "experiments/", "decisions/")):
            raise ValueError("Unexpected record path. ZIP a clean Trialweft handoff instead")
    if not {"project.json", ".gitignore"} <= records.keys():
        raise ValueError("ZIP a Trialweft handoff including .trialweft/project.json and .trialweft/.gitignore")
    return records


def _unpack(stream, path):
    # No archive-supplied folder names, permissions or unrelated files are restored.
    with ZipFile(_ZipReader(stream)) as archive:
        for relative, entry in _records(archive).items():
            dest = path / ".trialweft" / relative
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with archive.open(entry) as source, dest.open("xb") as out:
                shutil.copyfileobj(source, out, length=256 * 1024)
                if out.tell() != entry.file_size:
                    raise ValueError("Incomplete ZIP entry")


class Workspace:
    """Only generated IDs select directories. Project titles are display data."""

    def __init__(self, root: Path, *, allow_read_only=False):
        root = Path(root).absolute()
        if any(p.is_symlink() for p in (root, *root.parents)):
            raise ValueError("Choose a workspace without symbolic links")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root = root.resolve()
        if not allow_read_only and not self.writable:
            raise ValueError("Workspace needs read and write access for the current user")

    @property
    def writable(self):
        return os.access(self.root, os.R_OK | os.W_OK | os.X_OK)

    def get(self, identity: str) -> Project:
        if not isinstance(identity, str) or not _ID.fullmatch(identity):
            raise KeyError(identity)
        path = self.root / identity
        if path.is_symlink() or not path.is_dir():
            raise KeyError(identity)
        return Project(path)

    def list(self) -> list[tuple[str, str]]:
        projects = []
        for path in self.root.iterdir():
            try:
                projects.append((path.name, self.get(path.name).name))
            except (KeyError, ValueError, OSError, RecursionError):
                # A damaged project must not prevent switching to an intact one.
                continue
        return sorted(projects, key=lambda item: (item[1].casefold(), item[0]))

    def _publish(self, source: Path) -> str:
        identity = uuid4().hex
        _rename_new(source, self.root / identity)
        return identity

    def create(self, name: str) -> str:
        if not isinstance(name, str):
            raise ValueError("Provide a project name")
        with TemporaryDirectory(dir=self.root) as stage:
            Project.init(stage, name=name)
            return self._publish(Path(stage))

    def import_project(self, project: Project, expected: str | None = None) -> str:
        from .report import render

        if expected is not None and (not isinstance(expected, str) or not DIGEST.fullmatch(expected)):
            raise ValueError("Supply a full lowercase handoff SHA-256 digest")
        with TemporaryDirectory(dir=self.root) as stage:
            target = Path(stage) / "copy"
            # handoff rechecks the source and verifies the copy before returning.
            receipt = handoff(project, target)
            if expected is not None and receipt["sha256"] != expected:
                raise ValueError("Project inventory differs from the handoff receipt")
            try:
                render(Project(target))
            except (ValueError, OSError, KeyError, TypeError, ArithmeticError,
                    AttributeError, IndexError, RecursionError) as exc:
                raise ValueError("Imported project cannot be displayed") from exc
            return self._publish(target)

    def import_zip(self, stream, expected: str | None = None) -> str:
        try:
            with TemporaryDirectory(dir=self.root) as stage:
                _unpack(stream, Path(stage))
                return self.import_project(Project(stage), expected)
        except (BadZipFile, EOFError, struct.error, zlib.error, RuntimeError, OSError,
                KeyError, TypeError, AttributeError, IndexError, OverflowError) as exc:
            raise ValueError("Cannot read project ZIP. Check the handoff and available space") from exc
