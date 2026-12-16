"""Project-scoped research operations shared by MCP clients."""

from contextlib import ExitStack
from dataclasses import asdict
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from ai_scientist.utils.privacy import redact_sensitive_text

from .adapters.mlflow import Tracking, TrackingConfig, redact
from .adapters.xscientist import (MARKER, NativePrivacyError, ObservationCompletenessError, _import_snapshot_locked,
                                 check_attachment_privacy, check_observation_completeness, checkpoint_object,
                                 execution_attachment_path, open_backend, prepared_attachments, writer)
from .cli import comparison_input, create_plan
from .compare import Protocol
from .execution_provenance import MANIFEST, ExecutionCaptureError, validate_capture
from .git import git
from .hashing import Store, canonical, read_json, sha
from .input_provenance import STATIC_INPUT
from .mcp_config import Project, valid_branch
from .mcp_diagnostics import audit_report, diff_report
from .mcp_requests import (BindArgs, BranchArgs, CheckpointArgs, CompareArgs, ConcludeArgs, NarrativesArgs, ContextArgs, DiffArgs, DispositionArgs, FindingArgs,
                           MergeArgs, PlanArgs, ProjectArgs, PromoteArgs, PublishArgs, RecoverCodeArgs, ReviewArgs,
                           SearchArgs, SearchProjectsArgs, SyncArgs, WriteArgs)
from .models import Snapshot
from .narratives import SCHEMA as NARRATIVE, build_report, completion_plan, read_narratives
from .narrative_model import NarrativeError
from .retrieval import recover_code, search_projects
from .study_evidence import DISPOSITION_SCHEMA, disposition, study_plan

MAX_TREE_OBJECTS = 220
RECORDER = {"actor_id": "researchflow:mcp", "authority": "recorder"}


