"""Opt-in comparison of selected working files with local, same-path Git blobs."""

from datetime import datetime, timezone
from hashlib import new as new_hash
from io import BytesIO
from pathlib import Path

from researchflow.hashing import DIGEST, sha
from .trajectory import _MIB, _OID, _git, _heads, _root

SUFFIXES = {
    ".py", ".sh", ".bash", ".ps1", ".ipynb", ".r", ".jl", ".m", ".sql",
    ".c", ".cpp", ".h", ".rs", ".js", ".ts", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".json",
}
_PATHS = 32
_COMMITS = 128
_BLOB = 2 * _MIB
_TOTAL = 32 * _MIB
_NO_GIT = "No usable local Git history for comparison"
_NO_FILES = "No selected scripts or configuration files"
_READ = "Historical versions incomplete because local Git data was unavailable or over its read limit"
_TIME = "Some Git commit times were unavailable"
_SPECIAL = "Skipped historical links, directories or submodules"
_LARGE = "Skipped historical versions exceeding 2 MiB each or 32 MiB of unique blobs in total"
_MISSING = "Some working files could not be captured. Check the file inventory"
_PATH_LIMIT = "Comparison limited to 32 selected paths"
_HISTORY_LIMIT = "Comparison limited to 128 commits"
_ISSUES = {_NO_GIT, _NO_FILES, _READ, _TIME, _SPECIAL, _LARGE, _MISSING, _PATH_LIMIT, _HISTORY_LIMIT}


def _selected(files):
    # Avoid a directory of numbered JSON outputs crowding out executable scripts.
    candidates = [f for f in files if Path(f["path"]).suffix.lower() in SUFFIXES
                  or Path(f["path"]).name in {"Makefile", "Dockerfile", "requirements.txt"}]
    candidates.sort(key=lambda f: (f["path"].lower().endswith(".json"), f["path"]))
    return candidates[:_PATHS], len(candidates) > _PATHS


def _revisions(tree, head):
    commits = tree["commits"]
    selected = commits[:_COMMITS]
    if head and all(c["id"] != head for c in selected):
        current = next((c for c in commits if c["id"] == head), None)
        if current:
            selected[-1] = current
    return selected


def _times(repo, revisions):
    result = {}
    try:
        raw = _git(repo, "rev-list", "--timestamp", "--no-walk=unsorted",
                   *(c["id"] for c in revisions), "--")
        for line in raw.decode("ascii").splitlines():
            seconds, oid = line.split()
            result[oid] = datetime.fromtimestamp(int(seconds), timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OSError, OverflowError):
        pass
    return result


def _blobs(repo, algorithm, sizes):
    """Read distinct regular blobs once without checkout, filters or text conversion."""
    if not sizes:
        return
    stream = BytesIO(_git(repo, "cat-file", "--batch", limit=_TOTAL + _MIB,
                          stdin="".join(oid + "\n" for oid in sizes).encode("ascii")))
    for oid, size in sizes.items():
        expected = f"{oid} blob {size}\n".encode("ascii")
        if stream.readline() != expected:
            raise ValueError("Unexpected Git object header")
        data = stream.read(size)
        material = f"blob {size}\0".encode("ascii") + data
        if (stream.read(1) != b"\n" or
                new_hash(algorithm, material, usedforsecurity=False).hexdigest() != oid):
            raise ValueError("Git blob verification failed")
        yield oid, data


def _entries(repo, oid, paths, issues):
    raw = _git(repo, "ls-tree", "-lz", oid, "--", *paths, limit=256 * 1024)
    for line in raw.split(b"\0"):
        if not line:
            continue
        metadata, _, name = line.partition(b"\t")
        mode, kind, blob, size = metadata.decode("ascii").split()
        path = name.decode()
        if path not in paths or not _OID.fullmatch(blob):
            raise ValueError("Unexpected Git tree entry")
        if mode not in ("100644", "100755") or kind != "blob":
            issues.add(_SPECIAL)
            continue
        if not size.isdigit():
            raise ValueError("Missing blob size")
        yield path, blob, int(size)


