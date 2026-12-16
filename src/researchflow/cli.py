"""Console entry points for ResearchFlow."""

import argparse
import importlib.metadata
import json
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.parse import urlsplit

from .adapters.gitlab import GitLab, LOOPBACK, Project
from .adapters.mlflow import MetricRule, Tracking, TrackingConfig
from .adapters.xscientist import (COMMIT_ID, MARKER, ResearchGitError, checkpoint_object,
                                  import_snapshot, native_cli, open_backend, sdk_features)
from .compare import Protocol, compare, markdown
from .hashing import DIGEST, Store, canonical, read_file, read_json, sha
from .input_provenance import PINNED_INPUTS
from .models import Snapshot, matches
from .promotion import plan, resolve_code
from .publication import (Operations, configured_plan, observe, publish, require_operator_paths,
                          validate_ci, verified_plan, verify_authorization)
from .review_bundle import verify_review_bundle


def doctor() -> dict:
    return {"installed": {pkg: importlib.metadata.version(pkg) for pkg in ("xscientist", "mlflow")},
            "python": sys.version.split()[0],
            "sdk_features_detected": sdk_features(),
            "native_doctor": native_cli("doctor"),
            "tracking_endpoint": "explicit configuration required",
            "offline": "tested under scripts/run_phase0.py network namespace"}


def _retrieval_command(args) -> dict:
    from .mcp_config import load_projects
    from .mcp_requests import RecoverCodeArgs, SearchProjectsArgs
    from .retrieval import RetrievalError, recover_code, search_projects

    try:
        projects = load_projects(args.config, args.profile)
        if args.command == "recover-code":
            return recover_code(projects, RecoverCodeArgs(project_id=args.project_id, ref=args.ref,
                                                          object_id=args.object_id, file=args.file))
        checkpoints = {}
        for selector in args.at:
            project, separator, ref = selector.partition("=")
            if not separator or project in checkpoints:
                raise ValueError("Use one --at PROJECT=CHECKPOINT per explicitly selected project")
            checkpoints[project] = ref
        request = SearchProjectsArgs(query=args.query, checkpoints=checkpoints, limit=args.limit, offset=args.offset)
        return search_projects(projects, request)
    except RetrievalError as exc:
        raise ValueError(f"{exc.code}: {exc}") from None


def comparison_input(store: Store, spec: dict, *, frozen: Protocol | None = None):
    if not isinstance(spec, dict) or spec.get("schema_version", "researchflow.comparison-input.v1") != "researchflow.comparison-input.v1":
        raise ValueError("Unsupported comparison inputs schema")
    try:
        protocol = frozen if frozen is not None else Protocol(**spec["protocol"])
    except (KeyError, TypeError):
        raise ValueError("Invalid comparison protocol fields") from None
    arms = []
    for arm in ("baseline", "candidate"):
        digests = spec.get(arm)
        if not isinstance(digests, list) or any(not matches(DIGEST, digest) for digest in digests):
            raise ValueError("Each comparison arm requires a list of snapshot digests")
        arms.append([Snapshot(store.get(digest)) for digest in digests])
    baseline, candidate = arms
    return compare(protocol, baseline, candidate, store=store), [*baseline, *candidate]


def tracking_from_args(args, project: Project | None = None) -> Tracking:
    if project is not None:
        if args.tracking_config is None or args.tracking_uri is not None or args.alias is not None:
            raise ValueError("Configured promotion requires the approved tracking configuration")
        require_operator_paths(args.code_repo, args.repo, args.tracking_config)
        tracking = read_file(args.tracking_config)
        if sha(tracking) != project.tracking_config_sha256:
            raise ValueError("Tracking configuration differs from the trusted project policy")
        config = TrackingConfig.from_bytes(tracking)
        if project.mode == "fixture" and urlsplit(config.uri).hostname not in LOOPBACK:
            raise ValueError("Fixture promotion requires a loopback MLflow source")
        return Tracking.from_config(config)
    if args.tracking_config is not None:
        if args.tracking_uri is not None or args.alias is not None:
            raise ValueError("Provide either a tracking config or a tracking URI and alias")
        return Tracking.from_config(TrackingConfig.from_file(args.tracking_config))
    if args.tracking_uri is None or args.alias is None:
        raise ValueError("Provide a tracking config or a tracking URI and alias")
    return Tracking(args.tracking_uri, args.alias)


