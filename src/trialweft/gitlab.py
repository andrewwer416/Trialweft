"""Read-only preflight against existing GitLab resources, without a publishing credential."""

from pathlib import Path


def register(commands):
    client = commands.add_parser("gitlab", help="Inspect the configured enterprise GitLab instance")
    actions = client.add_subparsers(dest="action", required=True)
    fetch = actions.add_parser("fetch-review", help="Verify and download an existing signed review without publishing")
    fetch.add_argument("--project-config", type=Path, required=True)
    fetch.add_argument("--commit", required=True)
    fetch.add_argument("--manifest", required=True)
    fetch.add_argument("output", type=Path)
    check = actions.add_parser(
        "check", help="Read protected project settings via API with the configured read token")
    check.add_argument("--project-config", type=Path, required=True)


def _check_review(client, project):
    review = client.project_info(project.review_project_id)
    if (type(review.get("id")) is not int or review["id"] != project.review_project_id
            or review.get("path_with_namespace") != project.review_path or review.get("visibility") != "private"):
        raise ValueError("Review repository differs from the expected private project")


def check(config: Path):
    try:
        from researchflow.adapters.gitlab import GitLab, Project
        from researchflow.publication import protected_target
    except ModuleNotFoundError:
        raise ValueError("GitLab checks require trialweft[integrations]") from None
    project = Project.from_file(config)
    client = GitLab(project, "read")
    head = protected_target(client, project)
    _check_review(client, project)
    branch = client.branch(project.review_project_id, project.review_branch)
    if branch.get("name") != project.review_branch or branch.get("protected") is not True:
        raise ValueError("Review branch must be protected")
    return {"gitlab_url": project.gitlab_url, "code": project.code_path, "target_branch": project.target_branch,
            "target_sha": head, "review": project.review_path, "review_branch": project.review_branch,
            "ci_revision": project.ci_revision, "policy_digest": project.digest, "mode": project.mode,
            "checks": ["private projects", "protected refs", "pinned CI configuration", "successful pipeline required"],
            "read_only": True, "publication_authorized": False}


def fetch_review(config: Path, commit: str, digest: str, output: Path):
    """Retrieve an immutable, signed review as untrusted local records, without extracting it."""
    from tempfile import TemporaryDirectory
    import os

    from researchflow.datasets import _rename_new
    from researchflow.hashing import DIGEST, read_json, sha
    try:
        from researchflow.adapters.gitlab import GitLab, Project
        from researchflow.publication import GIT_ID, verified_plan, verify_authorization
    except ModuleNotFoundError:
        raise ValueError("GitLab review recovery requires trialweft[integrations]") from None

    if not GIT_ID.fullmatch(commit) or not DIGEST.fullmatch(digest):
        raise ValueError("Supply a full review commit and SHA-256 manifest digest")
    if (output.exists() or not output.parent.is_dir()
            or any(part.is_symlink() for part in (output, *output.parents))):
        raise ValueError("Select a new output directory under an existing parent")
    project = Project.from_file(config)
    client = GitLab(project, "read")
    _check_review(client, project)
    with TemporaryDirectory(dir=output.parent) as stage:
        def read(filename):
            data = client.review_bytes(f"review/{digest}/{filename}", commit)
            if not data:
                raise ValueError("Required review files unavailable at that commit")
            with (Path(stage) / filename).open("xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            return data
        identity = read_json(read("manifest.json"))
        if not isinstance(identity, dict) or set(identity) != {"manifest", "manifest_sha256"}:
            raise ValueError("Unexpected review manifest envelope")
        try:
            actual, manifest = verified_plan(identity, project)
        except (KeyError, TypeError):
            raise ValueError("Malformed review manifest") from None
        if actual != digest:
            raise ValueError("The requested review identity differs from the ledger")
        # Historical signature verification grants no authority to publish or merge now.
        grant = read_json(read("authorization.json"))
        verify_authorization(grant, project, digest, fresh=False)
        for name, field in (("comparison.json", "comparison_report_sha256"), ("review.zip", "review_bundle_sha256")):
            if sha(read(name)) != manifest[field]:
                raise ValueError("Retained review files differ from the signed record")
        _rename_new(stage, output)
    return {"review_commit": commit, "manifest_sha256": digest, "signature": "historical",
            "publication_authorized": False, "destination": str(output), "read_only": True,
            "research_commit": manifest["research_repo_commit"], "bundle_sha256": manifest["review_bundle_sha256"]}