def _versions(repo, algorithm, revisions, paths, issues):
    times = _times(repo, revisions)
    sizes, rows, total = {}, [], 0
    for commit in revisions:
        oid = commit["id"]
        versions = {}
        for path, blob, length in _entries(repo, oid, paths, issues):
            if blob not in sizes:
                if length > _BLOB or total + length > _TOTAL:
                    issues.add(_LARGE)
                    continue
                total += length
                sizes[blob] = length
            versions[path] = blob
        if oid not in times:
            issues.add(_TIME)
        rows.append({"id": oid, "parents": list(commit["parents"]), "committed_at": times.get(oid, ""),
                     "files": versions})
    digests = {oid: sha(data) for oid, data in _blobs(repo, algorithm, sizes)}
    for row in rows:
        row["files"] = {path: digests[blob] for path, blob in row["files"].items()}
    return rows


def _matches(selected, head, commits):
    rows = []
    for f in selected:
        path, digest = f["path"], f["digest"]
        matches = [c["id"] for c in commits if digest and c["files"].get(path) == digest]
        status = ("unavailable" if not digest or not commits else
                  "head" if head in matches else "elsewhere" if matches else "no_match")
        rows.append({"path": path, "digest": digest, "matches": matches, "status": status})
    return rows


_EXTRA = 32
_TRUNCATED = "Local history limited to 64 HEAD entries, 8 stashes and 32 extra revisions"
_UNREADABLE = "Local history unavailable or changed during inspection"
_NO_RECORDS = "No additional retained revisions found in the inspected local history"
_LOCAL_ISSUES = {_TRUNCATED, _UNREADABLE, _NO_RECORDS, _LARGE, _SPECIAL, _TIME}
_ORIGINS = ("HEAD reflog", "stash", "stash parent 2", "stash parent 3")


def _recent(repo, name, count, issues):
    raw = _git(repo, "rev-list", "--walk-reflogs", f"--max-count={count+1}", name, "--")
    rows = raw.decode("ascii").splitlines()
    if not all(_OID.fullmatch(row) for row in rows):
        raise ValueError
    if len(rows) > count:
        issues.add(_TRUNCATED)
    return rows[:count]


def _parents(repo, ids):
    if not ids:
        return {}
    raw = _git(repo, "rev-list", "--parents", "--no-walk=unsorted", *ids, "--")
    result = {}
    for line in raw.decode("ascii").splitlines():
        oid, *parents = line.split()
        if len(parents) > 128 or not all(_OID.fullmatch(v) for v in [oid, *parents]):
            raise ValueError
        result[oid] = parents
    if result.keys() != set(ids):
        raise ValueError
    return result


def _references(repo, known, issues):
    # Read only IDs. Reflog messages, authors and stash descriptions stay outside the bundle.
    candidates = {}
    stash_ref = _git(repo, "for-each-ref", "--format=%(objectname)", "refs/stash")
    if stash_ref:
        stashes = _recent(repo, "refs/stash", 8, issues)
        if not stashes or stashes[0] != stash_ref.decode("ascii").strip():
            raise ValueError
        parents = _parents(repo, list(dict.fromkeys(stashes)))
        for commit in stashes:
            candidates.setdefault(commit, "stash")
            for i, oid in enumerate(parents[commit][1:3], 2):
                candidates.setdefault(oid, f"stash parent {i}")
    for oid in _recent(repo, "HEAD", 64, issues):
        candidates.setdefault(oid, "HEAD reflog")
    extra = [(oid, origin) for oid, origin in candidates.items() if oid not in known]
    if len(extra) > _EXTRA:
        issues.add(_TRUNCATED)
    return dict(extra[:_EXTRA])


def _additional(root, paths, commits):
    issues = set()
    try:
        repo, _, algorithm, _, _ = _root(root)
        known = {c["id"] for c in commits}
        origins = _references(repo, known, issues)
        parents = _parents(repo, list(origins))
        revisions = [{"id": oid, "parents": parents[oid]} for oid in origins]
        rows = _versions(repo, algorithm, revisions, paths, issues) if revisions else []
        if _references(repo, known, issues) != origins:
            raise ValueError
        if not rows:
            issues.add(_NO_RECORDS)
        for row in rows:
            row["origin"] = origins[row["id"]]
    except (OSError, ValueError):
        rows, issues = [], {_UNREADABLE}
    return {"commits": rows, "issues": sorted(issues)}


