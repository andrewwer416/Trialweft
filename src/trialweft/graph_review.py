"""Verify a previously fetched GitLab review offline and index historical claims only."""

from pathlib import Path

from researchflow.hashing import DIGEST, canonical, read_file, read_json, sha

from .knowledge import ALIAS


def _comparison(report, manifest):
    """Cross-check the signed summary without trusting names, URLs or prose."""
    from researchflow.compare import Protocol, _summarize
    from researchflow.input_provenance import PINNED_INPUTS

    protocol = Protocol(**report["protocol"])
    protocol.validate()
    if (report["schema_version"] != "researchflow.comparison.v1"
            or report["status"] != "comparable" or report["blockers"] != []
            or protocol.revision != manifest["protocol_revision"]
            or protocol.reproduction_mode != manifest["reproduction_mode"]
            or [protocol.baseline_code_sha] != manifest["baseline_code_shas"]
            or ("replication" in report and report["replication"]["status"] != "passed")
            or (protocol.reproduction_mode == "statistical replication" and "replication" not in report)):
        raise ValueError

    inputs = {protocol.input_identity} if protocol.input_type in PINNED_INPUTS else set()
    snapshots = {}
    lines, paired = [], []
    for arm, commit in (("baseline", protocol.baseline_code_sha), ("candidate", manifest["code"]["candidate"])):
        group = report[arm]
        rows, excluded = group["replicates"], group["excluded"]
        if (not isinstance(rows, list) or not isinstance(excluded, list)
                or len(rows) < protocol.min_replicates or type(group["count"]) is not int
                or group["count"] != len(rows) or type(group["submitted"]) is not int
                or group["submitted"] != len(rows) + len(excluded)):
            raise ValueError
        for eligibility, records in (("eligible", rows), ("excluded", excluded)):
            for row in records:
                key = row["snapshot_id"]
                if key in snapshots:
                    raise ValueError
                snapshots[key] = (arm, eligibility)
        for row in rows:
            if row["code_sha"] != commit or type(row["value"]) not in (int, float):
                raise ValueError
            inputs.add(row["input_manifest_id"])
        if protocol.design == "paired":
            samples = {row["seed"]: row["value"] for row in rows}
            if len(samples) != len(rows):
                raise ValueError
            paired.append(samples)
        mean, sd = _summarize([row["value"] for row in rows])
        if (type(group["mean"]) not in (int, float) or isinstance(group["sample_sd"], bool)
                or (group["mean"], group["sample_sd"]) != (mean, sd)):
            raise ValueError
        lines.append(f"{arm.capitalize()} mean {mean}, sample SD {sd if sd is not None else 'unavailable'}, "
                     f"{len(rows)} eligible and {len(excluded)} excluded.")
    if paired:
        left, right = paired
        if left.keys() != right.keys():
            raise ValueError
        mean, sd = _summarize([right[seed] - left[seed] for seed in sorted(left)])
        if canonical(report["paired_differences"]) != canonical({"count": len(left), "mean": mean, "sample_sd": sd}):
            raise ValueError
    delta = report["difference_candidate_minus_baseline"]
    if (type(delta) not in (int, float) or delta != report["candidate"]["mean"] - report["baseline"]["mean"]
            or sorted(snapshots) != sorted(manifest["evidence_snapshot_ids"])
            or sorted(inputs) != sorted(manifest["input_manifest_ids"])):
        raise ValueError
    lines.append(f"Candidate minus baseline {delta}.")
    return protocol, " ".join(lines), snapshots


