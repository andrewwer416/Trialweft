"""Recoverable GitLab publication, observation and protected CI validation."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from html import escape
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .adapters.gitlab import GitLab, Project
from .compare import markdown
from .git import git
from .hashing import DIGEST, Store, canonical, read_file, read_json, sha
from .models import matches
from .promotion import CHECKPOINT_ID, DRY_RUN_HOLDS, GIT_ID, validate_plan
from .promotion_git import push_candidate
from .review_bundle import MAX_ZIP

MANIFEST_SCHEMA = "researchflow.promotion.v2"
AUTH_SCHEMA = "researchflow.promotion-authorization.v1"
OPERATION_SCHEMA = "researchflow.promotion-operation.v1"
OBSERVATION_SCHEMA = "researchflow.promotion-observation.v1"
SIGNATURE = re.compile(r"[0-9a-f]{128}")


def require_operator_paths(code_repo: Path, research_repo: Path, *paths: Path) -> None:
    roots = code_repo.resolve(), research_repo.resolve()
    if any(path.resolve().is_relative_to(root) for path in paths for root in roots):
        raise ValueError("Trusted project, tracking, authorization and operation files must be outside both worktrees")


def _check_project(client: GitLab, project_id: int, path: str, *, private: bool) -> dict:
    actual = client.project_info(project_id)
    if type(actual.get("id")) is not int or actual["id"] != project_id or actual.get("path_with_namespace") != path:
        raise ValueError("GitLab project identity differs from trusted configuration")
    if private and actual.get("visibility") != "private":
        raise ValueError("Scientific promotion requires private GitLab projects")
    return actual


def protected_target(client: GitLab, project: Project) -> str:
    details = _check_project(client, project.code_project_id, project.code_path, private=True)
    if (details.get("ci_config_path") != project.ci_config_path
            or details.get("only_allow_merge_if_pipeline_succeeds") is not True):
        raise ValueError("GitLab project does not confirm the approved external CI configuration and required pipeline")
    if project.mode != "fixture" and details.get("http_url_to_repo") != project.git_remote:
        raise ValueError("GitLab code transport URL differs from the approved project")
    ci = _check_project(client, project.ci_project_id, project.ci_path, private=True)
    external = client.branch(project.ci_project_id, project.ci_branch)
    ci_file = client.protected_ci_bytes()
    if (ci.get("default_branch") != project.ci_branch or external.get("name") != project.ci_branch
            or external.get("protected") is not True or external["commit"]["id"] != project.ci_revision
            or ci_file is None or sha(ci_file) != project.ci_file_sha256):
        raise ValueError("The approved protected external CI ref or file changed")
    branch = client.branch(project.code_project_id, project.target_branch)
    if branch.get("name") != project.target_branch or branch.get("protected") is not True:
        raise ValueError("GitLab target branch is not protected under the approved name")
    commit = branch["commit"]["id"]
    if not matches(GIT_ID, commit):
        raise ValueError("GitLab target branch has an invalid commit")
    return commit


def configured_plan(dry_run: dict, report: dict, project: Project, client: GitLab, science: dict) -> dict:
    base = dry_run["manifest"]
    blockers = [blocker for blocker in base["blockers"] if blocker not in DRY_RUN_HOLDS]
    if base["code"]["target_branch"] != project.target_branch:
        raise ValueError("Requested target differs from the approved GitLab target")
    _check_project(client, project.review_project_id, project.review_path, private=True)
    if protected_target(client, project) != base["code"]["target_base"]:
        blockers.append("GitLab target head differs from the reviewed target base.")
    reproduction = report["protocol"]["reproduction_mode"]
    if reproduction not in project.reproduction_modes:
        blockers.append("The frozen reproducibility mode is outside the trusted project policy.")
    if reproduction == "statistical replication" and "replication" not in report:
        blockers.append("The frozen protocol lacks a statistical replication policy.")
    manifest = {**base, "schema_version": MANIFEST_SCHEMA, "project_id": project.project_id,
                "policy_digest": project.digest, "mode": project.mode, "code_project_id": project.code_project_id,
                "review_project_id": project.review_project_id, "actor": f"gitlab-user-{project.publisher_user_id}",
                "reproduction_mode": reproduction, "science": science,
                "blockers": blockers, "ready_for_authorization": not blockers}
    digest = sha(canonical(manifest))
    return {"manifest": manifest, "manifest_sha256": digest, "comparison": report,
            "source_branch": _source_branch(digest), "mr_preview": _review_summary(manifest, report)}


def _source_branch(digest: str) -> str:
    return f"researchflow/{digest}"


def verified_plan(document: dict, project: Project) -> tuple[str, dict]:
    if not isinstance(document, dict) or not isinstance(document.get("manifest"), dict):
        raise ValueError("Invalid GitLab promotion manifest")
    manifest, digest = document["manifest"], document.get("manifest_sha256")
    if (not matches(DIGEST, digest) or sha(canonical(manifest)) != digest
            or manifest.get("schema_version") != MANIFEST_SCHEMA or manifest.get("project_id") != project.project_id
            or manifest.get("policy_digest") != project.digest or manifest.get("mode") != project.mode
            or manifest.get("code_project_id") != project.code_project_id
            or manifest.get("review_project_id") != project.review_project_id):
        raise ValueError("Promotion manifest is invalid or does not bind the trusted GitLab project")
    code = manifest["code"]
    evidence = manifest["evidence_snapshot_ids"]
    science = manifest.get("science")
    if (not isinstance(code, dict) or not isinstance(evidence, list)
            or not isinstance(science, dict) or any(not isinstance(science.get(field), str) or not science[field]
                                                    for field in ("motivation", "scope"))
            or manifest.get("ready_for_authorization") is not True or manifest.get("blockers") != []
            or code.get("clean") is not True or code.get("target_branch") != project.target_branch
            or any(not matches(GIT_ID, code.get(field)) for field in ("candidate", "tree", "target_base"))
            or manifest["tested_code_shas"] != [code["candidate"]]
            or not matches(GIT_ID, manifest["research_repo_commit"])
            or not matches(CHECKPOINT_ID, manifest["scientific_checkpoint_id"])
            or any(not matches(DIGEST, manifest.get(field)) for field in
                   ("protocol_revision", "review_bundle_sha256", "comparison_report_sha256"))
            or not evidence or any(not matches(DIGEST, value) for value in evidence)
            or set(evidence) != set(manifest["checkpoint_evidence"])
            or manifest["evidence_refresh"] != {value: value for value in evidence}
            or not manifest["input_manifest_ids"] or any(not matches(DIGEST, value) for value in manifest["input_manifest_ids"])
            or manifest["reproduction_mode"] not in project.reproduction_modes):
        raise ValueError("Promotion manifest fails required scientific, evidence, or code checks")
    return digest, manifest


def verify_authorization(grant: dict, project: Project, digest: str, *, fresh: bool = True) -> None:
    fields = {"schema_version", "manifest_sha256", "policy_digest", "reviewer_user_id", "scientific_review_sha256",
              "expires_at", "signature"}
    if (not isinstance(grant, dict) or grant.keys() != fields or grant["schema_version"] != AUTH_SCHEMA
            or grant["manifest_sha256"] != digest or grant["policy_digest"] != project.digest
            or type(grant["reviewer_user_id"]) is not int or grant["reviewer_user_id"] != project.reviewer_user_id
            or not matches(DIGEST, grant["scientific_review_sha256"]) or not matches(SIGNATURE, grant["signature"])):
        raise ValueError("Human authorization must bind the exact promotion, policy and scientific review")
    try:
        expiration = datetime.fromisoformat(grant["expires_at"])
        if expiration.utcoffset() is None or (fresh and expiration <= datetime.now(timezone.utc)):
            raise ValueError
        public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(project.authorization_public_key))
        unsigned = {key: value for key, value in grant.items() if key != "signature"}
        public_key.verify(bytes.fromhex(grant["signature"]), canonical(unsigned))
    except (TypeError, ValueError, InvalidSignature):
        raise ValueError("Human authorization signature or expiration is invalid") from None


class Operations:
    def __init__(self, root: Path):
        if root.is_symlink():
            raise ValueError("Promotion operation directory cannot be a symlink")
        self.root = root.resolve()

    def path(self, digest: str) -> Path:
        if not matches(DIGEST, digest):
            raise ValueError("Promotion operations require a full manifest digest")
        return self.root / f"{digest}.json"

    def read(self, digest: str) -> dict:
        operation = read_json(read_file(self.path(digest)))
        if operation.get("schema_version") != OPERATION_SCHEMA or operation.get("manifest_sha256") != digest:
            raise ValueError("Invalid promotion operation receipt")
        return operation

    @contextmanager
    def locked(self, digest: str):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o022:
            raise ValueError("Promotion operation directory must be operator-owned and protected")
        name = self.path(digest).with_suffix(".lock")
        fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another publisher holds the promotion lock") from None
            yield

    def write(self, digest: str, operation: dict) -> None:
        # Atomically preserve either the old receipt or the complete new state.
        with NamedTemporaryFile(dir=self.root, delete=False) as temporary:
            temporary.write(canonical(operation))
            temporary.flush()
            os.fsync(temporary.fileno())
            name = Path(temporary.name)
        try:
            os.replace(name, self.path(digest))
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            name.unlink(missing_ok=True)


def _review_summary(manifest: dict, report: dict) -> str:
    code = manifest["code"]
    baseline = ", ".join(manifest["baseline_code_shas"])
    comparisons = markdown(report)
    motivation = _plain_markdown(manifest["science"]["motivation"])
    scope = _plain_markdown(manifest["science"]["scope"])
    return (f"# Scientific review for {manifest['project_id']}\n\n"
            f"**Motivation** {motivation}\n\n**Scope** {scope}\n\n"
            f"Baseline `{baseline}` and candidate `{code['candidate']}` are compared under the frozen protocol "
            f"`{manifest['protocol_revision']}`. The candidate tree is `{code['tree']}`.\n\n"
            f"{comparisons}\n"
            f"Checkpoint `{manifest['scientific_checkpoint_id']}` at `{manifest['research_repo_commit']}`.\n\n"
            f"Retained evidence and native recovery are in `review.zip`. Apply the frozen "
            f"{manifest['reproduction_mode']} policy to the retained inputs. The report lists exclusions and variability.\n\n"
            "Human scientific review and protected CI govern promotion.\n")


def _plain_markdown(value: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+!|])", r"\\\1", escape(value, quote=False)).replace("@", "&#64;")


def _review_files(document: dict, grant: dict, bundle: Path) -> dict[str, bytes]:
    digest, manifest, report = document["manifest_sha256"], document["manifest"], document["comparison"]
    archive = read_file(bundle, limit=MAX_ZIP)
    if sha(archive) != manifest["review_bundle_sha256"] or sha(canonical(report)) != manifest["comparison_report_sha256"]:
        raise ValueError("Review bundle or scientific comparison changed after planning")
    root = f"review/{digest}"
    return {f"{root}/manifest.json": canonical({"manifest_sha256": digest, "manifest": manifest}),
            f"{root}/authorization.json": canonical(grant), f"{root}/review.zip": archive,
            f"{root}/comparison.json": canonical(report),
            f"{root}/index.md": _review_summary(manifest, report).encode()}


def _review_copy(project: Project, publisher: GitLab, reviewer: GitLab, digest: str,
                 files: dict[str, bytes]) -> str:
    root = f"review/{digest}"
    metadata = publisher.review_file(f"{root}/manifest.json", project.review_branch)
    if metadata is None:
        commit = publisher.publish_review(files, digest)
    else:
        commit = metadata.get("last_commit_id")
    if not matches(GIT_ID, commit):
        raise ValueError("Review publication returned an invalid Git commit")
    for path, expected in files.items():
        if reviewer.review_bytes(path, commit) != expected:
            raise ValueError("Independent reviewer could not verify the immutable review bytes")
    return commit


def _review_link(project: Project, digest: str, commit: str, name: str) -> str:
    return f"{project.gitlab_url}/{project.review_path}/-/blob/{commit}/review/{digest}/{name}"


def _marker(digest: str) -> str:
    return f"<!-- researchflow:sha256:{digest} -->"


def _describe(project: Project, document: dict, commit: str) -> str:
    digest, manifest, report = document["manifest_sha256"], document["manifest"], document["comparison"]
    text = _review_summary(manifest, report)
    links = [("Checkpoint and review instructions", "index.md"), ("Scientific comparison", "comparison.json"),
             ("Exact promotion manifest", "manifest.json"), ("Retained evidence and native recovery", "review.zip")]
    lines = [text, *[f"- [{label}]({_review_link(project, digest, commit, path)})" for label, path in links]]
    for arm in ("baseline", "candidate"):
        for row in report[arm]["replicates"]:
            url = quote(row["run_url"], safe=":/%#?&=._-[]@")
            lines.append(f"- [MLflow run {row['run_id']}](<{url}>)")
    lines.extend(["", _marker(digest)])
    return "\n".join(lines) + "\n"


def _same_description(current: object, expected: str) -> bool:
    return isinstance(current, str) and current.replace("\r\n", "\n").rstrip("\n") == expected.rstrip("\n")


def _mr_identity(item: dict, project: Project, digest: str, *, code_sha: str | None = None,
                 require_draft: bool = False, expected_description: str | None = None) -> dict:
    iid = item.get("iid")
    description = item.get("description")
    if (type(iid) is not int or iid <= 0 or item.get("source_project_id") != project.code_project_id
            or item.get("target_project_id") != project.code_project_id
            or item.get("source_branch") != _source_branch(digest) or item.get("target_branch") != project.target_branch
            or not isinstance(description, str) or _marker(digest) not in description.splitlines()
            or (code_sha is not None and item.get("sha") != code_sha)
            or (require_draft and (item.get("draft") is not True or item.get("state") != "opened"))):
        raise ValueError("GitLab merge request does not match the authorized operation")
    url = f"{project.gitlab_url}/{project.code_path}/-/merge_requests/{iid}"
    if item.get("web_url") != url:
        raise ValueError("GitLab merge request URL differs from its approved project")
    if expected_description is not None and not _same_description(description, expected_description):
        raise ValueError("GitLab merge request description differs from the authorized review links")
    return {"project_id": project.code_project_id, "iid": iid, "web_url": url, "source_sha": item.get("sha"),
            "state": item.get("state"), "draft": item.get("draft") is True}


def publish(project: Project, planned: dict, current: dict, authorization: dict, operations: Operations,
            code_repo: Path, bundle: Path, *, confirm_mr_absent: bool = False) -> dict:
    digest, manifest = verified_plan(planned, project)
    verify_authorization(authorization, project, digest)
    validate_plan(planned, current)
    verified_plan(current, project)
    publisher, reviewer, reader = GitLab(project, "publish"), GitLab(project, "review"), GitLab(project, "read")
    if publisher.user() != project.publisher_user_id or reviewer.user() != project.reviewer_user_id:
        raise ValueError("GitLab publisher and reviewer must authenticate as the distinct approved users")
    _check_project(publisher, project.review_project_id, project.review_path, private=True)
    _check_project(reviewer, project.review_project_id, project.review_path, private=True)
    code = manifest["code"]
    branch = _source_branch(digest)
    files = _review_files(current, authorization, bundle)
    operation = {"schema_version": OPERATION_SCHEMA, "manifest_sha256": digest, "project_id": project.project_id,
                 "policy_digest": project.digest, "source_branch": branch, "authorization_sha256": sha(canonical(authorization))}

    def check_target() -> None:
        if protected_target(reader, project) != code["target_base"]:
            raise ValueError("Promotion is stale because the protected GitLab target moved")

    with operations.locked(digest):
        if operations.path(digest).exists():
            saved = operations.read(digest)
            if any(saved.get(key) != value for key, value in operation.items()):
                raise ValueError("Saved promotion operation differs from its authorized intent")
            operation = saved
        else:
            operations.write(digest, operation)
        check_target()
        review_commit = _review_copy(project, publisher, reviewer, digest, files)
        if operation.get("review_commit", review_commit) != review_commit:
            raise ValueError("Private review ref was replaced after verification")
        operation.update(review_commit=review_commit, reviewer_user_id=project.reviewer_user_id,
                         review_bundle_sha256=manifest["review_bundle_sha256"],
                         review_url=_review_link(project, digest, review_commit, "index.md"))
        operations.write(digest, operation)
        check_target()
        before = publisher.branch(project.code_project_id, branch, optional=True)
        if before is not None and (before.get("name") != branch or before["commit"]["id"] != code["candidate"]):
            raise ValueError("GitLab candidate branch has a different commit")
        push_candidate(project, code_repo, code["candidate"], code["tree"], branch)
        after = publisher.branch(project.code_project_id, branch)
        if after.get("name") != branch or after["commit"]["id"] != code["candidate"]:
            raise ValueError("GitLab API did not confirm the authorized source branch")
        operation["pushed_sha"] = code["candidate"]
        operations.write(digest, operation)
        check_target()
        recorded = "merge_request" in operation
        description = _describe(project, current, review_commit)
        if recorded:
            existing = publisher.merge_request(operation["merge_request"]["iid"])
        else:
            matches_remote = publisher.matching_merge_requests(branch)
            if len(matches_remote) > 1:
                raise ValueError("More than one GitLab merge request matches the operation branch")
            if matches_remote:
                existing = publisher.merge_request(matches_remote[0]["iid"])
            else:
                if operation.get("mr_post_pending") and not confirm_mr_absent:
                    raise ValueError("A previous draft request is unresolved; reconcile its GitLab outcome before retrying")
                if operation.get("mr_post_pending"):
                    operation["mr_absence_confirmations"] = operation.get("mr_absence_confirmations", 0) + 1
                operation["mr_post_pending"] = True
                operations.write(digest, operation)
                existing = publisher.create_draft(branch, f"Scientific promotion {digest[:12]}", description)
        operation["merge_request"] = _mr_identity(existing, project, digest, code_sha=code["candidate"],
                                                   require_draft=not recorded, expected_description=description)
        operation.pop("mr_post_pending", None)
        operations.write(digest, operation)
    return operation


def _load_published(project: Project, client: GitLab, digest: str, operation: dict) -> dict:
    if operation.get("policy_digest") != project.digest or not matches(GIT_ID, operation.get("review_commit")):
        raise ValueError("Operation lacks an immutable review commit under the approved policy")
    _check_project(client, project.review_project_id, project.review_path, private=True)
    root, commit = f"review/{digest}", operation["review_commit"]
    manifest_bytes = client.review_bytes(f"{root}/manifest.json", commit)
    grant_bytes = client.review_bytes(f"{root}/authorization.json", commit)
    if manifest_bytes is None or grant_bytes is None:
        raise ValueError("Published manifest or human authorization is unavailable")
    document = read_json(manifest_bytes)
    published_digest, manifest = verified_plan(document, project)
    if published_digest != digest:
        raise ValueError("Published review manifest differs from the requested operation")
    grant = read_json(grant_bytes)
    if sha(grant_bytes) != operation.get("authorization_sha256"):
        raise ValueError("Published human authorization differs from the operation receipt")
    verify_authorization(grant, project, digest, fresh=False)
    comparison = client.review_bytes(f"{root}/comparison.json", commit)
    bundle = client.review_bytes(f"{root}/review.zip", commit)
    if (comparison is None or sha(comparison) != manifest["comparison_report_sha256"]
            or bundle is None or sha(bundle) != manifest["review_bundle_sha256"]):
        raise ValueError("Published scientific review bytes are missing or changed")
    result = read_json(comparison)
    if (manifest["reproduction_mode"] == "statistical replication"
            and result.get("replication", {}).get("status") != "passed"):
        raise ValueError("Published comparison lacks a passing frozen statistical replication policy")
    return {**document, "comparison": result}


def validate_ci(project: Project, operations: Operations, digest: str, code_repo: Path,
                *, mr_iid: int | None = None) -> dict:
    client = GitLab(project, "read")
    operation = operations.read(digest)
    document = _load_published(project, client, digest, operation)
    manifest = document["manifest"]
    code = manifest["code"]
    if protected_target(client, project) != code["target_base"]:
        raise ValueError("Promotion is stale because the protected GitLab target moved")
    saved_iid = operation.get("merge_request", {}).get("iid")
    iid = saved_iid if mr_iid is None else mr_iid
    if (type(iid) is not int or iid <= 0 or (saved_iid is not None and saved_iid != iid)
            or operation.get("pushed_sha") != code["candidate"]):
        raise ValueError("Protected CI requires the exact promotion merge request and recorded candidate push")
    item = client.merge_request(iid)
    receipt = _mr_identity(item, project, digest, code_sha=code["candidate"],
                           expected_description=_describe(project, document, operation["review_commit"]))
    source = client.branch(project.code_project_id, _source_branch(digest))
    if (source.get("name") != _source_branch(digest) or source["commit"]["id"] != code["candidate"]
            or git(code_repo, "--no-replace-objects", "rev-parse", "--verify", "HEAD^{commit}") != code["candidate"]
            or git(code_repo, "--no-replace-objects", "rev-parse", "--verify", "HEAD^{tree}") != code["tree"]
            or git(code_repo, "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("Promotion is stale because the checked-out source commit or tree changed")
    return {"schema_version": "researchflow.promotion-ci.v1", "manifest_sha256": digest,
            "target_base": code["target_base"], "candidate_tree": code["tree"], "verified": True, "merge_request": receipt}


def observe(project: Project, operations: Operations, digest: str) -> dict:
    client = GitLab(project, "read")
    operation = operations.read(digest)
    document = _load_published(project, client, digest, operation)
    manifest = document["manifest"]
    code = manifest["code"]
    target = protected_target(client, project)
    item = client.merge_request(operation["merge_request"]["iid"])
    mr = _mr_identity(item, project, digest)
    source = client.branch(project.code_project_id, _source_branch(digest), optional=True)
    sha_now = source["commit"]["id"] if source is not None else None
    source_stale = (mr["source_sha"] != code["candidate"]
                    or (source is not None and (source.get("name") != _source_branch(digest) or sha_now != code["candidate"]))
                    or (source is None and mr["state"] == "opened"))
    target_stale = target != code["target_base"] and mr["state"] == "opened"
    links_current = _same_description(item.get("description"), _describe(project, document, operation["review_commit"]))
    stale = source_stale or target_stale or not links_current
    pipeline = item.get("head_pipeline") or {}
    pipeline_verified = (pipeline.get("sha") == code["candidate"] and type(pipeline.get("id")) is int
                         and isinstance(pipeline.get("status"), str) and not stale)
    approvals = client.approvals(mr["iid"])
    approval_current = (isinstance(approvals, dict) and type(approvals.get("approved")) is bool
                        and not stale)
    merge_sha = item.get("merge_commit_sha") if mr["state"] == "merged" else None
    observation = {"schema_version": OBSERVATION_SCHEMA, "manifest_sha256": digest, "merge_request": mr,
                   "stale": stale, "review_links_current": links_current,
                   "observed_target_sha": target, "observed_source_sha": sha_now,
                   "pipeline": {"status": pipeline["status"] if pipeline_verified else "unknown",
                                "sha": pipeline["sha"] if pipeline_verified else None,
                                "id": pipeline["id"] if pipeline_verified else None},
                   "approval": {"state": ("approved" if approvals["approved"] else "pending") if approval_current else "unknown"},
                   "merge": {"state": mr["state"], "commit": merge_sha if matches(GIT_ID, merge_sha) else None}}
    identity = Store(operations.root / "observations").put(canonical(observation))
    return {**observation, "observation_sha256": identity}
