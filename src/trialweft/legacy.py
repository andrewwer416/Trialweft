"""Portable, explicit legacy inventories. Collection never runs code from the sources."""

from collections import Counter, defaultdict
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shlex
import stat
from tempfile import TemporaryDirectory

from researchflow.datasets import _rename_new, _stamp, _transfer
from researchflow.hashing import DIGEST, canonical, read_file, read_json, sha
from .graph_documents import _safe, _CREDENTIAL
from .knowledge import ALIAS, _write_new

SOURCES = "trialweft.sources.v1"
BUNDLE = "trialweft.collection.v1"
REVIEW = "trialweft.legacy-review.v1"
DECISIONS = "trialweft.assignments.v1"
RECORD = "trialweft.historical-data.v1"
MAX_JSON = 32 * 1024 * 1024
MAX_FILE = 128 * 1024 * 1024
MAX_ROWS = 6000
MAX_FILES = 512


def _check(test, reason):
    if not test:
        raise ValueError(reason)


def _safe_path(value):
    return (isinstance(value, str) and len(value) <= 768 and len(value.split("/")) <= 24
            and all(_safe(part) for part in value.split("/")))


def _path(path):
    p = Path(path).absolute()
    _check(not any(parent.is_symlink() for parent in (*p.parents[::-1], p)), "Paths cannot contain links")
    return p.resolve()


@contextmanager
def _stage(destination, sources=()):
    dest = _path(destination)
    _check(not dest.exists() and dest.parent.is_dir() and ".trialweft" not in dest.parts
           and not any(dest.is_relative_to(p) for p in sources),
           "Choose a new directory outside all selected inputs and project metadata")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        yield Path(tmp)
        _rename_new(tmp, dest)


def _write(path, value):
    data = canonical(value)
    _check(len(data) <= MAX_JSON, "Inventory too large. Use smaller selections.")
    _write_new(path, data)
    return sha(data)


def _read(path, schema, expected=None):
    raw = read_file(_path(path), limit=MAX_JSON)
    digest = sha(raw)
    _check(expected is None or expected == digest, "Unexpected digest for " + path.name)
    try:
        doc = read_json(raw)
    except RecursionError:
        raise ValueError("Excessively nested inventory") from None
    _check(isinstance(doc, dict) and doc.get("schema_version") == schema, "Expected " + schema)
    return doc, digest


def discover(root, alias, output):
    from .legacy_extract import SUPPORTED
    from .legacy_code import SUFFIXES
    root = _path(root)
    _check(root.is_dir() and ALIAS.fullmatch(alias), "Choose an existing source directory and a short alias")
    out = _path(output)
    _check(not out.is_relative_to(root) and ".trialweft" not in out.parts, "Keep the proposed selection outside the source")
    files, skipped, count = [], 0, 0
    def visit(path):
        nonlocal skipped, count
        with os.scandir(path) as it:
            for entry in it:
                count += 1
                _check(count <= 20000, "Narrow discovery to fewer than 20,000 entries")
                p = Path(entry.path)
                rel = p.relative_to(root).as_posix()
                if not _safe_path(rel) or entry.is_symlink():
                    skipped += 1
                elif entry.is_dir(follow_symlinks=False):
                    visit(p)
                elif (entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_nlink == 1
                      and p.suffix.lower() in SUPPORTED | SUFFIXES | {".md", ".rst", ".yaml", ".yml", ".py", ".sh", ".toml"}):
                    files.append(rel)
                else:
                    skipped += 1
    visit(root)
    _check(len(files) <= MAX_FILES, "Narrow discovery to 512 selected files")
    proposal = {"schema_version": SOURCES, "sources": {alias: {
        "path": os.path.relpath(root, out.parent), "files": sorted(files)}}}
    _write_new(out, (json.dumps(proposal, indent=2) + "\n").encode())
    return {"catalog": str(out), "proposed": len(files), "skipped_entries": skipped,
            "next": "Review the file list before collection. Selected bytes are private and unencrypted."}


def _selected(catalog, only):
    path = _path(catalog)
    doc, _ = _read(path, SOURCES)
    sources = doc.get("sources")
    _check(set(doc) == {"schema_version", "sources"} and isinstance(sources, dict) and 1 <= len(sources) <= 64
           and all(ALIAS.fullmatch(k) for k in sources), "Expected 1–64 named sources")
    selected = sorted(set(only or sources))
    _check(set(selected) <= sources.keys(), "Unknown source alias")
    result = {}
    for alias in selected:
        entry = sources[alias]
        _check(isinstance(entry, dict) and set(entry) == {"path", "files"} and isinstance(entry["path"], str)
               and entry["path"].strip() and isinstance(entry["files"], list) and entry["files"]
               and all(_safe_path(v) for v in entry["files"]) and len(set(entry["files"])) == len(entry["files"]),
               "Choose explicit, unique, safe relative files for " + alias)
        result[alias] = (_path(path.parent / entry["path"]), sorted(entry["files"]))
    _check(sum(len(files) for _, files in result.values()) <= MAX_FILES, "Choose at most 512 files")
    return result


