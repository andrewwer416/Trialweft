"""Private, append-only retrospective annotations. No tracker or recorder calls."""

from collections import defaultdict
from datetime import datetime, timezone
import fcntl
import os
from statistics import fmean
from tempfile import NamedTemporaryFile

from . import narratives as n
from .adapters.mlflow import SECRET_FIELD, TrackingConfig, redact
from .hashing import DIGEST, Store, canonical, read_file, read_json, sha
from .models import COMMIT_IDS, matches
from .project_map import ProjectMap
from .retrieval import read_checkpoint_objects

SCHEMA = "researchflow.retrospective.v1"
KINDS = ("research_plan", "experiment_attempt", "evidence", "question", "hypothesis",
         "claim", "review", "manuscript")


def clean(value):
    return n._clean(redact(value)) if isinstance(value, str) else ""


def scope(path, ref):
    """Account for the full native inventory, even records excluded from drafting."""
    objects = read_checkpoint_objects(path, ref, KINDS)
    old = {key for row in objects.values() for key in n._targets(row, "supersedes")}
    inactive = sorted(key for key, row in objects.items() if key in old or row["state"] == "superseded")
    plans = {key: row for key, row in objects.items() if row["kind"] == "research_plan"}
    attempts = {key: row for key, row in objects.items() if row["kind"] == "experiment_attempt"}
    memberships = {key: sorted(n._targets(row) & plans.keys()) for key, row in attempts.items()}
    evidence = {key: sorted(n._targets(row, "derived_from") & attempts.keys())
                for key, row in objects.items() if row["kind"] == "evidence"}
    return objects, plans, memberships, evidence, inactive


def _measurements(rows, metric, units):
    groups = defaultdict(list)
    for row in rows:
        if row["status"] == "completed" and metric in row["metrics"]:
            groups[row["condition"]].append(row["metrics"][metric])
    if not groups:
        return "No completed run supplied the planned measure."
    parts = []
    for label, values in sorted(groups.items()):
        value = f"{fmean(values):.6g}"
        if len(values) > 1:
            value += f" (n={len(values)}, range {min(values):.6g} to {max(values):.6g})"
        parts.append(f"{label} {value}")
    return f"Recorded {metric} ({units}), arithmetic means by condition. " + ", ".join(parts) + "."


def _observations(project, ref, pid, members, objects, plan, tag):
    path = project.worktree()
    n._require(project.tracking_bytes, "No explicit tracking scope for these attempts.")
    tracking = TrackingConfig.from_bytes(project.tracking_bytes)
    n._require(not tag or tag in tracking.tags and not SECRET_FIELD.search(tag),
               "The condition tag is outside the registered tracking scope.")
    _, attempts, evidence, refs, rows, counts, outcome = n._inventory(path, ref, [pid])
    n._require(set(members) == attempts.keys(), "Plan membership changed during validation.")
    for attempt in attempts.values():
        source = attempt["payload"]["source"]
        n._require(source.get("tracking_instance_id") == tracking.alias
                   and source.get("experiment_id") in tracking.experiment_ids,
                   "The recorded run is outside the registered tracking scope.")
    protocol = objects[pid]["payload"]["protocol"]
    metric = plan["protocol"]["metric"]

    def check(key, snapshot, row):
        params = snapshot["params"]
        condition = snapshot["tags"].get(tag) if tag else next(
            (params[field] for field in ("arm", "condition", "variant") if params.get(field)), None)
        if tag and params.get("arm"):
            n._require(params["arm"] == condition, "Conflicting recorded condition labels.")
        row["condition"] = clean(condition) or row["attempt"]
        if row["status"] == "completed":
            for field, target in (("protocol_revision", "revision"), ("evaluation_id", "evaluation_id"),
                                  ("metric_version", "metric_version"), ("metric_units", "units"),
                                  ("metric_direction", "direction")):
                n._require(params.get(field) and params[field] == protocol[target],
                           f"Missing or conflicting {field} binding.")
            if protocol["input_type"] == "immutable_file_manifest":
                n._require(params.get("input_manifest_id") == protocol["input_identity"],
                           "The recorded input manifest differs from the plan.")

    n._hydrate(path, ref, attempts, evidence, refs, rows, tracking, historical=check)
    for row in rows:
        row.setdefault("condition", row["attempt"])
        if row["status"] == "completed":
            n._require(metric in row["metrics"], "The planned measure is absent from a completed observation.")
        row["metrics"] = {metric: row["metrics"][metric]} if metric in row["metrics"] else {}
        row["run_name"] = row["condition"]
    ctx = dict(plans=[plan], observations=rows, counts=counts, outcome=outcome)
    return ctx, refs