def _validate_additional(local, paths, commits, check):
    check(isinstance(local, dict) and local.keys() == {"commits", "issues"})
    issues = local["issues"]
    check(isinstance(issues, list) and len(issues) <= len(_LOCAL_ISSUES)
          and all(isinstance(i, str) and i in _LOCAL_ISSUES for i in issues) and sorted(set(issues)) == issues)
    rows = local["commits"]
    check(isinstance(rows, list) and len(rows) <= _EXTRA and bool(rows) == (not {_UNREADABLE, _NO_RECORDS}.intersection(issues)))
    ids = {c["id"] for c in commits}
    for c in rows:
        check(isinstance(c, dict) and c.keys() == {"id", "origin", "parents", "files", "committed_at"})
        check(c["origin"] in _ORIGINS and isinstance(c["id"], str) and _OID.fullmatch(c["id"]) and c["id"] not in ids)
        ids.add(c["id"])
        check(isinstance(c["parents"], list) and len(c["parents"]) <= 128
              and all(isinstance(v, str) and _OID.fullmatch(v) and v != c["id"] for v in c["parents"]))
        check(_utc(c["committed_at"]) and (c["committed_at"] or _TIME in issues))
        check(isinstance(c["files"], dict) and c["files"].keys() <= paths
              and all(isinstance(v, str) and DIGEST.fullmatch(v) for v in c["files"].values()))


def inventory(root: Path, tree: dict, files: list, *, reflog=False) -> dict:
    """Use the captured digests, never a second reading of the working files."""
    selected, clipped = _selected(files)
    paths = [f["path"] for f in selected]
    head, commits, issues = "", [], set()
    if not paths:
        issues.add(_NO_FILES)
    if clipped:
        issues.add(_PATH_LIMIT)
    if any(not f["digest"] for f in selected):
        issues.add(_MISSING)
    if not tree["commits"]:
        issues.add(_NO_GIT)
    else:
        try:
            repo, _, algorithm, _, _ = _root(root)
            heads, head = _heads(repo)
            if heads != tree["heads"] or (head and head not in heads.values()
                                          and all(c["id"] != head for c in tree["commits"])):
                head = ""
                raise ValueError("Source branches changed")
            if paths:
                revisions = _revisions(tree, head)
                if len(revisions) < len(tree["commits"]):
                    issues.add(_HISTORY_LIMIT)
                if any(not _OID.fullmatch(c["id"]) for c in revisions):
                    raise ValueError("Invalid Git identity")
                commits = _versions(repo, algorithm, revisions, paths, issues)
            if _heads(repo) != (heads, head):
                head = ""
                raise ValueError("Source branches changed")
        except (ValueError, OSError):
            issues.add(_READ)
            commits = []
    result = {"head": head, "commits": commits, "files": _matches(selected, head, commits),
              "issues": sorted(issues)}
    if reflog and paths and commits:
        result["local_history"] = _additional(root, paths, commits)
    return result


def _utc(value):
    if value == "":
        return True
    if not isinstance(value, str) or len(value) != 20 or not value.endswith("Z"):
        return False
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return False
    return stamp.isoformat().replace("+00:00", "Z") == value


