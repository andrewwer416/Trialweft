"""Draft experiment reports derived from a frozen research commit. No live run reads."""

from collections import defaultdict
import math
from pathlib import Path

from . import narrative_model
from .adapters.mlflow import SECRET_FIELD, TrackingConfig
from .adapters.xscientist import MARKER, OBJECT_ID, _read_binding, check_observation_completeness, read_native_bytes, tool_receipt
from .git import local_objects
from .graph_labels import clean_label
from .hashing import DIGEST, canonical, sha
from .models import COMMIT_IDS, RUN_IDS, Snapshot, identity_gaps, matches
from .project_map import ProjectMap
from .retrieval import RetrievalError, read_checkpoint_objects

SCHEMA = "researchflow.narrative.v1"
TERMINAL = {"completed": "FINISHED", "failed": "FAILED", "cancelled": "KILLED", "timed_out": "FAILED"}


def _clean(value):
    return clean_label(narrative_model.stable_text(value)) if isinstance(value, str) else ""


def _require(condition, message="The experiment scope or its recorded evidence could not be confirmed."):
    if not condition:
        raise RetrievalError("narrative_scope", message)


def _targets(obj, relation="depends_on"):
    return {edge["target"] for edge in obj["relations"] if edge["type"] == relation}


def _active(path, ref, kind):
    records = read_checkpoint_objects(path, ref, (kind,))
    old = {target for row in records.values() for target in _targets(row, "supersedes")}
    return {key: row for key, row in records.items() if key not in old and row["state"] != "superseded"}


def _members(path, ref, plan_ids):
    plans = _active(path, ref, "research_plan")
    _require(all(key in plans and plans[key]["state"] == "locked" for key in plan_ids),
             "Select active locked plans at the source checkpoint.")
    members = {}
    for key, attempt in _active(path, ref, "experiment_attempt").items():
        linked = _targets(attempt)
        if linked.intersection(plan_ids):
            _require(len(linked.intersection(plans)) == 1)
            members[key] = attempt
    return plans, members


def _observed(path, ref, members):
    bindings = defaultdict(list)
    for key, record in _active(path, ref, "evidence").items():
        targets = _targets(record, "derived_from")
        if not targets.intersection(members) or record["actor"]["authority"] != "recorder":
            continue
        marker = record["payload"].get("result")
        if not isinstance(marker, str) or not MARKER.fullmatch(marker):
            continue
        _require(len(targets) == 1 and record["state"] == "completed")
        bindings[next(iter(targets))].append(record)
    for records in bindings.values():
        if len(records) > 1:
            # XScientist records refreshed snapshots as distinct immutable observations.
            snapshots = {}
            replaced = set()
            for row in records:
                sid, eid = MARKER.fullmatch(row["payload"]["result"]).groups()
                envelope = _read_binding(path, sid, eid, commit=ref)
                _require(envelope["attempt"] in _targets(row, "derived_from") and sid not in snapshots)
                snapshots[sid] = row
                replaced.update(envelope["supersedes"])
            records[:] = [row for sid, row in snapshots.items() if sid not in replaced]
            _require(len(records) == 1, "Resolve competing evidence revisions before drafting.")
    return {key: records[0] for key, records in bindings.items()}


def completion_plan(path, ref, attempt_id):
    """A sync can close only a plan with an explicitly declared terminal run count."""
    attempt = read_checkpoint_objects(path, ref, ("experiment_attempt",), (attempt_id,))[attempt_id]
    ids = _targets(attempt)
    if not ids:
        return None
    plans = read_checkpoint_objects(path, ref, ("research_plan",), tuple(sorted(ids)))
    if len(plans) != 1:
        return None
    plan_id, plan = next(iter(plans.items()))
    expected = plan["payload"].get("narrative_after_runs")
    if type(expected) is not int or not 1 <= expected <= 128:
        return None
    _, members = _members(path, ref, [plan_id])
    if len(members) != expected or any(row["state"] not in TERMINAL for row in members.values()):
        return None
    if set(_observed(path, ref, members)) != set(members):
        return None
    return plan_id