def _capture(root, rel, objects, *, times=False):
    from .legacy_extract import SQLITE
    path = root / rel
    value = {"path": rel, "digest": "", "size": None, "issues": []}
    def gap(reason):
        value["issues"].append(reason)
        return value

    def companions():
        return any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))

    try:
        if any((root / p).is_symlink() for p in reversed(Path(rel).parents)):
            return gap("linked path refused")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return gap("linked or special file refused")
        if info.st_size > MAX_FILE:
            return gap("over 128 MiB, select a smaller export")
        is_db = path.suffix.lower() in SQLITE
        if is_db and companions():
            return gap("database has sidecars, export a consistent backup")
        scratch = objects / "incoming"
        with scratch.open("xb") as stream:
            result = _transfer(path, stream, _stamp(info))
        if is_db and companions():
            return gap("database changed, export a consistent backup")
        if not is_db and result["size"] <= 4 * 1024 * 1024:
            text = read_file(scratch, limit=4 * 1024 * 1024).decode("utf-8", errors="ignore")
            if _CREDENTIAL.search(text):
                return gap("possible credentials, prepare a reviewed redacted export")
        dest = objects / result["sha256"]
        if not dest.exists():
            scratch.rename(dest)
        if times:
            value["mtime_ns"] = str(info.st_mtime_ns)
        value.update(digest=result["sha256"], size=result["size"])
        return value
    except FileNotFoundError:
        return gap("selected file missing")
    except (PermissionError, NotADirectoryError):
        return gap("source inaccessible")
    finally:
        (objects / "incoming").unlink(missing_ok=True)


def collect(catalog, output, *, only=None, code=False, reflog=False, git=True):
    from .trajectory import history
    code = code or reflog
    _check(git or not code, "Code and reflog inspection require Git inspection")
    selected = _selected(catalog, only)
    sources = {}
    with _stage(output, [p for p, _ in selected.values()]) as stage:
        objects = stage / "objects"
        objects.mkdir(mode=0o700)
        for alias, (root, paths) in selected.items():
            _check(root.is_dir(), f"Source {alias} unavailable. Collect on its host or select another alias.")
            tree = history(root) if git else {
                "heads": {}, "commits": [], "dirty": None, "issues": ["Git inspection disabled for web capture"]}
            files = [_capture(root, rel, objects, times=code) for rel in paths]
            sources[alias] = {"history": tree, "files": files}
            if code:
                from .legacy_code import inventory
                sources[alias]["code"] = inventory(root, tree, files, reflog=reflog)
            if git:
                _check(history(root) == tree, "Git history changed during collection, retry on a stable checkout")
        identity = _write(stage / "collection.json", {"schema_version": BUNDLE, "sources": sources})
    return {"sha256": identity, "sources": list(sources),
            "captured": sum(bool(f["digest"]) for src in sources.values() for f in src["files"]),
            "omitted": [{"source": a, **f} for a, s in sources.items() for f in s["files"] if not f["digest"]]}


def _issues(values):
    return (isinstance(values, list) and len(values) <= 32 and
            all(isinstance(v, str) and v.isprintable() and len(v) <= 512 for v in values))


def _validate_tree(tree):
    from .trajectory import _BRANCHES, _COMMITS, _OID
    def oid(value):
        return isinstance(value, str) and _OID.fullmatch(value)
    _check(isinstance(tree, dict) and tree.keys() == {"heads", "issues", "commits", "dirty"}
           and (tree["dirty"] is None or type(tree["dirty"]) is bool) and _issues(tree["issues"]),
           "Invalid history header")
    heads, commits = tree["heads"], tree["commits"]
    _check(isinstance(heads, dict) and len(heads) <= _BRANCHES and
           all(0 < len(b) <= 255 and b.isprintable() and not _CREDENTIAL.search(b) and oid(h)
               for b, h in heads.items()), "Invalid branch tips")
    _check(isinstance(commits, list) and len(commits) <= _COMMITS, "Invalid commit list")
    seen = set()
    for c in commits:
        _check(isinstance(c, dict) and c.keys() == {"id", "parents", "branches"} and oid(c["id"])
               and c["id"] not in seen and isinstance(c["parents"], list)
               and all(oid(h) and h not in seen and h != c["id"] for h in c["parents"])
               and isinstance(c["branches"], list) and len(c["branches"]) <= len(heads)
               and all(isinstance(b, str) and b in heads for b in c["branches"])
               and c["branches"] == sorted(set(c["branches"])), "Invalid commit record")
        seen.add(c["id"])