def _plan_science(repo, commit: str, native_plan: dict) -> dict:
    def text(value: object, fallback: str) -> str:
        return " ".join(value.split())[:1200] if isinstance(value, str) and value.strip() else fallback

    statements = []
    for relation in native_plan["relations"]:
        if relation["type"] == "depends_on":
            hypothesis = checkpoint_object(repo, commit, relation["target"], "hypothesis")
            if hypothesis is not None:
                statements.append(text(hypothesis["payload"].get("statement"), ""))
    return {"motivation": text(" ".join(statements), "Evaluate the candidate under the frozen research plan."),
            "scope": text(native_plan["payload"].get("summary"), "Compare the retained runs and documented inputs.")}


def create_plan(args, project: Project | None = None) -> dict:
    if project is None and args.project_config is not None:
        require_operator_paths(args.code_repo, args.repo, args.project_config)
        project = Project.from_file(args.project_config)
    track = tracking_from_args(args, project)
    store = Store(args.store)
    context = read_json(read_file(args.context))
    repo = open_backend(args.repo)
    if not COMMIT_ID.fullmatch(args.checkpoint):
        raise ValueError("Use the exact research Git commit for the checkpoint")
    exact = repo.show(args.checkpoint)
    if exact["commit"] != args.checkpoint or not exact["checkpoint_hash_valid"]:
        raise ValueError("Invalid native checkpoint")
    checkpoint = exact["checkpoint"]["checkpoint_id"]
    plan_id = context.get("protocol_plan")
    native_plan = checkpoint_object(repo, args.checkpoint, plan_id, "research_plan")
    if not native_plan or native_plan["state"] != "locked":
        raise ValueError("Promotion requires an exact locked native research plan at the selected checkpoint")
    try:
        frozen = Protocol(**native_plan["payload"]["protocol"])
    except (TypeError, KeyError):
        raise ValueError("Native research plan has an invalid comparison protocol") from None
    frozen.validate()
    spec = read_json(read_file(args.inputs))
    if "protocol" in spec and spec["protocol"] != native_plan["payload"]["protocol"]:
        raise ValueError("Comparison inputs differ from the frozen native protocol")
    report, snapshots = comparison_input(store, spec, frozen=frozen)
    input_ids = {row["input_manifest_id"] for group in ("baseline", "candidate")
                 for row in report[group]["replicates"]}
    if frozen.input_type in PINNED_INPUTS:
        input_ids.add(frozen.input_identity)
    if "input_ids" in context and context["input_ids"] != sorted(input_ids):
        raise ValueError("Promotion context input IDs differ from the selected input provenance")
    bundle_sha256 = verify_review_bundle(args.bundle, repo, research_commit=args.checkpoint,
                                          checkpoint=checkpoint, input_ids=input_ids)
    bindings, refreshed = set(), {}
    with TemporaryDirectory(prefix="researchflow-refresh-") as temporary:
        scratch = Store(Path(temporary))
        for snapshot in snapshots:
            sid, original = snapshot.identity, snapshot.payload
            if original["source"]["tracking_instance_id"] != track.alias:
                raise ValueError("Refresh tracking alias differs from snapshot source")
            rules = tuple(MetricRule(name, observed["rule"]["step"])
                          for name, observed in original["metrics"].items())
            fresh = track.snapshot(
                original["source"]["run_id"], scratch, metrics=rules,
                selected=tuple(a["path"] for a in original["artifacts"] if a["state"] != "uncollected"),
            )
            if fresh.payload["source"] != original["source"]:
                raise ValueError("Refresh returned a different MLflow source identity")
            refreshed[sid] = fresh.identity
            oid = context["native_objects"].get(sid)
            obj = checkpoint_object(repo, args.checkpoint, oid, "evidence")
            if obj is None or obj["actor"]["authority"] != "recorder":
                continue
            marker = MARKER.fullmatch(obj["payload"].get("result", ""))
            if not marker or marker[1] != sid:
                continue
            for edge in obj["relations"]:
                if edge["type"] != "derived_from":
                    continue
                attempt = checkpoint_object(repo, args.checkpoint, edge["target"], "experiment_attempt")
                if attempt and any(link["type"] == "depends_on" and link["target"] == plan_id
                                   for link in attempt["relations"]):
                    bindings.add(sid)
                    break
    checks = (context["validation_receipts"] if project is None else
              [sha(canonical({"schema_version": "researchflow.local-promotion-checks.v1",
                              "checkpoint": args.checkpoint, "comparison_sha256": sha(canonical(report)),
                              "review_bundle_sha256": bundle_sha256, "refreshed_evidence": refreshed}))])
    result = plan(code=resolve_code(args.code_repo, args.candidate_sha, args.target),
                  checkpoint=checkpoint, research_commit=args.checkpoint, protocol_plan=plan_id,
                  report=report, policy=context["policy"] if project is None else {"project_policy": project.digest},
                  evidence=refreshed, input_ids=sorted(input_ids), bundle_sha256=bundle_sha256,
                  evidence_in_checkpoint=bindings, fixture_validation=checks)
    return (result if project is None else configured_plan(result, report, project, GitLab(project, "read"),
                                                            _plan_science(repo, args.checkpoint, native_plan)))


