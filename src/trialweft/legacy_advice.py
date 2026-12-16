"""Prioritize review questions without entrusting a model with historical facts."""

from collections import defaultdict
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path

from researchflow.hashing import DIGEST, canonical, read_json, sha
from .knowledge import ALIAS
from .legacy import MAX_FILES, MAX_ROWS, REVIEW, _check, _path, _read, _write


# A fixed vocabulary keeps the request independent of paths, messages, and run data.
_GUIDE = {
    "missing_file": (
        "Can the original bytes still be recovered?",
        "Ask the source owner for a consistent export. Check the original checksum or retain the gap."),
    "conflict": (
        "Which attempts produced the different measurements under the same labels?",
        "Compare raw rows with job receipts, timestamps, units and restart boundaries. Preserve both versions."),
    "branch_mismatch": (
        "Does the reported branch match the checkout used by the job?",
        "Find a full commit and the job's recorded checkout. Check for rewritten branches or incomplete history."),
    "reused_run": (
        "Did these labels identify separate attempts, domains or machines?",
        "Use scheduler IDs, experiment namespaces and output directories to distinguish the attempts."),
    "missing_run": (
        "Which job emitted this measurement?",
        "Look for a tracking export or matching job receipt. Do not infer identity from row order or filenames."),
    "revision": (
        "Can the exact code and working tree be recovered?",
        "Locate a full Git object ID, job snapshot and any local patch. Leave the version unknown if unverified."),
    "shared_history": (
        "Which research objective did this shared code support?",
        "Compare the fork point, actual checkout and commands with each objective. Keep concurrent trajectories separate."),
    "duplicate": (
        "Is this a backup, a repeated log entry or an independent replication?",
        "Check object digests and attempt receipts before counting results. Matching bytes do not prove independence."),
    "extraction": (
        "Can the source owner explain the schema or incomplete records?",
        "Review the exact file issue and original export. Preserve the original and collect any corrected export separately."),
    "missing_seed": (
        "Was a seed recorded or was this a deterministic task?",
        "Check the launcher and resolved configuration. Keep undocumented randomness unknown."),
    "missing_command": (
        "Can the exact invocation and environment be recovered?",
        "Inspect archived batch scripts, argument files and environment locks. Never execute a recovered command blindly."),
    "missing_inputs": (
        "Where are the script, configuration and input versions used by this command?",
        "Check job working directories and launcher logs. Add any recovered files to a new collection for review."),
    "command": (
        "Is there independent evidence this invocation ran?",
        "Match the reported command with a dated job receipt, exit status and artifacts. A command string alone is insufficient."),
    "scope": (
        "Which trajectories, datasets and evaluation rules belong together?",
        "Confirm the objective, split, metric units, step definition and stopping rule with the owner. Exclude unresolved comparisons."),
}
_OBSERVATION = {
    "conflicting measurements for the same reported labels": "conflict",
    "branch and commit disagree in captured history": "branch_mismatch",
    "run label reused across sources": "reused_run",
    "run label has multiple code or command identities": "reused_run",
    "run identity unknown": "missing_run",
    "commit absent or abbreviated": "revision",
    "commit unknown": "revision",
    "commit found in local records outside the captured branch history": "revision",
    "commit reachable through multiple histories": "shared_history",
    "repeated measurement, possible duplicate": "duplicate",
    "seed unknown": "missing_seed",
    "command unknown": "missing_command",
    "command references a path outside this source selection": "missing_inputs",
    "command quoting incomplete": "missing_command",
    "reported command, execution not verified": "command",
}
_DUP = "identical bytes elsewhere, possible duplicate"


def _questions(report, sources, *, include_files=False):
    files = report.get("files")
    _check(isinstance(files, list) and 1 <= len(files) <= MAX_FILES, "Invalid file inventory")
    seen, affected = set(), defaultdict(list)
    total = 0
    for file in files:
        _check(isinstance(file, dict) and isinstance(file.get("source"), str), "Invalid source entry")
        alias = file["source"]
        if alias not in sources:
            continue
        observations = file.get("observations")
        _check(isinstance(observations, list), "Invalid observation list")
        total += len(observations)
        _check(total <= MAX_ROWS, "Too many measurements")
        for entry in (file, *observations):
            _check(isinstance(entry, dict) and isinstance(entry.get("id"), str)
                   and DIGEST.fullmatch(entry["id"]) and entry["id"] not in seen,
                   "Invalid or duplicate file or observation ID")
            seen.add(entry["id"])
            issues = entry.get("issues")
            _check(isinstance(issues, list) and all(isinstance(i, str) for i in issues), "Invalid issue list")
            ref = {"source": alias, "file_id": file["id"]}
            if entry is file:
                flags = {"scope"}
                if not file.get("digest"):
                    flags.add("missing_file")
                if _DUP in issues:
                    flags.add("duplicate")
                if file.get("digest") and any(i != _DUP for i in issues):
                    flags.add("extraction")
            else:
                ref["observation_id"] = entry["id"]
                flags = {_OBSERVATION.get(i, "extraction") for i in issues}
            for code in flags:
                affected[code].append(ref)
    _check({r["source"] for r in affected["scope"]} == set(sources), "No files for a selected source")
    questions = []
    for code, (question, action) in _GUIDE.items():
        if affected[code]:
            refs = affected[code]
            questions.append({"id": f"Q{len(questions)+1}", "category": code, "question": question,
                              "next_step": action, "affected_records": len(refs),
                              "examples": refs[:5], "examples_truncated": len(refs) > 5})
            if include_files:
                questions[-1]["files"] = sorted({ref["file_id"] for ref in refs})
    return questions