def validate(data, tree, files):
    """Check structure and derived matches against the validated enclosing collection."""
    def check(condition):
        if not condition:
            raise ValueError("Invalid historical code inventory")

    check(isinstance(data, dict) and data.keys() - {"local_history"} == {"head", "commits", "files", "issues"})
    head, commits, issues = data["head"], data["commits"], data["issues"]
    check(isinstance(issues, list) and len(issues) <= len(_ISSUES)
          and all(isinstance(i, str) and i in _ISSUES for i in issues)
          and issues == sorted(set(issues)))
    check(isinstance(head, str) and (head == "" or _OID.fullmatch(head)))
    check(not head or head in tree["heads"].values() or any(c["id"] == head for c in tree["commits"]))
    selected, clipped = _selected(files)
    paths = {f["path"] for f in selected}
    check((_NO_FILES in issues) == (not paths) and (_PATH_LIMIT in issues) == clipped)
    check((_NO_GIT in issues) == (not tree["commits"]))
    check((_MISSING in issues) == any(not f["digest"] for f in selected))
    expected = _revisions(tree, head) if paths and _READ not in issues else []
    check(isinstance(commits, list) and len(commits) == len(expected))
    if _READ not in issues:
        check((_HISTORY_LIMIT in issues) == (bool(paths) and len(tree["commits"]) > _COMMITS))
    for row, c in zip(commits, expected):
        check(isinstance(row, dict) and row.keys() == {"id", "parents", "committed_at", "files"}
              and row["id"] == c["id"] and row["parents"] == c["parents"])
        check(_utc(row["committed_at"]) and (row["committed_at"] or _TIME in issues))
        versions = row["files"]
        check(isinstance(versions, dict) and versions.keys() <= paths
              and all(isinstance(d, str) and DIGEST.fullmatch(d) for d in versions.values()))
    if _READ not in issues:
        check((_TIME in issues) == any(not c["committed_at"] for c in commits))
        check(commits or not {_LARGE, _SPECIAL}.intersection(issues))
    check(data["files"] == _matches(selected, head, commits))
    if "local_history" in data:
        check(bool(commits) and bool(paths))
        _validate_additional(data["local_history"], paths, commits, check)


def recover(directory: Path, alias: str, repo: Path, commit: str, relative: str, output: Path,
            *, expected: str) -> dict:
    """Publish one verified raw blob recorded in a pinned review, without checkout."""
    from .knowledge import _write_new
    from .legacy import REVIEW, _check, _path, _read, _safe_path

    _check(isinstance(expected, str) and DIGEST.fullmatch(expected), "Pin a trusted review digest")
    _check(isinstance(commit, str) and _OID.fullmatch(commit) and _safe_path(relative),
           "Specify the full commit ID and an exact safe path from the review")
    review = _path(directory)
    report, identity = _read(review / "review.json", REVIEW, expected)
    inventories = report.get("code")
    _check(isinstance(inventories, dict) and isinstance(alias, str) and isinstance(inventories.get(alias), dict),
           "No historical code inventory for this source")
    inventory = inventories[alias]
    commits = inventory.get("commits")
    _check(isinstance(commits, list) and len(commits) <= _COMMITS, "Invalid historical commits")
    extra = inventory.get("local_history", {}).get("commits", [])
    _check(isinstance(extra, list) and len(extra) <= _EXTRA, "Invalid local history")
    matches = [c for c in commits + extra if isinstance(c, dict) and c.get("id") == commit]
    _check(len(matches) == 1 and isinstance(matches[0].get("files"), dict),
           "Select an inspected commit from this source")
    key = matches[0]["files"].get(relative)
    _check(isinstance(key, str) and DIGEST.fullmatch(key), "No recorded version for this path and commit")

    repo, common, algorithm, _, _ = _root(repo)
    dest = _path(output)
    _check(dest.parent.is_dir() and not dest.exists()
           and not any(dest.is_relative_to(root) for root in (repo, common, review))
           and not {".git", ".trialweft"}.intersection(dest.parts),
           "Choose a new file outside the review, repository and metadata")
    _check(len(commit) == new_hash(algorithm, usedforsecurity=False).digest_size * 2
           and _git(repo, "cat-file", "-t", commit) == b"commit\n", "Expected a local commit")
    entries = list(_entries(repo, commit, [relative], set()))
    _check(len(entries) == 1 and entries[0][2] <= _BLOB, "Expected a bounded regular Git blob")
    _, blob, length = entries[0]
    _, data = next(_blobs(repo, algorithm, {blob: length}))
    _check(sha(data) == key, "Historical bytes differ from the pinned review")
    _write_new(dest, data)
    return {"review": identity, "source": alias, "commit": commit, "path": relative,
            "sha256": key, "bytes": len(data)}