def _bundle(root, expected=None):
    root = _path(root)
    doc, identity = _read(root / "collection.json", BUNDLE, expected)
    sources = doc["sources"]
    _check(isinstance(sources, dict) and 1 <= len(sources) <= 64 and all(ALIAS.fullmatch(a) for a in sources),
           "Invalid source aliases")
    _check(doc.keys() == {"sources", "schema_version"}, "Unexpected collection fields")
    checked = {}
    count = 0
    for source in sources.values():
        _check(isinstance(source, dict) and source.keys() - {"code"} == {"history", "files"}, "Invalid source")
        _validate_tree(source["history"])
        rows = source["files"]
        _check(isinstance(rows, list) and 1 <= len(rows) <= MAX_FILES and
               all(isinstance(f, dict) and f.keys() - {"mtime_ns"} == {"path", "digest", "size", "issues"}
                   and ("mtime_ns" not in f or ("code" in source and isinstance(f["mtime_ns"], str)
                        and re.fullmatch(r"-?[0-9]{1,21}", f["mtime_ns"])))
                   and _safe_path(f["path"]) and _issues(f["issues"]) for f in rows)
               and len({f["path"] for f in rows}) == len(rows), "Invalid file inventory")
        if "code" in source:
            from .legacy_code import validate
            validate(source["code"], source["history"], rows)
        count += len(rows)
        _check(count <= MAX_FILES, "Too many selected paths")
        for f in rows:
            key = f["digest"]
            if key == "" and f["issues"] and f["size"] is None:
                continue
            _check(isinstance(key, str) and DIGEST.fullmatch(key) and type(f["size"]) is int
                   and not f["issues"], "Invalid file identity")
            if key not in checked:
                file = _path(root / "objects" / key)
                info = file.lstat()
                _check(info.st_nlink == 1 and info.st_size <= MAX_FILE and stat.S_ISREG(info.st_mode),
                       "Expected a bounded regular object")
                check = _transfer(file, expected=_stamp(info))
                _check(check["sha256"] == key, "Object digest mismatch")
                checked[key] = check["size"]
            _check(checked[key] == f["size"], "Object size mismatch")
    _check({p.name for p in root.iterdir()} == {"objects", "collection.json"}
           and {p.name for p in _path(root / "objects").iterdir()} == checked.keys(),
           "Extra or missing collection entries")
    return sources, identity


def restore(bundle, alias, relative, output, *, expected):
    sources, identity = _bundle(bundle, expected)
    _check(alias in sources, "Unknown source alias")
    match = [f for f in sources[alias]["files"] if f["path"] == relative and f["digest"]]
    _check(len(match) == 1, "No captured bytes for this path")
    key = match[0]["digest"]
    dest = _path(output)
    _check(not dest.is_relative_to(_path(bundle)) and ".trialweft" not in dest.parts, "Use an external destination")
    data = read_file(_path(Path(bundle) / "objects" / key), limit=MAX_FILE)
    _check(sha(data) == key, "Object changed during recovery")
    _write_new(dest, data)
    return {"bundle": identity, "sha256": key, "bytes": len(data)}


def _invocation(command, available):
    """Identify a few common local references. This never resolves paths on the host."""
    try:
        words = shlex.split(command)
    except ValueError:
        return ["command quoting incomplete"]
    candidates = []
    if len(words) >= 2 and re.fullmatch(r"(?:python(?:3(?:[.]\d+)?)?|bash|sh|Rscript)", words[0]):
        if not words[1].startswith("-"):
            candidates.append(words[1])
    for position, word in enumerate(words):
        name, _, value = word.partition("=")
        if name in ("--config", "--dataset", "--data", "--checkpoint", "--labels"):
            candidates.append(value or (words[position+1] if position+1 < len(words) else ""))
    for item in candidates:
        if not _safe_path(item.removeprefix("./")) or item.removeprefix("./") not in available:
            return ["command references a path outside this source selection"]
    return []


