"""Preregistered paired replication and execution profiles for runtime experiments."""

from dataclasses import dataclass
from math import comb, isfinite
import os
import platform
from statistics import median
from sys import float_info
from typing import Mapping

from .hashing import DIGEST
from .models import COMMIT_IDS, matches

POLICY_SCHEMA = "researchflow.replication-policy.v1"
EXECUTION_SCHEMA = "researchflow.runtime-execution.v1"
SLURM_FIELDS = ("SLURM_JOB_ID", "SLURM_ARRAY_JOB_ID", "SLURM_ARRAY_TASK_ID", "SLURM_PROCID",
                "SLURM_NTASKS", "SLURM_CPUS_PER_TASK")


def _number(value: object) -> bool:
    return (type(value) is int and -float_info.max <= value <= float_info.max
            or type(value) is float and isfinite(value))


def _topology(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(type(part) is int and 1 <= part <= 4096 for part in value))


@dataclass(frozen=True)
class ReplicationPolicy:
    seeds: tuple[int, ...]
    alpha: float
    minimum_effect: float

    @classmethod
    def from_config(cls, config: object) -> "ReplicationPolicy":
        if (not isinstance(config, dict)
                or config.keys() != {"schema_version", "seeds", "alpha", "minimum_effect"}
                or config["schema_version"] != POLICY_SCHEMA):
            raise ValueError("Invalid runtime replication policy schema")
        seeds, alpha, minimum = config["seeds"], config["alpha"], config["minimum_effect"]
        if (not isinstance(seeds, list) or not 1 <= len(seeds) <= 256
                or any(type(seed) is not int for seed in seeds) or seeds != sorted(set(seeds))
                or not _number(alpha) or not 0 < alpha < 0.5 or not _number(minimum)):
            raise ValueError("Invalid runtime replication seeds, alpha, or effect margin")
        return cls(tuple(seeds), alpha, minimum)

    def evaluate(self, baseline: Mapping[str, float], candidate: Mapping[str, float], direction: str) -> dict:
        seed_ids = [str(seed) for seed in self.seeds]
        details = {"schema_version": "researchflow.replication-result.v1", "method": "paired exact sign test",
                   "alpha": self.alpha, "minimum_effect": self.minimum_effect, "frozen_seeds": list(self.seeds)}
        if direction not in {"higher", "lower"}:
            return {**details, "status": "incomplete", "reason": "unsupported directional metric"}
        if baseline.keys() != candidate.keys() or set(seed_ids) != baseline.keys():
            return {**details, "status": "incomplete", "reason": "replicates differ from the frozen seed schedule"}
        multiplier = 1 if direction == "higher" else -1
        changes = sorted(multiplier * (candidate[seed] - baseline[seed]) for seed in seed_ids)
        if not all(isfinite(change) for change in changes):
            return {**details, "status": "incomplete", "reason": "paired effects exceed finite numeric bounds"}
        count = len(changes)
        successes = sum(change > self.minimum_effect for change in changes)
        outcomes = 1 << count
        probability = sum(comb(count, k) for k in range(successes, count + 1)) / outcomes
        lower_bound = None
        covered = 0
        for index, change in enumerate(changes):
            covered += comb(count, index)
            if covered / outcomes > self.alpha:
                break
            lower_bound = change
        return {**details, "status": "passed" if probability <= self.alpha else "failed", "pairs": count,
                "pairs_above_margin": successes, "directional_median": median(changes),
                "one_sided_median_lower_bound": lower_bound, "p_value": probability}


def capture_execution(*, code_sha: str, config_sha256: str, environment_lock_sha256: str,
                      seed: int, worker_topology: list[int], container_digest: str | None = None) -> dict:
    """Capture resolved process metadata and a bounded allowlist of scheduler fields."""
    fields = {name: value for name in SLURM_FIELDS if (value := os.getenv(name)) and len(value) <= 24 and value.isascii()
              and value.isdecimal()}
    receipt = {"schema_version": EXECUTION_SCHEMA, "code_sha": code_sha,
               "environment_config_sha256": config_sha256, "environment_lock_sha256": environment_lock_sha256,
               "seed": seed, "worker_topology": worker_topology, "container_digest": container_digest,
               "python": platform.python_version(), "system": platform.system(), "machine": platform.machine(),
               "scheduler": "slurm" if "SLURM_JOB_ID" in fields else "local",
               "scheduler_fields": fields if "SLURM_JOB_ID" in fields else {}}
    validate_execution(receipt)
    return receipt


def validate_execution(receipt: dict) -> None:
    fields = receipt["scheduler_fields"]
    container = receipt["container_digest"]
    if (receipt["schema_version"] != EXECUTION_SCHEMA or not matches(COMMIT_IDS, receipt["code_sha"])
            or any(not matches(DIGEST, receipt[key]) for key in
                   ("environment_config_sha256", "environment_lock_sha256"))
            or type(receipt["seed"]) is not int or not _topology(receipt["worker_topology"])
            or (container is not None and not matches(DIGEST, container))
            or any(not isinstance(receipt[key], str) or not 1 <= len(receipt[key]) <= 80
                   for key in ("python", "system", "machine"))
            or not isinstance(fields, dict) or fields.keys() - set(SLURM_FIELDS)
            or any(not isinstance(value, str) or not 1 <= len(value) <= 24 or not value.isascii() or not value.isdecimal()
                   for value in fields.values())
            or (receipt["scheduler"] == "slurm" and "SLURM_JOB_ID" not in fields)
            or (receipt["scheduler"] == "local" and fields) or receipt["scheduler"] not in {"slurm", "local"}):
        raise ValueError("Invalid runtime execution capture")
