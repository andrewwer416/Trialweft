"""Import one MLflow observation into a private exploratory study. No tracker writes."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from researchflow.experiments import Run
from researchflow.hashing import DIGEST, Store, canonical, sha
from researchflow.models import RUN_IDS, Snapshot, identity_gaps, matches

if TYPE_CHECKING:
    from .project import Project


DATASET = "mlflow-evidence"
SCHEMA = "trialweft.tracking-snapshot.v1"


def register(commands):
    command = commands.add_parser("track", help="Import one finished MLflow run as exploratory evidence")
    command.add_argument("plan_id")
    command.add_argument("arm", choices=("baseline", "candidate"))
    command.add_argument("--seed", required=True, type=int)
    command.add_argument("--run-id", required=True)
    command.add_argument("--tracking-config", type=Path, required=True)


def execute(args, project: Project) -> dict:
    if args.project is None:
        raise ValueError("Select the receiving project explicitly with --project PATH before track")
    return import_run(project, args.plan_id, args.arm, seed=args.seed,
                      tracking_config=args.tracking_config, run_id=args.run_id)


def _required_metrics(plan, arm):
    required = {plan["metric"]}
    if arm == "candidate":
        required.update(plan.get("candidate_limits", {}))
    return required


def _capture(path, run_id, plan, arm, store):
    try:
        from researchflow.adapters.mlflow import Tracking, TrackingConfig
    except ImportError:
        raise ValueError("Install trialweft[integrations] for MLflow tracking") from None

    config = TrackingConfig.from_file(path)
    if not config.experiment_ids and not config.experiment_names:
        raise ValueError("Select allowed MLflow experiments by ID or name")
    if not _required_metrics(plan, arm).issubset(rule.name for rule in config.metrics):
        raise ValueError("Configure exact primary and applicable candidate constraint metric names")
    if len(config.artifacts) != len(set(config.artifacts)):
        raise ValueError("Select each artifact once")

    try:
        # The adapter resolves configured experiment names, enforces membership,
        # and compares two independent reads of the selected evidence.
        snapshot = Tracking.from_config(config).snapshot(run_id, store, verify_repeat=True)
    except Exception:
        # SDK and transport exceptions can include server response bodies and credentials.
        raise ValueError("MLflow read failed. Check run access, experiment scope and source stability") from None
    return config, snapshot


def _validate(config, snapshot: Snapshot, plan, arm, seed, run_id):
    data = snapshot.payload
    source = data["source"]
    if source["tracking_instance_id"] != config.alias or source["run_id"] != run_id:
        raise ValueError("MLflow returned an unexpected source identity")
    if not config.experiment_names and source["experiment_id"] not in config.experiment_ids:
        raise ValueError("MLflow returned an experiment outside the requested scope")
    selected = {item["path"] for item in data["artifacts"] if item["state"] == "retained"}
    if selected != set(config.artifacts):
        raise ValueError("Not all configured artifact bytes were retained")
    if ({k: v["rule"]["step"] for k, v in data["metrics"].items()}
            != {rule.name: rule.fixed_step for rule in config.metrics}):
        raise ValueError("Wrong MLflow metric selection")
    return _binding(snapshot, plan, arm, seed, sha(config.uri.rstrip("/").encode()))


def _binding(snapshot, plan, arm, seed, endpoint_sha256):
    """Reconstruct the same local binding on admission and offline review."""
    data = snapshot.payload
    source = data["source"]
    if (not matches(DIGEST, endpoint_sha256) or arm not in ("baseline", "candidate")
            or type(seed) is not int or not -(2**63) <= seed < 2**63
            or "seeds" in plan and seed not in plan["seeds"]):
        raise ValueError("Invalid tracking endpoint digest, arm or seed")
    params = data["params"]
    if (data["execution_status"] != "FINISHED" or data["start_ms"] is None
            or data["end_ms"] is None or data["end_ms"] < data["start_ms"]):
        raise ValueError("Only FINISHED MLflow runs with complete timestamps can be imported")
    if not data["complete"] or identity_gaps(params):
        raise ValueError("Incomplete MLflow provenance, selected metrics or requested artifacts")
    if (params["seed"] != str(seed) or params.get("arm", arm) != arm
            or params.get("trialweft.arm", arm) != arm
            or params.get("trialweft.plan_id", plan["id"]) != plan["id"]):
        raise ValueError("MLflow seed, arm or plan conflicts with the requested local binding")
    direction = plan["direction"]
    if params["metric_direction"] not in (direction, "higher" if direction == "maximize" else "lower"):
        raise ValueError("MLflow metric direction conflicts with the local plan")
    observed = data["metrics"]
    if not _required_metrics(plan, arm) <= observed.keys():
        raise ValueError("MLflow snapshot lacks required study metrics")
    preview = Run("preview")
    preview.bind_mlflow(**_external(source))
    metrics = {}
    for name, measurement in observed.items():
        if measurement["selected"] is None:
            raise ValueError("MLflow metric selection is unavailable or inconsistent")
        metrics[name] = measurement["selected"]["value"]
        preview.log_metric(name, metrics[name])

    # Runtime input manifests may legitimately differ by seed. Keep each
    # asserted input ID and compare the common protocol and evaluation identity.
    protocol = {key: params.get(key) for key in
                ("protocol_revision", "evaluation_id", "metric_version", "metric_units", "budget")}
    metadata = {"schema_version": SCHEMA, "source": source, "snapshot_sha256": snapshot.identity,
                "endpoint_sha256": endpoint_sha256, "verification": "unverified",
                "plan_id": plan["id"], "arm": arm, "seed": seed, "code_sha": data["code"]["sha"],
                "input_manifest_id": params["input_manifest_id"], "protocol_sha256": sha(canonical(protocol)),
                "rules": {name: obs["rule"] for name, obs in observed.items()}}
    return metadata, metrics


def _external(source):
    return {"alias": source["tracking_instance_id"], "experiment_id": source["experiment_id"],
            "run_id": source["run_id"]}


def _parameters(metadata, version):
    return {"source": "mlflow", "tracking_snapshot_dataset_id": version,
            "snapshot_sha256": metadata["snapshot_sha256"], "verification": "unverified",
            "asserted_code_sha": metadata["code_sha"],
            "asserted_input_manifest_id": metadata["input_manifest_id"]}


def _inventory(snapshot):
    items = [{"path": "snapshot.json", "sha256": snapshot.identity, "size": len(snapshot.data)}]
    for item in snapshot.payload["artifacts"]:
        if item["state"] == "retained":
            items.append({"path": "artifacts/" + item["path"], "size": item["size"], "sha256": item["sha256"]})
    return sorted(items, key=lambda entry: entry["path"])


def _verify_import(datasets, plan, run):
    params = run["parameters"]
    version = params["tracking_snapshot_dataset_id"]
    manifest = datasets.get(version)
    digest = params["snapshot_sha256"]
    if (manifest["name"] != DATASET or manifest["parents"] or not matches(DIGEST, digest)
            or not any(row["path"] == "snapshot.json" and row["sha256"] == digest for row in manifest["files"])):
        raise ValueError("Missing MLflow snapshot")
    snapshot = Snapshot(Store(datasets._objects).get(digest))
    metadata, metrics = _binding(snapshot, plan, run["arm"], run["seed"], manifest["metadata"]["endpoint_sha256"])
    if (canonical(metadata) != canonical(manifest["metadata"]) or manifest["files"] != _inventory(snapshot)
            or params != _parameters(metadata, version)):
        raise ValueError("Invalid MLflow evidence binding")
    # An interrupted import can be preserved explicitly in an unfinished handoff.
    if run["status"] == "running":
        if run["revision"] != run["id"] or run["mlflow"] is not None or run["metrics"] != {}:
            raise ValueError("Invalid interrupted tracking import")
    elif (run["status"] != "completed" or run["mlflow"] != _external(metadata["source"])
          or canonical(run["metrics"]) != canonical(metrics)):
        raise ValueError("MLflow observation differs from its retained snapshot")
    datasets.verify(version)
    return metadata


def verify_imports(datasets, plans, runs):
    """Check imported observations using retained bytes only. Plain SDK references stay advisory."""
    expected = {}

    def bind(key, value):
        if expected.setdefault(key, value) != value:
            raise ValueError("Incompatible tracking evidence")

    for run in runs:
        try:
            params = run["parameters"]
            if params.get("source") != "mlflow" and "tracking_snapshot_dataset_id" not in params:
                continue
            plan_id = run["plan_id"]
            meta = _verify_import(datasets, plans[plan_id], run)
            endpoint, source = meta["endpoint_sha256"], meta["source"]
            bind(("alias", source["tracking_instance_id"]), endpoint)
            bind(("run", endpoint, source["run_id"]), run["id"])
            bind(("slot", plan_id, run["arm"], run["seed"]), run["id"])
            bind(("protocol", plan_id), meta["protocol_sha256"])
            bind(("code", plan_id, run["arm"]), meta["code_sha"])
            for name, rule in meta["rules"].items():
                bind(("rule", plan_id, name), rule)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            raise ValueError(f"MLflow evidence verification failed for local run {run['id']}.") from None


def _check_intent(project, metadata):
    """The immutable evidence dataset also reserves a source and a study slot."""
    source = metadata["source"]
    found = None
    for item in project.datasets.list(DATASET):
        prior = item["metadata"]
        if prior.get("schema_version") != SCHEMA:
            continue
        other = prior["source"]
        same_alias = source["tracking_instance_id"] == other["tracking_instance_id"]
        same_endpoint = metadata["endpoint_sha256"] == prior["endpoint_sha256"]
        same_source = (same_alias or same_endpoint) and source["run_id"] == other["run_id"]
        same_plan = prior["plan_id"] == metadata["plan_id"]
        same_slot = same_plan and prior["arm"] == metadata["arm"] and prior["seed"] == metadata["seed"]
        if same_alias and not same_endpoint:
            raise ValueError("Tracking alias already identifies a different endpoint")
        if same_source or same_slot:
            if canonical(metadata) != canonical(prior) or found is not None:
                raise ValueError("MLflow evidence changed or the run or study slot is already bound")
            found = item["id"]
        if same_plan:
            shared = prior["rules"].keys() & metadata["rules"].keys()
            if (prior["protocol_sha256"] != metadata["protocol_sha256"]
                    or any(prior["rules"][k] != metadata["rules"][k] for k in shared)
                    or prior["arm"] == metadata["arm"] and prior["code_sha"] != metadata["code_sha"]):
                raise ValueError("Incompatible protocol, metric rules or implementation within this plan")
    return found


def _record(project, directory, metadata, metrics, inventory):
    exp = project.experiments
    plan_id, arm, seed = (metadata[k] for k in ("plan_id", "arm", "seed"))
    source = metadata["source"]
    external = _external(source)
    version = _check_intent(project, metadata)
    prior = None
    for run in exp.runs():
        slot = run["plan_id"] == plan_id and run["arm"] == arm and run["seed"] == seed
        if slot or run["mlflow"] == external:
            if (prior or not slot or not version or run["mlflow"] != external
                    or run["status"] != "completed" or canonical(run["metrics"]) != canonical(metrics)
                    or run["parameters"] != _parameters(metadata, version)):
                raise ValueError("Existing or interrupted attempt conflicts with this import. Inspect study runs")
            prior = run

    if version is None:
        version = project.datasets.save(DATASET, directory, metadata=metadata,
                                        message="MLflow snapshot and selected artifacts")["id"]
    if project.datasets.get(version)["files"] != inventory:
        raise ValueError("Stored dataset inventory conflicts with selected MLflow evidence")
    project.datasets.verify(version)
    if prior is None:
        parameters = _parameters(metadata, version)
        with exp.run(plan_id, arm, seed=seed, parameters=parameters, code_dir=project.path) as attempt:
            attempt.bind_mlflow(**external)
            for name, value in metrics.items():
                attempt.log_metric(name, value)
        row = exp.get_run(attempt.id)
    else:
        row = prior
    return {"run_id": row["id"], "revision": row["revision"], "plan_id": plan_id,
            "arm": arm, "seed": seed, "metrics": metrics, "source": source, "reused": prior is not None,
            "tracking_snapshot_dataset_id": version, "snapshot_sha256": metadata["snapshot_sha256"],
            "verification": "unverified"}


def import_run(project: Project, plan_id: str, arm: str, *, seed: int,
               tracking_config: Path, run_id: str) -> dict:
    """Bind a stable upstream observation to a local plan. The binding is an assertion."""
    if arm not in ("baseline", "candidate") or type(seed) is not int or not -(2**63) <= seed < 2**63:
        raise ValueError("Use baseline or candidate and a signed 64-bit integer seed")
    if not matches(RUN_IDS, run_id):
        raise ValueError("Supply a full MLflow run ID")
    plan = project.experiments.get_plan(plan_id)
    if "seeds" in plan and seed not in plan["seeds"]:
        raise ValueError("Seed outside the planned study")
    for version in set(plan["inputs"].values()):
        project.datasets.verify(version)

    with TemporaryDirectory() as temporary:
        store = Store(Path(temporary) / "objects")
        config, snapshot = _capture(Path(tracking_config), run_id, plan, arm, store)
        metadata, metrics = _validate(config, snapshot, plan, arm, seed, run_id)
        retained = snapshot.retained(store)
        directory = Path(temporary) / "evidence"
        directory.mkdir()
        (directory / "snapshot.json").write_bytes(snapshot.data)
        inventory = _inventory(snapshot)
        for item in inventory:
            if item["path"] != "snapshot.json":
                target = directory / item["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(retained[item["sha256"]])

        fd = os.open(project.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return _record(project, directory, metadata, metrics, inventory)
        finally:
            os.close(fd)