def _record(project, ref, pid, inventory, spec):
    objects, plans, links, evidence, inactive = inventory
    members = sorted(k for k, ids in links.items() if pid in ids and k not in inactive)
    related = sorted(key for key, ids in evidence.items() if set(ids).intersection(members))
    note = spec["notes"].get(pid, {})
    advice = note.get("advice_sha256")
    n._require(advice is None or matches(DIGEST, advice))
    audit_ids = {pid, *members, *related}
    diagnostics = {field: [row for row in items if row["object_id"] in audit_ids]
                   for field, items in spec["diagnostics"].items()}
    base = dict(ref=ref, scope_diagnostics=diagnostics, plan_ids=[pid], title=clean(note.get("title")) or spec["title"],
                verification="unverified", trajectory=project.project_id, project=spec["project"],
                parent=spec["parent"], audit=spec["audit"], attempt_ids=members, evidence_ids=related,
                generator={"mode": "template", "model": "historical-v1", "editorial": bool(note),
                           "advice_sha256": advice},
                reason="Separate locked plan. Only active attempts with a direct dependency are counted.")
    try:
        n._require(pid not in inactive and plans[pid]["state"] == "locked", "Inactive or unlocked plan.")
        plan, = n._plan_descriptions(project.worktree(), ref, [pid], plans)
        n._require(plan["hypothesis"] and plan["falsifier"] and plan["questions"],
                   "Missing recorded question, hypothesis or falsifier.")
        base.update(plan=plan, design_ids=sorted(n._targets(plans[pid]) |
                    {q for h in n._targets(plans[pid]) if h in objects for q in n._targets(objects[h])
                     if q in objects and objects[q]["kind"] == "question"}))
        if not members:
            n._require(not any(pid in ids for ids in links.values()), "Only superseded attempts remain.")
            return dict(base, status="design", reason="No attempts depend on this plan.",
                        summary=clean(note.get("summary")) or "Design only. " + plan["summary"],
                        next_steps=clean(note.get("next_steps")) or "Run the planned controls and retain the observations.")
        n._require(all(links[k] == [pid] for k in members), "Ambiguous plan dependencies.")
        ctx, refs = _observations(project, ref, pid, members, objects, plan, spec.get("condition_tag"))
        rows = ctx["observations"]
        facts = n._template(ctx)
        counts = ctx["counts"]
        metric = plan["protocol"]["metric"]
        measurements = _measurements(rows, metric, plan["protocol"].get("units", "units unavailable"))
        incomplete = sum(not row["complete"] for row in rows)
        noun = "attempt" if counts["attempts"] == 1 else "attempts"
        prefix = f'{counts["attempts"]} {noun}, {counts["failed"]} failed or cancelled, {incomplete} incomplete. '
        facts["observations"] = prefix + measurements if len(prefix + measurements) < 1199 else facts["observations"]
        if diagnostics["warnings"] or diagnostics["blockers"]:
            gaps = sorted({row["code"].replace("_", " ") for items in diagnostics.values() for row in items})
            facts["limitations"] = ("The source audit flags " + ", ".join(gaps) +
                                    ". These descriptive values cannot verify the comparison.")
        if not incomplete and not counts["failed"]:
            facts["interpretation"] = clean(note.get("interpretation")) or facts["interpretation"]
        facts["next_steps"] = clean(note.get("next_steps")) or facts["next_steps"]
        draft = n.narrative_model.read_draft(facts, ctx)
        n._require(draft == facts, "Recorded fields could not be safely displayed.")
        claims = {}
        for key, obj in objects.items():
            if obj["kind"] == "claim" and key not in inactive and n._targets(obj).intersection(related):
                claims[key] = {"state": obj["state"], "statement": clean(obj["payload"].get("statement"))}
        return dict(base, status="draft", summary=clean(note.get("summary")) or draft["observations"],
                    draft=draft, counts=counts, outcome=ctx["outcome"], references=refs,
                    measurements=rows, recorded_claims=claims,
                    excluded_evidence=sorted(set(related) - set(refs.values())))
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, n.RetrievalError) else "The retained snapshot, binding or draft failed validation."
        return dict(base, status="blocked", reason=reason, summary="Draft blocked. " + reason)


