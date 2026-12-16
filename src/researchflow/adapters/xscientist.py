"""Supported boundary around the pinned public SDK and native CAS/bundle CLI."""

import fcntl
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryFile
from typing import Protocol

from ai_scientist.utils.privacy import scan_file
from xscientist import ResearchRepository
from xscientist.research_git import ResearchGitError

from ..git import LOCAL_OBJECT_ENV, git
from ..hashing import DIGEST, Store, canonical, read_file, read_json, safe_relative, sha
from ..models import COMMIT_IDS as COMMIT_ID, Snapshot, identity_gaps, matches

OBJECT_ID = re.compile(r"rso-[0-9a-f]{16}")
SUPPORTED_RELEASE = "0.1.5"
RECEIPT_SCHEMA = "researchflow.import-receipt.v1"
BINDING_SCHEMA = "researchflow.native-binding.v2"
LEGACY_BINDING_SCHEMA = "researchflow.native-binding.v1"


class NativePrivacyError(ValueError):
    """The native privacy scanner refused bytes before checkpointing."""


class ObservationCompletenessError(ValueError):
    """The observation no longer agrees with the immutable attempt binding."""


def check_observation_completeness(attempt: dict, observed: dict) -> None:
    bound = attempt["payload"].get("observation_complete")
    if type(bound) is bool and observed["complete"] != bound:
        raise ObservationCompletenessError("Run completeness changed since binding. Reconcile the attempt explicitly.")


class ResearchBackend(Protocol):
    path: Path

    def record(self, kind: str, payload: dict, **options): ...
    def commit(self, *, stage: str, subject: str, **options): ...
    def log(self, *, ref: str): ...
    def show(self, commit: str): ...
    def diff(self, before: str, after: str, *, deep: bool): ...
    def fork(self, name: str, *, from_ref: str, switch: bool): ...
    def switch(self, name: str): ...
    def merge_preview(self, source: str): ...
    def merge(self, source: str, **options): ...
    def ingest_tool_evidence(self, receipt: dict, **options): ...
    def export_dag(self, destination: Path, *, ref: str, disclose_summaries: bool): ...
    def fsck(self, *, commit: str): ...
    def status(self): ...
    def get(self, identifier: str): ...
    def objects(self, *, kind: str): ...
    def blame(self, object_id: str, *, commit: str = "HEAD"): ...


def require_supported_release() -> None:
    if version("xscientist") != SUPPORTED_RELEASE:
        raise ValueError(f"ResearchFlow requires XScientist {SUPPORTED_RELEASE}")


def sdk_features() -> list[str]:
    require_supported_release()
    features = ("merge_preview", "merge", "fork", "switch", "ingest_tool_evidence", "export_dag",
                "revert", "audit", "fsck")
    return [name for name in features if hasattr(ResearchRepository, name)]


def open_backend(path: Path) -> ResearchBackend:
    require_supported_release()
    return ResearchRepository(path)


def initialize(path: Path, question: str) -> ResearchBackend:
    require_supported_release()
    return ResearchRepository.init(path, question=question, actor="phase0-recorder",
                                   git_user_name="Phase 0 recorder",
                                   git_user_email="fixture@example.invalid")


def checkpoint_object(repo: ResearchBackend, commit: str, identifier: str, kind: str) -> dict | None:
    """Use native blame to authenticate an exact commit-bound object before reading its payload."""
    if not isinstance(identifier, str) or not OBJECT_ID.fullmatch(identifier):
        return None
    try:
        summary = repo.blame(identifier, commit=commit)["object"]
    except ResearchGitError:
        return None
    path = f".xscientist/objects/{kind}/{identifier}.json"
    if summary["path"] != path or summary["kind"] != kind:
        return None
    obj = read_json(git(repo.path, "show", f"{commit}:{path}").encode())
    if obj["content_hash"] != summary["content_hash"]:
        return None
    return obj


