"""Searchable records for a verified local project. File contents are opt-in.

The selected fields omit environment, arbitrary settings, parameters and metadata.
Pattern checks are a precaution. Only index material authorized for local search.
"""

from pathlib import Path
import re

from researchflow.decisions import REVIEW_FIELDS
from researchflow.hashing import canonical, read_file, sha

from .graph_documents import _CREDENTIAL, _safe
from .handoff import _check_stable, _scan
from .project import Project


_TEXT_TYPES = {".txt", ".md", ".rst", ".csv", ".tsv", ".json", ".jsonl"}
_MAX_PREVIEW_BYTES = 256 * 1024
_PRIVATE = re.compile(r"\b(?:basic|bearer)\s+\S+|https?://\S*\?", re.I)
_ALIAS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")


def _text(value: str, limit: int) -> str:
    if _PRIVATE.search(value) or _CREDENTIAL.search(value):
        return "[sensitive content withheld]"
    value = " ".join(value.split())
    if len(value) > limit:
        return value[:limit - 12] + " [truncated]"
    return value


def _preview(project: Project, item: dict) -> str:
    path = Path(item["path"])
    if path.suffix.lower() not in _TEXT_TYPES or not all(_safe(part) for part in path.parts):
        return ""
    size = item["size"]
    if size > _MAX_PREVIEW_BYTES:
        return "[preview omitted: file exceeds 256 KiB]"
    raw = read_file(project.root / "datasets" / "objects" / item["sha256"], limit=size)
    if len(raw) != size or sha(raw) != item["sha256"]:
        raise ValueError("Artifact changed during graph extraction")
    try:
        value = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ""
    if any(not c.isprintable() and c not in "\n\r\t" for c in value):
        return ""
    return _text(value, 4096)


def _decision_text(decision: dict) -> str:
    report = decision["comparison"]
    delta = report["mean_delta"]
    effect = f"mean candidate minus baseline {delta}" if delta is not None else "no eligible mean difference"
    outcome = "met" if report["met"] else "did not meet"
    parts = [
        f"Exploratory {decision['status']} decision to {decision['disposition']}.",
        _text(report["question"], 1000),
        f"Across {len(report['pairs'])} complete pairs for {report['metric']}, {effect}. "
        f"The candidate {outcome} the advancement rule.",
        "Rationale: " + _text(decision["rationale"], 2000),
        "Follow-up: " + _text(decision["follow_up"] or "unspecified", 1500),
        "This local assessment grants no independent scientific approval or deployment authorization.",
    ]
    review = [f"{label} · {_text(decision[field], 512)}" for field, label in REVIEW_FIELDS.items()
              if field in decision]
    if review:
        parts.extend(["Self-reported review details.", *review])
    if decision["status"] == "superseded":
        parts.append(f"Replaced by decision {decision['superseded_by']}.")
    reasons = list(dict.fromkeys(report["blockers"] + decision["reasons"]))
    if reasons:
        parts.append("Limitations: " + _text(" ".join(reasons), 1200))
    if report.get("violations"):
        violations = (f"Seed {v['seed']} {v['metric']} {v['value']} exceeded {v['maximum']}."
                      for v in report["violations"])
        parts.append("Candidate limit violations: " + _text(" ".join(violations), 1200))
    return " ".join(parts)