def _analyse(files, trees, retained):
    by_hash, by_run, coordinates = defaultdict(list), defaultdict(list), defaultdict(list)
    available = defaultdict(set)
    for f in files:
        if f["digest"]:
            available[f["source"]].add(f["path"])
    commits = defaultdict(list)
    for alias, tree in trees.items():
        for c in tree["commits"]:
            commits[c["id"]].append((alias, c["branches"]))
    for file in files:
        if file["digest"]:
            by_hash[file["digest"]].append(file)
        for r in file["observations"]:
            issues = r["issues"] = []
            if not r["run"]:
                issues.append("run identity unknown")
            else:
                by_run[r["run"]].append((file["source"], r))
                coordinates[r["run"], r["metric"], r["seed"], r["step"]].append(r)
            for field in ("seed", "command", "commit"):
                if r[field] in (None, ""):
                    issues.append(field + " unknown")
            commit = r["commit"].lower()
            branches = r["reachable_from"] = {}
            if commit:
                if commit not in commits:
                    issues.append("commit found in local records outside the captured branch history"
                                  if commit in retained else "commit absent or abbreviated")
                for source, refs in commits.get(commit, []):
                    branches[source] = refs
                if len(branches) > 1 or any(len(group) > 1 for group in branches.values()):
                    issues.append("commit reachable through multiple histories")
                if r["branch"] and branches and not any(r["branch"] in refs for refs in branches.values()):
                    issues.append("branch and commit disagree in captured history")
            if r["command"]:
                issues.extend(_invocation(r["command"], available[file["source"]]))
                issues.append("reported command, execution not verified")
    for copies in by_hash.values():
        if len(copies) > 1:
            for f in copies:
                f["issues"].append("identical bytes elsewhere, possible duplicate")
    for group in by_run.values():
        alerts = []
        if len({source for source, _ in group}) > 1:
            alerts.append("run label reused across sources")
        if any(len({row[k] for _, row in group if row.get(k)}) > 1
               for k in ("branch", "commit", "command", "script_sha256")):
            alerts.append("run label has multiple code or command identities")
        for _, row in group:
            row["issues"].extend(alerts)
    for rows in coordinates.values():
        if len(rows) > 1:
            issue = ("conflicting measurements for the same reported labels" if len({r["value"] for r in rows}) > 1
                     else "repeated measurement, possible duplicate")
            for r in rows:
                r["issues"].append(issue)


def review(bundles, output, *, expected=None, previews=False, mappings=None, notebooks=False, trace=False):
    return _review(bundles, output, expected=expected, previews=previews, mappings=mappings,
                   notebooks=notebooks, trace=trace, combining=False, labels=None)


def combine(bundles, output, *, expected=None, labels=None, previews=False, notebooks=False, mappings=None, trace=False):
    """Review multiple captures together, keeping original aliases and receipts for restoration."""
    if labels is not None:
        _check(isinstance(labels, (list, tuple)) and len(labels) == len(bundles)
               and all(isinstance(label, str) and ALIAS.fullmatch(label) for label in labels)
               and len(set(labels)) == len(labels), "Provide one unique, valid label per collection in input order")
    return _review(bundles, output, expected=expected, previews=previews, mappings=mappings,
                   notebooks=notebooks, trace=trace, combining=True, labels=labels)