def native_cli(*args: str, cwd: Path | None = None, bounded_verify: bool = False, local_objects_only: bool = False) -> dict:
    require_supported_release()
    executable = Path(sys.executable).with_name("xscientist")
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR", "GIT_CONFIG_NOSYSTEM",
                                      "GIT_CONFIG_GLOBAL") if k in os.environ}
    if local_objects_only:
        if args[:1] != ("show",) or bounded_verify:
            raise ValueError("Bounded local research reads require the checkpoint show command")
        env.update(LOCAL_OBJECT_ENV)
    command = [str(executable), "research", *args, "--json"]
    if local_objects_only:
        limit = 1_048_576
        with TemporaryFile() as output:
            try:
                done = subprocess.run(["prlimit", f"--fsize={limit + 1}", "--", *command], cwd=cwd, env=env,
                                      stdout=output, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                      timeout=12, check=False)
            except subprocess.TimeoutExpired:
                raise ValueError("Native checkpoint read exceeded its time bound") from None
            output.seek(0)
            data = output.read(limit + 1)
        if done.returncode or len(data) > limit:
            raise ValueError("Native checkpoint could not be read within the local bounds")
        return read_json(data)
    timeout = 60
    if bounded_verify:
        if args[:2] != ("bundle", "verify") or cwd is None:
            raise ValueError("Bounded native verification requires a scratch directory")
        env.update(HOME=str(cwd), TMPDIR=str(cwd), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="pack.threads", GIT_CONFIG_VALUE_0="1",
                   GIT_CONFIG_KEY_1="index.threads", GIT_CONFIG_VALUE_1="1")
        command = ["prlimit", "--as=536870912", "--fsize=33554432", "--cpu=20", "--", *command]
        timeout = 25
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError(f"XScientist {args[0]} exceeded its time budget") from None
    if done.returncode:
        raise ValueError(f"XScientist {args[0]} exited {done.returncode}; inspect native command locally")
    if len(done.stdout) > 4_194_304:
        raise ValueError("XScientist JSON exceeded the output limit")
    return read_json(done.stdout)


@contextmanager
def writer(workspace: Path):
    # Cooperating ResearchFlow writers only. Hand-operated upstream mutations
    # must run outside this critical section.
    lock = workspace.parent / f".{workspace.name}.researchflow.lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb"):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another ResearchFlow writer holds the workspace lock") from None
        yield


def tool_receipt(snapshot: Snapshot, envelope_digest: str) -> dict:
    payload = snapshot.payload
    metrics = {"execution_status": payload["execution_status"]}
    for name, observation in payload["metrics"].items():
        selected = observation["selected"]
        if selected and selected["value"] is not None:
            metrics[name] = selected["value"]
    source = payload["source"]
    return {
        "schema_version": "xscientist.tool-evidence.v1",
        "tool": {"name": "mlflow", "version": payload["mlflow_client_version"]},
        "run_id": "/".join(source[key] for key in ("tracking_instance_id", "experiment_id", "run_id")),
        "result": f"ResearchFlow snapshot {snapshot.identity} envelope {envelope_digest}",
        "metrics": metrics,
        "artifact_hashes": sorted({f"sha256:{a['sha256']}" for a in payload["artifacts"]
                                   if a["state"] == "retained"} | {f"sha256:{snapshot.identity}",
                                                                   f"sha256:{envelope_digest}"}),
    }


MARKER = re.compile(r"ResearchFlow snapshot ([0-9a-f]{64}) envelope ([0-9a-f]{64})")


def _binding(repo, obj, snapshot, envelope_digest, attempt, hypothesis, direction):
    expected = tool_receipt(snapshot, envelope_digest)
    native = obj["payload"]
    if (native.get("external_tool") != expected["tool"]
            or native.get("external_run_id") != expected["run_id"]
            or native.get("result") != expected["result"]
            or native.get("metrics") != expected["metrics"]
            or native.get("artifact_hashes") != expected["artifact_hashes"]
            or obj["actor"]["authority"] != "recorder" or obj["state"] != "completed"):
        raise ValueError("Native evidence identity mismatch")
    actual = {(edge["type"], edge["target"]) for edge in obj["relations"]}
    relations = {("derived_from", attempt)}
    if direction != "context":
        relations.add((direction, hypothesis))
    if actual != relations:
        raise ValueError("Existing snapshot has a different native attempt or hypothesis binding; reconcile through native history")
    return {"snapshot_id": snapshot.identity, "envelope_id": envelope_digest,
            "native_object_id": obj["object_id"], "native_content_hash": obj["content_hash"],
            "native_source_receipt_hash": native["source_receipt_hash"],
            "native_blame": repo.blame(obj["object_id"]), "source": snapshot.payload["source"],
            "native_input": expected, "verification": "unverified"}


