from dataclasses import dataclass
import math
import re
from typing import TypedDict
from urllib.parse import urlsplit

from .hashing import DIGEST, MAX_BLOB, Store, canonical, read_json, safe_relative, sha

EVIDENCE_SCHEMA = "researchflow.evidence.v1"
ALIASES = re.compile(r"[A-Za-z0-9_.-]{1,80}")
EXPERIMENT_IDS = re.compile(r"[0-9]+")
RUN_IDS = re.compile(r"[0-9a-f]{32}")
COMMIT_IDS = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
TERMINAL = {"FINISHED", "FAILED", "KILLED"}
IDENTITY_PARAMS = ("seed", "protocol_revision", "evaluation_id", "metric_version",
                   "metric_units", "metric_direction", "input_manifest_id")
IDENTITY_FORMATS = {"seed": re.compile(r"(?:0|-?[1-9][0-9]*)"),
                    "protocol_revision": DIGEST, "evaluation_id": DIGEST, "input_manifest_id": DIGEST}
ARTIFACT_STATES = {"retained", "uncollected", "oversized", "missing", "denied", "unavailable",
                   "unsupported_transport"}
MAX_METRIC_HISTORY = 10_000


class Source(TypedDict):
    tracking_instance_id: str
    experiment_id: str
    run_id: str


class Artifact(TypedDict):
    path: str
    state: str
    sha256: str | None
    size: int | None


def matches(pattern: re.Pattern, value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def identity_gaps(params: dict[str, str]) -> dict[str, str]:
    gaps = {}
    for name in IDENTITY_PARAMS:
        value = params.get(name)
        if not value:
            gaps[name] = f"missing {name}"
        elif name in IDENTITY_FORMATS and not matches(IDENTITY_FORMATS[name], value):
            gaps[name] = f"malformed {name}"
    return gaps


def viewer_url(value: str) -> str:
    if not isinstance(value, str) or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("Unsafe MLflow viewer URL")
    parts = urlsplit(value)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
            or parts.query or "?" in value or "@" in parts.fragment or "\\" in value):
        raise ValueError("Unsafe MLflow viewer URL")
    return value


def metric_observation(points: list[dict], fixed_step: int | None) -> dict:
    history = sorted(points, key=lambda point: (point["step"], point["time_ms"],
                                                str(point["value"]), str(point["invalid"])))
    eligible = [point for point in history if fixed_step is None or point["step"] == fixed_step]
    selected = eligible[-1] if eligible else None
    gap = "no metric at requested step" if selected is None else None
    if selected is not None:
        values = {(point["value"], point["invalid"]) for point in eligible
                  if (point["step"], point["time_ms"]) == (selected["step"], selected["time_ms"])}
        if len(values) > 1:
            selected, gap = None, "ambiguous values at identical step and timestamp"
        elif selected["invalid"]:
            gap = "nonfinite selected value"
    return {"rule": {"kind": "last_step" if fixed_step is None else "fixed_step", "step": fixed_step},
            "history": history, "selected": selected, "gap": gap}


def _strings(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(item, str) for item in value.values())


def _validate_snapshot(record: object) -> None:
    if not isinstance(record, dict) or record.get("schema_version") != EVIDENCE_SCHEMA:
        raise ValueError("Unsupported evidence snapshot schema")
    try:
        source = record["source"]
        if (not isinstance(source, dict) or source.keys() != {"tracking_instance_id", "experiment_id", "run_id"}
                or not matches(ALIASES, source["tracking_instance_id"])
                or not matches(EXPERIMENT_IDS, source["experiment_id"])
                or not matches(RUN_IDS, source["run_id"])):
            raise ValueError("Invalid snapshot source identity")
        viewer_url(record["run_url"])
        if (not _strings(record["params"]) or not _strings(record["tags"])
                or not isinstance(record["mlflow_client_version"], str) or not record["mlflow_client_version"]):
            raise ValueError("Invalid snapshot run metadata")
        status = record["execution_status"]
        if (status not in TERMINAL | {"RUNNING", "SCHEDULED"} or record["verification"] != "unverified"
                or record["evidence_state"] != ("recorded" if status in TERMINAL else "provisional")
                or any(value is not None and (type(value) is not int or value < 0)
                       for value in (record["start_ms"], record["end_ms"]))):
            raise ValueError("Invalid snapshot lifecycle or authority")
        parent, children = record["parent_run_id"], record["child_run_ids"]
        if ((parent is not None and (not matches(RUN_IDS, parent) or parent == source["run_id"]))
                or not isinstance(children, list) or any(not matches(RUN_IDS, child) for child in children)
                or children != sorted(set(children)) or source["run_id"] in children):
            raise ValueError("Invalid snapshot nested run relationships")
        code = record["code"]
        commit = code["sha"]
        if ((commit is None and code["authority"] != "unknown")
                or (commit is not None and (not matches(COMMIT_IDS, commit) or code["authority"] != "run_assertion"))):
            raise ValueError("Invalid snapshot code provenance")
        inputs = record["inputs"]
        if not isinstance(inputs, list) or any(
                not isinstance(item, dict) or not _strings(item["tags"])
                or any(not isinstance(item[field], str) for field in ("name", "digest", "origin_type"))
                for item in inputs):
            raise ValueError("Invalid snapshot input metadata")
        gaps = record["gaps"]
        if (not isinstance(gaps, list) or any(not isinstance(gap, str) or not gap for gap in gaps)
                or record["complete"] is not (not gaps)):
            raise ValueError("Snapshot completeness disagrees with its provenance gaps")
        # Historical v1 snapshots retain their original claims. A caller uses
        # identity_gaps before relying on the format of those recorded values.
        missing = {f"missing {name}" for name in IDENTITY_PARAMS if not record["params"].get(name)}
        if commit is None:
            missing.add("missing full code identity")
        missing.update(_artifact_gaps(record["artifacts"]))
        missing.update(_metric_gaps(record["metrics"]))
        if not missing <= set(gaps):
            raise ValueError("Snapshot completeness disagrees with its provenance gaps")
    except (KeyError, TypeError):
        raise ValueError("Invalid evidence snapshot fields") from None