def _review(bundles, output, *, expected, previews, mappings, notebooks, trace, combining, labels):
    from . import legacy_mapping
    recipes = legacy_mapping.load(mappings)
    from .legacy_extract import extract, SUPPORTED
    from .legacy_view import render
    _check(1 <= len(bundles) <= 64 and (expected is None or len(expected) == len(bundles)),
           "Choose 1–64 collections and provide one digest per collection if pinning")
    trees, files, pins, inventories, origins = {}, [], {}, {}, {}
    total = 0
    with _stage(output, [_path(b) for b in bundles]) as stage:
        # Resolve names only after seeing every source. Input order must never decide which
        # of two snapshots keeps an alias, since file IDs and revisit decisions use it.
        captures, counts, selected = {}, Counter(), 0
        for i, bundle in enumerate(bundles):
            sources, digest = _bundle(bundle, expected[i] if expected else None)
            _check(digest not in captures,
                   f"Duplicate collection {digest}. Include each capture only once, even under a different alias.")
            counts.update(sources.keys())
            _check(counts.total() <= 64, "Review at most 64 sources at once. Split collections into smaller groups.")
            selected += sum(len(source["files"]) for source in sources.values())
            _check(selected <= MAX_FILES, "Review at most 512 selected files at once")
            captures[digest] = (bundle, sources, labels[i] if labels else None)
        for digest, (bundle, sources, label) in captures.items():
            for original, source in sources.items():
                alias = original
                if label:
                    alias = label if len(sources) == 1 else f"{label}-{original}"
                elif combining and counts[original] > 1:
                    # Long aliases may distinguish pipelines only in their final characters.
                    stem = original if len(original) <= 51 else f"{original[:38]}-{sha(original.encode())[:12]}"
                    alias = f"{stem}-{digest[:12]}"
                if combining:
                    _check(ALIAS.fullmatch(alias) and alias not in trees,
                           "Review aliases must be unique and at most 64 characters. Choose shorter, distinct labels.")
                    origins[alias] = {"source": original, "collection": digest}
                else:
                    _check(alias not in trees, "Choose unique aliases or use legacy combine to distinguish captures")
                trees[alias], pins[alias] = source["history"], digest
                if "code" in source:
                    inventories[alias] = source["code"]
                for f in source["files"]:
                    fid = sha(canonical([alias, f["path"], f["digest"]]))
                    item = {**f, "id": fid, "source": alias, "observations": []}
                    if alias != original:
                        item["collection_source"] = original
                    files.append(item)
                    suffix = Path(f["path"]).suffix.lower()
                    if not f["digest"]:
                        continue
                    if previews and suffix in {".txt", ".rst", ".md", ".log", ".py", ".sh", ".yaml",
                                               ".yml", ".toml"} and f["size"] <= 256 * 1024:
                        raw = read_file(_path(Path(bundle) / "objects" / f["digest"]), limit=256*1024)
                        _check(sha(raw) == f["digest"], "Preview source changed")
                        text = raw.decode("utf-8", errors="replace")
                        if not _CREDENTIAL.search(text):
                            item["preview"] = text[:1600]
                    recipe = recipes.pop((alias, f["path"]), None)
                    if recipe:
                        _check(f["digest"] == recipe["digest"], "Mapped file changed. Review the new bytes first.")
                    notebook = notebooks and suffix == ".ipynb"
                    if not notebook and not recipe and suffix not in SUPPORTED:
                        item["issues"].append("reference only, unsupported measurement format")
                        continue
                    # Give parsers a private, fixed copy. Never execute source code or open a live database.
                    with TemporaryDirectory(dir=stage) as tmp:
                        local = Path(tmp) / ("capture" + suffix)
                        with local.open("xb") as stream:
                            copied = _transfer(_path(Path(bundle) / "objects" / f["digest"]), stream)
                        _check(copied["sha256"] == f["digest"], "Object changed during review")
                        if notebook:
                            from . import legacy_notebook
                            result = legacy_notebook.extract(local)
                        else:
                            result = extract(local, suffix=suffix)
                        if recipe:
                            _check(not result["observations"], "Mappings cannot overwrite recognized observations")
                            item["interpretation"] = recipe
                            item["issues"].append("reviewer-defined measurement labels, interpretation unverified")
                            result = legacy_mapping.interpret(local, recipe)
                    item["issues"].extend(result["issues"])
                    if not result["observations"]:
                        item["issues"].append("no recognized measurements")
                    for j, row in enumerate(result["observations"]):
                        rid = sha(canonical([fid, j, row]))
                        item["observations"].append({**row, "id": rid})
                    total += len(item["observations"])
                    _check(total <= MAX_ROWS, "Review at most 6,000 observations at once")
        _check(not recipes, "Mapping names an unavailable file or source")
        files.sort(key=lambda f: (f["source"], f["path"]))
        retained = {c["id"] for data in inventories.values()
                    for c in data.get("local_history", {}).get("commits", [])}
        _analyse(files, trees, retained)
        if trace:
            from .legacy_inputs import trace as analyze_inputs
            analyze_inputs(files, pins, captures)
        summary = {"sources": len(trees), "files": len(files), "observations": total,
                   "missing_bytes": sum(not row["digest"] for row in files),
                   "file_issues": dict(Counter(issue for f in files for issue in f["issues"])),
                   "observation_issues": dict(Counter(issue for f in files for r in f["observations"]
                                                      for issue in r["issues"]))}
        report = {"schema_version": REVIEW, "collections": pins, "history": trees, "files": files, "summary": summary}
        if combining:
            report["origins"] = origins
        if inventories:
            from .reconstruction import link
            link(report, inventories)
        identity = _write(stage / "review.json", report)
        template = _template(report, identity)
        _write_new(stage / "mapping-template.json", (json.dumps(legacy_mapping.template(files), indent=2) + "\n").encode())
        _write_new(stage / "assignments.json", (json.dumps(template, indent=2) + "\n").encode())
        _write_new(stage / "review.html", render(report, template))
    receipt = {"sha256": identity, **summary}
    if combining:
        receipt.update(origins=origins, next="Open review.html to compare captures and assign trajectories. "
                       "Keep the original collections and use their original source names for restore.")
    return receipt