def _project_goals(project):
    for root in (project.root, *list(project.root.parents)[:2]):
        if not (root / "researchflow.projects.json").is_file():
            continue
        for group in ProjectMap.load(root).projects.values():
            if project.project_id in group.trajectories:
                return {"title": _clean(group.title), "goals": [_clean(g) for g in group.goals],
                        "trajectory": _clean(group.trajectories[project.project_id].title)}
    return {"goals": []}


def _snapshot(path, ref, attempt, evidence, tracking):
    payload = evidence["payload"]
    sid, eid = MARKER.fullmatch(payload["result"]).groups()
    binding = _read_binding(path, sid, eid, commit=ref)
    snapshot = Snapshot(read_native_bytes(path, f"researchflow/{sid}/{sid}", digest=sid, commit=ref))
    check_observation_completeness(attempt, snapshot.payload)
    source = snapshot.payload["source"]
    _require(binding["attempt"] == attempt["object_id"] and binding["hypothesis"] == attempt["payload"]["hypothesis_id"]
             and source == attempt["payload"]["source"] and snapshot.payload["execution_status"] == TERMINAL[attempt["state"]])
    if tracking:
        _require(tracking.alias == source["tracking_instance_id"] and source["experiment_id"] in tracking.experiment_ids,
                 "Narratives require the recorded tracking source and an explicit experiment ID in the tracking scope.")
    receipt = tool_receipt(snapshot, eid)
    _require(receipt["run_id"] == payload["external_run_id"] and receipt["tool"] == payload["external_tool"]
             and receipt["metrics"] == payload["metrics"] and receipt["artifact_hashes"] == payload["artifact_hashes"])
    return snapshot.payload


def _inventory(path, ref, plan_ids):
    plans, attempts = _members(path, ref, plan_ids)
    _require(0 < len(attempts) <= 128, "Select between one and 128 attempts across the requested plans.")
    for plan_id in plan_ids:
        _require(any(plan_id in _targets(row) for row in attempts.values()), "Each selected plan needs an attempt.")
    evidence = _observed(path, ref, attempts)
    sources, references, rows = set(), {}, []
    for i, (key, row) in enumerate(sorted(attempts.items()), 1):
        data = row["payload"]
        status, source = row["state"], data.get("source")
        _require(status in TERMINAL and data.get("execution_status", TERMINAL[status]) == TERMINAL[status],
                 "Finish or cancel outstanding attempts before concluding the experiment.")
        _require(isinstance(source, dict) and matches(RUN_IDS, source.get("run_id"))
                 and canonical(source) not in sources, "Each attempt needs a distinct recorded run.")
        sources.add(canonical(source))
        plan = next(pid for pid in plan_ids if pid in _targets(row))
        _require(data.get("hypothesis_id") in _targets(plans[plan]))
        ev = evidence.get(key)
        _require(ev or status != "completed", "Sync every completed run before concluding the experiment.")
        references[f"A{i}"] = key
        if ev:
            references[f"E{i}"] = ev["object_id"]
        rows.append({"attempt": f"A{i}", "evidence": f"E{i}" if ev else None, "status": status,
                     "plan": plan_ids.index(plan) + 1, "complete": False, "metrics": {}})
    failed = sum(row["status"] != "completed" for row in rows)
    counts = {"attempts": len(rows), "evidence": len(evidence), "failed": failed}
    outcome = "failed" if failed == len(rows) else "mixed" if failed else "completed"
    return plans, attempts, evidence, references, rows, counts, outcome