def build(project, ref, spec):
    inventory = scope(project.worktree(), ref)
    objects, plans, links, evidence, inactive = inventory
    n._require(spec["objects_sha256"] == sha(canonical({k: sha(canonical(v)) for k, v in objects.items()})),
               "Source object inventory differs from the pinned receipt.")
    n._require(spec["tracking_sha256"] == sha(project.tracking_bytes or b""), "Tracking scope changed.")
    records = [_record(project, ref, pid, inventory, spec) for pid in plans]
    records.sort(key=lambda r: (r["plan_ids"][0] != spec["primary"], r["status"] != "draft", -len(r["attempt_ids"])))
    return dict(records=records, inactive=inactive,
                unassigned_attempts=[k for k, ids in links.items() if len(ids) != 1],
                unassigned_evidence=[k for k, ids in evidence.items() if len(ids) != 1])


def location(workspace, group, project, ref):
    n._require(matches(COMMIT_IDS, ref))
    root = workspace / ".researchflow-history"
    path = root / group / project.project_id / ref
    n._require(path.resolve() == path and not any(path.is_relative_to(p) for p in project.worktrees))
    for directory in (root, path.parent.parent, path.parent, path):
        if directory.exists():
            info = directory.stat()
            n._require(info.st_uid == os.getuid() and not info.st_mode & 0o077 and directory.is_dir())
    return path


def _head(path):
    return read_file(path / "current", limit=64).decode("ascii") if (path / "current").exists() else None


def save(path, spec, data, revise=None):
    """Commit a validated bundle atomically, comparing the previous revision under a lock."""
    for directory in (path.parent.parent.parent, path.parent.parent, path.parent, path):
        directory.mkdir(mode=0o700, exist_ok=True)
    store = Store(path)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        head = _head(path)
        if head and read_json(store.get(head))["spec"] == spec:
            n._require(read_json(store.get(head))["data"] == data, "Changed generation requires a new spec version.")
            return head, "unchanged"
        n._require(head == revise, "Name the currently displayed digest with --revise to replace this draft.")
        bundle = dict(spec=spec, data=data, previous=head, created=datetime.now(timezone.utc).isoformat())
        digest = store.put(canonical(bundle))
        with NamedTemporaryFile(dir=path, delete=False) as f:
            f.write(digest.encode("ascii"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path / "current")
        os.fsync(fd)
        return digest, "saved"
    finally:
        os.close(fd)


def read_history(project, ref):
    """Only the authorized registration at this exact checkpoint can resolve its sidecar."""
    for workspace in (project.root, *list(project.root.parents)[:2]):
        if not (workspace / ".researchflow-history").is_dir():
            continue
        for group, item in ProjectMap.load(workspace).projects.items():
            if project.project_id not in item.trajectories:
                continue
            path = location(workspace, group, project, ref)
            digest = _head(path)
            records = []
            depth = 0
            while digest:
                depth += 1
                n._require(depth <= 128)
                bundle = read_json(Store(path).get(digest))
                spec = bundle["spec"]
                n._require(spec["schema"] == SCHEMA and spec["project"] == group and spec["ref"] == ref
                           and spec["trajectory"] == project.project_id
                           and spec["root"] == str(project.worktree().relative_to(workspace)))
                data = build(project, ref, spec)
                n._require(canonical(data) == canonical(bundle["data"]), "Invalid historical annotation.")
                for row in data["records"]:
                    pid = row["plan_ids"][0]
                    previous = bundle["previous"]
                    records.append(dict(row, object_id=f"hist-{digest}-{pid}", revision=digest,
                                        previous_id=f"hist-{previous}-{pid}" if previous else None,
                                        created=bundle["created"], current=depth == 1))
                digest = bundle["previous"]
            return records
    return []