def _template(report, identity):
    return {"schema_version": DECISIONS, "review_sha256": identity,
            "files": [{"id": f["id"], "source": f["source"], "path": f["path"], "trajectory": "",
                       "note": "", "overrides": {}} for f in report["files"]]}


def _allocate(report, choices, identity, *, allow_empty=False):
    _check(choices.keys() == {"schema_version", "files", "review_sha256"} and choices["review_sha256"] == identity
           and isinstance(choices["files"], list), "Assignments must belong to this exact review")
    decisions = {f["id"]: f for f in choices["files"]}
    _check(len(decisions) == len(choices["files"]) == len(report["files"])
           and decisions.keys() == {f["id"] for f in report["files"]}, "Account for each file exactly once")
    from .legacy_inputs import classify, REFERENCES
    groups, deferred = defaultdict(list), []
    for file in report["files"]:
        answer = decisions[file["id"]]
        _check(set(answer) - {"annotations", "assessments", "role", "version", "bindings"} == {"id", "source", "path", "trajectory", "note", "overrides"}
               and all(answer[k] == file[k] for k in ("source", "path")), "Use the original file identities and only edit review fields")
        note, overrides, default = answer["note"], answer["overrides"], answer["trajectory"]
        _check(isinstance(note, str) and len(note) <= 1000 and note.isprintable() and not _CREDENTIAL.search(note),
               "Use a single line of at most 1,000 characters without credentials")
        _check(isinstance(overrides, dict) and set(overrides) <= {r["id"] for r in file["observations"]},
               "Unknown observation override")
        _check(all(isinstance(name, str) and (name in ("", "-") or ALIAS.fullmatch(name))
                   for name in [default, *overrides.values()]), "Choose simple trajectory names or leave blank")
        _check(file["digest"] or default in ("", "-"), "Cannot assign a file with no captured bytes")
        annotations = answer.get("annotations", {})
        ids = {f["id"]: f for f in report["files"] if f["digest"]}
        _check(isinstance(annotations, dict) and annotations.keys() <= {r["id"] for r in file["observations"]},
               "Unknown observation annotation")
        assessments = answer.get("assessments", {})
        _check(isinstance(assessments, dict) and assessments.keys() <= {r["id"] for r in file["observations"]},
               "Unknown assessed observation")
        context = classify(file, answer)
        as_reference = context.get("role") in REFERENCES
        if not allow_empty and context.get("version_name"):
            _check(default not in ("", "-"), "Assign a trajectory to each named input before converting")
        if as_reference:
            _check(not (overrides or annotations or assessments), "Clear row edits before marking a file as an input")
        rows_to_review = [] if as_reference else file["observations"]
        selected = defaultdict(list)
        for row in rows_to_review:
            if "reconstruction" in row or row["id"] in assessments:
                from .reconstruction import reviewed
                row = reviewed(report, row, assessments.get(row["id"], {}))
            name = overrides.get(row["id"], default)
            if row["id"] in annotations:
                note_item = annotations[row["id"]]
                _check(isinstance(note_item, dict) and note_item.keys() == {"note", "support"}
                       and isinstance(note_item["note"], str) and note_item["note"].strip()
                       and note_item["note"].isprintable() and len(note_item["note"]) <= 1000
                       and not _CREDENTIAL.search(note_item["note"])
                       and isinstance(note_item["support"], str)
                       and (note_item["support"] == "" or note_item["support"] in ids),
                       "Choose a captured reference and a short, nonempty note without credentials")
                evidence = ids.get(note_item["support"])
                reference = None if evidence is None else {
                    **{k: evidence[k] for k in ("source", "path", "digest", "id")},
                    "collection": report["collections"][evidence["source"]]}
                if evidence and "collection_source" in evidence:
                    reference["collection_source"] = evidence["collection_source"]
                row = {**row, "annotation": {"note": note_item["note"], "reference": reference}}
            if name in ("", "-"):
                deferred.append({"file": file["id"], "observation": row["id"]})
            else:
                selected[name].append(row)
        if not rows_to_review:
            if default in ("", "-") or not file["digest"]:
                deferred.append({"file": file["id"]})
            else:
                selected[default] = []
        # Preserve references only. A CSV or database can contain rows belonging to another trajectory.
        for name, rows in selected.items():
            groups[name].append({**{k: v for k, v in file.items() if k not in {"preview", "trace"}},
                                 **context, "observations": rows, "reviewer_note": note,
                                 "collection": report["collections"][file["source"]]})
    if not allow_empty:
        for files in groups.values():
            assigned = {f["id"] for f in files}
            _check(all(link["target"] in assigned for f in files for link in f.get("references", [])),
                   "Assign both ends of a reviewed link to the same trajectory")
    _check(groups or allow_empty, "Assign at least one captured item to a trajectory. Nothing has been written.")
    _check(len(groups) <= 64 and len({k.casefold() for k in groups}) == len(groups),
           "Use at most 64 names distinct without regard to case")
    return groups, deferred


