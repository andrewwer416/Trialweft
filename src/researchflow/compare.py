"""Compare selected replicated measurements under a frozen specification."""

from dataclasses import asdict, dataclass, replace
import math
from statistics import fmean, stdev

from .hashing import DIGEST, Store, canonical, sha
from .input_provenance import RUNTIME_INPUT, SUPPORTED_INPUTS, input_problem, runtime_replication_policy
from .models import COMMIT_IDS, Snapshot, matches


@dataclass(frozen=True)
class Protocol:
    revision: str
    evaluation_id: str
    metric: str
    metric_version: str
    units: str
    direction: str
    aggregation: str = "mean"
    selection: str = "last_step"
    step: int | None = None
    min_replicates: int = 3
    design: str = "paired"
    budget: str = "two metric steps"
    reproduction_mode: str = "exact input recovery"
    input_type: str | None = None
    input_identity: str | None = None
    baseline_code_sha: str | None = None

    def freeze(self) -> "Protocol":
        return replace(self, revision=sha(canonical({**asdict(self), "revision": ""})))

    def validate(self) -> None:
        if (not isinstance(self.input_type, str) or self.input_type not in SUPPORTED_INPUTS
                or not matches(DIGEST, self.input_identity) or not matches(COMMIT_IDS, self.baseline_code_sha)):
            raise ValueError("Frozen protocol requires supported input provenance and a full baseline code SHA")
        if (not matches(DIGEST, self.evaluation_id) or type(self.min_replicates) is not int
                or self.min_replicates < 1 or any(not isinstance(value, str) or not value.strip()
                    for value in (self.metric, self.metric_version, self.units, self.direction, self.budget, self.reproduction_mode))):
            raise ValueError("Invalid frozen protocol comparison fields")
        if (self.aggregation != "mean" or self.design not in ("paired", "unpaired")
                or (self.selection, type(self.step)) not in (("last_step", type(None)), ("fixed_step", int))):
            raise ValueError("Unsupported aggregation, comparison design, or metric selection rule")
        if self != self.freeze():
            raise ValueError("Frozen protocol revision does not match its content")


def _summarize(values: list[float]) -> tuple[float | None, float | None]:
    try:
        mean = fmean(values) if values else None
        sd = stdev(values) if len(values) > 1 else None
        if any(value is not None and not math.isfinite(value) for value in (mean, sd)):
            raise OverflowError
    except OverflowError:
        raise ValueError("aggregate exceeds finite numeric bounds") from None
    return mean, sd


