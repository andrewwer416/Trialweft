"""Command line for standalone research projects."""

import argparse
import fcntl
import os
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import subprocess
import sys

from researchflow.experiments import Run
from researchflow.gitlab_url import gitlab_base
from researchflow.hashing import read_file, read_json

from .demo import demo
from .project import Project


def legacy(argv=None):
    """Keep existing operator scripts working without loading integrations for local use."""
    try:
        from researchflow.cli import main as old_main
    except ModuleNotFoundError as error:
        print(f"ResearchFlow requires the trialweft[integrations] extra (missing {error.name}).", file=sys.stderr)
        return 2
    return old_main(argv)


def doctor():
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        try:
            db.execute("CREATE VIRTUAL TABLE search_check USING fts5(body)")
            search = True
        except sqlite3.OperationalError:
            search = False
    packages = {}
    for package in ("mlflow", "xscientist", "mcp"):
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = None
    # Probe in an empty directory to avoid evaluating the user's Git project configuration.
    from tempfile import TemporaryDirectory
    capabilities = {}
    with TemporaryDirectory() as directory:
        for command, flag in (("merge-tree", "--write-tree"), ("worktree", "-z")):
            try:
                result = subprocess.run(["git", command, "-h"], cwd=directory, stderr=subprocess.STDOUT,
                                        stdout=subprocess.PIPE, timeout=5, check=False)
                capabilities[command + " " + flag] = flag.encode() in result.stdout
            except (OSError, subprocess.TimeoutExpired):
                capabilities[command + " " + flag] = False
    return {"python": sys.version.split()[0], "sqlite_fts5": search, "optional_packages": packages, "git_help": capabilities,
            "integration_hint": "Run researchflow doctor --json for the native check" if all(capabilities.values())
            else "Use a Git with merge-tree --write-tree and worktree list -z for XScientist. Tested with 2.51.2."}


def _mapping(items):
    result = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not key or not sep or not value or key in result:
            raise ValueError("Use one NAME=VALUE per flag with unique names")
        result[key] = value
    return result


def _document(path):
    if path is None:
        return {}
    doc = read_json(read_file(path))
    if not isinstance(doc, dict):
        raise ValueError("Expected a JSON object")
    return doc