def apply(directory, assignments, output, *, expected, project_name=None, collections=()):
    from .legacy_summary import render
    from .legacy_inputs import save_versions
    from .project import Project
    from .library import refresh
    from .handoff import _scan
    _check(isinstance(expected, str) and DIGEST.fullmatch(expected), "Pin a trusted review digest")
    report, identity = _read(Path(directory) / "review.json", REVIEW, expected)
    choices, selection = _read(Path(assignments), DECISIONS)
    groups, deferred = _allocate(report, choices, identity)
    results, catalog = {}, {"schema_version": "trialweft.catalog.v1", "projects": {}}
    with _stage(output, [_path(directory)]) as stage:
        shared = Project.init(stage / "project", name=project_name) if project_name is not None else None
        for name, files in sorted(groups.items()):
            relative = "project" if shared else "trajectories/" + name
            project = shared or Project.init(stage / relative, name=name)
            inputs = save_versions(project, files, collections, identity, stage)
            aliases = {f["source"] for f in files}
            history = {a: report["history"][a]["issues"] for a in aliases}
            data = {"schema_version": RECORD, "trajectory": name, "review_sha256": identity,
                    "assignments_sha256": selection, "history_issues": history, "files": files}
            with TemporaryDirectory(dir=stage) as tmp:
                path = Path(tmp) / "history.json"
                _write(path, data)
                count = sum(len(f["observations"]) for f in files)
                metadata = {"legacy_schema": RECORD, "review_sha256": identity}
                if shared:
                    metadata.update(trajectory=name, observations=count)
                captured = project.datasets.save("legacy-history", path,
                    message=(f"Trajectory {name}. " if shared else "") +
                            "Historical observations and references. Execution, inputs and comparability are unverified.",
                    metadata=metadata)
            project.datasets.verify(captured["id"])
            results[name] = {"path": relative, "dataset": captured["id"], "observations": count}
            if inputs:
                results[name]["inputs"] = inputs
            catalog["projects"]["recovered" if shared else name] = {"path": relative}
            if not shared:
                results[name]["project_sha256"] = _scan(project)[0]["sha256"]
        if shared:
            pin = _scan(shared)[0]["sha256"]
            for entry in results.values():
                entry["project_sha256"] = pin
        _write(stage / "catalog.json", catalog)
        graph = refresh(stage / "catalog.json", stage / "library")
        receipt = {"schema_version": "trialweft.migration.v1", "review_sha256": identity,
                   "assignments_sha256": selection, "projects": results, "graph_sha256": graph["graph_sha256"],
                   "deferred": deferred, "authority": "historical_unverified"}
        if shared:
            receipt["project_name"] = shared.name
        _write(stage / "migration.json", receipt)
        _write_new(stage / "index.html", render(receipt, groups))
    return {**receipt, "deferred": len(deferred), "index": str(Path(output).resolve() / "index.html")}


