"""Shared scientific checks and the original local dry-run format."""

import re
from dataclasses import dataclass, asdict
from pathlib import Path
from urllib.parse import urlsplit

from .compare import markdown
from .git import git
from .hashing import DIGEST, canonical, sha

GIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
CHECKPOINT_ID = re.compile(r"rcp-[0-9a-f]{16}")
REF_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,79}")
DRY_RUN_HOLDS = ("Independent scientific review is pending.",
                 "Protected validation CI and human authorization are pending.",
                 "Private reviewer access and GitLab target have not been verified.")


@dataclass(frozen=True)
class Code:
    candidate: str
    tree: str
    target_branch: str
    target_base: str
    clean: bool


def resolve_code(repo: Path, candidate: str, target: str) -> Code:
    if not GIT_ID.fullmatch(candidate) or not REF_NAME.fullmatch(target):
        raise ValueError("Candidate must be a full Git ID and target a local branch")
    if git(repo, "rev-parse", "--verify", f"{candidate}^{{commit}}") != candidate:
        raise ValueError("Candidate must identify the exact commit")
    return Code(candidate, git(repo, "rev-parse", "--verify", f"{candidate}^{{tree}}"), target,
                git(repo, "rev-parse", "--verify", f"refs/heads/{target}^{{commit}}"),
                not git(repo, "status", "--porcelain", "--untracked-files=all"))


def plan(*, code: Code, checkpoint: str, research_commit: str, protocol_plan: str, report: dict, policy: dict,
         evidence: dict[str, str], input_ids: list[str], bundle_sha256: str,
         evidence_in_checkpoint: set[str], fixture_validation: list[str]) -> dict:
    """Evidence maps reviewed snapshot IDs to independently refreshed snapshot IDs."""
    if not CHECKPOINT_ID.fullmatch(checkpoint) or not GIT_ID.fullmatch(research_commit):
        raise ValueError("Promotion requires an exact native checkpoint and commit")
    for digest in [bundle_sha256, *input_ids, *evidence, *evidence.values(), *fixture_validation]:
        if not DIGEST.fullmatch(digest):
            raise ValueError("Invalid review digest")
    blockers = list(DRY_RUN_HOLDS)
    listed = {row["snapshot_id"] for group in ("baseline", "candidate")
              for collection in ("replicates", "excluded") for row in report[group][collection]}
    if not listed or listed != evidence.keys() or not listed <= evidence_in_checkpoint:
        blockers.append("Evidence is missing from the exact checkpoint or refresh results.")
    if any(reviewed != live for reviewed, live in evidence.items()):
        blockers.append("Live evidence changed after the checkpoint.")
    if report["status"] != "comparable":
        blockers.append("Comparison is blocked under the frozen protocol.")
    if "replication" in report and report["replication"]["status"] != "passed":
        blockers.append("The frozen statistical replication policy has not passed.")
    if not code.clean:
        blockers.append("Candidate workspace has dirty or untracked files.")
    tested = sorted({row["code_sha"] for row in report["candidate"]["replicates"] if row["code_sha"]})
    baseline = sorted({row["code_sha"] for row in report["baseline"]["replicates"] if row["code_sha"]})
    if tested != [code.candidate]:
        blockers.append("Candidate commit does not match evaluated implementation.")
    if not input_ids or not fixture_validation:
        blockers.append("Input or validation receipts are missing.")
    payload = {"schema_version": "researchflow.promotion.v1", "project_id": "researchflow-fixture",
               "scientific_checkpoint_id": checkpoint, "research_repo_commit": research_commit,
               "code": asdict(code), "tested_code_shas": tested, "baseline_code_shas": baseline,
               "protocol_revision": report["protocol"]["revision"], "native_protocol_plan_id": protocol_plan,
               "input_manifest_ids": sorted(input_ids),
               "evidence_snapshot_ids": sorted(listed), "evidence_refresh": dict(evidence),
               "comparison_report_sha256": sha(canonical(report)), "policy_digest": sha(canonical(policy)),
               "validation_receipt_ids": sorted(fixture_validation), "review_bundle_sha256": bundle_sha256,
               "checkpoint_evidence": sorted(evidence_in_checkpoint & listed), "blockers": blockers,
               "actor": "phase0-recorder", "publishable": False}
    digest = sha(canonical(payload))
    root = f"https://gitlab.example.invalid/researchflow/science/-/blob/{research_commit}"
    lines = ["# Draft: Evaluate the synthetic static-input candidate", "",
             "The paired-seed fixture measures whether the changed toy implementation improves the baseline.",
             f"Baseline implementation(s): {', '.join(baseline) or 'unknown'}.",
             f"Candidate commit `{code.candidate}`, tree `{code.tree}`, target base `{code.target_base}`.",
             f"Scientific checkpoint `{checkpoint}` at `{research_commit}`.", "",
             markdown(report), "", "## Reproduction and review", "",
             "The fixture recovers exact input bytes. Run the local acceptance suite using the bundled seeds.",
             "The code identities were asserted by fixture runs and require independent scientific review.",
             f"Promotion manifest SHA-256 `{digest}` and review bundle SHA-256 `{bundle_sha256}`.",
             "", "Proposed private links use a reserved example domain. Reviewer access is unverified.", "",
             f"- [Science checkpoint index]({root}/review/{checkpoint}/index.md)",
             f"- [Comparison and input manifest index]({root}/review/{checkpoint}/comparison.json)"]
    lines.extend(f"- [Evidence `{sid}`]({root}/review/{checkpoint}/evidence/{sid}.json)"
                 for sid in sorted(listed) if DIGEST.fullmatch(sid))
    for group in ("baseline", "candidate"):
        for row in report[group]["replicates"]:
            if re.fullmatch(r"[0-9a-f]{32}", row["run_id"]):
                url = row["run_url"]
                parts = urlsplit(url)
                if (parts.scheme == "http" and parts.hostname == "127.0.0.1"
                        and parts.username is None and not parts.query and "@" not in parts.fragment
                        and re.fullmatch(r"[A-Za-z0-9:/#._-]+", url)):
                    lines.append(f"- [Fixture MLflow run `{row['run_id']}`]({url})")
                else:
                    lines.append(f"- [Run record `{row['run_id']}`]({root}/review/{checkpoint}/mlflow/{row['run_id']}.md)")
    lines.extend(["", "## Publication blockers", "", *[f"- {item}" for item in blockers]])
    return {"manifest": payload, "manifest_sha256": digest, "mr_preview": "\n".join(lines) + "\n"}


def validate_plan(old: dict, current: dict) -> None:
    if old["manifest_sha256"] != sha(canonical(old["manifest"])):
        raise ValueError("Promotion manifest failed digest verification")
    if old["manifest_sha256"] != current["manifest_sha256"]:
        raise ValueError("Promotion plan is stale")
