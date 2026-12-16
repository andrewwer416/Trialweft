"""Local, exploratory decisions. No operation here grants review or publication authority."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
import fcntl
from fractions import Fraction
import math
import os
from pathlib import Path

from .datasets import Datasets
from .experiments import Experiments
from .hashing import DIGEST, MAX_BLOB, Store, canonical, read_json


SCHEMA = "researchflow.local-decision.v1"
ARMS = ("baseline", "candidate")
REVIEW_FIELDS = {"owner": "Owner", "reviewer": "Reviewer", "review_on": "Next review (UTC)",
                 "trigger": "Review trigger"}


def review_metadata(row: dict) -> dict[str, str]:
    """Validate only the self-reported review fields present on this revision."""
    result = {}
    for field in REVIEW_FIELDS:
        if field not in row:
            continue
        value = row[field]
        if field == "review_on":
            try:
                if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except ValueError:
                raise ValueError("Use a calendar date in YYYY-MM-DD format for review_on") from None
        else:
            limit = 512 if field == "trigger" else 120
            if (not isinstance(value, str) or not value.isprintable()
                    or not value.strip() or len(value) > limit):
                raise ValueError(f"Provide 1–{limit} printable characters for {field}")
        result[field] = value.strip()
    return result


def _number(value) -> bool:
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def _paired(runs: list[dict], metric: str, blockers: list[str]) -> tuple[list[dict], Fraction | None]:
    """Count every attempt. A failed retry or duplicate cannot be silently discarded."""
    groups = defaultdict(lambda: defaultdict(list))
    for run in runs:
        arm, seed = run["arm"], run["seed"]
        if arm not in ARMS or type(seed) is not int:
            blockers.append(f"Invalid arm or seed for run {run['id']}.")
            continue
        groups[seed][arm].append(run)
    if not groups:
        blockers.append("No paired runs recorded.")

    pairs = []
    total = Fraction()
    for seed, group in sorted(groups.items()):
        values = {}
        for arm in ARMS:
            entries = group[arm]
            if len(entries) != 1:
                issue = "missing" if not entries else "duplicate"
                blockers.append(f"Seed {seed} has {issue} {arm} runs.")
                continue
            run = entries[0]
            value = run["metrics"].get(metric)
            if run["status"] != "completed":
                blockers.append(f"Seed {seed} {arm} is {run['status']}.")
            elif not _number(value):
                blockers.append(f"Seed {seed} {arm} has a missing or invalid metric.")
            else:
                values[arm] = value
        if len(values) != 2:
            continue
        # Compare the recorded JSON numbers exactly so a margin tie like
        # 0.8 - 0.7 == 0.1 cannot become an accidental advancement.
        delta = Fraction(str(values["candidate"])) - Fraction(str(values["baseline"]))
        try:
            pairs.append({"seed": seed, **values, "delta": float(delta)})
        except OverflowError:
            blockers.append(f"Seed {seed} has a difference outside numeric bounds.")
            continue
        total += delta
    return pairs, total / len(pairs) if pairs and not blockers else None


class Decisions:
    """Record and recheck paired experiments against their original input versions."""

    def __init__(self, root: Path):
        self.datasets = Datasets(root)
        self.experiments = Experiments(root)
        self.directory = root / "decisions"

    def compare(self, plan_id: str) -> dict:
        """Report candidate minus baseline. A strict gain is required in either direction."""
        plan = self.experiments.get_plan(plan_id)
        metric, direction, margin = plan["metric"], plan["direction"], plan["margin"]
        if (plan["id"] != plan_id or direction not in ("maximize", "minimize")
                or not _number(margin) or margin < 0):
            raise ValueError("Invalid plan identity or advancement rule")
        blockers = []
        for role, digest in sorted(plan["inputs"].items()):
            try:
                self.datasets.verify(digest)
            except (ValueError, OSError):
                blockers.append(f"Dataset verification failed for {role}.")

        runs = sorted(self.experiments.runs(plan_id), key=lambda row: row["id"])
        if any(run["plan_id"] != plan_id for run in runs):
            raise ValueError("Run belongs to a different plan")
        if len({run["id"] for run in runs}) != len(runs):
            blockers.append("Duplicate run identity.")
        sources = [canonical(run["mlflow"]) for run in runs if run.get("mlflow")]
        if len(set(sources)) != len(sources):
            blockers.append("Duplicate MLflow source run.")
        from trialweft.tracking import verify_imports
        try:
            verify_imports(self.datasets, {plan_id: plan}, runs)
        except ValueError as error:
            blockers.append(str(error))
        evidence = [{key: run[key] for key in ("id", "revision", "arm", "seed", "status")} for run in runs]
        if "seeds" in plan and set(plan["seeds"]) != {r["seed"] for r in runs}:
            blockers.append("The recorded seeds differ from the planned study.")
        violations = []
        for run in runs:
            if run["arm"] != "candidate":
                continue
            for key, cap in plan.get("candidate_limits", {}).items():
                value = run["metrics"].get(key)
                if not _number(value):
                    blockers.append(f"Seed {run['seed']} is missing the required candidate metric {key}.")
                elif value > cap:
                    violations.append({"seed": run["seed"], "metric": key, "value": value, "maximum": cap})
        pairs, mean = _paired(runs, metric, blockers)
        sign = 1 if direction == "maximize" else -1
        result = {"plan_id": plan_id, "question": plan["question"], "inputs": plan["inputs"],
                "metric": metric, "direction": direction, "margin": margin,
                "evidence": evidence, "pairs": pairs, "blockers": blockers,
                "mean_delta": float(mean) if mean is not None else None,
                "met": mean is not None and sign * mean > Fraction(str(margin))}
        if "candidate_limits" in plan:
            result.update(candidate_limits=plan["candidate_limits"], violations=violations, primary_met=result["met"])
            result["met"] = result["primary_met"] and not violations
        return result

    def record(self, plan_id: str, *, disposition: str, rationale: str, follow_up: str = "",
               supersedes: str | None = None, owner: str | None = None, review_on: str | None = None,
               trigger: str | None = None, reviewer: str | None = None) -> dict:
        if disposition not in ("retain", "advance", "hold", "reject"):
            raise ValueError("Choose retain, advance, hold or reject")
        if not isinstance(rationale, str) or not rationale.strip() or not isinstance(follow_up, str):
            raise ValueError("Provide a rationale and optional follow-up text")
        supplied = {"owner": owner, "reviewer": reviewer, "review_on": review_on, "trigger": trigger}
        review = review_metadata({key: value for key, value in supplied.items() if value is not None})
        comparison = self.compare(plan_id)
        if disposition == "advance" and not comparison["met"]:
            raise ValueError("Cannot advance without a complete comparison exceeding the plan margin and satisfying all limits")

        # Serialize supersessions so two concurrent edits cannot both replace the same revision.
        store = Store(self.directory)
        store.root.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(store.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            history = [row for row in self.list() if row["plan_id"] == plan_id]
            if supersedes is None and history:
                replaced = {row["supersedes"] for row in history}
                head = next(row["id"] for row in history if row["id"] not in replaced)
                raise ValueError(f"This plan already has a decision. Review it and set supersedes to {head}")
            if supersedes is not None:
                if self.get(supersedes)["plan_id"] != plan_id:
                    raise ValueError("Only decisions on the same plan can be superseded")
                if any(row["supersedes"] == supersedes for row in history):
                    raise ValueError("The selected decision has already been superseded")
            payload = {"schema_version": SCHEMA, "authority": "exploratory", "plan_id": plan_id,
                       "created_at": datetime.now(timezone.utc).isoformat(), "comparison": comparison,
                       "disposition": disposition, "rationale": rationale.strip(),
                       "follow_up": follow_up.strip(), "supersedes": supersedes, **review}
            encoded = canonical(payload)
            if len(encoded) > MAX_BLOB:
                raise ValueError("Decision including evidence exceeds the local 1 MiB record limit")
            return {"id": store.put(encoded), **payload}
        finally:
            os.close(fd)

    def get(self, decision_id: str) -> dict:
        """Read the original snapshot even when live evidence is unavailable."""
        if not isinstance(decision_id, str) or not DIGEST.fullmatch(decision_id):
            raise ValueError("Use a full SHA-256 decision ID")
        try:
            payload = read_json(Store(self.directory).get(decision_id))
        except OSError as exc:
            raise ValueError("Decision missing or inaccessible") from exc
        if (not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA
                or payload.get("authority") != "exploratory" or "id" in payload):
            raise ValueError("Unknown local decision format")
        review_metadata(payload)
        return {"id": decision_id, **payload}

    def list(self) -> list[dict]:
        directory = Store(self.directory).root
        if not directory.exists():
            return []
        rows = (self.get(path.name) for path in directory.iterdir() if DIGEST.fullmatch(path.name))
        return sorted(rows, key=lambda row: (row["created_at"], row["id"]), reverse=True)

    def queue(self) -> list[dict]:
        """Recheck active decisions. Keep past revisions visible with a successor link."""
        rows = self.list()
        successors = {row["supersedes"]: row["id"] for row in rows if row["supersedes"]}
        live = {}
        for row in rows:
            plan_id = row["plan_id"]
            if row["id"] in successors or plan_id in live:
                continue
            try:
                live[plan_id] = self.compare(plan_id)
            except (ValueError, OSError):
                live[plan_id] = None

        for row in rows:
            successor = successors.get(row["id"])
            current = live.get(row["plan_id"])
            reasons = []
            if successor:
                status = "superseded"
            elif current is None:
                status = "stale"
                reasons.append("Plan or run evidence is unavailable or failed verification.")
            elif current != row["comparison"]:
                status = "stale"
                if current["evidence"] != row["comparison"]["evidence"]:
                    reasons.append("Run evidence changed after this decision.")
                reasons.extend(current["blockers"])
                if not reasons:
                    reasons.append("Comparison changed after this decision.")
            elif current["blockers"]:
                status = "blocked"
                reasons.extend(current["blockers"])
            else:
                status = "hold" if row["disposition"] == "hold" else "current"
            row.update(status=status, stale=status == "stale", reasons=reasons, superseded_by=successor)
        return rows