def _operation_id(snapshot: Snapshot, attempt: str, hypothesis: str, direction: str) -> str:
    return sha(canonical({"schema_version": RECEIPT_SCHEMA, "snapshot_id": snapshot.identity,
                          "attempt": attempt, "hypothesis": hypothesis, "direction": direction}))


def _read_binding(workspace: Path, sid: str, digest: str, *, commit: str | None = None) -> dict:
    binding = read_json(read_native_bytes(workspace, f"researchflow/{sid}/{digest}", digest=digest, commit=commit))
    try:
        timestamp = datetime.fromisoformat(binding["ingested_at"])
        supersedes = binding["supersedes"]
        if (binding["schema_version"] not in {BINDING_SCHEMA, LEGACY_BINDING_SCHEMA}
                or binding["snapshot_id"] != sid or not isinstance(supersedes, list) or len(supersedes) > 1
                or any(not matches(DIGEST, item) or item == sid for item in supersedes)
                or not matches(OBJECT_ID, binding["attempt"]) or not matches(OBJECT_ID, binding["hypothesis"])
                or binding["direction"] not in {"supports", "refutes", "context"} or timestamp.utcoffset() is None):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("Invalid native import binding") from None
    return binding


def _operation_receipt(repo, obj, snapshot, envelope_digest, attempt, hypothesis, direction, *, reconciled):
    receipt = _binding(repo, obj, snapshot, envelope_digest, attempt, hypothesis, direction)
    origin = receipt["native_blame"]["origin"]
    commit = origin["commit"]
    if not matches(COMMIT_ID, commit) or checkpoint_object(repo, commit, obj["object_id"], "evidence") != obj:
        raise ValueError("Native evidence is missing from its origin checkpoint")
    origin_checkpoint = repo.show(commit)
    if (origin_checkpoint["commit"] != commit or not origin_checkpoint["checkpoint_hash_valid"]
            or origin_checkpoint["checkpoint"]["checkpoint_id"] != origin["checkpoint_id"]):
        raise ValueError("Invalid native import checkpoint")
    sid = snapshot.identity
    envelope = _read_binding(repo.path, sid, envelope_digest, commit=commit)
    if (envelope["attempt"], envelope["hypothesis"], envelope["direction"]) != (attempt, hypothesis, direction):
        raise ValueError("Existing envelope has a different native attempt or hypothesis binding")
    operation_id = _operation_id(snapshot, attempt, hypothesis, direction)
    branch, expected_head = None, None
    if envelope["schema_version"] == BINDING_SCHEMA:
        branch, expected_head = envelope.get("branch"), envelope.get("expected_head")
        if (envelope.get("operation_id") != operation_id or not isinstance(branch, str) or not branch
                or not matches(COMMIT_ID, expected_head)
                or git(repo.path, "rev-list", "--parents", "-n", "1", commit).split() != [commit, expected_head]):
            raise ValueError("Native import receipt does not match its prepared operation")
    read_native_bytes(repo.path, f"researchflow/{sid}/native-input.json",
                      digest=sha(canonical(receipt["native_input"])), commit=commit)
    for digest in (sid, *(artifact["sha256"] for artifact in snapshot.payload["artifacts"]
                           if artifact["state"] == "retained")):
        read_native_bytes(repo.path, f"researchflow/{sid}/{digest}", digest=digest, commit=commit)
    return {**receipt, "schema_version": RECEIPT_SCHEMA,
            "operation": {"id": operation_id, "branch": branch, "expected_head": expected_head,
                          "checkpoint_commit": commit, "checkpoint_id": origin["checkpoint_id"],
                          "attempt": attempt, "hypothesis": hypothesis, "direction": direction},
            "supersedes": envelope["supersedes"], "stale_review": bool(envelope["supersedes"]),
            "reconciled": reconciled}


def import_snapshot(workspace: Path, snapshot: Snapshot, store: Store, *,
                    attempt: str, hypothesis: str, branch: str, expected_head: str,
                    direction: str = "supports", after_commit=None) -> dict:
    workspace = workspace.resolve(strict=True)
    with writer(workspace):
        return _import_snapshot_locked(workspace, snapshot, store, attempt=attempt, hypothesis=hypothesis,
                                       branch=branch, expected_head=expected_head, direction=direction,
                                       after_commit=after_commit)


