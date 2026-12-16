"""Resolve explicitly selected local dataset aliases before freezing a study."""

import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from researchflow.hashing import DIGEST, canonical, read_file, read_json
from .project import Project

SCHEMA = "trialweft.pins.v1"
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")


def _validate(aliases):
    if not isinstance(aliases, dict) or not 1 <= len(aliases) <= 512:
        raise ValueError("Specify 1–512 dataset aliases")
    seen = set()
    for name, value in aliases.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError("Use short alias names without the @ prefix or path separators")
        if name.lower() in seen:
            raise ValueError("Conflicting aliases differing only by case")
        seen.add(name.lower())
        if not isinstance(value, str) or not DIGEST.fullmatch(value):
            raise ValueError("Each alias requires a full lowercase dataset SHA-256 ID")
    return aliases


def _read(project, file):
    path = project.datasets._external(file)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Expected a regular, unlinked pins file")
    doc = read_json(read_file(path, limit=128 * 1024))
    if not isinstance(doc, dict) or set(doc) != {"schema_version", "aliases"} or doc["schema_version"] != SCHEMA:
        raise ValueError("Expected a trialweft.pins.v1 document")
    return _validate(doc["aliases"])


def _verify(project, values):
    for digest in sorted(set(values)):
        project.datasets.verify(digest)


def resolve(project: Project, inputs: dict, file: Path | None = None) -> dict:
    """Return a fresh role-to-ID map. No implicit discovery or alias chains."""
    if not isinstance(inputs, dict) or not inputs:
        raise ValueError("Supply input roles with explicit dataset IDs or @aliases")
    aliases = _read(project, file) if file is not None else {}
    resolved = {}
    for role, value in inputs.items():
        if not isinstance(role, str) or not role.strip() or not isinstance(value, str):
            raise ValueError("Expected string input roles and dataset IDs")
        if value.startswith("@"):
            if file is None:
                raise ValueError("Using an @alias requires an explicit --pins FILE")
            if value[1:] not in aliases:
                raise ValueError("Unknown dataset alias in the selected pins file")
            value = aliases[value[1:]]
        if not DIGEST.fullmatch(value):
            raise ValueError("Use a full lowercase dataset SHA-256 ID or an explicit @alias")
        resolved[role] = value
    _verify(project, resolved.values())
    return resolved


def check(project: Project, file: Path) -> dict:
    aliases = _read(project, file)
    _verify(project, aliases.values())
    return {"aliases": aliases, "verified": True}


def export(project: Project, file: Path, aliases: dict) -> dict:
    """Create a verified external mapping without replacing any existing file."""
    path = project.datasets._external(file)
    aliases = dict(_validate(aliases))
    _verify(project, aliases.values())
    with NamedTemporaryFile(dir=path.parent) as temporary:
        temporary.write(canonical({"schema_version": SCHEMA, "aliases": aliases}) + b"\n")
        temporary.flush()
        os.fsync(temporary.fileno())
        os.link(temporary.name, path)
    return {"aliases": aliases, "verified": True}


def register(commands):
    top = commands.add_parser("pins", help="Check or create an explicit local dataset alias file")
    actions = top.add_subparsers(dest="action", required=True)
    actions.add_parser("check", help="Verify all pinned datasets").add_argument("file", type=Path)
    save = actions.add_parser("export", help="Write a new pins file")
    save.add_argument("file", type=Path)
    save.add_argument("--pin", action="append", required=True, metavar="NAME=DATASET_ID")


def execute(args, project: Project) -> dict:
    if args.action == "check":
        return check(project, args.file)
    aliases = {}
    for item in args.pin:
        name, sep, value = item.partition("=")
        if not sep or name in aliases:
            raise ValueError("Use a unique NAME=DATASET_ID per --pin flag")
        aliases[name] = value
    return export(project, args.file, aliases)
