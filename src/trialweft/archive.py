"""Portable, deduplicated snapshots of local Trialweft projects in one trust domain."""

import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory

from researchflow.datasets import _rename_new, _stamp, _transfer
from researchflow.hashing import DIGEST, canonical, read_file, read_json, sha

from .handoff import _check_stable, _scan, verify as verify_handoff
from .knowledge import ALIAS, CATALOG, _selection
from .project import Project


_SCHEMA = "trialweft.archive.v1"
_LIMIT = 64 * 1024 * 1024
_RECORD = re.compile(
    r"(?:datasets/(?:objects|versions)|experiments/(?:plans|runs|outcomes/[0-9a-f]{64})"
    r"|decisions)/([0-9a-f]{64})"
)


def _path(value):
    path = Path(value).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Archive paths cannot contain symlinks")
    return path.resolve()


def _destination(value, sources):
    dest = _path(value)
    if dest.exists() or not dest.parent.is_dir() or any(dest.is_relative_to(root) for root in sources):
        raise ValueError("Choose a new directory under an existing parent, outside all sources")
    return dest


def _regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Archive inputs must be single-link regular files")
    return _stamp(info)


def _projects(catalog, only):
    path = _path(catalog)
    spec = read_json(read_file(path))
    if (not isinstance(spec, dict) or spec.get("schema_version") != CATALOG
            or spec.keys() - {"schema_version", "projects", "concepts", "links"}
            or not isinstance(spec.get("projects"), dict) or not 1 <= len(spec["projects"]) <= 64
            or not all(ALIAS.fullmatch(a) for a in spec["projects"])):
        raise ValueError("Use a trialweft.catalog.v1 file with 1–64 project aliases")
    sources = {}
    for alias in _selection(only, spec["projects"]):
        entry = spec["projects"][alias]
        if not isinstance(entry, dict) or entry.get("type", "trialweft") != "trialweft":
            raise ValueError("Only local Trialweft projects can be archived. Select them with --only")
        if (entry.keys() - {"type", "path", "documents", "artifact_text"}
                or not isinstance(entry.get("path"), str) or not entry["path"].strip()):
            raise ValueError("Expected an explicit local project path")
        sources[alias] = _path(path.parent / entry["path"])
    if len(set(sources.values())) != len(sources):
        raise ValueError("Choose distinct local projects")
    return sources


def _copy(source, dest, digest, stamp):
    if _regular(source) != stamp:
        raise ValueError("Source changed during copy")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with dest.open("xb") as out:
        result = _transfer(source, out, expected=stamp)
        if result["sha256"] != digest:
            raise ValueError("Copied content failed SHA-256 verification")
        out.flush()
        os.fsync(out.fileno())


def _index(manifest):
    """Only fixed handoff paths can be restored. No user-selected path is extracted."""
    if (not isinstance(manifest, dict) or set(manifest) != {"schema_version", "projects"}
            or manifest["schema_version"] != _SCHEMA or not isinstance(manifest["projects"], dict)
            or not 1 <= len(manifest["projects"]) <= 64):
        raise ValueError("Unsupported archive manifest")
    sizes = {}
    for alias, entry in manifest["projects"].items():
        if (not ALIAS.fullmatch(alias) or not isinstance(entry, dict) or set(entry) != {"sha256", "files"}
                or not isinstance(entry["files"], list)):
            raise ValueError("Invalid archive project")
        files = entry["files"]
        if sha(canonical({"schema_version": "trialweft.handoff.v1", "files": files})) != entry["sha256"]:
            raise ValueError("Archived handoff inventory digest mismatch")
        previous = ""
        headers = {".gitignore", "project.json"}
        for row in files:
            if (not isinstance(row, dict) or set(row) != {"path", "sha256", "size"}
                    or not isinstance(row["path"], str) or row["path"] <= previous
                    or not isinstance(row["sha256"], str) or not DIGEST.fullmatch(row["sha256"])
                    or type(row["size"]) is not int or row["size"] < 0):
                raise ValueError("Invalid or unordered archive inventory")
            previous = row["path"]
            digest = row["sha256"]
            if previous in headers:
                headers.remove(previous)
            else:
                match = _RECORD.fullmatch(previous)
                if not match or match[1] != digest:
                    raise ValueError("Unexpected record path or content identity")
            if sizes.setdefault(digest, row["size"]) != row["size"]:
                raise ValueError("Conflicting sizes for an archived object")
        if headers:
            raise ValueError("Incomplete project header")
    return sizes