def _import_snapshot_locked(workspace: Path, snapshot: Snapshot, store: Store, *,
                            attempt: str, hypothesis: str, branch: str, expected_head: str,
                            direction: str = "supports", after_commit=None) -> dict:
    """Import while the workspace coordinator lock is already held."""
    if not matches(OBJECT_ID, attempt) or not matches(OBJECT_ID, hypothesis):
        raise ValueError("Exact upstream object IDs are required")
    if not matches(COMMIT_ID, expected_head) or direction not in {"supports", "refutes", "context"}:
        raise ValueError("Expected an exact commit ID and a supported relation")
    observed = snapshot.payload
    if observed["evidence_state"] != "recorded":
        raise ValueError("Provisional runs cannot enter native completed evidence")
    if observed["execution_status"] != "FINISHED" or not observed["complete"] or identity_gaps(observed["params"]):
        direction = "context"
    repo = open_backend(workspace)
    status = repo.status()
    if status["branch"] != branch:
        raise ValueError("Research branch changed")
    if any(status.get(key) for key in ("staged_paths", "tracked_changes", "eligible_changes")) or (
        status.get("research_stage", {}).get("paths")
    ):
        raise ValueError("Uncheckpointed changes require operator reconciliation before retry")
    attempt_object = repo.get(attempt)
    if (attempt_object["kind"] != "experiment_attempt" or
            attempt_object["payload"].get("source") != observed["source"] or
            attempt_object["payload"].get("hypothesis_id") != hypothesis or
            repo.get(hypothesis)["kind"] != "hypothesis"):
        raise ValueError("Native objects do not match the snapshot source or kind")
    check_observation_completeness(attempt_object, observed)
    capture = attempt_object["payload"].get("execution_capture", {})
    if capture.get("status") == "retained":
        if snapshot.identity != capture["snapshot_sha256"]:
            raise ValueError("The current evidence differs from the attempt's recorded execution capture")
        manifest_id = capture["manifest_sha256"]
        read_native_bytes(workspace, execution_attachment_path(manifest_id, manifest_id),
                          digest=manifest_id, commit=status["head"])
    elif capture.get("status") == "context_only":
        direction = "context"
    source_key = tool_receipt(snapshot, "0" * 64)["run_id"]
    prior = {}
    for obj in repo.objects(kind="evidence"):
        if obj["payload"].get("external_run_id") != source_key:
            continue
        marker = MARKER.fullmatch(obj["payload"].get("result", ""))
        if not marker:
            continue
        sid, eid = marker.groups()
        if sid in prior:
            raise ValueError("Duplicate native evidence requires reconciliation")
        prior[sid] = (eid, obj)
    if snapshot.identity in prior:
        eid, obj = prior[snapshot.identity]
        return _operation_receipt(repo, obj, snapshot, eid, attempt, hypothesis, direction, reconciled=True)
    if status["head"] != expected_head:
        raise ValueError("Research head changed")
    pointer = _pointer_path(workspace, f"researchflow/{snapshot.identity}/{snapshot.identity}",
                            snapshot.identity).relative_to(workspace).as_posix()
    if git(workspace, "log", "--all", "-1", "--format=%H", "--", pointer):
        raise ValueError("Snapshot already exists outside this branch; reconcile through native history")
    referenced = {previous for sid, (eid, _) in prior.items()
                  for previous in _read_binding(workspace, sid, eid, commit=status["head"])["supersedes"]}
    supersedes = sorted(prior.keys() - referenced)
    if len(supersedes) > 1:
        raise ValueError("Conflicting source revisions require reconciliation")
    blobs = snapshot.retained(store)
    envelope_data = canonical({"schema_version": BINDING_SCHEMA,
                               "snapshot_id": snapshot.identity, "supersedes": supersedes,
                               "attempt": attempt, "hypothesis": hypothesis, "direction": direction,
                               "operation_id": _operation_id(snapshot, attempt, hypothesis, direction),
                               "branch": branch, "expected_head": expected_head,
                               "ingested_at": datetime.now(timezone.utc).isoformat()})
    eid = sha(envelope_data)
    normalized = tool_receipt(snapshot, eid)
    normalized_data = canonical(normalized)
    logical_root = f"researchflow/{snapshot.identity}"
    attachments = {f"{logical_root}/native-input.json": normalized_data,
                   **{f"{logical_root}/{digest}": data for digest, data in blobs.items()},
                   f"{logical_root}/{eid}": envelope_data}
    options = {direction: [hypothesis]} if direction != "context" else {}
    with prepared_attachments(repo, store, attachments, expected_head):
        entry = repo.ingest_tool_evidence(normalized, attempt_ids=[attempt], commit=False, **options)
        result = repo.commit(stage="evidence", subject=f"Import MLflow snapshot {snapshot.identity[:12]}")
        if not result.committed:
            raise ValueError("Native evidence checkpoint did not commit")
    if after_commit is not None:
        after_commit()
    obj = repo.get(entry["object"].object_id)
    return _operation_receipt(repo, obj, snapshot, eid, attempt, hypothesis, direction, reconciled=False)


