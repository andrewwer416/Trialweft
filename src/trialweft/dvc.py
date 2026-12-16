"""Offline verification and capture of already materialized DVC 3 registry outputs."""

import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from researchflow.datasets import _inventory, _rename_new, _transfer
from researchflow.git import local_objects
from researchflow.hashing import read_file, sha

from .project import Project


_LIMIT = 4096
_REVISION = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_ALIAS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}")
# Deliberately accept only the literal one-output block written by DVC 3 add.
# No YAML constructors, indirection, commands, imports or external URLs.
_POINTER = re.compile(
    r"outs:\n- md5: (?P<digest>[0-9a-f]{32}(?:\.dir)?)\n"
    r"  size: (?P<size>0|[1-9][0-9]{0,19})\n"
    r"(?:  nfiles: (?P<count>[1-9][0-9]{0,9})\n)?"
    r"  hash: md5\n"
    r"  path: (?P<path>[a-zA-Z0-9_][a-zA-Z0-9_. -]{0,230})\n?"
)


def _pointer_path(value: str) -> Path:
    if (not isinstance(value, str) or len(value) > 1024 or not value.endswith(".dvc")
            or not all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_. -]{0,234}", s)
                       and s == s.strip() for s in value.split("/"))):
        raise ValueError("Expected a relative registry path to a .dvc pointer without hidden entries")
    return Path(value)


def _metadata(alias: str, rev: str, pointer: str, data: bytes) -> dict:
    relative = _pointer_path(pointer)
    if not isinstance(alias, str) or not _ALIAS.fullmatch(alias):
        raise ValueError("Use a short registry alias, without credentials or URLs")
    if not isinstance(rev, str) or not _REVISION.fullmatch(rev):
        raise ValueError("Supply a full, lowercase Git registry commit ID")
    if len(data) > _LIMIT:
        raise ValueError("Pointer exceeds 4 KiB")
    text = data.decode("ascii")
    match = _POINTER.fullmatch(text.replace("\r\n", "\n"))
    if not match or relative.stem != match["path"] or match["path"].endswith(" "):
        raise ValueError("Expected a simple DVC 3 add pointer naming its sibling output with hash: md5")
    directory = match["digest"].endswith(".dir")
    if directory != bool(match["count"]):
        raise ValueError("DVC directory hashes require an explicit file count")
    return {"schema_version": "trialweft.dvc.v1", "registry_alias": alias, "registry_commit": rev,
            "pointer": pointer, "pointer_sha256": sha(data), "pointer_text": text,
            "path": str(relative.with_suffix("")), "type": "directory" if directory else "file",
            "hash": "md5", "md5": match["digest"], "size": int(match["size"]),
            "nfiles": int(match["count"] or 1)}


def _pinned(registry: Path, alias: str, rev: str, pointer: str) -> dict:
    relative = _pointer_path(pointer)
    if not isinstance(rev, str) or not _REVISION.fullmatch(rev):
        raise ValueError("Supply a full, lowercase Git registry commit ID")
    path = registry / relative
    if (registry / ".git").is_symlink() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Registry and pointer paths cannot involve symlinks")

    def git(*args):
        return local_objects(registry, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                             *args, limit=_LIMIT)

    if git("rev-parse", "--is-inside-work-tree", "--show-prefix", "--verify", "HEAD") != (
            f"true\n\n{rev}\n".encode()):
        raise ValueError("Use the registry worktree root checked out at the exact requested commit")
    listing = git("ls-tree", "-z", rev, "--", pointer)
    entry = re.fullmatch(rb"100(?:644|755) blob ([0-9a-f]+)\t" + re.escape(pointer.encode()) + rb"\x00", listing)
    if not entry or len(entry[1]) != len(rev):
        raise ValueError("Pointer must be a regular Git blob at the requested commit")
    data = git("cat-file", "blob", entry[1].decode())
    if read_file(path, _LIMIT) != data:
        raise ValueError("Worktree pointer differs from the pinned Git blob")
    return _metadata(alias, rev, pointer, data)


class _MD5Copy:
    """Compute DVC's compatibility checksum while streaming the exact same bytes."""

    def __init__(self, target=None):
        self.checksum = hashlib.md5(usedforsecurity=False)
        self.target = target

    def write(self, chunk):
        self.checksum.update(chunk)
        if self.target is not None:
            self.target.write(chunk)


