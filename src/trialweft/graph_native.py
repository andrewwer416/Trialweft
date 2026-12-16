"""Read a bounded, profile-authorized XScientist checkpoint into the local graph.

Only local checkpoint data, retained narrative evidence and scoped sidecars are read.
Native states describe the original checkpoint, not a new scientific review.
"""

from pathlib import Path
import re
from subprocess import TimeoutExpired


_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
_DRAFT_FIELDS = ("motivation", "intervention", "observations", "interpretation",
                 "assessment", "limitations", "next_steps")
_PRIVATE = re.compile(
    r"""(?ix) (?:password|passwd|token|api[_\ -]?key|secret|credential|authorization)["']?\s*[:=]
        | -----BEGIN\ [^-]*PRIVATE\ KEY
        | \b(?:basic|bearer)\s+[a-z0-9._~+/-]{4,}
        | \b(?:glpat-|sk-|gh[pousr]_)\S{8,}
        | [a-z][\w+.-]*://
        | (?:^|[\s="'(])(?:[~.]{0,2}/|\\)
    """
)


def _describe(label, values, redact):
    parts = []
    for value in values:
        for item in value[:6] if isinstance(value, list) else [value]:
            if not isinstance(item, str) or not item.strip():
                continue
            clean = " ".join(item.replace("\0", " ").split())
            # Omit suspicious fields entirely. Redact before truncating the rest.
            if _PRIVATE.search(clean):
                continue
            parts.append(redact(clean)[:800])
    return (parts[0] if parts else label)[:160], " ".join(parts)[:7500]


def _draft(record, redact):
    draft = record.get("draft", {})
    values = [record.get("title"), record["summary"], record.get("next_steps")]
    values.extend(draft.get(key) for key in _DRAFT_FIELDS)
    title, text = _describe("Experiment narrative", values, redact)
    return title, f"Unverified research annotation. {text}"


def native_records(alias: str, config: Path, profile: str, project_id: str,
                   ref: str | None = None) -> tuple[list[dict], list[dict]]:
    """Resolve HEAD once when ref is omitted. Explicit refs must be full commit IDs."""
    if not all(isinstance(name, str) and _NAME.fullmatch(name) for name in (alias, project_id, profile)):
        raise ValueError("Invalid graph alias, native project ID or profile")
    try:
        from ai_scientist.protocol.research_vcs import RESEARCH_RELATION_TYPES
        from ai_scientist.utils.privacy import redact_sensitive_text
        from researchflow import retrieval
        from researchflow.historical import read_history
        from researchflow.mcp_config import load_projects
        from researchflow.narratives import read_narratives
    except ImportError:
        raise ValueError("Install trialweft[integrations] to read native checkpoints") from None

    # Never forward configuration errors with raw values, worktree paths or endpoints.
    try:
        projects = load_projects(Path(config), profile)
    except (ValueError, TypeError, OSError, TimeoutExpired, RecursionError, RuntimeError):
        raise ValueError("Cannot load the requested native profile. Check permissions and configuration.") from None
    fields = {"question": ("text", "question", "summary"), **retrieval.FIELDS}
    try:
        project = retrieval._project(projects, project_id)
        selected = retrieval._select(project, ref, (*fields, "manuscript"))
        manuscripts = {row["object_id"]: row for row in read_narratives(project.worktree(), selected.ref)}
        history = read_history(project, selected.ref)
        if len(selected.objects) + len(history) > retrieval.MAX_PROJECT_OBJECTS:
            raise retrieval.RetrievalError("inventory_limit", "Combined narrative and object limit exceeded.")
    except retrieval.RetrievalError as exc:
        raise ValueError(f"{exc.code}: {exc}") from None
    except (ValueError, TypeError, KeyError, AttributeError, OSError, TimeoutExpired, RuntimeError):
        raise ValueError("Native checkpoint unavailable or beyond local read limits") from None

    def redact(value):
        return redact_sensitive_text(retrieval.redact(value))

    root = f"{alias}:project:root"
    citation = f"XScientist {project_id} · {selected.ref} · {selected.checkpoint_id}"
    nodes = [{"id": root, "project": alias, "kind": "project", "title": project_id,
              "text": f"Research checkpoint {selected.checkpoint_id}", "source": citation,
              "digest": "", "status": ""}]
    ids = {key: f"{alias}:{obj['kind']}:{key}" for key, obj in selected.objects.items()
           if obj["kind"] != "manuscript" or key in manuscripts}
    ids.update({row["object_id"]: f"{alias}:annotation:{row['object_id']}" for row in history})
    edges = []

    def add(key, kind, title, text, digest, status, source_ref=None):
        source = f"{citation} · {key}"
        if source_ref and source_ref != selected.ref:
            source += f" · based on {source_ref}"
        nodes.append({"id": ids[key], "project": alias, "kind": kind, "title": title,
                      "text": text, "source": source, "status": status, "digest": digest})
        edges.append({"source": root, "relation": "contains", "target": ids[key]})

    def link(key, relation, target):
        if target in ids:
            edges.append({"source": ids[key], "relation": relation, "target": ids[target]})

    for key, obj in sorted(selected.objects.items()):
        if key not in ids:
            continue
        kind, payload = obj["kind"], obj["payload"]
        digest = obj["content_hash"].removeprefix("sha256:")
        if kind == "manuscript":
            # Only use the validated draft, never arbitrary manuscript fields.
            record = manuscripts[key]
            title, text = _draft(record, redact)
            add(key, kind, title, text, digest, "unverified_draft", record["ref"])
        else:
            values = [payload.get(name) for name in fields[kind]]
            protocol = payload.get("protocol")
            if kind == "research_plan" and isinstance(protocol, dict):
                values.extend(protocol.get(k) for k in ("metric", "units", "reproduction_mode", "input_type"))
            label = f"{kind.replace('_', ' ').capitalize()} {key}"
            title, text = _describe(label, values, redact)
            add(key, kind, title, text, digest, obj["state"])
        for relation in obj["relations"]:
            if relation["type"] in RESEARCH_RELATION_TYPES:
                link(key, relation["type"], relation["target"])
    for record in history:
        key = record["object_id"]
        title, text = _draft(record, redact)
        status = "unverified_" + record["status"] if record["current"] else "superseded"
        add(key, "annotation", title, "Retrospective. " + text, record["revision"], status)
        for plan_id in record["plan_ids"]:
            link(key, "annotates", plan_id)
        for name in record.get("draft", {}).get("citations", ()):
            link(key, "cites", record["references"][name])
        if record["previous_id"]:
            link(key, "supersedes", record["previous_id"])
    return nodes, edges
