"""Validate run-declared execution identities against retained and local bytes."""

from dataclasses import dataclass
from pathlib import Path
import re

from .compare import Protocol
from .git import local_objects
from .hashing import DIGEST, MAX_BLOB, Store, read_json
from .input_provenance import STATIC_INPUT, input_problem
from .models import COMMIT_IDS, Snapshot, matches
from .retrieval import GIT_FILE_MODES, _object_id, _tree

MANIFEST = "execution-manifest.json"
ENVIRONMENT = "environment.json"
LOCK = "requirements.lock"
SCHEMA = "researchflow.execution-manifest.v1"
REQUIRED_ARTIFACTS = {"config.json", ENVIRONMENT, LOCK}
STDLIB_LOCK = b"# ResearchFlow stdlib-only\n"
LOCK_ENTRY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*==[A-Za-z0-9][A-Za-z0-9.+!_-]*"
                        r"(?:[ \t]+--hash=sha256:[0-9a-f]{64})+")
SEED_RANGE = range(-(2**63), 2**63)


class ExecutionCaptureError(ValueError):
    """An explicitly declared capture failed a bounded provenance check."""


@dataclass(frozen=True)
class ExecutionCapture:
    manifest_id: str
    provenance: dict
    retained: dict[str, bytes]

    def descriptor(self, snapshot: Snapshot) -> dict:
        return {"status": "retained", "manifest_sha256": self.manifest_id,
                "snapshot_sha256": snapshot.identity,
                "authority": "run_assertion_with_verified_bytes"}


def _capture_check(condition: object, message: str) -> None:
    if not condition:
        raise ExecutionCaptureError(message)


def _hash(value):
    return matches(DIGEST, value)


def _artifact_digests(observed: dict) -> dict:
    return {item["path"]: item["sha256"] for item in observed["artifacts"] if item["state"] == "retained"}


def _json(store: Store, digest: str, message: str) -> dict:
    try:
        value = read_json(store.get(digest))
    except (OSError, ValueError, RecursionError):
        raise ExecutionCaptureError(message) from None
    _capture_check(isinstance(value, dict), message)
    return value


def _tracked_lock(repo: Path, commit: str, lock: bytes) -> None:
    try:
        contents = local_objects(repo, "cat-file", "commit", commit, limit=128 * 1024)
        entries = _tree(repo, commit, LOCK)
        _capture_check(_object_id("commit", contents, commit) == commit and len(entries) == 1,
                       "The recorded code commit or tracked dependency lock is unavailable.")
        entry = entries[0]
        _capture_check(entry.path == LOCK.encode() and entry.mode in GIT_FILE_MODES and entry.kind == b"blob"
                       and entry.size == len(lock) and _object_id("blob", lock, entry.oid) == entry.oid,
                       "The dependency lock does not match the exact recorded code commit.")
        tracked = local_objects(repo, "cat-file", "blob", entry.oid, limit=MAX_BLOB)
        _capture_check(tracked == lock, "The dependency lock does not match the exact recorded code commit.")
    except ExecutionCaptureError:
        raise
    except (OSError, ValueError):
        raise ExecutionCaptureError("The recorded code commit or tracked dependency lock is unavailable.") from None
    try:
        requirements = lock.decode("utf-8").replace("\\\n", " ").splitlines()
    except UnicodeDecodeError:
        raise ExecutionCaptureError("Use a UTF-8 hash-locked requirements file.") from None
    requirements = [line.strip() for line in requirements if line.strip() and not line.lstrip().startswith("#")]
    _capture_check(lock == STDLIB_LOCK or (requirements and all(LOCK_ENTRY.fullmatch(line) for line in requirements)),
                   "Use fully pinned, hash-locked requirements or the explicit standard-library-only lock.")