def _hydrate(path, ref, attempts, evidence, refs, rows, tracking=None, *, historical=None):
    """Recheck the same immutable snapshots for generation and later display."""
    for row in rows:
        key = refs[row["attempt"]]
        attempt = attempts[key]
        row["failure_reason"] = _clean(attempt["payload"].get("failure_reason"))
        row["run_name"] = _clean(attempt["payload"].get("summary"))
        if key in evidence:
            snapshot = _snapshot(path, ref, attempt, evidence[key], tracking)
            if historical is not None:
                historical(key, snapshot, row)
            row["run_name"] = _clean(snapshot["tags"].get("mlflow.runName")) or row["run_name"]
            row["identity_gaps"] = list(identity_gaps(snapshot["params"]).values())
            row["complete"] = snapshot["complete"] is True and not row["identity_gaps"]
            row["metrics"] = {_clean(k): v for k, v in evidence[key]["payload"]["metrics"].items()
                              if type(v) in (int, float) and math.isfinite(v) and not SECRET_FIELD.search(k)}
            # Only selected scientific factors, never the full user parameter/tag dictionary.
            row["factors"] = {k: _clean(snapshot["params"][k]) for k in ("seed", "arm", "variant", "condition")
                              if k in snapshot["params"]}


def _plan_descriptions(path, ref, ids, plans):
    hypotheses = read_checkpoint_objects(path, ref, ("hypothesis",))
    questions = read_checkpoint_objects(path, ref, ("question",))
    selected = []
    for index, pid in enumerate(ids, 1):
        plan = plans[pid]
        linked = _targets(plan).intersection(hypotheses)
        _require(len(linked) == 1, "Each locked plan needs one recorded hypothesis.")
        hyp = hypotheses[next(iter(linked))]
        protocol = plan["payload"].get("protocol", {})
        selected.append({"number": index, "summary": _clean(plan["payload"].get("summary")),
                         "hypothesis": _clean(hyp["payload"].get("statement")),
                         "falsifier": _clean(hyp["payload"].get("falsifier")),
                         "questions": [_clean(questions[k]["payload"].get("text"))
                                       for k in sorted(_targets(hyp).intersection(questions))],
                         "protocol": {k: _clean(protocol.get(k)) for k in ("metric", "units", "direction", "design",
                                       "selection", "budget") if isinstance(protocol.get(k), str)}})
    return selected


def _inputs(project, ref, ids, previous):
    path = project.worktree()
    plans, attempts, evidence, refs, rows, counts, outcome = _inventory(path, ref, ids)
    selected = _plan_descriptions(path, ref, ids, plans)
    tracking = TrackingConfig.from_bytes(project.tracking_bytes) if project.tracking_bytes else None
    _hydrate(path, ref, attempts, evidence, refs, rows, tracking)
    claims = read_checkpoint_objects(path, ref, ("claim",))
    prior = [{"statement": _clean(row["payload"].get("statement")), "state": row["state"]}
             for row in sorted(claims.values(), key=lambda r: r["created_at"], reverse=True)[:5]]
    context = {"project": _project_goals(project), "plans": selected, "observations": rows, "counts": counts,
               "outcome": outcome, "prior_claims_for_context_only": prior,
               "earlier_unverified_drafts": [item["summary"] for item in previous[:3]]}
    return context, refs