def review_records(alias: str, root: Path, config: Path, digest: str) -> tuple[list[dict], list[dict]]:
    """Read four fixed files under a trusted local root. Never interpret the ZIP."""
    try:
        from researchflow.adapters.gitlab import Project
        from researchflow.publication import verified_plan, verify_authorization
        from researchflow.review_bundle import MAX_ZIP
    except ImportError:
        raise ValueError("Review graphs require trialweft[integrations]") from None

    if (not isinstance(alias, str) or not ALIAS.fullmatch(alias)
            or not isinstance(digest, str) or not DIGEST.fullmatch(digest)):
        raise ValueError("Expected a valid project alias and full review manifest SHA-256")
    try:
        if any(part.is_symlink() for path in (root, config) for part in (path, *path.parents)):
            raise ValueError
        project = Project.from_file(config)
        envelope = read_json(read_file(root / "manifest.json"))
        if not isinstance(envelope, dict) or envelope.keys() != {"manifest", "manifest_sha256"}:
            raise ValueError
        actual, manifest = verified_plan(envelope, project)
        if (actual != digest or type(manifest["code_project_id"]) is not int
                or type(manifest["review_project_id"]) is not int):
            raise ValueError
        grant = read_json(read_file(root / "authorization.json"))
        verify_authorization(grant, project, digest, fresh=False)
        data = read_file(root / "comparison.json")
        if (sha(data) != manifest["comparison_report_sha256"]
                or sha(read_file(root / "review.zip", limit=MAX_ZIP)) != manifest["review_bundle_sha256"]):
            raise ValueError
        report = read_json(data)
        if data != canonical(report):
            raise ValueError
        protocol, summary, observations = _comparison(report, manifest)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, OSError, RecursionError):
        raise ValueError("Cannot verify the historical review against its policy, manifest and files") from None

    nodes, edges = [], []
    citation = f"{alias} / Historical GitLab review {digest}"
    project_id = f"{alias}:project:root"

    def edge(source, relation, target):
        edges.append({"source": source, "relation": relation, "target": target})

    def add(kind, key, title, text, identity):
        node_id = f"{alias}:{kind}:{key}"
        nodes.append({"id": node_id, "project": alias, "kind": kind, "title": title,
                      "text": text, "source": citation, "digest": identity, "status": "historical"})
        if kind != "project":
            edge(project_id, "contains", node_id)
        return node_id

    add("project", "root", f"Historical GitLab review · {alias}",
        "Offline signed review. Historical evidence only. No present publication or merge authority.", project.digest)
    review = add("review", digest, f"Signed review · {digest[:12]}",
                 f"Historical signature verified against policy {project.digest}. "
                 f"Authorization record SHA-256 {sha(canonical(grant))}. "
                 f"Candidate commit {manifest['code']['candidate']}. Baseline commit {protocol.baseline_code_sha}. "
                 "No current approval or publication implied.", digest)
    result_id = manifest["comparison_report_sha256"]
    comparison = add("review_comparison", result_id, "Historical baseline and candidate comparison",
                     f"Reported comparable in a {protocol.design} study. {summary} "
                     "Consult comparison.json for metric, units and exclusions.", result_id)
    edge(review, "reports_comparison", comparison)
    direction = protocol.direction if protocol.direction in {"higher", "lower"} else "see comparison.json"
    frozen = add("review_protocol", protocol.revision, "Frozen comparison protocol",
                 f"Historical {protocol.design} study. Metric direction {direction}. "
                 f"Reproduction mode {protocol.reproduction_mode}. Evaluation {protocol.evaluation_id}.",
                 protocol.revision)
    edge(comparison, "uses_protocol", frozen)
    checkpoint = manifest["scientific_checkpoint_id"]
    science = add("review_checkpoint", checkpoint, f"Research checkpoint · {checkpoint}",
                  f"Reported historical checkpoint {checkpoint} at research commit {manifest['research_repo_commit']}.", "")
    edge(review, "cites_checkpoint", science)
    archive = manifest["review_bundle_sha256"]
    bundle = add("review_bundle", archive, "Retained review archive",
                 "Hash verified against the historical record. Archive contents were not inspected.", archive)
    edge(review, "retains_bundle", bundle)
    for key in sorted(manifest["input_manifest_ids"]):
        item = add("review_input", key, f"Input manifest · {key[:12]}", f"Historical input manifest {key}.", key)
        edge(comparison, "uses_input", item)
    for key, (arm, eligibility) in sorted(observations.items()):
        item = add("review_evidence", key, f"{arm.capitalize()} snapshot · {key[:12]}",
                   f"Historical {arm} submission {key} marked {eligibility} in this comparison.", key)
        edge(comparison, "cites_snapshot", item)
    return nodes, edges