def validate_capture(snapshot: Snapshot, scratch: Store, store: Store, code_repo: Path | None,
                     protocol: Protocol) -> ExecutionCapture:
    observed = snapshot.payload
    params = observed["params"]
    manifest_id = params.get("execution_manifest_sha256")
    selected = _artifact_digests(observed)
    _capture_check(_hash(manifest_id) and selected.get(MANIFEST) == manifest_id,
                   "The execution manifest digest must match the exact retained run artifact.")
    manifest = _json(scratch, manifest_id, "The retained execution manifest is unreadable.")
    _capture_check(manifest.keys() == {"schema_version", "source", "protocol_revision", "code_sha",
                   "input_manifest_id", "dataset_sha256", "split_sha256", "seeds", "artifacts", "model", "tokenizer"}
                   and manifest["schema_version"] == SCHEMA,
                   "The retained execution manifest schema or fields are unsupported.")
    _capture_check(manifest["source"] == observed["source"]
                   and manifest["protocol_revision"] == params.get("protocol_revision") == protocol.revision,
                   "The execution manifest must bind this source and frozen protocol.")
    code_sha = manifest["code_sha"]
    _capture_check(code_repo is not None and matches(COMMIT_IDS, code_sha)
                   and code_sha == observed["code"]["sha"],
                   "The execution manifest must bind the asserted SHA in the configured code repository.")
    seeds = manifest["seeds"]
    _capture_check(isinstance(seeds, dict) and seeds.keys() == {"training", "evaluation"}
                   and all(type(seed) is int and seed in SEED_RANGE for seed in seeds.values())
                   and str(seeds["training"]) == params.get("training_seed")
                   and str(seeds["evaluation"]) == params.get("seed"),
                   "The exact integer training and evaluation seeds must agree with the run.")
    artifacts = manifest["artifacts"]
    _capture_check(isinstance(artifacts, dict) and REQUIRED_ARTIFACTS <= artifacts.keys()
                   and len(artifacts) <= 7 and all(_hash(digest) for digest in artifacts.values())
                   and all(selected.get(path) == digest for path, digest in artifacts.items()) and MANIFEST not in artifacts,
                   "The declared execution artifacts must match their exact retained bytes.")
    for field in ("model", "tokenizer"):
        value = manifest[field]
        _capture_check(value is None or (isinstance(value, str) and value in artifacts
                       and value not in REQUIRED_ARTIFACTS),
                       f"Declared {field} bytes must be a separate retained execution artifact.")
    resolved = _json(scratch, artifacts["config.json"], "The resolved execution configuration is unreadable.")
    _capture_check(type(resolved.get("training_seed")) is int and resolved["training_seed"] == seeds["training"]
                   and type(resolved.get("seed")) is int and resolved["seed"] == seeds["evaluation"],
                   "The resolved execution configuration does not match both recorded seeds.")
    env = _json(scratch, artifacts[ENVIRONMENT], "The training environment fingerprint is unreadable.")
    _capture_check(env.keys() == {"schema_version", "role", "python_implementation", "python_version", "platform"}
                   and env["schema_version"] == "researchflow.training-environment.v1" and env["role"] == "training"
                   and all(isinstance(env[field], str) and re.fullmatch(pattern, env[field]) for field, pattern in {
                       "python_implementation": r"[A-Za-z0-9_.-]{1,40}",
                       "python_version": r"[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.+-]*",
                       "platform": r"[A-Za-z0-9_.-]{1,80}",
                   }.items()), "Capture a structured fingerprint from the actual training environment.")
    manifest_input = manifest["input_manifest_id"]
    dataset = manifest["dataset_sha256"]
    split = manifest["split_sha256"]
    _capture_check(protocol.input_type == STATIC_INPUT and all(_hash(value) for value in (manifest_input, dataset, split))
                   and manifest_input == params.get("input_manifest_id") == protocol.input_identity
                   and split == params.get("evaluation_id") == protocol.evaluation_id,
                   "Execution provenance requires the exact frozen static input and evaluation split.")
    try:
        _tracked_lock(code_repo, code_sha, scratch.get(artifacts[LOCK]))
        closure = {digest: store.get(digest) for digest in (manifest_input, dataset, split)}
        data_manifest = read_json(closure[manifest_input])
        split_manifest = read_json(closure[split])
        _capture_check(isinstance(data_manifest, dict) and isinstance(split_manifest, dict)
                       and data_manifest.get("dataset_sha256") == split_manifest.get("dataset_sha256") == dataset
                       and data_manifest.get("split_sha256") == split,
                       "The execution manifest does not match the retained dataset and split bindings.")
        for blob in closure.values():
            scratch.put(blob)
        _capture_check(input_problem(scratch, observed, input_type=STATIC_INPUT, input_identity=protocol.input_identity,
                                     evaluation_id=protocol.evaluation_id) is None,
                       "The retained input and resolved run configuration do not match the frozen plan.")
        retained = {**closure, **{digest: scratch.get(digest) for digest in {manifest_id, *artifacts.values()}}}
    except ExecutionCaptureError:
        raise
    except (OSError, ValueError, RecursionError):
        raise ExecutionCaptureError("Execution inputs or retained artifacts are missing or fail digest verification.") from None
    provenance = {"code_commit": code_sha, "dataset_hashes": [f"sha256:{dataset}"],
                  "environment_hash": f"sha256:{artifacts[ENVIRONMENT]}",
                  "dependency_lock_hashes": [f"sha256:{artifacts[LOCK]}"], "seeds": sorted(set(seeds.values()))}
    return ExecutionCapture(manifest_id, provenance, retained)
