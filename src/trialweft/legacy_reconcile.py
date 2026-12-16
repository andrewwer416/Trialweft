"""Cross-review conflicts and copies, with a pinned index and no inferred job identity."""

from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
import os
from pathlib import Path

from researchflow.hashing import DIGEST, canonical, read_json, sha
from .knowledge import _write_new
from .legacy import (MAX_FILES, MAX_JSON, MAX_ROWS, REVIEW, _check, _path, _read, _safe_path,
                     _stage, _write)
from .legacy_extract import _label

SET = "trialweft.review-set.v1"
INDEX = "trialweft.reconciliation.v1"
_MAX_FILES = 100_000
_MAX_ROWS = 250_000
_MAX_INPUT = 512 * 1024 * 1024
_MAX_INDEX = 256 * 1024 * 1024
_MAX_CASE = 64 * 1024 * 1024


def _sources(reviews, expected, manifest):
    if manifest is not None:
        _check(not reviews and not expected, "Choose a review set or positional reviews with matching digests")
        doc, _ = _read(manifest, SET)
        _check(set(doc) == {"schema_version", "reviews"} and isinstance(doc["reviews"], list)
               and all(isinstance(f, dict) and set(f) == {"path", "sha256"} and _safe_path(f["path"])
                       for f in doc["reviews"]), "Use relative review directories and their original digests")
        reviews = [manifest.parent / f["path"] for f in doc["reviews"]]
        expected = [f["sha256"] for f in doc["reviews"]]
    _check(2 <= len(reviews) <= 2000 and expected and len(expected) == len(reviews)
           and all(isinstance(key, str) and DIGEST.fullmatch(key) for key in expected)
           and len(set(expected)) == len(expected), "Provide 2–2,000 distinct review pins in input order")
    return sorted((pin, _path(p)) for p, pin in zip(reviews, expected, strict=True))


def _collect(inputs):
    versions, groups, coverage = defaultdict(list), defaultdict(list), Counter()
    paths = {}
    total = 0
    for pin, directory in inputs:
        path = _path(directory / "review.json")
        total += path.stat().st_size
        _check(total <= _MAX_INPUT, "Select up to 512 MiB of pinned reviews")
        report, _ = _read(path, REVIEW, pin)
        files = report["files"]
        _check(isinstance(files, list) and len(files) <= MAX_FILES, "Invalid review file list")
        coverage["files"] += len(files)
        _check(coverage["files"] <= _MAX_FILES, "Choose at most 100,000 paths")
        seen, count = set(), 0
        for f in files:
            source, relative, key = f["source"], f["path"], f["digest"]
            _check(isinstance(source, str) and _safe_path(relative) and isinstance(key, str)
                   and (not key or DIGEST.fullmatch(key)) and source in report["collections"]
                   and (source, relative) not in seen and isinstance(f["observations"], list)
                   and f["id"] == sha(canonical([source, relative, key])), "Invalid review source or file")
            seen.add((source, relative))
            if not key:
                coverage["missing"] += 1
                continue
            versions[key].append((pin, f["id"]))
            paths[pin, f["id"]] = {"review": pin, "source": source, "path": relative, "digest": key,
                                   "file_id": f["id"]}
            count += len(f["observations"])
            _check(count <= MAX_ROWS and coverage["observations"] + count <= _MAX_ROWS,
                   "Choose at most 250,000 measurements with up to 6,000 in each review")
            for row in f["observations"]:
                if not row["run"]:
                    coverage["anonymous"] += 1
                    continue
                _check(_label(row["run"]) and _label(row["metric"]) and type(row["value"]) in (int, float)
                       and isinstance(row["id"], str) and DIGEST.fullmatch(row["id"])
                       and all(x is None or type(x) is int for x in [row["seed"], row["step"]]),
                       "Invalid reported measurement")
                labels = row["run"], row["metric"], row["seed"], row["step"]
                ref = {"observation": row["id"], "locator": row["locator"], "value": row["value"],
                       "commit": row["commit"], "branch": row["branch"],
                       "command_sha256": sha(row["command"].encode()) if row["command"] else "",
                       "script_sha256": row.get("script_sha256", ""),
                       "mapping_sha256": row.get("mapping_sha256", "")}
                groups[labels].append((pin, f["id"], ref))
        coverage["observations"] += count
    coverage["reviews"] = len(inputs)
    coverage["distinct_files"] = len(versions)
    return versions, groups, paths, coverage


def _cases(versions, groups, paths):
    for labels in sorted(groups, key=canonical):
        rows = groups[labels]
        if len(rows) < 2 or all(r[0] == rows[0][0] for r in rows):
            continue
        values = {r["value"] for _, _, r in rows}
        changes = [k for k in ("commit", "branch", "command_sha256", "mapping_sha256", "script_sha256")
                   if len({r[k] for _, _, r in rows if r[k]}) > 1]
        yield {"kind": "conflict" if len(values) > 1 else "repeat",
               "run": labels[0], "metric": labels[1], "seed": labels[2], "step": labels[3],
               "differences": changes, "references": [{**paths[pin, fid], **ref} for pin, fid, ref in rows]}
    for key in sorted(versions):
        refs = versions[key]
        if len(refs) > 1 and any(pin != refs[0][0] for pin, _ in refs):
            yield {"kind": "same_bytes", "digest": key, "references": [paths[ref] for ref in refs]}


