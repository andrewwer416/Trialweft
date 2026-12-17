"""Carry explicit choices forward only when their recorded evidence still matches."""

from collections import defaultdict
from pathlib import Path

from .legacy import DECISIONS, REVIEW, _allocate, _check, _path, _read, _template, _write


def _context(report):
    runs = defaultdict(set)
    copies = defaultdict(set)
    files = {}
    for f in report["files"]:
        files[f["id"]] = {k: v for k, v in f.items() if k not in {"preview", "mtime_ns"}}
        copies[f["digest"]].add(f["id"])
        for row in f["observations"]:
            if row["run"]:
                runs[row["run"]].add(row["id"])
    return files, runs, copies


def revisit(previous, assignments, directory, output, *, prior, expected):
    """Produce a draft and list which files need review, without changing either input."""
    old, first = _read(Path(previous) / "review.json", REVIEW, prior)
    new, last = _read(Path(directory) / "review.json", REVIEW, expected)
    choices, choice_pin = _read(Path(assignments), DECISIONS)
    _allocate(old, choices, first, allow_empty=True)
    draft = _template(new, last)
    original, before, copies = _context(old)
    current, after, now = _context(new)
    answers = {a["id"]: a for a in choices["files"]}

    previous_paths = {(f["source"], f["path"]): f for f in old["files"]}
    current_times = {f["id"]: f.get("mtime_ns") for f in new["files"]}
    changed_runs = {run for run in after if before[run] != after[run]}
    changed_copies = {digest for digest in now if copies[digest] != now[digest]}
    changed_history = {alias for alias, tree in new["history"].items() if old["history"].get(alias) != tree}

    def reasons(f):
        fid, alias = f["id"], f["source"]
        if fid not in original:
            return ["content or availability changed" if (alias, f["path"]) in previous_paths else "new path"]
        changes = []
        older = original[fid]
        if older != f:
            if older.get("interpretation") != f.get("interpretation"):
                changes.append("reviewer mapping changed")
            previous_code = {row["id"]: row.get("reconstruction") for row in older["observations"]}
            if any(row["id"] in previous_code and row.get("reconstruction") != previous_code[row["id"]]
                   for row in f["observations"]):
                changes.append("code candidates or supporting context changed")
            if not changes:
                changes.append("extracted evidence or issues changed")
        if alias in changed_history:
            changes.append("captured Git history changed")
        if f["digest"] and f["digest"] in changed_copies:
            changes.append("set of identical copies changed")
        if any(r["run"] in changed_runs for r in f["observations"]):
            changes.append("other records for a reported run changed")
        return changes

    differences = {key: reasons(file) for key, file in current.items()}
    stable = {key for key, changes in differences.items() if not changes}
    kept, inspect, explanations, retimed = [], [], [], []
    for entry in draft["files"]:
        fid = entry["id"]
        answer = answers.get(fid, {})
        refs = {v["support"] for v in answer.get("annotations", {}).values() if v["support"]}
        named = {"source": entry["source"], "path": entry["path"]}
        previous_file = previous_paths.get((entry["source"], entry["path"]))
        if fid in original and previous_file.get("mtime_ns") != current_times[fid]:
            retimed.append({**named, "previous_ns": previous_file.get("mtime_ns"), "current_ns": current_times[fid]})
        refs.update(answer.get("bindings", {}).values())
        if fid in stable and refs <= stable:
            entry.update(answer)
            kept.append(named)
        else:
            inspect.append(named)
            change = {**named, "reasons": differences[fid]}
            if refs - stable:
                change["reasons"].append("supporting reference changed or disappeared")
            digest = current[fid]["digest"]
            if digest and fid not in original and copies[digest]:
                # Identical bytes could be copies from unrelated jobs. Never transfer choices by digest alone.
                change["prior_matches"] = len(copies[digest])
                change["prior_examples"] = [{"source": original[key]["source"], "path": original[key]["path"]}
                                            for key in sorted(copies[digest])[:8]]
            explanations.append(change)
    paths = {(f["source"], f["path"]) for f in current.values()}
    removed = [{"source": f["source"], "path": f["path"]} for f in original.values()
               if (f["source"], f["path"]) not in paths]
    _allocate(new, draft, last, allow_empty=True)
    dest = _path(output)
    _check(".trialweft" not in dest.parts, "Choose a new draft outside project metadata")
    return {"sha256": _write(dest, draft), "previous_sha256": first, "review_sha256": last,
            "previous_assignments_sha256": choice_pin, "unchanged": kept,
            "needs_review": inspect, "removed": removed,
            "changes": explanations, "mtime_changes": retimed,
            "next": "Load this draft in the new review and check every assignment before applying."}