def parser():
    top = argparse.ArgumentParser(prog="trialweft", description="Version data, run paired studies and review decisions.")
    try:
        release = version("trialweft")
    except PackageNotFoundError:
        release = "development"
    top.add_argument("--version", action="version", version="%(prog)s " + release)
    top.add_argument("--project", type=Path, help="Local project directory (default: current directory)")
    commands = top.add_subparsers(dest="command", required=True)
    from . import graph_cli, gitlab, dvc, tracking, archive, pins
    from . import legacy as migration, trajectory
    from . import model_picker
    model_picker.register(commands)
    migration.register(commands)
    trajectory.register(commands)
    pins.register(commands)
    archive.register(commands)
    graph_cli.register(commands)
    gitlab.register(commands)
    dvc.register(commands)
    tracking.register(commands)
    init = commands.add_parser("init", help="Create a private .trialweft directory in a project")
    init.add_argument("path", nargs="?", type=Path)
    init.add_argument("--name")
    example = commands.add_parser("demo", help="Build a synthetic retrieval study in a new directory")
    example.add_argument("path", nargs="?", type=Path)
    check = commands.add_parser("doctor", help="Check optional integration prerequisites offline")
    check.add_argument("--gitlab-url", help="Validate the existing HTTPS instance URL without connecting")
    commands.add_parser("status", help="Summarize a project")
    export = commands.add_parser("report", help="Write a standalone HTML report to a new file")
    export.add_argument("output", type=Path)
    from . import viewer
    viewer.register(commands)
    transfer = commands.add_parser("handoff", help="Copy a project with verified evidence to a new directory")
    transfer.add_argument("destination", type=Path)
    transfer.add_argument("--include-unfinished", action="store_true",
                          help="Include attempts without an outcome as incomplete snapshots")
    verify = commands.add_parser("verify", help="Check this project against the handoff digest")
    verify.add_argument("digest")
    datasets = commands.add_parser("dataset", help="Capture and restore immutable data versions")
    data = datasets.add_subparsers(dest="action", required=True)
    save = data.add_parser("save", help="Version a file or directory")
    save.add_argument("name")
    save.add_argument("source", type=Path)
    save.add_argument("--message", "-m", default="")
    save.add_argument("--parent", action="append", default=[], metavar="ID")
    save.add_argument("--metadata", type=Path, metavar="JSON_FILE")
    data.add_parser("list").add_argument("name", nargs="?")
    for action in ("show", "verify", "restore"):
        command = data.add_parser(action)
        command.add_argument("id")
        if action == "restore":
            command.add_argument("destination", type=Path)
    diff = data.add_parser("diff")
    diff.add_argument("left")
    diff.add_argument("right")
    studies = commands.add_parser("study", help="Define a comparison and capture observations")
    study = studies.add_subparsers(dest="action", required=True)
    plan = study.add_parser("plan")
    plan.add_argument("question")
    plan.add_argument("--input", action="append", required=True, metavar="ROLE=DATASET_ID")
    plan.add_argument("--pins", type=Path, help="Resolve @aliases in input roles from this file")
    plan.add_argument("--metric", required=True)
    plan.add_argument("--direction", choices=["maximize", "minimize"], default="maximize")
    plan.add_argument("--margin", type=float, default=0.0)
    plan.add_argument("--seed", dest="seeds", action="append", type=int, help="Required seed (repeatable)")
    plan.add_argument("--max", dest="limits", action="append", default=[], metavar="METRIC=LIMIT",
                      help="Inclusive per-candidate metric ceiling (repeatable)")
    plan.add_argument("--settings", type=Path, metavar="JSON_FILE")
    study.add_parser("list")
    for name in ("show", "history"):
        study.add_parser(name).add_argument("plan_id")
    revise = study.add_parser("revise", help="Create a new protocol or replication linked to a frozen plan")
    revise.add_argument("plan_id")
    revise.add_argument("--reason", required=True)
    revise.add_argument("--changes", type=Path, help="JSON object of complete replacement fields")
    compare = study.add_parser("diff", help="Compare two immutable protocols")
    compare.add_argument("left")
    compare.add_argument("right")
    study.add_parser("runs").add_argument("plan_id", nargs="?")
    study.add_parser("compare").add_argument("plan_id")
    add = study.add_parser("observe", help="Record manually supplied metrics as exploratory observations")
    add.add_argument("plan_id")
    add.add_argument("arm", choices=("baseline", "candidate"))
    add.add_argument("--seed", required=True, type=int)
    add.add_argument("--metric", required=True, action="append", metavar="NAME=VALUE")
    decisions = commands.add_parser("decision", help="Record or recheck exploratory decisions")
    decision = decisions.add_subparsers(dest="action", required=True)
    decision.add_parser("queue")
    decision.add_parser("show").add_argument("id")
    record = decision.add_parser("record")
    record.add_argument("plan_id")
    record.add_argument("disposition", choices=("retain", "hold", "reject", "advance"))
    record.add_argument("--rationale", required=True)
    record.add_argument("--follow-up", default="")
    record.add_argument("--supersedes")
    record.add_argument("--owner", help="Self-reported person responsible for follow-up")
    record.add_argument("--reviewer", help="Self-reported reviewer name")
    record.add_argument("--review-on", help="Next review date in UTC (YYYY-MM-DD)")
    record.add_argument("--trigger", help="Condition requiring another review")
    return top


def _dataset(data, args):
    match args.action:
        case "save":
            return data.save(args.name, args.source, message=args.message,
                             parents=tuple(args.parent), metadata=_document(args.metadata))
        case "list":
            return data.list(args.name)
        case "show":
            return data.get(args.id)
        case "verify":
            return data.verify(args.id)
        case "restore":
            return data.restore(args.id, args.destination)
        case "diff":
            return data.diff(args.left, args.right)


