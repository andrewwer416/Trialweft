"""Offline exploratory protocols and attempts. No tracker or model client is needed."""

from contextlib import contextmanager
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import platform
import re
import secrets
import subprocess
from typing import Iterator

from .git import LOCAL_OBJECT_ENV
from .hashing import DIGEST, Store, canonical, read_json


_PLAN = "researchflow.local-plan.v1"
_START = "researchflow.local-attempt.v1"
_END = "researchflow.local-outcome.v1"
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_./ @%-]{0,127}")
_SECRET = re.compile(r"password|secret|credential|authorization|api[_-]?key|private[_-]?key|(?:^|[_-])token$", re.I)
_PRIVATE_URL = re.compile(r"\w+://[^\s/]*@|\w+://\S*\?")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _name(value: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or value != value.strip():
        raise ValueError("Use a short label starting with a letter or number")
    return value


def _number(value) -> float | int:
    try:
        if type(value) in (int, float) and math.isfinite(value):
            return value
    except OverflowError:
        pass
    raise ValueError("A finite numeric value is required")


def _settings(data: dict | None) -> dict:
    """Take a bounded JSON snapshot. Supply only public experiment parameters."""
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")

    def check(item, depth=0):
        if depth > 20:
            raise ValueError("Experiment settings are nested too deeply")
        if isinstance(item, dict):
            for key, value in item.items():
                if not isinstance(key, str) or _SECRET.search(key) or _PRIVATE_URL.search(key):
                    raise ValueError("Use public parameter names and keep credentials outside the experiment")
                check(value, depth + 1)
        elif isinstance(item, list):
            for value in item:
                check(value, depth + 1)
        elif isinstance(item, str):
            if _PRIVATE_URL.search(item):
                raise ValueError("Avoid credentials and query strings in experiment URLs")
        elif type(item) not in (int, float, bool, type(None)):
            raise ValueError("Settings must contain JSON data")

    check(data)
    encoded = canonical(data)
    if len(encoded) > 256 * 1024:
        raise ValueError("Store large inputs as versioned datasets")
    return read_json(encoded)


def _code(directory: Path) -> dict:
    """Best-effort read of a trusted local checkout. Missing facts stay unknown."""
    result = {"sha": None, "dirty": None}
    env = {**LOCAL_OBJECT_ENV, "PATH": os.environ.get("PATH", os.defpath)}

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(directory), "-c", "core.fsmonitor=false",
             "-c", "core.hooksPath=/dev/null", *args],
            env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdout=subprocess.PIPE, timeout=5, check=False,
        )

    try:
        head = git("rev-parse", "--verify", "HEAD^{commit}")
        if head.returncode or not re.fullmatch(rb"[a-f0-9]{40}(?:[a-f0-9]{24})?", head.stdout.strip()):
            return result
        result["sha"] = head.stdout.strip().decode("ascii")
        # Status can invoke local clean filters. Leave dirty unknown in those repositories.
        if git("config", "--name-only", "--get-regexp", r"^filter\..*\.(process|clean)$").returncode == 1:
            status = git("status", "--porcelain=v1", "--untracked-files=normal", "--ignore-submodules=none")
            if status.returncode == 0:
                result["dirty"] = bool(status.stdout)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return result