def _page(stats, samples, pin):
    cards = "".join(f"<div><b>{stats[key]:,}</b>{label}</div>" for key, label in (
        ("reviews", "Reviews"), ("files", "File entries"), ("conflict", "Conflicting groups"),
        ("repeat", "Repeated groups"), ("same_bytes", "Shared digests"), ("anonymous", "Anonymous rows")))
    rows = []
    for item in samples:
        label = escape(item.get("run", "")+" · "+item.get("metric", "")) if "run" in item else item["digest"][:16]
        refs = item["references"]
        values = " · ".join(escape(str(v)) for v in sorted({r["value"] for r in refs})[:6]) if "run" in item else ""
        lines = "".join("<li>"+escape(f'{r["source"]} / {r["path"]} {r.get("locator","")}')+
                        f' · review <code>{r["review"][:12]}</code></li>' for r in refs[:6])
        rows.append(f'<details><summary>{item["kind"].replace("_"," ")} · {label} · {len(refs)} entries</summary>'
                    f'{values}<ul>{lines}</ul></details>')
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Across reviews · Trialweft</title>
<style>body{{background:#f4f6f0;color:#12373c;font:16px/1.55 system-ui;margin:32px auto;padding:0 5%;max-width:960px;overflow-wrap:anywhere}}
h1{{font:40px Georgia;margin:12px 0}}small,summary,a{{color:#00695f;font-weight:650}}
section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(138px,1fr));gap:8px}}
div,details{{padding:14px;background:white;border:1px solid #c9d8d1;border-radius:10px;margin-bottom:6px}}
div b{{display:block;font-size:26px}}summary{{cursor:pointer}}p{{max-width:80ch}}</style>
<small>Trialweft · Private comparison</small><h1>Across reviews</h1><section>{cards}</section>
<p>Matching labels can belong to different jobs. A conflict groups the same reported run, metric, seed and step with
different values across reviews. Repeated values do not establish replication. Missing fields and units need review.</p>
<p>Showing up to 30 cases per category and six sources per case. Use <code>trialweft legacy find</code> for all references
to a specific run or source digest. See the <a href="report.json">receipt</a> and <a href="findings.jsonl">full index</a>.</p>
{''.join(rows)}<p>Report SHA-256 <code>{pin}</code></p></html>""".encode()


def reconcile(reviews, output, *, expected=None, manifest=None):
    inputs = _sources(reviews, expected, manifest)
    with _stage(output, [p for _, p in inputs]) as stage:
        versions, groups, paths, stats = _collect(inputs)
        digest, size, samples = sha256(), 0, defaultdict(list)
        with (stage / "findings.jsonl").open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            for item in _cases(versions, groups, paths):
                line = canonical(item) + b"\n"
                size += len(line)
                _check(len(line) <= _MAX_CASE and size <= _MAX_INDEX, "Split the review set into smaller batches")
                digest.update(line)
                stream.write(line)
                kind = item["kind"]
                stats[kind] += 1
                if len(samples[kind]) < 30:
                    samples[kind].append(item)
        summary = {k: stats[k] for k in ("reviews", "files", "missing", "distinct_files", "observations",
                                          "anonymous", "conflict", "repeat", "same_bytes")}
        report = {"schema_version": INDEX, "reviews": [key for key, _ in inputs],
                  "summary": summary, "findings_sha256": digest.hexdigest()}
        pin = _write(stage / "report.json", report)
        _write_new(stage / "index.html", _page(stats, samples["conflict"]+samples["repeat"]+samples["same_bytes"], pin))
    return {**summary, "sha256": pin, "index": str(output.resolve() / "index.html")}


def find(directory, *, expected, run=None, digest=None, limit=20, offset=0):
    _check(isinstance(expected, str) and DIGEST.fullmatch(expected), "Use the original report SHA-256")
    report, _ = _read(directory / "report.json", INDEX, expected)
    _check((bool(run) != bool(digest)) and (_label(run) if run else DIGEST.fullmatch(digest))
           and 1 <= limit <= 100 and offset >= 0, "Choose one run or SHA-256 and pages of 1–100 references")
    path = _path(directory / "findings.jsonl")
    hasher, total, results, count = sha256(), 0, [], 0
    import stat
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as data:
        _check(stat.S_ISREG(os.fstat(data.fileno()).st_mode), "Expected a regular index")
        while line := data.readline(_MAX_CASE+1):
            total += len(line)
            _check(len(line) <= _MAX_CASE and total <= _MAX_INDEX, "Unexpected index size")
            hasher.update(line)
            entry = read_json(line)
            if not isinstance(entry, dict):
                raise ValueError("Invalid reconciliation entry")
            if (run and entry.get("run") == run) or (digest and entry.get("digest") == digest):
                for ref in entry["references"]:
                    if offset <= count < offset+limit:
                        results.append({**{k:v for k,v in entry.items() if k != "references"}, **ref})
                    count += 1
    _check(hasher.hexdigest() == report["findings_sha256"], "Reconciliation index changed")
    return {"sha256": expected, "total_references": count, "offset": offset, "results": results}


def register(actions):
    cmd = actions.add_parser("reconcile", help="Find cross-batch conflicts, repetitions and identical files")
    cmd.add_argument("output", type=Path)
    cmd.add_argument("reviews", type=Path, nargs="*")
    cmd.add_argument("--expected", action="append")
    cmd.add_argument("--manifest", type=Path)
    cmd = actions.add_parser("find", help="Find cross-review cases by exact run or shared file digest")
    cmd.add_argument("directory", type=Path)
    cmd.add_argument("--expected", required=True)
    query = cmd.add_mutually_exclusive_group(required=True)
    query.add_argument("--run")
    query.add_argument("--digest")
    cmd.add_argument("--offset", type=int, default=0)
    cmd.add_argument("--limit", type=int, default=20)


def execute(args):
    if args.action == "reconcile":
        return reconcile(args.reviews, args.output, expected=args.expected, manifest=args.manifest)
    return find(args.directory, expected=args.expected, run=args.run, digest=args.digest,
                offset=args.offset, limit=args.limit)