def compare(protocol: Protocol, baseline: list[Snapshot], candidate: list[Snapshot], *, store: Store) -> dict:
    protocol.validate()
    problems = []
    groups = {}
    sources = set()
    replication_policy = None
    expected = {"protocol_revision": protocol.revision, "evaluation_id": protocol.evaluation_id,
                "metric_version": protocol.metric_version, "metric_units": protocol.units,
                "metric_direction": protocol.direction, "budget": protocol.budget}
    for label, snapshots in (("baseline", baseline), ("candidate", candidate)):
        accepted, excluded = [], []
        seeds = set()
        for snapshot in sorted(snapshots, key=lambda item: item.identity):
            data = snapshot.payload
            source = tuple(sorted(data["source"].items()))
            run_id = data["source"]["run_id"]
            code_sha = data["code"]["sha"]
            seed = data["params"].get("seed")
            row = {"snapshot_id": snapshot.identity, "run_id": run_id,
                   "run_url": data["run_url"], "seed": seed, "code_sha": code_sha,
                   "input_manifest_id": data["params"].get("input_manifest_id")}
            if source in sources:
                problems.append(f"{label} {run_id}: duplicate source")
                excluded.append({**row, "reasons": ["duplicate source"]})
                continue
            sources.add(source)
            reasons = [f"{key} mismatch" for key, value in expected.items()
                       if data["params"].get(key) != value]
            observation = data["metrics"].get(protocol.metric)
            if observation and observation["rule"] != {"kind": protocol.selection,
                                                         "step": protocol.step}:
                reasons.append("metric selection rule mismatch")
            if data["execution_status"] == "FINISHED" and not data["child_run_ids"]:
                if not matches(COMMIT_IDS, code_sha):
                    reasons.append("missing or invalid code SHA")
                elif label == "baseline" and code_sha != protocol.baseline_code_sha:
                    reasons.append("baseline code SHA mismatch")
                input_issue = input_problem(store, data, input_type=protocol.input_type,
                                            input_identity=protocol.input_identity,
                                            evaluation_id=protocol.evaluation_id)
                if input_issue:
                    reasons.append(input_issue)
            if reasons:
                problems.extend(f"{label} {run_id}: {reason}" for reason in reasons)
            if data["execution_status"] != "FINISHED":
                reasons.append(f"execution {data['execution_status']}")
            if data["child_run_ids"]:
                reasons.append("parent run is not an independent replicate")
            selected = observation and observation["selected"]
            if not selected or selected["value"] is None:
                reasons.append("no valid selected metric")
            if not data["complete"]:
                reasons.extend(data["gaps"])
            if seed and seed in seeds and not reasons:
                problems.append(f"{label} {run_id}: duplicate seed")
                reasons.append("duplicate seed")
            if reasons:
                excluded.append({**row, "reasons": sorted(set(reasons))})
            else:
                seeds.add(seed)
                accepted.append({**row, "value": selected["value"]})
                if protocol.input_type == RUNTIME_INPUT and replication_policy is None:
                    replication_policy = runtime_replication_policy(store, data)
        if len({row["code_sha"] for row in accepted}) > 1:
            problem = f"{label}: mixed implementations"
            problems.append(problem)
            excluded.extend({**row, "reasons": [problem]} for row in accepted)
            accepted.clear()
        values = [row["value"] for row in accepted]
        if len(values) < protocol.min_replicates:
            problems.append(f"{label}: insufficient eligible replicates")
        try:
            mean, sample_sd = _summarize(values)
        except ValueError as exc:
            problems.append(f"{label}: {exc}")
            mean, sample_sd = None, None
        groups[label] = {"submitted": len(snapshots), "count": len(values), "replicates": accepted,
                         "excluded": excluded, "mean": mean, "sample_sd": sample_sd}
    delta = None
    paired = None
    replication = None
    if replication_policy is not None:
        if (protocol.design != "paired" or protocol.reproduction_mode != "statistical replication"
                or protocol.direction not in {"higher", "lower"}):
            problems.append("runtime replication requires a paired directional statistical protocol")
        replication = {"schema_version": "researchflow.replication-result.v1", "status": "incomplete",
                       "reason": "comparison has blockers"}
    if protocol.design == "paired":
        left, right = ({row["seed"]: row["value"] for row in groups[key]["replicates"]}
                       for key in ("baseline", "candidate"))
        if left.keys() != right.keys():
            problems.append("paired seed sets differ")
        if not problems:
            differences = [right[seed] - left[seed] for seed in sorted(left)]
            try:
                mean, sample_sd = _summarize(differences)
            except ValueError as exc:
                problems.append(f"paired differences: {exc}")
            else:
                paired = {"count": len(differences), "mean": mean, "sample_sd": sample_sd}
                if replication_policy is not None:
                    replication = replication_policy.evaluate(left, right, protocol.direction)
    if not problems:
        difference = groups["candidate"]["mean"] - groups["baseline"]["mean"]
        if math.isfinite(difference):
            delta = difference
        else:
            problems.append("candidate minus baseline exceeds finite numeric bounds")
    report = {"schema_version": "researchflow.comparison.v1", "protocol": asdict(protocol),
              "status": "blocked" if problems else "comparable", "blockers": sorted(problems),
              **groups, "difference_candidate_minus_baseline": delta, "paired_differences": paired}
    if replication is not None:
        report["replication"] = replication
    return report


def markdown(report: dict) -> str:
    lines = ["## Scientific comparison", "",
             f"Comparison status **{report['status']}**. Metric and units are defined in the comparison JSON.",
             "", "| Group | Included / submitted | Mean | Sample SD |",
             "|---|---:|---:|---:|"]
    for key in ("baseline", "candidate"):
        group = report[key]
        mean = f"{group['mean']:.6g}" if group["mean"] is not None else "unknown"
        sd = f"{group['sample_sd']:.6g}" if group["sample_sd"] is not None else "unknown"
        lines.append(f"| {key.capitalize()} | {group['count']} / {group['submitted']} | {mean} | {sd} |")
    if report["difference_candidate_minus_baseline"] is not None:
        lines.extend(["", f"Candidate minus baseline mean is {report['difference_candidate_minus_baseline']:.6g}."])
    paired = report["paired_differences"]
    if paired and paired["sample_sd"] is not None:
        lines.append(f"The sample SD of {paired['count']} paired differences is {paired['sample_sd']:.6g}.")
    replication = report.get("replication")
    if replication is None:
        lines.extend(["", "No statistical significance test was performed."])
    elif "p_value" in replication:
        lines.extend(["", f"Frozen paired replication **{replication['status']}** with exact sign-test p-value "
                      f"{replication['p_value']:.6g} at alpha {replication['alpha']:.6g}."])
    else:
        lines.extend(["", "The frozen paired replication policy is incomplete."])
    for key in ("baseline", "candidate"):
        for row in report[key]["excluded"]:
            # Only codes and IDs are interpolated into the preview. The full
            # reasons, including source-provided metadata, are in the JSON.
            run_id = row["run_id"]
            if len(run_id) == 32 and all(c in "0123456789abcdef" for c in run_id):
                lines.append(f"- {key.capitalize()} excluded run `{run_id}`. See comparison JSON for reasons.")
    return "\n".join(lines) + "\n"