def _artifact_gaps(artifacts: object) -> set[str]:
    if not isinstance(artifacts, list):
        raise ValueError("Invalid snapshot artifact list")
    paths, gaps = set(), set()
    for artifact in artifacts:
        path = safe_relative(artifact["path"])
        state, digest, size = artifact["state"], artifact["sha256"], artifact["size"]
        if (path in paths or state not in ARTIFACT_STATES
                or (size is not None and (type(size) is not int or size < 0))
                or (state == "retained" and (not matches(DIGEST, digest) or size is None or size > MAX_BLOB))
                or (state != "retained" and digest is not None)):
            raise ValueError("Invalid snapshot artifact state or binding")
        paths.add(path)
        if state not in {"retained", "uncollected"}:
            gaps.add(f"{path} {state}")
    return gaps


def _metric_gaps(metrics: object) -> set[str]:
    if not isinstance(metrics, dict):
        raise ValueError("Invalid snapshot metrics")
    gaps = set()
    for name, observed in metrics.items():
        history = observed["history"]
        fixed_step = observed["rule"]["step"]
        if (not name or (fixed_step is not None and type(fixed_step) is not int)
                or not isinstance(history, list) or len(history) > MAX_METRIC_HISTORY):
            raise ValueError("Invalid snapshot metric rule or history")
        for point in history:
            value, invalid = point["value"], point["invalid"]
            if (type(point["step"]) is not int or type(point["time_ms"]) is not int
                    or (value is None and invalid not in {"nan", "inf", "-inf"})
                    or (value is not None and (type(value) not in {int, float}
                                               or (type(value) is float and not math.isfinite(value))
                                               or invalid is not None))):
                raise ValueError("Invalid snapshot metric observation")
        if canonical(observed) != canonical(metric_observation(history, fixed_step)):
            raise ValueError("Snapshot metric selection disagrees with history")
        if observed["gap"]:
            gaps.add(f"{name}: {observed['gap']}")
    return gaps


@dataclass(frozen=True)
class Snapshot:
    """The canonical bytes are the immutable value and sole identity input."""

    data: bytes

    def __post_init__(self):
        if not isinstance(self.data, bytes) or len(self.data) > MAX_BLOB:
            raise ValueError("Invalid evidence snapshot size")
        record = read_json(self.data)
        if canonical(record) != self.data:
            raise ValueError("Invalid canonical snapshot")
        _validate_snapshot(record)

    @classmethod
    def seal(cls, payload: dict, store: Store) -> "Snapshot":
        snapshot = cls(canonical(payload))
        store.put(snapshot.data)
        return snapshot

    @property
    def identity(self) -> str:
        return sha(self.data)

    @property
    def payload(self) -> dict:
        return read_json(self.data)

    def retained(self, store: Store) -> dict[str, bytes]:
        result = {self.identity: self.data}
        for artifact in self.payload["artifacts"]:
            if artifact["state"] == "retained":
                data = store.get(artifact["sha256"])
                if len(data) != artifact["size"]:
                    raise ValueError("Retained artifact size mismatch")
                result[artifact["sha256"]] = data
        return result