def publish_promotion(args) -> dict:
    require_operator_paths(args.code_repo, args.repo, args.project_config, args.authorization, args.operations)
    project = Project.from_file(args.project_config)
    planned = read_json(read_file(args.plan))
    digest, manifest = verified_plan(planned, project)
    grant = read_json(read_file(args.authorization))
    verify_authorization(grant, project, digest)
    args.candidate_sha, args.target = manifest["code"]["candidate"], manifest["code"]["target_branch"]
    args.checkpoint = manifest["research_repo_commit"]
    return publish(project, planned, create_plan(args, project), grant, Operations(args.operations),
                   args.code_repo, args.bundle, confirm_mr_absent=args.confirm_mr_absent)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="researchflow")
    commands = top.add_subparsers(dest="command", required=True)
    check = commands.add_parser("doctor")
    check.add_argument("--json", action="store_true", help="JSON output (default)")
    mcp_server = commands.add_parser("mcp", help="Serve the scoped MCP tools over stdio")
    mcp_server.add_argument("--config", required=True, type=Path)
    mcp_server.add_argument("--profile", default="read-only")
    search = commands.add_parser("search", help="Search exact checkpoints of configured projects")
    recover = commands.add_parser("recover-code", help="Read a file at an exact recorded implementation")
    for command in (search, recover):
        command.add_argument("--config", required=True, type=Path)
        command.add_argument("--profile", default="read-only")
    search.add_argument("--at", action="append", default=[], metavar="PROJECT=CHECKPOINT")
    search.add_argument("--query", required=True)
    search.add_argument("--offset", type=int, default=0)
    search.add_argument("--limit", type=int, default=10)
    for option in ("project-id", "ref", "object-id", "file"):
        recover.add_argument(f"--{option}", required=True)
    finish = commands.add_parser("conclude", help="Draft or revise a report for one experiment")
    sync = commands.add_parser("sync", help="Sync a bound run and trigger any planned narrative")
    reports = commands.add_parser("narratives", help="Read drafts from an exact research checkpoint")
    for command in (finish, sync, reports):
        command.add_argument("--config", required=True, type=Path)
        command.add_argument("--profile", default="read-only")
        command.add_argument("--project-id", required=True)
    for command in (finish, sync):
        for name in ("expected-head", "expected-branch", "request-id"):
            command.add_argument("--" + name, required=True)
    finish.add_argument("--plan-id", dest="plan_ids", required=True, action="append")
    finish.add_argument("--generator", choices=("auto", "llm", "template"), default="auto")
    finish.add_argument("--previous-id")
    finish.add_argument("--feedback")
    sync.add_argument("--attempt-id", required=True)
    reports.add_argument("--ref", required=True)
    reports.add_argument("--object-id")
    reports.add_argument("--offset", type=int, default=0)
    reports.add_argument("--limit", type=int, default=1)
    measure = commands.add_parser("snapshot")
    measure.add_argument("--store", required=True, type=Path)
    measure.add_argument("--run-id", required=True)
    measure.add_argument("--metric", action="append", default=[])
    measure.add_argument("--fixed-step", type=int)
    measure.add_argument("--artifact", action="append", default=[])
    discover = commands.add_parser("discover")
    discover.add_argument("--tracking-config", required=True, type=Path)
    discover.add_argument("--page-size", default=50, type=int)
    discover.add_argument("--page-token")
    record = commands.add_parser("import")
    record.add_argument("--store", required=True, type=Path)
    record.add_argument("--repo", required=True, type=Path)
    for name in ("snapshot", "attempt", "hypothesis", "branch", "expected-head"):
        record.add_argument(f"--{name}", required=True)
    record.add_argument("--direction", choices=("supports", "refutes", "context"), default="supports")
    compare_cmd = commands.add_parser("compare")
    compare_cmd.add_argument("--store", required=True, type=Path)
    compare_cmd.add_argument("--inputs", required=True, type=Path)
    promotion = commands.add_parser("promotion")
    actions = promotion.add_subparsers(dest="action", required=True)
    promote, publish_cmd = actions.add_parser("plan"), actions.add_parser("publish")
    for command in (promote, publish_cmd):
        for name in ("repo", "code-repo", "store", "inputs", "context", "bundle"):
            command.add_argument(f"--{name}", required=True, type=Path)
    promote.add_argument("--project-config", type=Path)
    for name in ("candidate-sha", "target", "checkpoint"):
        promote.add_argument(f"--{name}", required=True)
    for name in ("project-config", "plan", "authorization", "operations"):
        publish_cmd.add_argument(f"--{name}", type=Path, required=True)
    publish_cmd.add_argument("--confirm-mr-absent", action="store_true")
    for action in ("observe", "validate"):
        command = actions.add_parser(action)
        for name in ("project-config", "operations"):
            command.add_argument(f"--{name}", type=Path, required=True)
        command.add_argument("--manifest-sha256", required=True)
        if action == "validate":
            command.add_argument("--code-repo", type=Path, required=True)
            command.add_argument("--mr-iid", type=int)
    for command in (measure, promote, publish_cmd):
        command.add_argument("--tracking-uri")
        command.add_argument("--alias")
        command.add_argument("--tracking-config", type=Path)
    return top


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "doctor":
            result = doctor()
        elif args.command in {"search", "recover-code"}:
            result = _retrieval_command(args)
        elif args.command in {"conclude", "sync", "narratives"}:
            from .mcp_config import load_projects
            from .mcp_service import Service, Gate
            from .mcp_requests import ConcludeArgs, NarrativesArgs, SyncArgs
            from .retrieval import RetrievalError
            model = {"conclude": ConcludeArgs, "sync": SyncArgs, "narratives": NarrativesArgs}[args.command]
            request = model.model_validate({k: v for k, v in vars(args).items() if k in model.model_fields})
            try:
                result = Service(load_projects(args.config, args.profile)).invoke("research_" + args.command, request)
            except (Gate, RetrievalError) as error:
                raise ValueError(f"{error.code}: {error}") from None
        elif args.command == "mcp":
            try:
                from .mcp_server import serve
            except ModuleNotFoundError as exc:
                if exc.name != "mcp":
                    raise
                raise ValueError("Install the optional pinned MCP SDK to start the stdio server") from None
            serve(args.config, args.profile)
            return 0
        elif args.command == "discover":
            track = Tracking.from_config(TrackingConfig.from_file(args.tracking_config))
            result = track.discover(page_size=args.page_size, page_token=args.page_token)
        elif args.command == "snapshot":
            track = tracking_from_args(args)
            metrics = None
            if args.metric or args.fixed_step is not None:
                names = args.metric or [rule.name for rule in track.config.metrics]
                metrics = tuple(MetricRule(name, args.fixed_step) for name in names)
            result = track.snapshot(args.run_id, Store(args.store), metrics=metrics,
                                    selected=tuple(args.artifact) if args.artifact else None)
            result = {"snapshot_id": result.identity, "payload": result.payload}
        elif args.command == "import":
            store = Store(args.store)
            result = import_snapshot(args.repo, Snapshot(store.get(args.snapshot)), store,
                                     attempt=args.attempt, hypothesis=args.hypothesis,
                                     branch=args.branch, expected_head=args.expected_head,
                                     direction=args.direction)
        elif args.command == "compare":
            report, _ = comparison_input(Store(args.store), read_json(read_file(args.inputs)))
            result = {"report": report, "markdown": markdown(report)}
        elif args.action == "plan":
            result = create_plan(args)
        elif args.action == "publish":
            result = publish_promotion(args)
        else:
            project = Project.from_file(args.project_config)
            operations = Operations(args.operations)
            if args.action == "validate":
                require_operator_paths(args.code_repo, args.code_repo, args.project_config, args.operations)
                result = validate_ci(project, operations, args.manifest_sha256, args.code_repo, mr_iid=args.mr_iid)
            else:
                result = observe(project, operations, args.manifest_sha256)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))
        return 0
    except (ValueError, OSError, KeyError, TypeError, ResearchGitError) as exc:
        from .adapters.mlflow import redact
        # Keep unknown upstream failures terse to avoid disclosing source data.
        message = redact(str(exc)) if type(exc) is ValueError else type(exc).__name__
        print(f"ResearchFlow: {message[:500]}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
