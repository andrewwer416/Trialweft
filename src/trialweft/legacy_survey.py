"""Propose bounded, private selection catalogs using directory metadata alone."""

from collections import Counter
from html import escape
import json
import os
from pathlib import Path
import stat
from unicodedata import normalize

from researchflow.datasets import _open
from .knowledge import ALIAS, _write_new
from .legacy import MAX_FILE, MAX_FILES, MAX_JSON, SOURCES, _check, _path, _safe_path, _stage, _write
from .legacy_extract import SQLITE, SUPPORTED


_MAX_ENTRIES = 100_000
_MAX_FILES = 50_000
_MAX_BATCHES = 2_000
_SIDECARS = ("-wal", "-journal", "-shm")


def _kind(path):
    from .legacy_code import SUFFIXES
    suffix = Path(path).suffix.lower()
    if suffix in SQLITE:
        return "database"
    if suffix in SUPPORTED:
        return "possible measurements"
    if suffix in {".md", ".markdown", ".rst", ".tex", ".pdf", ".docx", ".org"}:
        return "documents"
    if suffix in SUFFIXES or Path(path).name in {"Dockerfile", "Makefile"}:
        return "code and configuration"
    return "other files"


def _name(path):
    return normalize("NFC", Path(path).name.casefold())


def _scan(root):
    entries, size, skipped, rows = 0, 0, Counter(), []

    def visit(fd, prefix):
        nonlocal entries, size
        with os.scandir(fd) as listing:
            for item in listing:
                entries += 1
                _check(entries <= _MAX_ENTRIES, "Survey exceeds 100,000 entries. Select a narrower root.")
                path = prefix + item.name
                if not _safe_path(path) or not _safe_path(item.name.replace(" ", "_")):
                    skipped["excluded name or path"] += 1
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        child = os.open(item.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        try:
                            visit(child, path + "/")
                        finally:
                            os.close(child)
                    elif stat.S_ISLNK(info.st_mode):
                        skipped["symbolic link"] += 1
                    elif not stat.S_ISREG(info.st_mode):
                        skipped["special file"] += 1
                    elif info.st_nlink != 1:
                        skipped["hard link"] += 1
                    elif item.name.lower().endswith(_SIDECARS):
                        skipped["database sidecar"] += 1
                    else:
                        kind = _kind(path)
                        if kind == "database" and _has_sidecar(fd, item.name):
                            skipped["database with sidecars"] += 1
                            continue
                        _check(len(rows) < _MAX_FILES, "Survey exceeds 50,000 files. Select a narrower root.")
                        size += len(path.encode("utf-8"))
                        _check(size <= MAX_JSON // 2, "Survey path data too large. Select a narrower root.")
                        row = {"path": path, "bytes": info.st_size, "mtime_ns": info.st_mtime_ns, "kind": kind}
                        if info.st_size > MAX_FILE:
                            row["excluded"] = "over 128 MiB"
                            skipped[row["excluded"]] += 1
                        rows.append(row)
                except (FileNotFoundError, PermissionError, NotADirectoryError):
                    skipped["inaccessible or changed"] += 1

    with _open(root) as fd:
        visit(fd, "")
    return sorted(rows, key=lambda r: r["path"]), entries, dict(skipped)


def _has_sidecar(fd, name):
    for suffix in _SIDECARS:
        try:
            os.stat(name + suffix, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        return True
    return False


def _render(report):
    # Only generated catalog paths become links. Source paths remain plain text.
    def pairs(counts):
        return "".join(f"<li>{escape(name)} <strong>{n:,}</strong></li>"
                       for name, n in sorted(counts.items())) or "<li>None</li>"

    batches = "".join(
        f'<tr><td><a href="{escape(b["catalog"])}">{escape(b["alias"])}</a></td>'
        f'<td>{b["files"]:,}</td><td>{b["bytes"]:,}</td></tr>' for b in report["batches"])
    repeats = [r for r in report["files"] if r.get("same_name_count", 0) > 1]
    examples = "".join(f'<li><code>{escape(r["path"])}</code></li>' for r in repeats[:12])
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Archive survey · {escape(report['alias'])}</title>
<style>
body{{margin:0 auto;padding:4vw;max-width:54rem;background:#f5f5ef;color:#162e30;font:1rem/1.55 system-ui}}
h1,h2{{line-height:1.2;margin:.5em 0}}h1{{font-size:clamp(1.8rem,6vw,3rem)}}
header{{border-top:5px solid #007264}}header,section{{padding:1rem;background:white;margin-bottom:1rem}}
div{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,17rem),1fr));gap:1rem}}
a{{color:#006556}}ul{{padding-left:1rem}}li,p,h1,td{{overflow-wrap:anywhere}}
table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}
td,th{{padding:.5rem .3rem;border-bottom:1px solid #ccd6d7;text-align:right}}
td:first-child,th:first-child{{text-align:left}}
</style>
<header><b>PRIVATE · METADATA ONLY</b><h1>{escape(report['alias'])}</h1>
<p><strong>{report['proposed']:,} files</strong> · {report['bytes']:,} bytes ·
{len(report['batches']):,} proposed catalogs</p>
<p>Review each catalog before copying. Filenames and dates do not establish run identity.
File contents have not been checked for sensitive data.</p>
<a href="survey.json">Complete metadata and paths</a></header>
<div><section><h2>Proposed</h2><ul>{pairs(report['kinds'])}</ul></section>
<section><h2>Skipped entries</h2><ul>{pairs(report['skipped'])}</ul>
A skipped directory counts once.</section></div>
<section><h2>Repeated filenames</h2>
{len(repeats):,} paths share a name after case folding and Unicode normalization.
Each stays separate. Showing {min(12, len(repeats))}.<ul>{examples}</ul></section>
<section><h2>Selection catalogs</h2>
<table><thead><tr><th>Catalog</th><th>Files</th><th>Bytes</th></tr></thead><tbody>{batches}</tbody></table>
</section></html>""".encode("utf-8")


def survey(root, output, *, alias, batch_size=200):
    root, dest = _path(root), _path(output)
    _check(isinstance(alias, str) and len(alias) <= 59 and ALIAS.fullmatch(alias) and _safe_path(alias),
           "Choose a safe source alias of at most 59 characters")
    _check(type(batch_size) is int and 1 <= batch_size <= MAX_FILES, "Choose a batch size from 1 to 512")
    _check(root.is_dir() and len(root.parts) > 2 and root != Path.home().resolve()
           and root.parts[1] not in {"dev", "proc", "sys", "etc"} and all(_safe_path(p.replace(" ", "_")) for p in root.parts[1:]),
           "Choose a specific project directory outside hidden, sensitive and system paths")
    with _stage(dest, [root]) as stage:
        rows, entries, skipped = _scan(root)
        selected = [r for r in rows if "excluded" not in r]
        _check(len(selected) <= _MAX_BATCHES * batch_size,
               "Survey exceeds 2,000 catalogs. Increase --batch-size or select a narrower root.")
        frequencies = Counter(_name(r["path"]) for r in selected)
        batches = []
        for start in range(0, len(selected), batch_size):
            group = selected[start:start + batch_size]
            name = f"{alias}-{len(batches) + 1:04d}"
            for row in group:
                row["alias"] = name
                row["same_name_count"] = frequencies[_name(row["path"])]
            catalog = f"{name}/sources.json"
            (stage / name).mkdir()
            source = {"path": os.path.relpath(root, dest / name), "files": [r["path"] for r in group]}
            document = {"schema_version": SOURCES, "sources": {name: source}}
            _write_new(stage / catalog, (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode())
            batches.append({"alias": name, "catalog": catalog, "files": len(group),
                            "bytes": sum(r["bytes"] for r in group)})
        summary = {"alias": alias, "entries": entries, "proposed": len(selected),
                   "bytes": sum(r["bytes"] for r in selected), "skipped": skipped,
                   "kinds": dict(Counter(r["kind"] for r in selected))}
        report = {**summary, "schema_version": "trialweft.survey.v1", "batch_size": batch_size,
                  "files": rows, "batches": batches}
        digest = _write(stage / "survey.json", report)
        _write_new(stage / "index.html", _render(report))
    return {**summary, "catalogs": len(batches), "survey": str(dest / "survey.json"), "sha256": digest,
            "index": str(dest / "index.html"),
            "next": "Review each sources.json before collection. Keep the survey and collections private."}


def register(actions):
    cmd = actions.add_parser("survey", help="Propose smaller selections from a large archive using metadata only")
    cmd.add_argument("root", type=Path)
    cmd.add_argument("output", type=Path)
    cmd.add_argument("--alias", required=True)
    cmd.add_argument("--batch-size", type=int, default=200, help="Files per proposed catalog (1 to 512)")


def execute(args):
    return survey(args.root, args.output, alias=args.alias, batch_size=args.batch_size)