def records(alias: str, project: Project, *, include_text: bool = False) -> tuple[list[dict], list[dict]]:
    """Return nodes and edges at a stable inventory. Reject missing or corrupted data."""
    if not isinstance(alias, str) or not _ALIAS.fullmatch(alias) or type(include_text) is not bool:
        raise ValueError("Use a valid project alias and an explicit boolean for text previews")
    receipt, files, counts = _scan(project)
    nodes, edges = [], []

    def key(kind, identity):
        return f"{alias}:{kind}:{identity}"

    def edge(source, relation, target):
        edges.append({"source": source, "relation": relation, "target": target})

    def add(kind, identity, title, text, source, digest, status):
        node_id = key(kind, identity)
        nodes.append({"id": node_id, "project": alias, "kind": kind, "title": _text(title, 160),
                      "text": _text(text, 8192), "source": _text(f"{alias} / {source}", 1024),
                      "digest": digest, "status": status})
        if kind != "project":
            edge(key("project", "root"), "contains", node_id)
        return node_id

    add("project", "root", project.name,
        f"{project.name} has {counts['dataset_versions']} dataset versions, {counts['plans']} plans, "
        f"{counts['runs']} runs and {counts['decisions']} exploratory decisions.",
        f"Project inventory {receipt['sha256']}", receipt["sha256"], "verified")

    datasets = {d["id"]: d for d in project.datasets.list()}
    for version, dataset in datasets.items():
        name = dataset["name"]
        parent_names = ", ".join(datasets[p]["name"] for p in dataset["parents"])
        dvc = dataset["metadata"].get("dvc")
        registry = ""
        if isinstance(dvc, dict) and dvc.get("schema_version") == "trialweft.dvc.v1":
            registry = f" DVC registry {dvc.get('registry_alias')} at {dvc.get('registry_commit')}."
        ref = add("dataset", version, f"{name} · {version[:12]}",
                  f"{name} dataset with {dataset['file_count']} files and {dataset['size']} bytes. "
                  f"{_text(dataset['message'], 4000)}"
                  + (f" Derived from {parent_names}." if parent_names else "") + registry,
                  f"Dataset {name} {version}", version, "verified")
        if "legacy_schema" in dataset["metadata"]:
            from .legacy_graph import extend
            extend(project, dataset, version, ref, add, edge)
        for parent in dataset["parents"]:
            edge(ref, "derived_from", key("dataset", parent))
        for item in project.datasets.get(version)["files"]:
            path = _text(item["path"], 512)
            blob = item["sha256"]
            # Distinct paths and versions retain their own citations even when bytes match.
            identity = sha(canonical([version, item["path"]]))
            preview = _preview(project, item) if include_text else ""
            file_ref = add("artifact", identity, path,
                           f"{path} in dataset {name}. {item['size']} bytes. {preview}",
                           f"Dataset {version} / {path} / SHA-256 {blob}", blob, "verified")
            edge(ref, "contains_file", file_ref)

    plans = {p["id"]: p for p in project.experiments.plans()}
    for identity, plan in plans.items():
        inputs = ", ".join(f"{role} uses {datasets[digest]['name']}" for role, digest in plan["inputs"].items())
        limits = ", ".join(f"{metric} at most {value}" for metric, value in plan.get("candidate_limits", {}).items())
        seeds = f"Planned seeds: {_text(str(plan['seeds']), 512)}." if "seeds" in plan else ""
        question = _text(plan["question"], 3000)
        ref = add("plan", identity, question,
                  f"{question} Paired baseline and candidate. Goal: {plan['direction']} {plan['metric']} "
                  f"by more than {plan['margin']}. {seeds} "
                  + (f"Candidate limits: {_text(limits, 1000)}. " if limits else "") + f"Inputs: {inputs}.",
                  f"Experiment plan {identity}", identity, "exploratory")
        if "previous_plan" in plan:
            edge(ref, "revises", key("plan", plan["previous_plan"]))
            nodes[-1]["text"] += " Revision reason: " + _text(plan["change_reason"], 1000)
        for dataset_id in dict.fromkeys(plan["inputs"].values()):
            edge(ref, "uses", key("dataset", dataset_id))

    runs = {r["id"]: r for r in project.experiments.runs()}
    for identity, run in runs.items():
        plan = plans[run["plan_id"]]
        arm = f"{run['arm']} seed {run['seed']}"
        revision = run["revision"]
        citation = f"Run {identity} / revision {revision}"
        question = _text(plan["question"], 500)
        outcome = run["status"]
        failure = f" Failure type {run['failure_type']}." if run["failure_type"] else ""
        values = ", ".join(f"{name} {value}" for name, value in run["metrics"].items())
        ref = add("run", identity, f"{arm} · {question}",
                  f"{question} {arm} {outcome}.{failure} Primary metric {plan['metric']}. "
                  f"Recorded metrics: {values or 'none'}.", citation, revision, outcome)
        tracking = run["parameters"].get("tracking_snapshot_dataset_id")
        if tracking:
            edge(ref, "recorded_from", key("dataset", tracking))
        edge(ref, "attempts", key("plan", run["plan_id"]))
        for metric, value in run["metrics"].items():
            measurement = sha(canonical([revision, metric]))
            role = "Primary" if metric == plan["metric"] else "Secondary"
            observed = add("metric", measurement, f"{metric} = {value} · {arm}",
                           f"{question} {arm} {outcome}. {role} metric {metric} measured {value}.",
                           f"{citation} / {metric}", revision, outcome)
            edge(ref, "reports", observed)

    def detail(parent, kind, relation, title, text, citation, status, occurrence=0):
        identity = [parent, kind, text]
        if occurrence:
            identity.append(occurrence)
        child_id = sha(canonical(identity))
        child = add(kind, child_id, title, text, citation, "", status)
        edge(parent, relation, child)

    def assessment(parent, report, citation, status, reasons=()):
        for message in dict.fromkeys([*report["blockers"], *reasons]):
            detail(parent, "limitation", "has_limitation", "Review limitation", message, citation, status)
        # Duplicate candidate attempts can yield identical breaches. Preserve
        # every observation even when the comparison is blocked by duplicates.
        seen = {}
        for item in report.get("violations", ()):
            message = (f"Seed {item['seed']} · {item['metric']} measured {item['value']}, "
                       f"above the maximum of {item['maximum']}.")
            occurrence = seen.get(message, 0)
            detail(parent, "violation", "reports_violation", item["metric"], message, citation, status, occurrence)
            seen[message] = occurrence + 1

    # Keep the recorded comparison separate from any later, unreviewed evidence.
    needs_comparison = set(plans)
    for decision in project.decisions.queue():
        identity = decision["id"]
        report = decision["comparison"]
        ref = add("decision", identity, f"{decision['disposition'].capitalize()} · {report['question']}",
                  _decision_text(decision), f"Decision {identity} / {decision['created_at']}",
                  identity, decision["status"])
        edge(ref, "evaluates", key("plan", decision["plan_id"]))
        citation = f"Decision {identity}"
        if decision["status"] not in ("superseded", "stale"):
            needs_comparison.discard(decision["plan_id"])
        if decision["follow_up"]:
            detail(ref, "follow_up", "records_follow_up", "Recorded next step", decision["follow_up"],
                   citation, decision["status"])
        for field, label in REVIEW_FIELDS.items():
            if field in decision:
                detail(ref, field, "records_" + field, f"{label} · self-reported",
                       decision[field], citation, decision["status"])
        assessment(ref, report, citation, decision["status"], decision["reasons"])
        if decision["supersedes"]:
            edge(ref, "supersedes", key("decision", decision["supersedes"]))
        for evidence in report["evidence"]:
            # A still-running attempt may have finished after the original decision.
            same = runs[evidence["id"]]["revision"] == evidence["revision"]
            edge(ref, "cites" if same else "cites_start", key("run", evidence["id"]))

    for identity in sorted(needs_comparison):
        assessment(key("plan", identity), project.decisions.compare(identity),
                   f"Snapshot comparison for plan {identity}", "unreviewed")

    _check_stable(project, files, counts)
    return nodes, edges