class Gate(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _text(value: object, limit: int = 260) -> str:
    return redact(" ".join(value.split()))[:limit] if isinstance(value, str) else ""


def _checkpoint(repo, ref: str) -> dict:
    exact = repo.show(ref)
    if exact.get("commit") != ref or not exact.get("checkpoint_hash_valid"):
        raise Gate("invalid_ref", "Provide an exact native research checkpoint commit.")
    return exact


def _record(repo, ref: str, identifier: str, kind: str) -> dict:
    obj = checkpoint_object(repo, ref, identifier, kind)
    if obj is None:
        raise Gate("not_found", "The requested scientific object is absent at this checkpoint.")
    return obj


def _inventory(repo, ref: str, kind: str) -> list[str]:
    directory = f".xscientist/objects/{kind}/"
    files = git(repo.path, "--no-replace-objects", "ls-tree", "--name-only", "-r", ref, "--", directory).splitlines()
    if len(files) > MAX_TREE_OBJECTS:
        raise Gate("inventory_limit", "This object inventory exceeds the MCP inspection bound.")
    return sorted(Path(name).stem for name in files if name.endswith(".json"))


def _relation(kind: str, target: str) -> dict:
    return {"type": kind, "target": target}


def _dirty(state: dict) -> bool:
    return (any(state.get(key) for key in ("staged_paths", "tracked_changes", "eligible_changes"))
            or bool(state.get("research_stage", {}).get("paths")))


def _checkpoint_result(head: str, exact: dict, identifier: str, kind: str, payload: dict) -> dict:
    result = {"head": head, "checkpoint_id": exact["checkpoint"]["checkpoint_id"],
              "object_id": identifier, "kind": kind}
    if kind == "research_plan":
        result["protocol_revision"] = payload["protocol"]["revision"]
    elif kind == "experiment_attempt":
        result.update(source=payload["source"], execution_status=payload["execution_status"])
        if "execution_capture" in payload:
            result["execution_capture"] = payload["execution_capture"]
    elif kind == "manuscript" and payload.get("schema_version") == NARRATIVE:
        result.update(verification="unverified", state="draft", generator=payload["generator"],
                      source_ref=payload["ref"], counts=payload["counts"], assessment=payload["draft"]["assessment"])
    elif kind == "claim":
        result["verification"] = "unverified"
    elif kind == "review" and payload.get("schema_version") == DISPOSITION_SCHEMA:
        result.update(claim_id=payload["claim_id"], plan_id=payload["plan_id"],
                      disposition_count=len(payload["observations"]), authority=payload["authority"])
    return result


class RequestJournal:
    def __init__(self, path: Path, project_id: str):
        self.path = path / "mcp-requests.sqlite3"
        self.project_id = project_id
        self.database = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if (self.path.parent.stat().st_uid != os.geteuid() or self.path.parent.stat().st_mode & 0o022
                or self.path.resolve() != self.path):
            raise Gate("unsafe_storage", "The operator must protect the MCP receipt directory.")
        self.database = sqlite3.connect(self.path, timeout=3)
        self.database.execute("PRAGMA synchronous=FULL")
        self.database.execute("CREATE TABLE IF NOT EXISTS requests ("
                              "project TEXT, request TEXT, fingerprint TEXT, data BLOB, PRIMARY KEY (project, request))")
        return self

    def __exit__(self, *exc):
        self.database.close()

    def lookup(self, request: str, fingerprint: str) -> dict | None:
        row = self.database.execute("SELECT fingerprint, data FROM requests WHERE project = ? AND request = ?",
                                    (self.project_id, request)).fetchone()
        if row is None:
            return None
        if row[0] != fingerprint:
            raise Gate("request_conflict", "This request ID already names different arguments.")
        return read_json(row[1])

    def record(self, request: str, fingerprint: str, data: dict) -> None:
        with self.database:
            self.database.execute("INSERT INTO requests VALUES (?, ?, ?, ?) ON CONFLICT(project, request) "
                                  "DO UPDATE SET data = excluded.data",
                                  (self.project_id, request, fingerprint, canonical(data)))


class Service:
    def __init__(self, projects: dict[str, Project]):
        self.projects = projects

    def _repo(self, project: Project):
        repo = open_backend(project.worktree())
        if repo.path != project.worktree():
            raise Gate("unsafe_storage", "The configured native worktree root does not match the repository.")
        return repo

    def invoke(self, name: str, args: ProjectArgs | SearchProjectsArgs) -> dict:
        if isinstance(args, SearchProjectsArgs):
            return search_projects(self.projects, args)
        if isinstance(args, RecoverCodeArgs):
            return recover_code(self.projects, args)
        project = self.projects.get(args.project_id)
        if project is None:
            raise Gate("project_denied", "This profile cannot access the requested project.")
        if isinstance(args, WriteArgs):
            if name not in project.writes:
                raise Gate("write_denied", "This profile does not authorize the requested local write.")
            result = self._mutate(name, args, project)
            if isinstance(args, SyncArgs) and "research_conclude" in project.writes:
                return self._after_sync(project, args, result)
            return result
        return getattr(self, name)(project, args)

    def _after_sync(self, project, args, result):
        # The evidence commit and receipt are durable even if the provider goes offline.
        # Deriving the second request ID from the first makes a lost response replayable.
        try:
            plan = completion_plan(project.worktree(), result["head"], args.attempt_id)
            if plan is None:
                return result
            request = ConcludeArgs(project_id=project.project_id, plan_ids=[plan],
                                   expected_head=result["head"], expected_branch=args.expected_branch,
                                   request_id="narrative-" + result["operation_id"])
            draft = self._mutate("research_conclude", request, project)
        except (ValueError, OSError, KeyError) as error:
            return {**result, "narrative": {"status": "pending", "code": getattr(error, "code", "narrative_unavailable"),
                    "action": "The evidence is saved. Retry this sync request or conclude the study explicitly."}}
        return {**result, "evidence_head": result["head"], "evidence_checkpoint_id": result["checkpoint_id"],
                "head": draft["head"], "checkpoint_id": draft["checkpoint_id"],
                "narrative": {"status": "draft", **draft}}

    def _research_conclude(self, project: Project, repo, args: ConcludeArgs):
        try:
            return build_report(project, args)
        except NarrativeError as error:
            raise Gate("narrative_unavailable", str(error)) from None

    def research_narratives(self, project: Project, args: NarrativesArgs):
        repo = self._repo(project)
        _checkpoint(repo, args.ref)
        from .historical import read_history

        rows = read_narratives(repo.path, args.ref)
        if not args.native_only:
            rows.extend(read_history(project, args.ref))
        if args.object_id:
            rows = [row for row in rows if row["object_id"] == args.object_id]
        end = args.offset + args.limit
        return {"ref": args.ref, "items": rows[args.offset:end], "total": len(rows),
                "next_offset": end if end < len(rows) else None}

    def research_status(self, project: Project, args: ProjectArgs) -> dict:
        repo = self._repo(project)
        state = repo.status()
        branches = repo.branches()
        return {"branch": state["branch"], "head": state["head"], "dirty": _dirty(state),
                "allowed_writes": sorted(project.writes), "publish_mode": "operator_handoff",
                "branches": [{"name": row["name"], "commit": row["commit"]} for row in branches[:20]],
                "branches_truncated": len(branches) > 20}

    def research_context(self, project: Project, args: ContextArgs) -> dict:
        repo = self._repo(project)
        exact = _checkpoint(repo, args.ref)
        history = repo.log(ref=args.ref, limit=args.limit)
        return {"ref": args.ref, "checkpoint_id": exact["checkpoint"]["checkpoint_id"],
                "history": [{"commit": row["commit"], "subject": _text(row.get("subject"))} for row in history]}

    def research_search(self, project: Project, args: SearchArgs) -> dict:
        repo = self._repo(project)
        _checkpoint(repo, args.ref)
        ids = _inventory(repo, args.ref, args.kind)
        window = ids[args.offset:args.offset + args.limit]
        results = []
        for identifier in window:
            obj = _record(repo, args.ref, identifier, args.kind)
            payload = obj["payload"]
            summary = next((_text(payload.get(key)) for key in ("statement", "text", "summary", "name")
                            if isinstance(payload.get(key), str) and payload[key].strip()), "")
            if args.query.casefold() in f"{identifier} {summary}".casefold():
                results.append({"object_id": identifier, "kind": args.kind, "state": obj["state"], "summary": summary})
        next_offset = args.offset + len(window)
        return {"ref": args.ref, "items": results,
                "next_offset": next_offset if next_offset < len(ids) and next_offset <= 200 else None,
                "truncated": len(ids) > next_offset > 200}

    def research_diff(self, project: Project, args: DiffArgs) -> dict:
        repo = self._repo(project)
        _checkpoint(repo, args.before)
        _checkpoint(repo, args.after)
        store = Store(project.operator_path(project.layout.store))
        return diff_report(repo.diff(args.before, args.after, deep=False), repo.path, store,
                           args.before, args.after, args.offset, args.limit)

    def research_merge_preview(self, project: Project, args: MergeArgs) -> dict:
        repo = self._repo(project)
        _checkpoint(repo, args.source_ref)
        _checkpoint(repo, args.target_ref)
        with TemporaryDirectory(prefix="researchflow-merge-preview-") as temporary:
            base = Path(temporary)
            scratch = base / "preview"
            # Native merge-tree creates temporary Git objects. Keep that effect outside the configured worktree.
            git(base, "clone", "--shared", "--no-checkout", "--", str(repo.path), str(scratch))
            git(scratch, "config", "core.hooksPath", "/dev/null")
            git(scratch, "branch", "mcp-source", args.source_ref)
            git(scratch, "switch", "-c", "mcp-target", args.target_ref)
            preview = open_backend(scratch).merge_preview("mcp-source")
        return {"source_ref": preview["source_commit"], "target_ref": preview["target_commit"],
                "base": preview["base_commit"], "clean": preview["clean"],
                "conflict_count": len(preview["conflicts"]),
                "conflicts": [_text(str(item), 180) for item in preview["conflicts"][:15]]}

    def research_review(self, project: Project, args: ReviewArgs) -> dict:
        repo = self._repo(project)
        _checkpoint(repo, args.ref)
        audit = repo.audit(ref=args.ref, level=args.level)
        return audit_report(audit, args.ref, args.level, args.offset, args.limit)

    def research_compare(self, project: Project, args: CompareArgs) -> dict:
        repo = self._repo(project)
        _checkpoint(repo, args.ref)
        native_plan = _record(repo, args.ref, args.plan_id, "research_plan")
        if native_plan["state"] != "locked":
            raise Gate("unfrozen_protocol", "Comparisons require a locked plan at the exact checkpoint.")
        wanted = set(args.baseline) | set(args.candidate)
        bound = set()
        for identifier in _inventory(repo, args.ref, "evidence"):
            obj = _record(repo, args.ref, identifier, "evidence")
            marker = MARKER.fullmatch(obj["payload"].get("result", ""))
            if obj["actor"]["authority"] != "recorder" or marker is None or marker[1] not in wanted:
                continue
            for edge in obj["relations"]:
                if edge["type"] == "derived_from":
                    attempt = _record(repo, args.ref, edge["target"], "experiment_attempt")
                    if _relation("depends_on", args.plan_id) in attempt["relations"]:
                        bound.add(marker[1])
            if bound == wanted:
                break
        if bound != wanted:
            raise Gate("evidence_not_bound", "All snapshots must be recorded on the selected checkpoint and frozen plan.")
        protocol = Protocol(**native_plan["payload"]["protocol"])
        store = Store(project.operator_path(project.layout.store))
        report, _ = comparison_input(store, {"baseline": args.baseline, "candidate": args.candidate}, frozen=protocol)
        return {"ref": args.ref, "plan_id": args.plan_id, "report": report}

    def research_promote_plan(self, project: Project, args: PromoteArgs) -> dict:
        recipe = project.layout.promotions.get(args.recipe_id)
        if recipe is None or not valid_branch(args.target):
            raise Gate("not_configured", "Choose an operator-configured promotion recipe and target branch.")
        with TemporaryDirectory(prefix="researchflow-mcp-tracking-") as temporary:
            tracking_path = Path(temporary) / "tracking.json"
            tracking_path.write_bytes(self._tracking_bytes(project))
            call = SimpleNamespace(repo=self._repo(project).path, code_repo=project.path(project.layout.code_repo),
                                   store=project.operator_path(project.layout.store), tracking_config=tracking_path,
                                   tracking_uri=None, alias=None, inputs=project.operator_path(recipe.inputs),
                                   context=project.operator_path(recipe.context), bundle=project.operator_path(recipe.bundle),
                                   project_config=project.operator_path(recipe.project_config) if recipe.project_config else None,
                                   candidate_sha=args.candidate_sha, target=args.target, checkpoint=args.ref)
            return create_plan(call)

    def research_promote_publish(self, project: Project, args: PublishArgs) -> dict:
        return {"status": "operator_handoff", "manifest_sha256": args.manifest_sha256,
                "required": "Use the ResearchFlow CLI with the approved project configuration and signed authorization."}

    def _mutate(self, name: str, args: WriteArgs, project: Project) -> dict:
        if not valid_branch(args.expected_branch):
            raise Gate("invalid_arguments", "Use a valid expected native branch name.")
        arguments = args.model_dump(mode="json")
        if isinstance(args, PlanArgs) and args.narrative_after_runs is None:
            arguments.pop("narrative_after_runs")  # Preserve fingerprints of existing plan requests.
        fingerprint = sha(canonical({"operation": name, "arguments": arguments}))
        repo = self._repo(project)
        journal = RequestJournal(project.operator_path(project.layout.receipts), project.project_id)
        with writer(repo.path):
            state = repo.status()
            if not journal.path.exists():
                self._require_head(state, args)
            with journal:
                intent = journal.lookup(args.request_id, fingerprint)
                if intent is not None and "result" in intent:
                    return intent["result"]
                if _dirty(state):
                    raise Gate("needs_reconciliation", "Uncheckpointed native changes require operator reconciliation.")
                prior = intent is not None
                intent = intent if intent is not None else {"schema_version": "researchflow.mcp-intent.v1"}

                def persist() -> None:
                    journal.record(args.request_id, fingerprint, intent)

                if name == "research_branch":
                    outcome = self._branch(repo, state, args, prior, persist)
                elif name == "research_sync":
                    outcome = self._sync(project, repo, state, args, intent, persist)
                else:
                    outcome = self._checkpointed(name, project, repo, state, args, fingerprint, intent, persist)
                result = {"request_id": args.request_id, "operation_id": fingerprint, **outcome}
                intent["result"] = result
                persist()
                return result

    @staticmethod
    def _require_head(state: dict, args: WriteArgs) -> None:
        if state["head"] != args.expected_head or state["branch"] != args.expected_branch:
            raise Gate("stale_head", "The checked-out research branch or expected head changed.")
        if _dirty(state):
            raise Gate("needs_reconciliation", "Uncheckpointed native changes require operator reconciliation.")

    def _branch(self, repo, state: dict, args: BranchArgs, prior: bool, persist) -> dict:
        if not valid_branch(args.name):
            raise Gate("invalid_arguments", "Use a valid new native branch name.")
        _checkpoint(repo, args.from_ref)
        existing = next((row for row in repo.branches() if row["name"] == args.name), None)
        if existing is not None:
            if not prior or existing["commit"] != args.from_ref:
                raise Gate("branch_conflict", "The requested branch name is already in use.")
            if args.switch and state["branch"] != args.name:
                self._require_head(state, args)
                repo.switch(args.name)
        else:
            self._require_head(state, args)
            persist()
            repo.fork(args.name, from_ref=args.from_ref, switch=args.switch)
        after = repo.status()
        if args.switch and (after["branch"] != args.name or after["head"] != args.from_ref):
            raise Gate("needs_reconciliation", "The requested branch change could not be confirmed.")
        return {"branch": args.name, "head": args.from_ref, "checked_out": args.switch}

    def _checkpointed(self, name: str, project: Project, repo, state: dict, args: WriteArgs, fingerprint: str,
                      intent: dict, persist) -> dict:
        identifier, kind = intent.get("object_id"), intent.get("kind")
        if identifier is not None and state["head"] != args.expected_head:
            if state["branch"] != args.expected_branch:
                raise Gate("stale_head", "Restore the operation's original branch to reconcile the receipt.")
            origin = repo.blame(identifier, commit=state["head"])["origin"]["commit"]
            obj = _record(repo, origin, identifier, kind)
            parents = git(repo.path, "--no-replace-objects", "rev-list", "--parents", "-n", "1", origin).split()
            if obj["payload"].get("researchflow_request") != fingerprint or parents != [origin, args.expected_head]:
                raise Gate("needs_reconciliation", "Native history does not confirm this prepared request.")
            exact = _checkpoint(repo, origin)
            return _checkpoint_result(origin, exact, identifier, kind, obj["payload"])
        self._require_head(state, args)
        _checkpoint(repo, args.expected_head)
        kind, payload, object_state, relations, stage, *execution = getattr(self, f"_{name}")(project, repo, args)
        if name == "research_conclude":
            self._require_head(repo.status(), args)
        capture = execution[0] if execution else None
        persist()
        try:
            with ExitStack() as admission:
                if capture is not None:
                    store = Store(Path(admission.enter_context(TemporaryDirectory(prefix="researchflow-execution-"))))
                    inputs = {execution_attachment_path(capture.manifest_id, digest): data
                              for digest, data in capture.retained.items()}
                    admission.enter_context(prepared_attachments(repo, store, inputs, args.expected_head))
                item = repo.record(kind, {**payload, "researchflow_request": fingerprint}, state=object_state,
                                   relations=relations, actor=RECORDER,
                                   **({"provenance": capture.provenance} if capture is not None else {}))
                intent.update(object_id=item.object_id, kind=kind)
                persist()
                checkpoint = repo.commit(stage=stage, subject=f"ResearchFlow MCP {name.removeprefix('research_')}",
                                         actor="researchflow:mcp")
                if not checkpoint.committed or not checkpoint.commit:
                    raise Gate("needs_reconciliation", "The native checkpoint could not be confirmed.")
        except NativePrivacyError as error:
            raise Gate("privacy_refused", str(error)) from None
        exact = _checkpoint(repo, checkpoint.commit)
        return _checkpoint_result(checkpoint.commit, exact, item.object_id, kind, payload)

    def _research_plan(self, project: Project, repo, args: PlanArgs):
        _record(repo, args.expected_head, args.hypothesis_id, "hypothesis")
        protocol = Protocol(revision="", **args.protocol.model_dump()).freeze()
        protocol.validate()
        payload = {"summary": args.summary, "protocol": asdict(protocol)}
        if args.narrative_after_runs is not None:
            if not {"research_conclude", "research_sync"} <= project.writes:
                raise Gate("write_denied", "Automatic narratives require sync and conclude permissions.")
            payload["narrative_after_runs"] = args.narrative_after_runs
        return ("research_plan", payload, "locked",
                [_relation("depends_on", args.hypothesis_id)], "preregister")

    @staticmethod
    def _tracking_bytes(project: Project) -> bytes:
        if project.tracking_bytes is None:
            raise Gate("not_configured", "The operator has not configured MLflow for this project.")
        return project.tracking_bytes

    def _tracking(self, project: Project) -> Tracking:
        return Tracking.from_config(TrackingConfig.from_bytes(self._tracking_bytes(project)))

    def _research_bind_run(self, project: Project, repo, args: BindArgs):
        _record(repo, args.expected_head, args.hypothesis_id, "hypothesis")
        plan = _record(repo, args.expected_head, args.plan_id, "research_plan")
        if plan["state"] != "locked" or _relation("depends_on", args.hypothesis_id) not in plan["relations"]:
            raise Gate("unfrozen_protocol", "Bind a run to an exact locked plan for the selected hypothesis.")
        with TemporaryDirectory(prefix="researchflow-bind-") as temporary:
            scratch = Store(Path(temporary))
            snapshot = self._tracking(project).snapshot(args.run_id, scratch)
            capture, descriptor = self._execution_capture(project, plan, snapshot, scratch)
        observed = snapshot.payload
        execution = observed["execution_status"]
        relations = [_relation("depends_on", args.plan_id)]
        matches = [obj for obj in repo.objects(kind="experiment_attempt")
                   if obj["payload"].get("source") == observed["source"]]
        if len(matches) > MAX_TREE_OBJECTS:
            raise Gate("inventory_limit", "The source binding inventory exceeds the MCP bound.")
        superseded = {edge["target"] for item in matches for edge in item["relations"] if edge["type"] == "supersedes"}
        active = [item for item in matches if item["object_id"] not in superseded]
        if active:
            if (len(active) != 1 or active[0]["state"] != "draft" or observed["evidence_state"] != "recorded"
                    or active[0]["payload"].get("hypothesis_id") != args.hypothesis_id
                    or relations[0] not in active[0]["relations"]):
                raise Gate("run_binding_conflict", "This source already has an active attempt binding.")
            relations.append(_relation("supersedes", active[0]["object_id"]))
        state = {"FINISHED": "completed", "FAILED": "failed", "KILLED": "cancelled"}.get(execution, "draft")
        payload = {"source": observed["source"], "hypothesis_id": args.hypothesis_id, "execution_status": execution,
                   "study_phase": "exploratory", "code": observed["code"], "start_ms": observed["start_ms"],
                   "end_ms": observed["end_ms"], "input_manifest_id": observed["params"].get("input_manifest_id"),
                   "execution_capture": descriptor, "observation_complete": observed["complete"]}
        if state == "draft":
            payload["attempt_hash"] = f"sha256:{snapshot.identity}"
        else:
            payload["status"] = state
        if state in {"failed", "cancelled"}:
            value = next((observed["tags"][key] for key in ("failure_reason", "mlflow.failureReason", "fixture.failure_reason")
                          if observed["tags"].get(key)), "")
            reason = _text(redact_sensitive_text(value))
            if reason and not (reason.upper().startswith("[REDACTED") and reason.endswith("]")
                               and reason.count("]") == 1):
                payload["failure_reason"] = reason
        return "experiment_attempt", payload, state, relations, "experiment", capture

    @staticmethod
    def _execution_capture(project: Project, plan: dict, snapshot: Snapshot, scratch: Store):
        observed = snapshot.payload
        if observed["execution_status"] != "FINISHED":
            reason = "execution is provisional or did not finish"
        elif ("execution_manifest_sha256" not in observed["params"]
              and not any(item["path"] == MANIFEST and item["state"] == "retained" for item in observed["artifacts"])):
            reason = "execution manifest is missing"
        else:
            try:
                protocol = Protocol(**plan["payload"]["protocol"])
                protocol.validate()
            except (KeyError, TypeError, ValueError):
                raise Gate("unfrozen_protocol", "Execution provenance requires a valid frozen comparison protocol.") from None
            if protocol.input_type != STATIC_INPUT:
                reason = "execution capture does not support this input type"
            else:
                try:
                    capture = validate_capture(snapshot, scratch, Store(project.operator_path(project.layout.store)),
                                               project.path(project.layout.code_repo) if project.layout.code_repo else None,
                                               protocol)
                except ExecutionCaptureError as error:
                    raise Gate("invalid_execution_capture", str(error)) from None
                if observed["complete"]:
                    return capture, capture.descriptor(snapshot)
                reason = "run evidence is incomplete"
        return None, {"status": "context_only", "gaps": [reason]}

    def _sync(self, project: Project, repo, state: dict, args: SyncArgs, intent: dict, persist) -> dict:
        _checkpoint(repo, args.expected_head)
        attempt = _record(repo, args.expected_head, args.attempt_id, "experiment_attempt")
        store = Store(project.operator_path(project.layout.store))
        snapshot_id = intent.get("snapshot_id")
        if snapshot_id is None:
            self._require_head(state, args)
            source = attempt["payload"].get("source", {})
            tracking = self._tracking(project)
            if source.get("tracking_instance_id") != tracking.alias:
                raise Gate("source_mismatch", "The attempt does not belong to the configured tracking source.")
            with TemporaryDirectory(prefix="researchflow-sync-") as temporary:
                scratch = Store(Path(temporary))
                snapshot = tracking.snapshot(source.get("run_id"), scratch)
                observed = snapshot.payload
                if observed["source"] != source or observed["execution_status"] != attempt["payload"].get("execution_status"):
                    raise Gate("source_mismatch", "The attempt binding must match the current run identity and lifecycle.")
                if observed["evidence_state"] != "recorded":
                    raise Gate("provisional_run", "A provisional run cannot enter native completed evidence.")
                try:
                    check_observation_completeness(attempt, observed)
                except ObservationCompletenessError as error:
                    raise Gate("observation_completeness_changed", str(error)) from None
                capture = attempt["payload"].get("execution_capture", {})
                if capture.get("status") == "retained" and snapshot.identity != capture["snapshot_sha256"]:
                    raise Gate("execution_capture_changed", "The current run differs from its retained attempt capture.")
                retained = snapshot.retained(scratch)
                try:
                    check_attachment_privacy(repo.path, scratch, retained)
                except NativePrivacyError as error:
                    raise Gate("privacy_refused", str(error)) from None
                for blob in retained.values():
                    store.put(blob)
            intent["snapshot_id"] = snapshot.identity
            persist()
        else:
            snapshot = Snapshot(store.get(snapshot_id))
        try:
            imported = _import_snapshot_locked(repo.path, snapshot, store, attempt=args.attempt_id,
                                               hypothesis=attempt["payload"]["hypothesis_id"], branch=args.expected_branch,
                                               expected_head=args.expected_head, direction="context")
        except NativePrivacyError as error:
            raise Gate("privacy_refused", str(error)) from None
        except ObservationCompletenessError as error:
            raise Gate("observation_completeness_changed", str(error)) from None
        return {"head": imported["operation"]["checkpoint_commit"], "checkpoint_id": imported["operation"]["checkpoint_id"],
                "snapshot_id": imported["snapshot_id"], "object_id": imported["native_object_id"],
                "verification": "unverified", "stale_review": imported["stale_review"]}

    def _research_record_finding(self, project: Project, repo, args: FindingArgs):
        plan_id = study_plan(repo.path, args.expected_head, args.evidence_ids, primary=True)
        return ("claim", {"statement": args.statement, "scope_note": args.scope, "limitations": args.limitations,
                          "plan_id": plan_id, "review": "unverified"}, "draft",
                [_relation("depends_on", item) for item in sorted(args.evidence_ids)], "evidence")

    def _research_record_disposition(self, project: Project, repo, args: DispositionArgs):
        return disposition(repo.path, args)

    def _research_checkpoint(self, project: Project, repo, args: CheckpointArgs):
        value = {"summary": args.summary, "ref": args.expected_head}
        return ("context_snapshot", {"context_hash": f"sha256:{sha(canonical(value))}", **value},
                "draft", [], "checkpoint")