def _attach(workspace: Path, store: Store, logical: str, digest: str):
    result = native_cli("object", "add", str(store.path(digest)), "--repo", str(workspace),
                        "--logical-path", logical)
    if result["object_hash"] != f"sha256:{digest}":
        raise ValueError("Native CAS failed to bind the artifact digest")


def check_attachment_privacy(workspace: Path, store: Store, digests) -> None:
    for digest in digests:
        if scan_file(store.path(digest), root=workspace, scope="research_object"):
            raise NativePrivacyError("The native privacy gate refused retained data. Matched values are withheld.")


@contextmanager
def prepared_attachments(repo: ResearchBackend, store: Store, attachments: dict[str, bytes], expected_head: str):
    prepared = {}
    for logical, data in attachments.items():
        digest = store.put(data)
        prepared[logical] = digest
    check_attachment_privacy(repo.path, store, set(prepared.values()))

    candidates = []
    try:
        for logical, digest in prepared.items():
            pointer = _pointer_path(repo.path, logical, digest)
            if not pointer.exists() and not pointer.is_symlink():
                candidates.append((pointer, logical, digest))
            _attach(repo.path, store, logical, digest)
        yield
    except Exception:
        status = repo.status() if candidates else {}
        if (status.get("head") == expected_head and not status.get("staged_paths")
                and not status.get("tracked_changes") and not status.get("research_stage", {}).get("paths")):
            for pointer, logical, digest in reversed(candidates):
                if pointer.parent.is_symlink() or pointer.is_symlink() or not pointer.is_file():
                    continue
                try:
                    payload = read_json(read_file(pointer))
                    if payload["object_hash"] == f"sha256:{digest}" and payload["logical_path"] == logical:
                        pointer.unlink()
                except (OSError, ValueError, TypeError, KeyError):
                    continue
        raise


def execution_attachment_path(manifest_id: str, digest: str) -> str:
    if not matches(DIGEST, manifest_id) or not matches(DIGEST, digest):
        raise ValueError("Exact execution capture digests are required")
    return f"researchflow-execution/{manifest_id}/{digest}"


def _pointer_path(workspace: Path, logical_path: str, digest: str) -> Path:
    if not DIGEST.fullmatch(digest):
        raise ValueError("Invalid native CAS digest")
    suffix = sha(safe_relative(logical_path).encode())[:16]
    return workspace / "research-objects" / f"sha256-{digest}-{suffix}.json"


def read_native_bytes(workspace: Path, logical_path: str, *, digest: str, commit: str | None = None) -> bytes:
    pointer = _pointer_path(workspace, logical_path, digest)
    if pointer.parent.is_symlink():
        raise ValueError("Unexpected symlink in native pointer path")
    if commit is not None and not matches(COMMIT_ID, commit):
        raise ValueError("Native CAS reads require an exact checkpoint commit")
    pointer_bytes = (read_file(pointer) if commit is None else
                     git(workspace, "--no-replace-objects", "show", f"{commit}:{pointer.relative_to(workspace)}").encode())
    payload = read_json(pointer_bytes)
    if (payload["object_hash"] != f"sha256:{digest}" or payload["logical_path"] != logical_path):
        raise ValueError("Native pointer has an unexpected binding")
    relpath = safe_relative(payload["store_relpath"].removeprefix(".ara-store/"))
    if not payload["store_relpath"].startswith(".ara-store/"):
        raise ValueError("Unsupported native CAS layout")
    candidate = workspace / ".ara-store" / relpath
    if candidate.absolute() != candidate.resolve():
        raise ValueError("Unexpected symlink in native store")
    data = read_file(candidate)
    if sha(data) != digest or len(data) != payload["size"]:
        raise ValueError("Native CAS failed digest or size check")
    return data
