"""Bounded competing code hypotheses. Times, filenames and Git tips never select a winner."""

from collections import defaultdict
from pathlib import PurePosixPath
import re
import shlex

from researchflow.hashing import canonical, sha
from .graph_documents import _CREDENTIAL

_MAX_SHOWN = 24
_WORD = re.compile(r"[a-zA-Z0-9_./@%:+-]+")
_DIGITS = re.compile(r"(?<![a-zA-Z0-9_])[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?![A-Za-z0-9_])")
_SCRIPT = re.compile(r"[^\s\\]+[.](?:py|sh|r|jl|m|js|ps1|ipynb|sql|bash|ts)", re.I)


def _tokens(text):
    return {w.rstrip(".:") for w in _WORD.findall(text)}


def _scripts(tokens):
    return {PurePosixPath(t).name for t in tokens if _SCRIPT.fullmatch(t)}


def _notes(files):
    """Look only inside opted-in excerpts. Preserve identities of edited numeric reports."""
    by_label, similar = defaultdict(list), defaultdict(list)
    for f in files:
        text = f.get("preview", "")
        if not text:
            continue
        for segment in re.split(r"[\n;]|(?<=[.?!])\s+", text):
            tokens = _tokens(segment)
            scripts = _scripts(tokens)
            if scripts:
                for term in tokens:
                    if len(term) >= 4:
                        by_label[term].append((f["id"], scripts))
        if PurePosixPath(f["path"]).suffix.lower() in {".md", ".rst", ".txt"}:
            body = " ".join(text.split())
            template = _DIGITS.sub("#", body)
            if len(template) >= 50 and body != template:
                similar[template].append((body, f))
    for group in similar.values():
        if len({body for body, f in group}) > 1:
            for _, f in group:
                f["issues"].append("similar text with changed numbers, compare the original reports")
    return by_label


def _versions(code):
    versions = defaultdict(list)
    for alias, inventory in sorted(code.items()):
        for f in inventory["files"]:
            if f["digest"]:
                versions[f["digest"]].append({"source": alias, "path": f["path"], "status": f["status"]})
        for c in inventory["commits"] + inventory.get("local_history", {}).get("commits", []):
            for path, digest in c["files"].items():
                versions[digest].append({"source": alias, "path": path, "commit": c["id"],
                                         "committed_at": c["committed_at"],
                                         **({"local_origin": c["origin"]} if "origin" in c else {})})
    return dict(versions)


def link(report, code):
    """Resolve literal clues to distinct content versions, preserving contrary evidence."""
    files = report["files"]
    versions = _versions(code)
    report["code"] = code
    report["versions"] = versions
    by_name, by_commit = defaultdict(set), defaultdict(set)
    for digest, origins in versions.items():
        for origin in origins:
            by_name[PurePosixPath(origin["path"]).name].add(digest)
            if "commit" in origin:
                by_commit[origin["commit"]].add(digest)
    origin_hashes = {digest: sha(canonical(origins)) for digest, origins in versions.items()}
    notes = _notes(files)
    count = ambiguous = unknown = 0
    for f in files:
        for row in f["observations"]:
            try:
                command = _scripts(shlex.split(row["command"]))
            except ValueError:
                command = set()
            mentions = [(key, names) for key, names in notes.get(row["run"], [])
                        if names and key != f["id"]]
            named = {s for _, names in mentions for s in names}
            reported = by_commit.get(row["commit"].lower(), set())
            direct = {key for name in command for key in by_name.get(name, ())}
            indirect = {key for name in named for key in by_name.get(name, ())}
            # Do not interpret an unrelated config at the same commit as an entry point.
            pool = direct | indirect
            if not command and not named:
                pool = set(reported)
            declared = row.get("script_sha256", "")
            saved_cell = row.get("notebook", {}).get("saved_source_sha256", "")
            pool.update(d for d in (declared, saved_cell) if d in versions)
            ordered = sorted(pool, key=lambda d: (d != declared, d not in reported, d != saved_cell, d not in direct, d))
            candidates = {}
            for digest in ordered[:_MAX_SHOWN]:
                reasons = []
                if digest == declared:
                    reasons.append("exact reported script SHA-256")
                if digest == saved_cell:
                    reasons.append("same bytes as saved notebook cell")
                if digest in reported:
                    reasons.append("bytes present at reported commit")
                if digest in direct:
                    reasons.append("script name in command")
                if digest in indirect:
                    reasons.append("script name near run label in excerpt")
                candidates[digest] = reasons
            if len(pool) > 1:
                ambiguous += 1
            elif not pool:
                unknown += 1
            count += 1
            context = sha(canonical([[origin_hashes[d] for d in ordered], sorted(k for k, _ in mentions)]))
            flags = []
            if declared and declared not in versions:
                flags.append("reported script hash absent from inspected bytes")
            if declared and reported and declared not in reported:
                flags.append("reported script hash absent at the reported commit in this inventory")
            if command and not direct:
                flags.append("command script absent from inspected versions")
            if command and row["reachable_from"] and not reported.intersection(direct):
                flags.append("no inspected script with that name at the reported commit")
            if len(ordered) > _MAX_SHOWN:
                flags.append("only the first 24 candidate versions are displayed")
            row["reconstruction"] = {"candidates": candidates, "total": len(pool), "context": context,
                                     "issues": flags}
    report["summary"]["code"] = {"distinct_versions": len(versions), "observations": count,
                                  "multiple_candidates": ambiguous, "no_candidate": unknown,
                                  "one_candidate": count - ambiguous - unknown,
                                  "working_only": sum(all("commit" not in o for o in origins)
                                                      for origins in versions.values())}


def reviewed(report, row, assessments):
    """Keep unselected origins in the private review. Export only deliberate reviewer assertions."""
    info = row.get("reconstruction", {})
    candidates = info.get("candidates", {})
    if not isinstance(assessments, dict) or not assessments.keys() <= candidates.keys():
        raise ValueError("Assess only code versions suggested for this observation")
    data = {k: v for k, v in row.items() if k != "reconstruction"}
    data["candidate_count"] = info.get("total", 0)
    selected = []
    for digest, choice in sorted(assessments.items()):
        origins = report["versions"][digest]
        if (not isinstance(choice, dict) or choice.keys() != {"position", "note", "origin"}
                or choice["position"] not in ("possible", "unlikely", "undetermined")
                or not isinstance(choice["note"], str) or not choice["note"].strip()
                or len(choice["note"]) > 1000 or not choice["note"].isprintable()
                or _CREDENTIAL.search(choice["note"]) or type(choice["origin"]) is not int
                or not 0 <= choice["origin"] < len(origins)):
            raise ValueError("Each code assessment needs a valid origin, a position and a short explanation")
        origin = origins[choice["origin"]]
        selected.append({**choice, "digest": digest, "origin": origin,
                         "collection": report["collections"][origin["source"]],
                         "basis": candidates[digest]})
    if selected:
        data["assessments"] = selected
    return data
