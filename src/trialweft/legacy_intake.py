"""Plan one reviewable catalog across independent source folders, using metadata only."""

from collections import Counter
from fnmatch import fnmatchcase
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex

from researchflow.datasets import _open
from .knowledge import ALIAS, _write_new
from .legacy import MAX_FILES, SOURCES, _check, _path, _safe_path
from .legacy_survey import _MAX_ENTRIES, _scan


def _directory(path, *, parent=False):
    root = _path(path)
    _check(root.is_dir() and (len(root.parts) > 2 or (parent and root == Path("/recovery")))
           and root != Path.home().resolve() and root.parts[1] not in {"dev", "proc", "sys", "etc"}
           and all(_safe_path(p) and _safe_path(p.replace(" ", "_")) for p in root.parts[1:]),
           "Choose a specific project directory outside hidden, sensitive and system paths")
    return root


def _alias(name):
    if ALIAS.fullmatch(name):
        return name
    # Keep the same alias even when another folder with a similar spelling appears.
    suffix = sha256(name.encode()).hexdigest()[:12]
    stem = re.sub(r"[^a-zA-Z0-9_.-]+", "-", name).lstrip("-_.")[:51]
    candidate = f"{stem}-{suffix}"
    return candidate if ALIAS.fullmatch(candidate) and _safe_path(candidate) else f"source-{suffix}"


def roots(parent: Path, *, skipped=None, limit=64) -> dict[str, Path]:
    """Treat each safe immediate subdirectory as its own source, preserving Git boundaries."""
    base = _directory(parent, parent=True)
    found = {}
    with _open(base) as fd, os.scandir(fd) as listing:
        for index, item in enumerate(listing, 1):
            _check(index <= _MAX_ENTRIES, "Too many entries in --parent. Select specific --source folders.")
            if (not _safe_path(item.name) or not _safe_path(item.name.replace(" ", "_"))
                    or not item.is_dir(follow_symlinks=False)):
                if skipped is not None:
                    skipped["excluded name or not a directory"] += 1
                continue
            alias = _alias(item.name)
            _check(alias not in found, "Source aliases collide. Use --source ALIAS=PATH to name folders explicitly.")
            found[alias] = base / item.name
            _check(len(found) <= limit, f"Choose up to {limit} source folders. Use --source to select a subset.")
    return dict(sorted(found.items()))


def scan(root: Path):
    """Return survey rows, entries visited and skip counts without reading file contents."""
    return _scan(_directory(root))


def _selection(root, include, exclude):
    rows, entries, omitted = scan(root)
    skipped = Counter(omitted)
    selected = []
    for row in rows:
        if "excluded" in row:
            continue  # Already counted by the survey.
        path = row["path"]
        if any(fnmatchcase(path, pattern) for pattern in exclude):
            skipped["excluded by pattern"] += 1
        elif include and not any(fnmatchcase(path, pattern) for pattern in include):
            skipped["outside include patterns"] += 1
        elif not include and row["kind"] == "other files":
            skipped["other files"] += 1
        else:
            selected.append(row)
    summary = {"entries": entries, "proposed": len(selected), "bytes": sum(r["bytes"] for r in selected),
               "kinds": dict(Counter(r["kind"] for r in selected)), "skipped": dict(skipped)}
    return [r["path"] for r in selected], summary


def plan(output, *, source=(), parent=None, include=(), exclude=()):
    out = _path(output)
    _check(out.parent.is_dir() and not out.exists() and ".trialweft" not in out.parts,
           "Choose a new catalog file outside project metadata in an existing directory")
    parent_skipped = Counter()
    folders = {}
    if parent is not None:
        base = _directory(parent, parent=True)
        _check(not out.is_relative_to(base), "Save the catalog outside the parent folder")
        folders = roots(base, skipped=parent_skipped)
    for spec in source:
        alias, _, path = spec.partition("=")
        _check(ALIAS.fullmatch(alias) and _safe_path(alias) and path.strip(),
               "Use --source ALIAS=PATH with a safe, short alias and a directory")
        _check(alias not in folders, f"Duplicate source alias {alias}. Choose a unique name for each source.")
        folders[alias] = _directory(path)
    _check(1 <= len(folders) <= 64, "Choose 1–64 source folders with --parent DIR or --source ALIAS=PATH")
    for root in folders.values():
        _check(not out.is_relative_to(root), "Save the catalog outside all source folders")
        _check(sum(root.is_relative_to(p) for p in folders.values()) == 1,
               "Source folders overlap. Select each checkout or results folder only once.")

    sources, summaries, count = {}, {}, 0
    for alias, root in sorted(folders.items()):
        paths, summaries[alias] = _selection(root, include, exclude)
        count += len(paths)
        if paths and count <= MAX_FILES:
            sources[alias] = {"path": os.path.relpath(root, out.parent), "files": paths}
    _check(count, "No eligible files. Check your source folders and filters or use --include '*' for all safe file types.")
    if count > MAX_FILES:
        largest = sorted(summaries, key=lambda name: -summaries[name]["proposed"])[:3]
        counts = ", ".join(f"{a} ({summaries[a]['proposed']})" for a in largest)
        raise ValueError(f"{count} files exceed the {MAX_FILES}-file limit. Largest sources include {counts}. "
                         "Narrow with --include '*.csv', --exclude 'cache/*' or fewer --source folders. "
                         "For batches use trialweft legacy survey ROOT OUTPUT --alias NAME.")
    document = {"schema_version": SOURCES, "sources": sources}
    _write_new(out, (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode())
    return {"catalog": str(out), "proposed": count, "sources": summaries, "parent_skipped": dict(parent_skipped),
            "next": "Review the paths in the catalog and remove unwanted files and empty sources. "
                    "Contents have not been checked for secrets. To copy into a new private directory, run "
                    f"trialweft legacy collect {shlex.quote(str(out))} COLLECTION --code"}


def register(actions):
    cmd = actions.add_parser("plan", help="Propose one catalog across multiple folders without reading file contents",
                             description="Plan from one or more --source folders or a --parent directory. "
                             "Review the proposed catalog before using legacy collect. Globs apply to case-sensitive "
                             "source-relative paths. '*' matches across directories, so '*.csv' includes nested files.")
    cmd.add_argument("output", type=Path, help="New JSON catalog outside the inputs")
    cmd.add_argument("--parent", type=Path, metavar="DIR", help="Use each immediate subdirectory as a separate source")
    cmd.add_argument("--source", action="append", default=[], metavar="ALIAS=PATH", help="Name a source folder (repeatable)")
    cmd.add_argument("--include", action="append", default=[], metavar="GLOB",
                     help="Select matching files instead of the default code, config, documents and results (repeatable)")
    cmd.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                     help="Omit matching files even if included (repeatable)")


def execute(args):
    return plan(args.output, source=args.source, parent=args.parent, include=args.include, exclude=args.exclude)