def register(commands):
    root = commands.add_parser("legacy", help="Reconstruct scattered experiments without inventing missing history")
    actions = root.add_subparsers(dest="action", required=True)
    from . import legacy_survey
    from . import legacy_reconcile
    from . import legacy_intake
    legacy_intake.register(actions)
    legacy_reconcile.register(actions)
    legacy_survey.register(actions)
    recover = actions.add_parser("recover-code", help="Recover exact historical script bytes from a local Git repository")
    recover.add_argument("review", type=Path)
    recover.add_argument("alias")
    recover.add_argument("repo", type=Path)
    recover.add_argument("commit")
    recover.add_argument("relative")
    recover.add_argument("output", type=Path)
    recover.add_argument("--expected", required=True)
    for name, help_text in [
        ("discover", "Propose a file list without opening source files"),
        ("collect", "Capture the explicitly selected files on this host"),
        ("verify", "Check a collection against its original receipt"),
        ("restore", "Recover one selected file to a new path"),
        ("review", "Prepare an interactive review from collections with unique source names"),
        ("combine", "Review several captures together, distinguishing repeated source names"),
        ("advise", "Generate questions for a pinned review"),
        ("revisit", "Draft assignments against an updated inventory"),
        ("apply", "Create a project per trajectory or one named project from reviewed assignments")]:
        cmd = actions.add_parser(name, help=help_text)
        if name == "discover":
            cmd.add_argument("root", type=Path)
            cmd.add_argument("--alias", required=True)
        if name == "collect":
            cmd.add_argument("catalog", type=Path)
            cmd.add_argument("--code", action="store_true", help="Compare selected scripts and record file times")
            cmd.add_argument("--reflog", action="store_true", help="Include --code and inspect recent local HEAD and stash entries")
            cmd.add_argument("--only", action="append")
        if name in ("verify", "restore"):
            cmd.add_argument("bundle", type=Path)
        if name == "restore":
            cmd.add_argument("alias")
            cmd.add_argument("relative")
        if name == "revisit":
            cmd.add_argument("previous", type=Path)
            cmd.add_argument("assignments", type=Path)
            cmd.add_argument("--prior", required=True, help="Digest of the previous review")
        if name in ("apply", "advise", "revisit"):
            cmd.add_argument("review", type=Path)
        if name == "apply":
            cmd.add_argument("assignments", type=Path)
            cmd.add_argument("--collection", action="append", type=Path, default=[], help="Original collection containing named inputs (repeatable)")
            cmd.add_argument("--project-name", help="Keep all trajectories in one new project under OUTPUT/project")
        if name == "advise":
            cmd.add_argument("--only", action="append", required=True)
            cmd.add_argument("--model", action="store_true")
        if name != "verify":
            cmd.add_argument("output", type=Path)
        if name == "combine":
            cmd.description = ("Check captured collections and write one review to a new output directory. "
                               "Repeated source names get a suffix from the collection digest. "
                               "No files are moved and no trajectories are assigned.")
            cmd.add_argument("--label", action="append", dest="labels", metavar="LABEL",
                             help="Give one label per collection in input order. Multi-source aliases become LABEL-SOURCE.")
        if name in ("review", "combine"):
            cmd.add_argument("bundles", nargs="+", type=Path, metavar="BUNDLE",
                             help="Captured directory containing collection.json and objects/")
            cmd.add_argument("--trace", action="store_true", help="Look for command lines, file roles and references in selected files")
            cmd.add_argument("--notebooks", action="store_true", help="Inspect plain-text outputs of selected Jupyter notebooks")
            cmd.add_argument("--mappings", type=Path, help="Interpret files using a mapping template with the same review aliases")
            cmd.add_argument("--previews", action="store_true", help="Include short private note previews in the review")
            cmd.add_argument("--expected", action="append", help="Collection digest, repeated in input order")
        elif name in ("apply", "advise", "verify", "restore", "revisit"):
            cmd.add_argument("--expected", required=True)


def execute(args):
    match args.action:
        case "plan":
            from . import legacy_intake
            return legacy_intake.execute(args)
        case "reconcile" | "find":
            from .legacy_reconcile import execute as lookup
            return lookup(args)
        case "survey":
            from .legacy_survey import execute as survey
            return survey(args)
        case "recover-code":
            from .legacy_code import recover
            return recover(args.review, args.alias, args.repo, args.commit, args.relative, args.output,
                           expected=args.expected)
        case "discover":
            return discover(args.root, args.alias, args.output)
        case "collect":
            return collect(args.catalog, args.output, only=args.only, code=args.code, reflog=args.reflog)
        case "verify":
            sources, identity = _bundle(args.bundle, args.expected)
            return {"verified": True, "sha256": identity, "sources": sorted(sources)}
        case "restore":
            return restore(args.bundle, args.alias, args.relative, args.output, expected=args.expected)
        case "review":
            return review(args.bundles, args.output, expected=args.expected, previews=args.previews, mappings=args.mappings,
                          notebooks=args.notebooks, trace=args.trace)
        case "combine":
            return combine(args.bundles, args.output, expected=args.expected, labels=args.labels, previews=args.previews,
                           mappings=args.mappings, notebooks=args.notebooks, trace=args.trace)
        case "advise":
            from .legacy_advice import advise
            return advise(args.review, args.output, expected=args.expected, sources=args.only, model=args.model)
        case "revisit":
            from .legacy_revisit import revisit
            return revisit(args.previous, args.assignments, args.review, args.output,
                           prior=args.prior, expected=args.expected)
        case "apply":
            return apply(args.review, args.assignments, args.output, expected=args.expected, project_name=args.project_name,
                         collections=args.collection)
