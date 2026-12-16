"""Bound and sanitize diagnostic projections of the pinned native research history."""

from collections import Counter
import re

from .hashing import DIGEST, Store, read_json
from .input_provenance import PINNED_INPUTS, SUPPORTED_INPUTS
from .retrieval import RetrievalError, read_checkpoint_objects

TOKEN = re.compile(r"[a-z][a-z0-9_-]{0,79}")
OBJECT = re.compile(r"(?:rso|rcp)-[0-9a-f]{16}")
VERIFY_REQUIREMENTS = ("claim_not_verified", "missing_passing_gate", "missing_verified_reproduction")


def _token(value: object) -> str:
    return value if isinstance(value, str) and TOKEN.fullmatch(value) else "other"


def _digest(value: object) -> str | None:
    if isinstance(value, str) and DIGEST.fullmatch(value.removeprefix("sha256:")):
        return value.removeprefix("sha256:")
    return None


def _page(fields: dict[str, list], offset: int, limit: int) -> tuple[dict, dict, int | None]:
    totals = {key: len(rows) for key, rows in fields.items()}
    next_offset = offset + limit if offset + limit < max(totals.values(), default=0) else None
    return {key: rows[offset:offset + limit] for key, rows in fields.items()}, totals, next_offset


def audit_report(audit: dict, ref: str, level: str, offset: int, limit: int) -> dict:
    pages, totals, next_offset = _page({key: audit[key] for key in ("blockers", "warnings")}, offset, limit)
    by_code = {key: dict(sorted(Counter(_token(row.get("code")) for row in audit[key]).items()))
               for key in pages}
    diagnostics = {}
    for key, rows in pages.items():
        diagnostics[key] = [{"code": _token(row.get("code")), "object_id": identifier
                             if isinstance(identifier := row.get("object_id"), str) and OBJECT.fullmatch(identifier)
                             else None} for row in rows]
    verify = audit.get("closure_levels", {}).get("verify", {}).get("blocker_codes", [])
    return {"ref": ref, "level": level, "status": audit["status"], "complete": audit["complete"],
            "counts": audit["counts"], "verification_authority": "native_audit_observation",
            "blocker_codes": [row["code"] for row in diagnostics["blockers"]],
            "warning_codes": [row["code"] for row in diagnostics["warnings"]],
            "blocker_count": totals["blockers"], "warning_count": totals["warnings"],
            "blockers_by_code": by_code["blockers"], "warnings_by_code": by_code["warnings"],
            "pending_verification": [code for code in VERIFY_REQUIREMENTS if code in verify],
            **diagnostics, "offset": offset, "next_offset": next_offset,
            "truncated": offset > 0 or next_offset is not None}


def _binding(row: dict) -> tuple[str, str | None, str | None] | None:
    payload = row["payload"]
    if row["kind"] == "research_plan" and isinstance(protocol := payload.get("protocol"), dict):
        kind = protocol.get("input_type")
        if isinstance(kind, str) and kind in SUPPORTED_INPUTS:
            identity = _digest(protocol.get("input_identity"))
            if identity is not None:
                return kind, identity if kind in PINNED_INPUTS else None, identity
    if row["kind"] == "experiment_attempt" and (identity := _digest(payload.get("input_manifest_id"))):
        return "recorded", identity, None
    return None


def _input_record(store: Store, binding: tuple[str, str | None, str | None]) -> dict:
    kind, manifest_id, identity = binding
    row = {"input_type": kind, "input_manifest_id": manifest_id, "input_identity": identity,
           "dataset_sha256": None, "split_sha256": None, "status": "protocol_identity"}
    if manifest_id is None:
        return row
    try:
        manifest = read_json(store.get(manifest_id))
        declared = manifest["type"]
        if (manifest["schema_version"] != "researchflow.input.v1" or declared not in SUPPORTED_INPUTS
                or kind not in {"recorded", declared}):
            raise ValueError
        dataset = _digest(manifest.get("dataset_sha256"))
        split = _digest(manifest.get("split_sha256"))
        if declared in PINNED_INPUTS and (dataset is None or split is None):
            raise ValueError
    except (OSError, TypeError, KeyError, ValueError):
        return {**row, "status": "manifest_unavailable_or_invalid"}
    return {**row, "input_type": declared, "dataset_sha256": dataset, "split_sha256": split,
            "status": "manifest_resolved"}


def diff_report(native: dict, repo, store: Store, before: str, after: str, offset: int, limit: int) -> dict:
    objects = native["semantic"]["research_objects"]
    groups = {key: objects[key] for key in ("added", "removed", "unchanged", "integrity_conflicts")}
    groups.update({f"relations_{key}": objects["relations"][key] for key in ("added", "removed")})
    inputs_status = "available"
    for label, ref in (("inputs_before", before), ("inputs_after", after)):
        try:
            records = read_checkpoint_objects(repo, ref, ("research_plan", "experiment_attempt"))
            bindings = {binding for row in records.values() if (binding := _binding(row)) is not None}
            groups[label] = sorted(bindings, key=lambda item: tuple(value or "" for value in item))
        except RetrievalError as exc:
            groups[label] = []
            inputs_status = exc.code
    page, totals, next_offset = _page(groups, offset, limit)
    changes = {key: [{"object_id": row["object_id"], "kind": _token(row["kind"]), "state": _token(row["state"])}
                     for row in page[key]] for key in ("added", "removed")}
    changes.update(unchanged=page["unchanged"], integrity_conflicts=page["integrity_conflicts"])
    relations = {key: [{**edge, "type": _token(edge["type"]), "role": _token(edge["role"]) if edge["role"] else ""}
                       for edge in page[f"relations_{key}"]] for key in ("added", "removed")}
    inputs = {key: [_input_record(store, binding) for binding in page[f"inputs_{key}"]]
              for key in ("before", "after")}
    return {"before": before, "after": after, "objects": changes, "relations": relations,
            "scientific_inputs": {"status": inputs_status, **inputs}, "totals": totals,
            "offset": offset, "next_offset": next_offset, "truncated": offset > 0 or next_offset is not None}