def _template(context):
    rows, plans, counts = context["observations"], context["plans"], context["counts"]
    failed = [row for row in rows if row["status"] != "completed"]
    reasons = list(dict.fromkeys(row["failure_reason"] for row in failed if row["failure_reason"]))
    incomplete = sum(not row["complete"] for row in rows)
    observations = [f'{counts["attempts"]} attempts, {counts["failed"]} failed or cancelled, '
                    f'{counts["evidence"]} evidence records.']
    if incomplete:
        observations.append(f"Evidence incomplete for {incomplete} of {len(rows)} attempts.")
    if reasons:
        observations.append("Reported failure reasons include " + " ".join(reasons)[:300])
    # Preserve exact labels and values for small comparisons, without assigning
    # control/treatment roles, pooling across plans or computing an effect.
    for index, plan in enumerate(plans, 1):
        subset = [row for row in rows if row["plan"] == index and row["status"] == "completed"]
        metric = plan["protocol"].get("metric")
        names = sorted({name for row in subset for name in row["metrics"]}, key=lambda k: (k != metric, k))
        if len(plans) > 1 and names:
            observations.append(f"Plan {index}.")
        if len(rows) <= 4:
            for row in subset:
                label = row["run_name"][:60] or row["attempt"]
                values = [f'{name} = {row["metrics"][name]}' for name in names[:3] if name in row["metrics"]]
                observations.append(f'{label} ({row["evidence"]}) recorded ' + (", ".join(values) or "no numeric metrics") + ".")
        else:
            for name in names[:4]:
                values = [row["metrics"][name] for row in subset if name in row["metrics"]]
                observations.append(f"{name} ranged from {min(values)} to {max(values)} across {len(values)} completed runs.")
    summary = ""
    for phrase in observations:
        if len(summary) + len(phrase) > 1100:
            summary += " See the cited records for additional observations."
            break
        summary = (summary + " " + phrase).strip()
    gaps = sorted({gap.replace("_", " ") for row in rows for gap in row.get("identity_gaps", [])})
    limitations = "This descriptive summary does not test significance or verify the hypothesis."
    if gaps:
        limitations = "Recorded provenance gaps include " + ", ".join(gaps) + "."
    if failed:
        interpretation = "Execution failures limit interpretation. Check the failure records before drawing conclusions."
    elif incomplete:
        interpretation = "The recorded values describe these runs. Incomplete evidence limits what they tell us about the hypothesis."
    else:
        interpretation = "A causal effect has not been established."
    return {"motivation": " ".join(p["hypothesis"] for p in plans)[:1100].strip() or "Investigate the locked plan.",
            "intervention": " ".join(p["summary"] for p in plans)[:1100].strip() or "Run the selected protocol.",
            "observations": summary, "assessment": "inconclusive",
            "interpretation": interpretation, "limitations": limitations,
            "next_steps": ("Investigate the failure and repeat the affected runs under the locked protocol."
                           if failed else "Compare the recorded conditions under the locked protocol and inspect variability."),
            "citations": [row["evidence"] or row["attempt"] for row in rows]}


def _grounded_fields(rows):
    fields = ["observations", "intervention", "citations"]
    if any(not row["complete"] or row["status"] != "completed" for row in rows):
        fields.extend(["interpretation", "assessment", "limitations"])
    return fields


def _relations(plan_ids, refs, prior):
    return ([{"type": "depends_on", "target": key} for key in plan_ids]
            + [{"type": "derived_from", "target": key} for key in sorted(refs.values())]
            + ([{"type": "supersedes", "target": prior}] if prior else []))


def build_report(project, args):
    path, ref = project.worktree(), args.expected_head
    ids = sorted(set(args.plan_ids))
    _require(len(ids) == len(args.plan_ids), "List each plan once.")
    earlier = read_narratives(path, ref)
    same = [row for row in earlier if row["plan_ids"] == ids]
    latest = same[0] if same else None
    _require(args.previous_id == (latest and latest["object_id"]),
             "Provide the latest draft ID to revise this experiment, or omit it for a first draft.")
    _require(not args.feedback or latest, "Feedback is for revision of a specific draft.")
    context, refs = _inputs(project, ref, ids, earlier)
    if latest:
        context["draft_to_revise"] = latest["draft"]
    facts = _template(context)
    context["recorded_observations"] = facts["observations"]
    if args.generator == "template" or (args.generator == "auto" and not narrative_model.provider_requested()):
        _require(not args.feedback, "A model is required to incorporate feedback.")
        draft, meta = facts, {"mode": "template", "model": "descriptive-v1"}
    else:
        draft, meta = narrative_model.generate(context, args.feedback)
        meta = {**meta, "mode": "llm"}
        draft = narrative_model.validated_draft(draft, context)
    # The measured results and plan always come from the checkpoint, including
    # all adverse runs even when the model selected only a favorable subset.
    for field in _grounded_fields(context["observations"]):
        draft[field] = facts[field]
    checked = narrative_model.validated_draft(draft, context, template=meta["mode"] == "template")
    _require(all(checked[k] == draft[k] for k in _grounded_fields(context["observations"])),
             "A recorded field conflicts with the current privacy settings.")
    draft = checked
    summary = draft["observations"][:500]
    payload = {"schema_version": SCHEMA, "title": "Experiment narrative", "summary": summary, "ref": ref,
               "plan_ids": ids, "references": refs, "draft": draft, "generator": meta,
               "outcome": context["outcome"], "counts": context["counts"], "previous_id": args.previous_id,
               "verification": "unverified", "input_sha256": sha(canonical(context))}
    return "manuscript", payload, "draft", _relations(ids, refs, args.previous_id), "checkpoint"