def _prioritize(questions):
    from researchflow import narrative_model as nm

    scheme, host, port, path, model, key, base, options = nm._request_config("legacy")
    if host not in ("127.0.0.1", "::1") or scheme not in ("http", "https"):
        raise ValueError
    ids = [q["id"] for q in questions]
    inputs = [{k: q[k] for k in ("id", "category", "affected_records")} for q in questions]
    schema = {"type": "object", "properties": {
        "priority": {"type": "array", "items": {"type": "string", "enum": ids},
                     "minItems": 1, "maxItems": min(3, len(ids))}},
        "required": ["priority"], "additionalProperties": False}
    prompt = {"messages": [
        {"role": "system", "content": "Select up to three distinct review question IDs to investigate first "
         "when reconstructing incomplete research records. Prioritize risks of false attribution, "
         "conflicting results and lost evidence. Counts alone are not severity. Return JSON only."},
        {"role": "user", "content": canonical(inputs).decode()}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "review_priority", "strict": True, "schema": schema}}}
    body = canonical({**prompt, **(options or {}), "model": model, "temperature": 0, "max_tokens": 256, "stream": False})
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    conn = (HTTPSConnection if scheme == "https" else HTTPConnection)(host, port, timeout=90)
    try:
        conn.request("POST", path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError
        raw = response.read(32769)
    finally:
        conn.close()
    if len(raw) > 32768:
        raise ValueError
    choice = read_json(raw)["choices"][0]
    if choice.get("finish_reason") not in (None, "stop"):
        raise ValueError
    result = read_json(choice["message"]["content"].encode())
    if not isinstance(result, dict) or result.keys() != {"priority"}:
        raise ValueError
    priority = result["priority"]
    if (not isinstance(priority, list) or not 1 <= len(priority) <= 3
            or any(label not in ids for label in priority) or len(set(priority)) != len(priority)):
        raise ValueError
    return {"priority": priority, "verification": "unverified", "prompt_sha256": sha(canonical(prompt)),
            **nm._catalog_receipt(base, model, options)}


def advise(directory: Path, output: Path, *, expected: str, sources: list[str], model: bool = False) -> dict:
    """Write a new advisory file. No provider access unless explicitly requested."""
    _check(isinstance(expected, str) and DIGEST.fullmatch(expected), "Supply the full trusted review SHA-256")
    _check(type(model) is bool and isinstance(sources, list) and 1 <= len(sources) <= 64
           and all(isinstance(alias, str) and ALIAS.fullmatch(alias) for alias in sources)
           and len(set(sources)) == len(sources), "Select distinct source aliases")
    output = _path(output)
    _check(not output.exists() and output.parent.is_dir() and ".trialweft" not in output.parts,
           "Choose a new advisory file outside project metadata")
    report, digest = _read(Path(directory) / "review.json", REVIEW, expected)
    _check(isinstance(report.get("collections"), dict) and set(sources) <= report["collections"].keys(),
           "Unknown source in this review")
    questions = _questions(report, sources)
    status, suggestion = "not_requested", None
    if model:
        try:
            suggestion = _prioritize(questions)
            status = "unverified"
        except ImportError:
            status = "install_trialweft_integrations"
        except (ValueError, OSError, HTTPException, AttributeError, KeyError, TypeError, IndexError,
                OverflowError, RecursionError):
            status = "local_provider_or_validation_failure"
    payload = {"schema_version": "trialweft.legacy-advice.v1", "review_sha256": digest, "sources": sorted(sources),
               "questions": questions, "model_status": status, "model_suggestion": suggestion,
               "notice": "Review prompts only. No assignments, measurements or missing facts were changed."}
    return {"sha256": _write(output, payload), "review_sha256": digest, "questions": len(questions),
            "model_status": status, "model_suggestion": suggestion}
