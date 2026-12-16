"""Local presentation labels for exact XScientist nodes. No live tracking requests."""

from collections import defaultdict
import math
from pathlib import Path
import re
from subprocess import TimeoutExpired

from ai_scientist.utils.privacy import redact_sensitive_text

from .adapters.mlflow import SECRET_FIELD, TrackingConfig, redact
from .adapters.xscientist import MARKER, _read_binding, read_native_bytes, tool_receipt
from .models import COMMIT_IDS, RUN_IDS, Snapshot, matches
from .retrieval import read_checkpoint_objects

# Only these human-facing fields can become searchable node labels.
_FIELDS = {
    "question": ("text", "question", "statement", "summary"),
    "hypothesis": ("statement", "text", "summary"),
    "research_plan": ("summary", "title", "objective"),
    "experiment_attempt": ("summary", "title", "description"),
    "evidence": ("summary", "statement", "description", "result"),
    "claim": ("statement", "summary"),
    "context_snapshot": ("summary", "title"),
    "manuscript": ("summary",),
    "review": ("summary", "title"),
}
_OPAQUE = re.compile(
    r"(?i)\b(?:(?:manifest|lock|sha256|(?:validation )?checks)\s+)?"
    r"(?:(?:rso-|rcp-)[a-f0-9]{16}|(?:sha256:)?[a-f0-9]{32,})\b"
)
_MAX_SNAPSHOTS = 128


def _clean(value: object) -> str:
    return clean_label(redact(value)) if isinstance(value, str) else ""


def clean_label(value: object) -> str:
    """Normalize text after the caller's credential and URL policy."""
    if not isinstance(value, str):
        return ""
    text = _OPAQUE.sub("", redact_sensitive_text(value))
    text = " ".join(text.split()).strip(" ·|,;")
    return text if len(text) <= 1200 else text[:1199] + "…"


def _description(obj: dict) -> str:
    kind, payload = obj["kind"], obj["payload"]
    if kind == "manuscript" and payload.get("schema_version") != "researchflow.narrative.v1":
        return ""
    for field in _FIELDS[kind]:
        value = payload.get(field)
        if field == "result" and isinstance(value, str) and value.startswith("ResearchFlow snapshot "):
            continue
        if label := _clean(value):
            return label
    if kind == "experiment_attempt":
        return " · ".join(filter(None, (_clean(payload.get("study_phase")),
                                        _clean(payload.get("execution_status") or payload.get("status")))))
    return ""


def _measures(payload: dict) -> str:
    metrics = payload.get("metrics")
    if not isinstance(metrics, dict):
        return ""
    rows = []
    for key, value in sorted(metrics.items()):
        if (type(value) not in (int, float) or SECRET_FIELD.search(key)
                or (type(value) is float and not math.isfinite(value))):
            continue
        if name := _clean(key):
            rows.append(f"{name} {value}")
            if len(rows) == 3:
                break
    return " · ".join(rows)


def _retained_name(path: Path, ref: str, obj: dict, attempts: dict,
                   tracking: TrackingConfig) -> tuple[str, str] | None:
    """Only a recorder's exact, in-scope snapshot can supply an MLflow name."""
    payload = obj["payload"]
    marker = payload.get("result")
    if (obj["actor"]["authority"] != "recorder" or obj["state"] != "completed"
            or not isinstance(marker, str) or not (match := MARKER.fullmatch(marker))):
        return None
    targets = [edge["target"] for edge in obj["relations"] if edge["type"] == "derived_from"]
    if len(targets) != 1 or targets[0] not in attempts:
        return None
    attempt = attempts[targets[0]]["payload"]
    source = attempt.get("source")
    # Name-only experiment selectors cannot be resolved from a snapshot offline.
    if (not isinstance(source, dict) or source.get("tracking_instance_id") != tracking.alias
            or source.get("experiment_id") not in tracking.experiment_ids or not matches(RUN_IDS, source.get("run_id"))):
        return None
    sid, eid = match.groups()
    envelope = _read_binding(path, sid, eid, commit=ref)
    if envelope["attempt"] != targets[0] or envelope["hypothesis"] != attempt.get("hypothesis_id"):
        return None
    snapshot = Snapshot(read_native_bytes(path, f"researchflow/{sid}/{sid}", digest=sid, commit=ref))
    data = snapshot.payload
    receipt = tool_receipt(snapshot, eid)
    if (data["source"] != source or receipt["run_id"] != payload.get("external_run_id")
            or receipt["tool"] != payload.get("external_tool") or receipt["metrics"] != payload.get("metrics")
            or receipt["artifact_hashes"] != payload.get("artifact_hashes")):
        return None
    if name := _clean(data["tags"].get("mlflow.runName")):
        return targets[0], name
    return None


def graph_labels(path: Path, ref: str, graph: dict, tracking: TrackingConfig | None) -> dict[str, str]:
    """Return sidecar labels without changing graph identity, proof levels or edges."""
    if not matches(COMMIT_IDS, ref) or graph.get("commit") != ref:
        return {}
    nodes = {n["id"]: n for n in graph.get("nodes", [])
             if n.get("source") == "research_vcs" and n.get("source_ref") == ref and isinstance(n.get("id"), str)}
    objects = {}
    for kind in _FIELDS:
        if not any(node.get("kind") == kind for node in nodes.values()):
            continue
        try:
            records = read_checkpoint_objects(path, ref, (kind,))
        except (OSError, ValueError, RecursionError):
            continue
        for key, obj in records.items():
            node = nodes.get(key)
            if node and node.get("kind") == kind and node.get("content_hash") == obj["content_hash"]:
                objects[key] = obj
    labels = {key: _description(obj) for key, obj in objects.items()}
    attempts = {key: obj for key, obj in objects.items() if obj["kind"] == "experiment_attempt"}
    names = defaultdict(set)
    remaining = _MAX_SNAPSHOTS
    for key, obj in objects.items():
        if obj["kind"] != "evidence":
            continue
        if tracking and remaining:
            remaining -= 1
            try:
                binding = _retained_name(path, ref, obj, attempts, tracking)
            except (KeyError, OSError, TypeError, ValueError, RecursionError, TimeoutExpired):
                binding = None
            if binding:
                attempt_id, name = binding
                names[attempt_id].add(name)
                labels[key] = name
        # Keep measured numbers out of the opaque identifier filter.
        labels[key] = " · ".join(filter(None, (labels[key], _measures(obj["payload"]))))
    for key, candidates in names.items():
        if len(candidates) == 1:
            labels[key] = next(iter(candidates))
    return {key: label for key, label in labels.items() if label}