def read_narratives(path: Path, ref: str) -> list[dict]:
    """Read only draft reports with matching checkpoint ancestry, references and native relations."""
    manuscripts = read_checkpoint_objects(path, ref, ("manuscript",))
    result = []
    for key, row in manuscripts.items():
        p = row["payload"]
        if p.get("schema_version") != SCHEMA:
            continue
        try:
            original = p["ref"]
            ids = p["plan_ids"]
            _require(row["state"] == "draft" and row["actor"]["authority"] == "recorder"
                     and p["verification"] == "unverified" and matches(COMMIT_IDS, original) and original != ref
                     and matches(DIGEST, p["input_sha256"]) and isinstance(ids, list) and 1 <= len(ids) <= 16
                     and all(matches(OBJECT_ID, item) for item in ids) and ids == sorted(set(ids)))
            local_objects(path, "merge-base", "--is-ancestor", original, ref, limit=100)
            plans, attempts, evidence, refs, observations, counts, outcome = _inventory(path, original, ids)
            _hydrate(path, original, attempts, evidence, refs, observations)
            facts = _template({"observations": observations, "counts": counts,
                               "plans": _plan_descriptions(path, original, ids, plans)})
            prior = p["previous_id"]
            if prior is not None:
                _require(matches(OBJECT_ID, prior) and prior in manuscripts and prior != key
                         and manuscripts[prior]["payload"].get("schema_version") == SCHEMA
                         and manuscripts[prior]["payload"].get("plan_ids") == ids
                         and read_checkpoint_objects(path, original, ("manuscript",), (prior,)).get(prior) == manuscripts[prior])
            _require(p["references"] == refs and p["counts"] == counts and p["outcome"] == outcome
                     and sorted(canonical(edge) for edge in row["relations"]) ==
                     sorted(canonical(edge) for edge in _relations(ids, refs, prior)))
            generator = p["generator"]
            _require(generator["mode"] in ("llm", "template") and isinstance(generator["model"], str)
                     and (generator["mode"] != "llm" or matches(DIGEST, generator["prompt_sha256"])))
            draft = narrative_model.read_draft(p["draft"], {"observations": observations, "outcome": outcome})
            _require(draft["assessment"] == p["draft"]["assessment"] and p["summary"] == p["draft"]["observations"][:500]
                     and all(p["draft"][field] == facts[field]
                             for field in _grounded_fields(observations)))
            result.append((row["created_at"], {"object_id": key, "draft": draft, "summary": draft["observations"][:500],
                           **{name: p[name] for name in ("ref", "references", "plan_ids", "previous_id", "counts",
                                                        "outcome", "generator", "verification", "input_sha256")}}))
        except (KeyError, TypeError, AttributeError, OSError, ValueError):
            raise RetrievalError("invalid_narrative", "A draft could not be matched to its source checkpoint.") from None
    # Native timestamps can tie. A revision must always precede its source draft.
    ordered = []
    pending = sorted(result, key=lambda item: (item[0], item[1]["object_id"]), reverse=True)
    while pending:
        parents = {record["previous_id"] for _, record in pending}
        latest = [record for _, record in pending if record["object_id"] not in parents]
        _require(latest, "A narrative revision chain is cyclic.")
        ordered.extend(latest)
        pending = [pair for pair in pending if pair[1]["object_id"] in parents]
    return ordered
