"""Verify static, DVC and procedural input bindings from retained evidence."""

import re
from urllib.parse import urlsplit

from .hashing import DIGEST, Store, canonical, read_json, safe_relative, sha
from .models import COMMIT_IDS, matches
from .replication import ReplicationPolicy, validate_execution

STATIC_INPUT = "immutable_file_manifest"
DVC_INPUT = "dvc_dataset"
RUNTIME_INPUT = "runtime_simulation"
PINNED_INPUTS = {STATIC_INPUT, DVC_INPUT}
SUPPORTED_INPUTS = {*PINNED_INPUTS, RUNTIME_INPUT}
DVC_BINDING_FIELDS = ("registry_repository", "registry_commit", "path", "remote_alias", "dvc_digest",
                      "dataset_sha256", "split_sha256")


def runtime_input_identity(config: dict) -> str:
    """Bind the scenario and simulator settings shared by the treatment arms."""
    shared = {key: value for key, value in config.items() if key not in {"seed", "generator_sha"}}
    return sha(canonical(shared))


def _retained_digest(snapshot: dict, path: str):
    matching = [entry for entry in snapshot["artifacts"] if entry["path"] == path]
    if len(matching) != 1 or matching[0]["state"] != "retained":
        raise ValueError("Required input artifact is not retained")
    return matching[0]["sha256"]


def runtime_replication_policy(store: Store, snapshot: dict) -> ReplicationPolicy | None:
    manifest = read_json(store.get(snapshot["params"]["input_manifest_id"]))
    config = read_json(store.get(_retained_digest(snapshot, manifest["environment"]["path"])))
    return ReplicationPolicy.from_config(config["replication_policy"]) if "replication_policy" in config else None


def _execution_matches(store: Store, snapshot: dict, manifest: dict, config: dict, config_digest: str) -> bool:
    capture_digest = _retained_digest(snapshot, "execution.json")
    lock_digest = _retained_digest(snapshot, "environment.lock")
    store.get(lock_digest)
    capture = read_json(store.get(capture_digest))
    validate_execution(capture)
    execution = manifest["execution"]
    return (execution["capture_sha256"] == capture_digest and capture["environment_config_sha256"] == config_digest
            and capture["environment_lock_sha256"] == config["environment_lock_sha256"] == lock_digest
            and capture["code_sha"] == snapshot["code"]["sha"] and capture["seed"] == config["seed"]
            and capture["worker_topology"] == config["worker_topology"] == execution["worker_topology"]
            and capture["container_digest"] == execution["container_digest"])


def _verified_dvc_recovery(store: Store, manifest: dict) -> bool:
    registry = urlsplit(manifest["registry_repository"])
    digest = manifest["dvc_digest"]
    if (registry.scheme not in {"https", "ssh"} or not registry.hostname or not registry.path
            or registry.password is not None or (registry.scheme == "https" and registry.username is not None)
            or registry.query or registry.fragment or not matches(COMMIT_IDS, manifest["registry_commit"])
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", manifest["remote_alias"])
            or manifest["availability"] != "registry"
            or not isinstance(manifest["sensitivity"], str) or not manifest["sensitivity"].strip()
            or digest.get("algorithm") != "md5" or not re.fullmatch(r"[0-9a-f]{32}", digest["value"])
            or not DIGEST.fullmatch(manifest["dataset_sha256"])):
        return False
    safe_relative(manifest["path"])
    receipt = read_json(store.get(manifest["recovery_receipt_sha256"]))
    return (receipt["schema_version"] == "researchflow.dvc-recovery.v1" and receipt["verified"] is True
            and receipt["independent_restore"] is True and receipt["pins_verified"] is True
            and all(receipt[field] == manifest[field] for field in DVC_BINDING_FIELDS))


def input_problem(store: Store, snapshot: dict, *, input_type: str, input_identity: str,
                  evaluation_id: str) -> str | None:
    params = snapshot["params"]
    manifest_id = params.get("input_manifest_id")
    if not isinstance(manifest_id, str) or not DIGEST.fullmatch(manifest_id):
        return "missing or invalid input_manifest_id"
    if input_type in PINNED_INPUTS and manifest_id != input_identity:
        return "input_manifest_id mismatch for frozen static input"
    try:
        manifest = read_json(store.get(manifest_id))
        if (manifest["schema_version"] != "researchflow.input.v1" or manifest["type"] != input_type
                or manifest["role"] != "evaluation" or manifest["complete"] is not True):
            return "input manifest type, role or completeness mismatch"
        if input_type in PINNED_INPUTS:
            split = read_json(store.get(manifest["split_sha256"]))
            if input_type == STATIC_INPUT:
                store.get(manifest["dataset_sha256"])
            elif not _verified_dvc_recovery(store, manifest):
                return "DVC recovery receipt does not bind the frozen registry, dataset and split"
            config = read_json(store.get(_retained_digest(snapshot, "config.json")))
            if input_type == DVC_INPUT and config.get("input_manifest_id") != manifest_id:
                return "resolved DVC run does not bind the frozen registry input manifest"
            if (manifest["split_sha256"] != evaluation_id or config["split"] != evaluation_id
                    or split["dataset_sha256"] != manifest["dataset_sha256"]):
                return "retained static split mismatch"
            metric_version = config.get("metric_version")
            if (not isinstance(metric_version, str) or not metric_version
                    or metric_version != params.get("metric_version")):
                return "retained static metric version missing, invalid, or mismatched"
            seed = config.get("seed")
            if type(seed) is not int or str(seed) != params.get("seed"):
                return "retained static seed missing, invalid, or mismatched"
        else:
            environment = manifest["environment"]
            config_digest = _retained_digest(snapshot, environment["path"])
            policy_digest = _retained_digest(snapshot, "policy.json")
            config = read_json(store.get(config_digest))
            store.get(policy_digest)
            seed = config["seed"]
            manifest_seed = manifest["execution"]["seed"]
            if (environment["run_id"] != snapshot["source"]["run_id"]
                    or environment["sha256"] != config_digest
                    or manifest["evaluation"]["policy_sha256"] != policy_digest
                    or manifest["implementation_sha"] != snapshot["code"]["sha"]
                    or config["generator_sha"] != snapshot["code"]["sha"]
                    or type(seed) is not int or type(manifest_seed) is not int
                    or str(seed) != params.get("seed") or manifest_seed != seed):
                return "runtime input manifest does not bind this run, code, seed or artifacts"
            scenarios = config["scenarios"]
            if (manifest["evaluation"]["scenario_ids"] != scenarios
                    or sha(canonical(scenarios)) != evaluation_id
                    or runtime_input_identity(config) != input_identity):
                return "runtime input settings or evaluation suite mismatch"
            if "replication_policy" in config:
                ReplicationPolicy.from_config(config["replication_policy"])
                if not _execution_matches(store, snapshot, manifest, config, config_digest):
                    return "runtime execution capture does not bind the environment, lock, seed or worker topology"
    except (AttributeError, KeyError, TypeError, ValueError, OSError):
        return "input provenance is missing, unreadable or invalid"
    return None