def _verify_output(source: Path, pointer: dict, snapshot: Path | None = None):
    directory = pointer["type"] == "directory"
    if source.is_symlink() or source.is_dir() != directory:
        raise ValueError("Output type differs from the DVC pointer or is a symlink")
    files = _inventory(source)
    if len(files) != pointer["nfiles"] or sum(stamp[2] for _, stamp in files.values()) != pointer["size"]:
        raise ValueError("Materialized size or file count differs from the DVC pointer")
    entries = []
    for relative, (path, stamp) in sorted(files.items()):
        if snapshot is None:
            sink = _MD5Copy()
            _transfer(path, sink, stamp)
        else:
            target = snapshot / relative if directory else snapshot
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                sink = _MD5Copy(output)
                _transfer(path, sink, stamp)
        entries.append({"md5": sink.checksum.hexdigest(), "relpath": relative})
    if directory:
        # DVC-data 3 uses path order, default JSON separators and ASCII escaping.
        data = json.dumps(entries, sort_keys=True).encode()
        digest = hashlib.md5(data, usedforsecurity=False).hexdigest() + ".dir"
    else:
        digest = entries[0]["md5"]
    if digest != pointer["md5"]:
        raise ValueError("Materialized output failed DVC checksum verification")
    if files != _inventory(source):
        raise ValueError("Output changed during DVC verification")


def _capture(project, registry, alias, rev, pointer, stage=None):
    registry = Path(registry).absolute()
    metadata = _pinned(registry, alias, rev, pointer)
    source = project.datasets._external(registry / metadata["path"])
    _verify_output(source, metadata, stage / source.name if stage is not None else None)
    if metadata != _pinned(registry, alias, rev, pointer):
        raise ValueError("Registry changed during DVC verification")
    return metadata


def check(project: Project, registry: Path, *, alias: str, rev: str, pointer: str) -> dict:
    """Read the exact committed pointer and compare its pre-materialized output."""
    return {**_capture(project, registry, alias, rev, pointer), "verified": True}


def attach(project: Project, name: str, registry: Path, *, alias: str, rev: str, pointer: str,
           parents: tuple[str, ...] = (), message: str = "") -> dict:
    """Capture a verified output from a private staging copy, never a second source read."""
    with TemporaryDirectory() as scratch:
        stage = Path(scratch)
        metadata = _capture(project, registry, alias, rev, pointer, stage)
        return project.datasets.save(name, stage / Path(metadata["path"]).name, parents=parents,
                                     message=message, metadata={"dvc": metadata})


def recover(project: Project, dataset_id: str, destination: Path) -> dict:
    """Reconstruct the exact .dvc pointer and its output under a new directory."""
    manifest = project.datasets.get(dataset_id)
    data = manifest["metadata"].get("dvc")
    try:
        pointer_bytes = data["pointer_text"].encode("ascii")
        expected = _metadata(data["registry_alias"], data["registry_commit"], data["pointer"], pointer_bytes)
    except (KeyError, AttributeError, TypeError, UnicodeError) as exc:
        raise ValueError("Expected a dataset captured by dvc attach") from exc
    if data != expected:
        raise ValueError("Dataset DVC metadata disagrees with the retained pointer")
    dest = project.datasets._external(destination)
    if dest.exists() or not dest.parent.is_dir():
        raise ValueError("Recovery requires a new directory under an existing parent")
    with TemporaryDirectory(dir=dest.parent) as temporary:
        stage = Path(temporary) / "registry"
        output = stage / data["path"]
        output.parent.mkdir(mode=0o700, parents=True)
        restored = Path(temporary) / "snapshot"
        project.datasets.restore(dataset_id, restored)
        if data["type"] == "file":
            if len(manifest["files"]) != 1 or manifest["files"][0]["path"] != output.name:
                raise ValueError("Dataset file does not match the DVC output")
            restored = restored / output.name
        os.rename(restored, output)
        _verify_output(output, expected)
        (stage / data["pointer"]).write_bytes(pointer_bytes)
        _rename_new(stage, dest)
    return {"id": dataset_id, "destination": str(dest), "verified": True,
            "pointer": data["pointer"], "path": data["path"], "md5": data["md5"]}


def register(commands):
    top = commands.add_parser("dvc", help="Check and import materialized DVC 3 registry data offline")
    actions = top.add_subparsers(dest="action", required=True)
    check_cmd = actions.add_parser("check", help="Verify the pointer and output without saving a version")
    save = actions.add_parser("attach", help="Verify a local output and capture an immutable dataset")
    save.add_argument("name")
    save.add_argument("--parent", action="append", default=[], metavar="ID")
    save.add_argument("--message", "-m", default="")
    for command in (check_cmd, save):
        command.add_argument("--registry", type=Path, required=True, help="Local Git registry worktree root")
        command.add_argument("--alias", required=True, help="Credential-free registry identifier")
        command.add_argument("--rev", required=True, help="Exact full commit ID matching registry HEAD")
        command.add_argument("--pointer", required=True, help="Registry-relative .dvc path")
    restore = actions.add_parser("recover", help="Restore an attached pointer and output offline")
    restore.add_argument("id")
    restore.add_argument("destination", type=Path)


def execute(args, project: Project) -> dict:
    if args.action == "recover":
        return recover(project, args.id, args.destination)
    if args.action == "check":
        return check(project, args.registry, alias=args.alias, rev=args.rev, pointer=args.pointer)
    return attach(project, args.name, args.registry, alias=args.alias, rev=args.rev,
                  pointer=args.pointer, parents=tuple(args.parent), message=args.message)