def _inspect(root, digest):
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("Supply the original full archive SHA-256 digest")
    directory = root / "objects"
    path = root / "manifest.json"
    if not stat.S_ISDIR(directory.lstat().st_mode) or set(root.iterdir()) != {directory, path}:
        raise ValueError("Unexpected archive layout")
    stamp = _regular(path)
    data = read_file(path, limit=_LIMIT)
    if sha(data) != digest:
        raise ValueError("Archive digest differs from the expected receipt")
    manifest = read_json(data)
    if canonical(manifest) != data:
        raise ValueError("Noncanonical archive manifest")
    sizes = _index(manifest)
    stamps = {}
    for blob in directory.iterdir():
        if blob.name not in sizes:
            raise ValueError("Unexpected object in archive")
        info = _regular(blob)
        if info[2] != sizes[blob.name] or _transfer(blob, expected=info)["sha256"] != blob.name:
            raise ValueError("Archived object failed size or SHA-256 verification")
        stamps[blob.name] = info
    if stamps.keys() != sizes.keys():
        raise ValueError("Missing archived object")
    if (stamp != _regular(path) or set(root.iterdir()) != {directory, path}
            or {p.name: _regular(p) for p in directory.iterdir()} != stamps):
        raise ValueError("Archive changed during verification")
    projects = manifest["projects"]
    total = sum(row["size"] for item in projects.values() for row in item["files"])
    stored = sum(sizes.values())
    receipt = {"sha256": digest, "verified": True,
               "projects": {a: entry["sha256"] for a, entry in projects.items()},
               "files": sum(len(p["files"]) for p in projects.values()), "objects": len(sizes),
               "logical_bytes": total, "stored_bytes": stored, "saved_bytes": total - stored}
    return receipt, projects, stamps


def create(catalog: Path, destination: Path, *, only=None) -> dict:
    """Verify selected complete handoffs and publish a new private snapshot."""
    sources = _projects(catalog, only)
    dest = _destination(destination, sources.values())
    snapshots = []
    projects = {}
    with TemporaryDirectory(dir=dest.parent) as temporary:
        stage = Path(temporary)
        for alias, path in sources.items():
            project = Project(path)
            receipt, files, counts = _scan(project)
            if counts["unfinished"]:
                raise ValueError(f"Project {alias} has unfinished runs")
            snapshots.append((project, files, counts))
            inventory = []
            for relative, (digest, stamp) in sorted(files.items()):
                source = project.root / relative
                blob = stage / "objects" / digest
                if _regular(source) != stamp:
                    raise ValueError("Project changed during archiving")
                if not blob.exists():
                    _copy(source, blob, digest, stamp)
                inventory.append({"path": relative, "sha256": digest, "size": stamp[2]})
            projects[alias] = {"sha256": receipt["sha256"], "files": inventory}
        data = canonical({"schema_version": _SCHEMA, "projects": projects})
        if len(data) > _LIMIT:
            raise ValueError("Archive manifest exceeds 64 MiB. Select fewer projects")
        with (stage / "manifest.json").open("xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        result = verify(stage, sha(data))
        for snapshot in snapshots:
            _check_stable(*snapshot)
        _rename_new(temporary, dest)
    return result


def verify(directory: Path, digest: str) -> dict:
    """Check the independent manifest digest, all handoff inventories and every blob."""
    return _inspect(_path(directory), digest)[0]


def restore(directory: Path, digest: str, alias: str, destination: Path) -> dict:
    """Restore one independent project and validate it using the normal handoff reader."""
    root = _path(directory)
    dest = _destination(destination, [root])
    _, projects, stamps = _inspect(root, digest)
    if alias not in projects:
        raise ValueError("Unknown archive project alias")
    entry = projects[alias]
    with TemporaryDirectory(dir=dest.parent) as temporary:
        stage = Path(temporary) / ".trialweft"
        for row in entry["files"]:
            key = row["sha256"]
            _copy(root / "objects" / key, stage / row["path"], key, stamps[key])
        result = verify_handoff(Project(temporary), entry["sha256"])
        if result["unfinished"]:
            raise ValueError("Cannot restore a project with unfinished runs")
        _rename_new(temporary, dest)
    return {**result, "alias": alias, "archive_sha256": digest}


def register(commands):
    top = commands.add_parser("archive", help="Consolidate verified local projects into an offline archive")
    actions = top.add_subparsers(dest="action", required=True)
    pack = actions.add_parser("create", help="Archive selected local projects in a new directory")
    pack.add_argument("catalog", type=Path)
    pack.add_argument("destination", type=Path)
    pack.add_argument("--only", action="extend", nargs="+", metavar="ALIAS")
    check = actions.add_parser("verify", help="Recheck an archive using the original digest")
    unpack = actions.add_parser("restore", help="Recover one project into a new directory")
    for command in (check, unpack):
        command.add_argument("directory", type=Path)
        command.add_argument("digest", help="Full SHA-256 from archive creation")
    unpack.add_argument("alias")
    unpack.add_argument("destination", type=Path)


def execute(args) -> dict:
    if args.action == "create":
        return create(args.catalog, args.destination, only=args.only)
    if args.action == "verify":
        return verify(args.directory, args.digest)
    return restore(args.directory, args.digest, args.alias, args.destination)