def _study(project, args):
    exp = project.experiments
    match args.action:
        case "plan":
            inputs = _mapping(args.input)
            if args.pins is not None:
                from .pins import resolve
                inputs = resolve(project, inputs, args.pins)
            return exp.plan(args.question, inputs=inputs, metric=args.metric,
                            direction=args.direction, margin=args.margin, settings=_document(args.settings),
                            seeds=args.seeds, candidate_limits={k: float(v) for k, v in _mapping(args.limits).items()})
        case "list":
            return exp.plans()
        case "show":
            return exp.get_plan(args.plan_id)
        case "history":
            return exp.history(args.plan_id)
        case "revise":
            return exp.revise(args.plan_id, reason=args.reason, changes=_document(args.changes))
        case "diff":
            return exp.diff(args.left, args.right)
        case "runs":
            return exp.runs(args.plan_id)
        case "compare":
            return project.decisions.compare(args.plan_id)
        case "observe":
            values = {name: float(value) for name, value in _mapping(args.metric).items()}
            if exp.get_plan(args.plan_id)["metric"] not in values:
                raise ValueError("Supply the plan's primary metric")
            # A transcription error must not leave an irreversible failed attempt.
            preview = Run("preview")
            for name, value in values.items():
                preview.log_metric(name, value)
            fd = os.open(project.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if any(row["arm"] == args.arm and row["seed"] == args.seed for row in exp.runs(args.plan_id)):
                    raise ValueError("This arm and seed already have an attempt. Use a revised plan for retries.")
                with exp.run(args.plan_id, args.arm, seed=args.seed, parameters={"source": "manual"}, code_dir=project.path) as run:
                    for name, value in values.items():
                        run.log_metric(name, value)
                return exp.get_run(run.id)
            finally:
                os.close(fd)


def execute(args):
    if args.command == "models":
        from .model_picker import execute as models
        return models(args)
    if args.command == "legacy":
        from .legacy import execute as migrate
        return migrate(args)
    if args.command == "trajectory":
        from .trajectory import execute as trajectory
        return trajectory(args)
    if args.command == "archive":
        from .archive import execute as archive
        return archive(args)
    if args.command == "gitlab":
        from .gitlab import check, fetch_review
        if args.action == "fetch-review":
            return fetch_review(args.project_config, args.commit, args.manifest, args.output)
        return check(args.project_config)
    if args.command == "graph":
        from .graph_cli import execute as graph
        return graph(args)
    if args.command in ("demo", "init"):
        if args.project and args.path:
            raise ValueError("Choose either --project or a positional path")
        if args.command == "demo":
            return demo(args.path or args.project or Path("trialweft-demo"))
        return Project.init(args.path or args.project or ".", name=args.name).status()
    if args.command == "doctor":
        checks = doctor()
        if args.gitlab_url is not None:
            base = gitlab_base(args.gitlab_url)
            checks["gitlab"] = {"gitlab_url": base, "api": base + "/api/v4", "mode": "existing",
                                "network_checked": False}
        return checks
    if args.command == "serve":
        from .viewer import serve
        if args.project is not None and (args.html is not None or args.library is not None):
            raise ValueError("Choose either --project, --html or --library")
        project = None
        if args.project or not (args.html or args.library or args.workspace):
            project = Project(args.project or ".")
        return serve(project, args.port, host=args.host, local_port=args.local_port, cert=args.cert,
                     key=args.key, bind=args.bind, password_file=args.password_file,
                     require_password=args.require_password, html=args.html, library=args.library,
                     workspace=args.workspace, imports=args.imports, mlflow_profiles=args.mlflow_profiles)
    project = Project(args.project or ".")
    match args.command:
        case "pins":
            from .pins import execute as pins
            return pins(args, project)
        case "dvc":
            from .dvc import execute as dvc
            return dvc(args, project)
        case "track":
            from .tracking import execute as track
            return track(args, project)
        case "status":
            return project.status()
        case "dataset":
            return _dataset(project.datasets, args)
        case "study":
            return _study(project, args)
        case "decision":
            if args.action == "queue":
                return project.decisions.queue()
            if args.action == "show":
                return project.decisions.get(args.id)
            return project.decisions.record(args.plan_id, disposition=args.disposition,
                                            rationale=args.rationale, follow_up=args.follow_up,
                                            supersedes=args.supersedes, owner=args.owner, reviewer=args.reviewer,
                                            review_on=args.review_on, trigger=args.trigger)
        case "handoff" | "verify":
            from .handoff import handoff, verify
            if args.command == "handoff":
                return handoff(project, args.destination, include_unfinished=args.include_unfinished)
            return verify(project, args.digest)
        case "report":
            from .report import export
            return export(project, args.output)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = execute(args)
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2))
        return 0
    except FileExistsError:
        reason = "Destination already exists. Choose a new path."
    except OSError as exc:
        reason = exc.strerror or "Cannot access project files"
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "Invalid project record or argument"
    print(f"Trialweft: {reason[:400]}", file=sys.stderr)
    return 2
