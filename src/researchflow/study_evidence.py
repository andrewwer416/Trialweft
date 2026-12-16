"""Validate study evidence scope before recording an interpretation or disposition."""

from .adapters.mlflow import redact
from .adapters.xscientist import MARKER
from .hashing import canonical
from .retrieval import RetrievalError, read_checkpoint_objects

DISPOSITION_SCHEMA = "researchflow.evidence-disposition.v1"
ACTIVE = {"completed", "verified", "promoted"}


def _targets(record: dict, relation: str) -> set[str]:
    return {edge["target"] for edge in record["relations"] if edge["type"] == relation}


def study_plan(repo, ref: str, identifiers: list[str], *, primary: bool) -> str:
    if len(set(identifiers)) != len(identifiers):
        raise RetrievalError("duplicate_evidence", "Each evidence ID may appear only once.")
    inventory = {**read_checkpoint_objects(repo, ref, ("evidence",)),
                 **read_checkpoint_objects(repo, ref, ("experiment_attempt",))}
    superseded = {target for row in inventory.values() if row["state"] in ACTIVE
                  for target in _targets(row, "supersedes")}
    rows = {identifier: inventory[identifier] for identifier in identifiers
            if identifier in inventory and inventory[identifier]["kind"] == "evidence"}
    if rows.keys() != set(identifiers) or superseded.intersection(rows) or any(
            row["state"] not in ACTIVE for row in rows.values()):
        raise RetrievalError("evidence_not_bound", "Select active evidence from the exact checkpoint.")
    if any(row["actor"]["authority"] != "recorder" or not MARKER.fullmatch(row["payload"].get("result", ""))
           or len(_targets(row, "derived_from")) != 1 for row in rows.values()):
        raise RetrievalError("evidence_not_bound", "Each observation must have a recorded run and a single native attempt.")
    wanted = set().union(*(_targets(row, "derived_from") for row in rows.values()))
    attempts = {identifier: inventory[identifier] for identifier in wanted
                if identifier in inventory and inventory[identifier]["kind"] == "experiment_attempt"}
    if attempts.keys() != wanted or superseded.intersection(attempts) or any(
            row["state"] in {"draft", "running", "superseded"}
            or primary and (row["state"] != "completed" or row["payload"].get("observation_complete") is False)
            for row in attempts.values()):
        raise RetrievalError("attempt_not_eligible", "The evidence needs an eligible terminal study attempt.")
    if primary and (len(attempts) != len(rows)
                    or len({canonical(row["payload"].get("source")) for row in attempts.values()}) != len(rows)):
        raise RetrievalError("duplicate_observation", "A finding can cite only one observation for each recorded run.")
    linked = set().union(*(_targets(row, "depends_on") for row in attempts.values()))
    if not linked:
        raise RetrievalError("study_scope", "Every observation must belong to the same locked study plan.")
    plans = read_checkpoint_objects(repo, ref, ("research_plan",), tuple(sorted(linked)))
    if len(plans) != 1:
        raise RetrievalError("study_scope", "Every observation must belong to the same locked study plan.")
    plan_id, plan = next(iter(plans.items()))
    if plan["state"] != "locked" or any(plan_id not in _targets(row, "depends_on") for row in attempts.values()):
        raise RetrievalError("study_scope", "Every observation must belong to the same locked study plan.")
    return plan_id


def disposition(repo, args) -> tuple:
    ref = args.expected_head
    entries = sorted((item.model_dump() for item in args.observations), key=lambda row: row["evidence_id"])
    evidence = [entry["evidence_id"] for entry in entries]
    claim = read_checkpoint_objects(repo, ref, ("claim",), (args.claim_id,)).get(args.claim_id)
    if claim is None or claim["state"] != "draft":
        raise RetrievalError("claim_not_draft", "Select an exact draft claim for advisory study dispositions.")
    targets = _targets(claim, "depends_on")
    primary = read_checkpoint_objects(repo, ref, ("evidence",), tuple(sorted(targets))) if targets else {}
    if not primary or study_plan(repo, ref, list(primary), primary=True) != args.plan_id:
        raise RetrievalError("study_scope", "The draft claim must belong to the selected locked study plan.")
    if set(evidence).intersection(primary):
        raise RetrievalError("primary_evidence", "Primary claim observations cannot also receive a separate disposition.")
    if study_plan(repo, ref, evidence, primary=False) != args.plan_id:
        raise RetrievalError("study_scope", "Disposition evidence must belong to the selected locked study plan.")
    if any(redact(entry["reason"]) != entry["reason"] for entry in entries):
        raise RetrievalError("unsafe_reason", "Use a disposition reason without credentials or private URL data.")
    reviews = read_checkpoint_objects(repo, ref, ("review",))
    for review in reviews.values():
        payload = review["payload"]
        if (review["state"] in ACTIVE and payload.get("schema_version") == DISPOSITION_SCHEMA
                and payload.get("plan_id") == args.plan_id and _targets(review, "evaluates").intersection(evidence)):
            raise RetrievalError("disposition_conflict", "An observation already has a disposition in this study.")
    payload = {"schema_version": DISPOSITION_SCHEMA, "status": "completed", "authority": "recorder_advisory",
               "summary": "Record explicit dispositions for sibling study observations.", "claim_id": args.claim_id,
               "plan_id": args.plan_id, "based_on_checkpoint": ref, "observations": entries}
    return ("review", payload, "completed", [{"type": "evaluates", "target": item} for item in evidence], "evidence")