class Run:
    """A local attempt. Its ID is available inside and after the context."""

    def __init__(self, identity: str):
        self._id = identity
        self._metrics = {}
        self._mlflow = None
        self._closed = False

    @property
    def id(self) -> str:
        return self._id

    def log_metric(self, name: str, value: float) -> None:
        """Record one final value per metric. Metric histories belong in the tracker."""
        if self._closed or _name(name) in self._metrics or len(self._metrics) >= 1024:
            raise ValueError("Log each of at most 1024 final metrics once while the run is active")
        self._metrics[name] = _number(value)

    def bind_mlflow(self, alias: str, experiment_id: str, run_id: str) -> None:
        """Record an asserted external identity without requesting credentials or contacting MLflow."""
        if self._closed or self._mlflow is not None:
            raise ValueError("Bind one tracker run while the attempt is active")
        values = (alias, experiment_id, run_id)
        if any(not isinstance(v, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", v)
               for v in values):
            raise ValueError("Use a tracking alias and explicit experiment and run IDs")
        self._mlflow = {"alias": alias, "experiment_id": experiment_id, "run_id": run_id}


class Experiments:
    """Record immutable exploratory plans and their attempts in a private metadata directory.

    The attempt ID hashes its start record. A separate content digest (revision)
    identifies the outcome, so an interrupted attempt remains visible as running.
    No record grants scientific approval.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("Initialize the local project first")
        self.root = self.root.resolve()

    def _store(self, *parts: str) -> Store:
        path = self.root
        for part in ("experiments", *parts):
            path = path / part
            if path.is_symlink():
                raise ValueError("Experiment storage cannot use symbolic links")
        return Store(path)

    @staticmethod
    def _ids(store: Store) -> list[str]:
        if not store.root.exists():
            return []
        return sorted(p.name for p in store.root.iterdir() if DIGEST.fullmatch(p.name))

    @staticmethod
    def _read(store: Store, identity: str, schema: str) -> dict:
        if not isinstance(identity, str) or not DIGEST.fullmatch(identity):
            raise ValueError("Use a full SHA-256 experiment ID")
        try:
            value = read_json(store.get(identity))
        except OSError:
            raise ValueError("Experiment record missing or inaccessible") from None
        if not isinstance(value, dict) or value.get("schema_version") != schema:
            raise ValueError("Unexpected experiment record schema")
        return value

    def _verify_inputs(self, inputs: dict[str, str]) -> None:
        from .datasets import Datasets

        datasets = Datasets(self.root)
        for version in set(inputs.values()):
            datasets.verify(version)

    def plan(self, question: str, *, inputs: dict[str, str], metric: str, direction: str = "maximize",
             margin: float = 0.0, settings: dict | None = None, seeds: list[int] | None = None,
             candidate_limits: dict[str, float] | None = None, previous_plan: str | None = None,
             change_reason: str | None = None) -> dict:
        """Freeze a directional exploratory comparison. Any change produces a new ID."""
        if not isinstance(question, str) or not question.strip() or len(question) > 4000 or _PRIVATE_URL.search(question):
            raise ValueError("Provide a short research question free of private URLs")
        if not isinstance(inputs, dict) or not 1 <= len(inputs) <= 128:
            raise ValueError("Specify between 1 and 128 input roles")
        roles = {_name(role): version for role, version in inputs.items()}
        if any(not isinstance(v, str) or not DIGEST.fullmatch(v) for v in roles.values()):
            raise ValueError("Each input role requires a full dataset version ID")
        margin = _number(margin)
        if float(margin) != margin:
            raise ValueError("Use a margin representable as a finite float")
        margin = float(margin) if margin else 0.0
        if direction not in ("maximize", "minimize") or margin < 0:
            raise ValueError("Choose maximize or minimize and a nonnegative margin")
        data = {"schema_version": _PLAN, "question": question.strip(), "inputs": roles,
                "metric": _name(metric), "direction": direction, "margin": margin,
                "settings": _settings(settings)}
        if seeds is not None:
            if (not isinstance(seeds, list) or not seeds or
                    any(type(s) is not int or not -(2**63) <= s < 2**63 for s in seeds)
                    or len(set(seeds)) != len(seeds)):
                raise ValueError("Supply unique integer seeds")
            data["seeds"] = sorted(seeds)
        if candidate_limits is not None:
            if not isinstance(candidate_limits, dict) or len(candidate_limits) > 100:
                raise ValueError("Use at most 100 candidate metric limits")
            if candidate_limits:
                data["candidate_limits"] = {_name(k): _number(v) for k, v in candidate_limits.items()}
        if previous_plan is not None or change_reason is not None:
            if (not isinstance(change_reason, str) or not change_reason.strip() or len(change_reason) > 1000
                    or not change_reason.isprintable() or _PRIVATE_URL.search(change_reason)):
                raise ValueError("Include a short, single-line reason for this revision")
            self.get_plan(previous_plan)
            data.update(previous_plan=previous_plan, change_reason=change_reason.strip())
        self._verify_inputs(roles)
        return {**data, "id": self._store("plans").put(canonical(data))}

    def revise(self, plan_id: str, *, reason: str, changes: dict) -> dict:
        """Freeze a child protocol. Supplied fields replace the complete prior field."""
        original = self.get_plan(plan_id)
        fields = {"question", "inputs", "metric", "direction", "margin", "settings", "seeds", "candidate_limits"}
        if not isinstance(changes, dict) or changes.keys() - fields:
            raise ValueError("Use a JSON object containing only plan fields")
        values = {name: original[name] for name in fields if name in original}
        values.update(changes)
        return self.plan(**values, previous_plan=plan_id, change_reason=reason)

    def diff(self, left: str, right: str) -> dict:
        """Report byte-significant field changes, without pooling attempts across protocols."""
        before, after = self.get_plan(left), self.get_plan(right)
        fields = sorted((before.keys() | after.keys()) - {"id", "previous_plan", "change_reason"})
        return {"left": left, "right": right, "direct_revision": after.get("previous_plan") == left,
                "right_change_reason": after.get("change_reason"),
                "changes": {field: {"before": before.get(field), "after": after.get(field)}
                            for field in fields if canonical(before.get(field)) != canonical(after.get(field))}}

    def history(self, plan_id: str) -> list[dict]:
        """Follow the declared revision chain, latest first."""
        chain, seen = [], set()
        while True:
            if plan_id in seen:
                raise ValueError("Circular plan history")
            seen.add(plan_id)
            current = self.get_plan(plan_id)
            chain.append({k: v for k, v in current.items() if k in
                          {"id", "previous_plan", "question", "metric", "change_reason"}})
            if "previous_plan" not in current:
                return chain
            plan_id = current["previous_plan"]

    def get_plan(self, plan_id: str) -> dict:
        data = self._read(self._store("plans"), plan_id, _PLAN)
        return {**data, "id": plan_id}

    def plans(self) -> list[dict]:
        return [self.get_plan(identity) for identity in self._ids(self._store("plans"))]

    @contextmanager
    def run(self, plan_id: str, arm: str, *, seed: int, parameters: dict | None = None,
            code_dir: Path | None = None) -> Iterator[Run]:
        """Capture a completed or failed attempt, propagating the caller's exceptions."""
        if arm not in ("baseline", "candidate") or type(seed) is not int or not -(2**63) <= seed < 2**63:
            raise ValueError("Use a baseline or candidate arm and a signed 64-bit integer seed")
        plan = self.get_plan(plan_id)
        if "seeds" in plan and seed not in plan["seeds"]:
            raise ValueError("Seed outside the planned study")
        self._verify_inputs(plan["inputs"])
        start = {"schema_version": _START, "nonce": secrets.token_hex(16), "plan_id": plan_id,
                 "arm": arm, "seed": seed, "parameters": _settings(parameters),
                 "code": _code(Path.cwd() if code_dir is None else Path(code_dir)),
                 "environment": {"python": platform.python_version(), "system": platform.system(),
                                 "machine": platform.machine()}, "started_at": _now()}
        run = Run(self._store("runs").put(canonical(start)))
        failure = None
        try:
            yield run
            if plan["metric"] not in run._metrics:
                failure = "MissingPrimaryMetric"
        except BaseException as exc:
            failure = type(exc).__name__[:128]
            raise
        finally:
            run._closed = True
            outcome = {"schema_version": _END, "run_id": run.id, "finished_at": _now(),
                       "status": "completed" if failure is None else "failed", "failure_type": failure,
                       "metrics": run._metrics, "mlflow": run._mlflow}
            self._store("outcomes", run.id).put(canonical(outcome))

    def get_run(self, run_id: str) -> dict:
        data = self._read(self._store("runs"), run_id, _START)
        return self._with_outcome(run_id, data)

    def _with_outcome(self, run_id: str, data: dict) -> dict:
        store = self._store("outcomes", run_id)
        revisions = self._ids(store)
        if not revisions:
            return {**data, "id": run_id, "revision": run_id, "status": "running", "metrics": {},
                    "mlflow": None, "failure_type": None, "finished_at": None}
        if len(revisions) != 1:
            raise ValueError("Ambiguous experiment outcome")
        end = self._read(store, revisions[0], _END)
        if end.pop("run_id", None) != run_id:
            raise ValueError("Outcome does not belong to this experiment")
        end.pop("schema_version")
        return {**data, **end, "id": run_id, "revision": revisions[0]}

    def runs(self, plan_id: str | None = None) -> list[dict]:
        if plan_id is not None:
            self.get_plan(plan_id)
        store = self._store("runs")
        rows = []
        for identity in self._ids(store):
            start = self._read(store, identity, _START)
            if plan_id is None or start["plan_id"] == plan_id:
                rows.append(self._with_outcome(identity, start))
        return sorted(rows, key=lambda r: (r["started_at"], r["id"]))
