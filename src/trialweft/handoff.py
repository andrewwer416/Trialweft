"""Copy trusted local project records and referenced data. No code is executed.

The receipt covers the logical project, excluding unrelated files, temporary
writes and unreferenced blobs. Keep its digest separately from the copy.
"""

import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from researchflow.datasets import _rename_new, _stamp, _transfer
from researchflow.hashing import DIGEST, canonical, sha

from .project import Project, SCHEMA
from .tracking import verify_imports


def _catalog(project: Project):
    """Resolve known record types from their readers, never walk the whole project."""
    root = project.root
    if root.is_symlink():
        raise ValueError("Symlinked project metadata")
    files = {}

    def include(relative, digest, size=None):
        path = root / relative
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or (size is not None and info.st_size != size):
            raise ValueError("Missing or invalid project file")
        files[relative] = (digest, _stamp(info))

    header = canonical({"schema_version": SCHEMA, "name": project.name})
    include("project.json", sha(header))
    include(".gitignore", sha(b"*\n"))

    plans = {row["id"]: row for row in project.experiments.plans()}
    runs = {row["id"]: row for row in project.experiments.runs()}
    verify_imports(project.datasets, plans, runs.values())
    versions = {row["id"] for row in project.datasets.list()}
    for key in versions:
        include(f"datasets/versions/{key}", key)
        manifest = project.datasets.get(key)
        if not versions.issuperset(manifest["parents"]):
            raise ValueError("Missing dataset parent")
        for item in manifest["files"]:
            digest = item["sha256"]
            include(f"datasets/objects/{digest}", digest, item["size"])

    for key, plan in plans.items():
        if "previous_plan" in plan and plan["previous_plan"] not in plans:
            raise ValueError("Missing previous study plan")
        if not versions.issuperset(plan["inputs"].values()):
            raise ValueError("Missing dataset used by a plan")
        include(f"experiments/plans/{key}", key)

    for key, run in runs.items():
        if run["plan_id"] not in plans:
            raise ValueError("Missing plan used by a run")
        include(f"experiments/runs/{key}", key)
        if run["status"] == "running":
            continue
        revision = run["revision"]
        include(f"experiments/outcomes/{key}/{revision}", revision)
    outcomes = root / "experiments/outcomes"
    if outcomes.is_symlink() or (outcomes.exists() and any(
            DIGEST.fullmatch(p.name) and p.name not in runs for p in outcomes.iterdir())):
        raise ValueError("Unbound experiment outcomes")

    decisions = {row["id"]: row for row in project.decisions.list()}
    for key, decision in decisions.items():
        plan_id = decision["plan_id"]
        previous = decision["supersedes"]
        if plan_id not in plans or (previous and decisions.get(previous, {}).get("plan_id") != plan_id):
            raise ValueError("Missing plan or superseded decision")
        for evidence in decision["comparison"]["evidence"]:
            run = runs.get(evidence["id"])
            # A snapshot can cite a still-running attempt which has since finished.
            if (not run or run["plan_id"] != plan_id or
                    evidence["revision"] not in (run["revision"], run["id"])):
                raise ValueError("Missing experiment evidence for a decision")
        include(f"decisions/{key}", key)

    counts = {"name": project.name, "dataset_versions": len(versions), "plans": len(plans),
              "runs": len(runs), "decisions": len(decisions),
              "unfinished": sum(run["status"] == "running" for run in runs.values())}
    return files, counts


def _scan(project: Project, target: Path | None = None):
    try:
        files, counts = _catalog(project)
        inventory = []
        for relative, (digest, stamp) in sorted(files.items()):
            source = project.root / relative
            if target is None:
                result = _transfer(source, expected=stamp)
            else:
                dest = target / relative
                dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with dest.open("xb") as output:
                    result = _transfer(source, output, stamp)
                    output.flush()
                    os.fsync(output.fileno())
            if result["sha256"] != digest:
                raise ValueError("Project file failed SHA-256 verification")
            inventory.append({"path": relative, **result})
        _check_stable(project, files, counts)
    except (OSError, KeyError, TypeError) as exc:
        raise ValueError("Missing, inaccessible or malformed project record") from exc
    digest = sha(canonical({"schema_version": "trialweft.handoff.v1", "files": inventory}))
    receipt = {"sha256": digest, "verified": True, "files": len(files),
               "bytes": sum(item["size"] for item in inventory), **counts}
    return receipt, files, counts


def _check_stable(project, files, counts):
    if _catalog(project) != (files, counts):
        raise ValueError("Project changed during handoff verification")


def verify(project: Project, digest: str) -> dict:
    """Verify all project records against a separately obtained inventory digest."""
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("Supply the full handoff SHA-256 digest")
    receipt, _, _ = _scan(project)
    if receipt["sha256"] != digest:
        raise ValueError("Project inventory differs from the handoff receipt")
    return receipt


def handoff(project: Project, destination: Path, *, include_unfinished: bool = False) -> dict:
    """Publish a verified project copy into a new directory outside this project."""
    destination = Path(destination).absolute()
    if any(path.is_symlink() for path in (destination, *destination.parents)):
        raise ValueError("Handoff cannot use a symlinked destination")
    destination = destination.resolve()
    if destination.exists() or not destination.parent.is_dir() or destination.is_relative_to(project.path):
        raise ValueError("Choose a new directory outside the project under an existing parent")
    with TemporaryDirectory(dir=destination.parent) as temporary:
        receipt, files, counts = _scan(project, Path(temporary) / ".trialweft")
        if counts["unfinished"] and not include_unfinished:
            raise ValueError("Unfinished runs found. Wait for outcomes or explicitly use --include-unfinished")
        verify(Project(temporary), receipt["sha256"])
        _check_stable(project, files, counts)
        _rename_new(temporary, destination)
    return receipt
