"""A local signed review is historical evidence, never a live approval."""

from dataclasses import asdict
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from researchflow.adapters.gitlab import Project
from researchflow.compare import Protocol
from researchflow.hashing import canonical, read_json, sha
from researchflow.publication import AUTH_SCHEMA, MANIFEST_SCHEMA
from trialweft.graph_review import review_records
from trialweft.knowledge import KnowledgeGraph
from trialweft.portfolio import portfolio


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Historical review indexing must stay offline and leave the archive unopened")

    monkeypatch.setattr("researchflow.adapters.gitlab.GitLab.__init__", forbidden)
    monkeypatch.setattr("zipfile.ZipFile.__init__", forbidden)
    for role in ("READ", "PUBLISH", "REVIEW"):
        monkeypatch.delenv(f"RESEARCHFLOW_GITLAB_{role}_TOKEN", raising=False)

    key = Ed25519PrivateKey.generate()
    root = tmp_path / "review"
    root.mkdir()
    config = tmp_path / "policy.json"
    config.write_bytes(canonical({
        "schema_version": "researchflow.gitlab-project.v1", "mode": "existing", "project_id": "lab",
        "gitlab_url": "https://example.invalid", "code_project_id": 1, "code_path": "lab/code",
        "review_project_id": 2, "review_path": "lab/review", "review_branch": "ledger", "target_branch": "main",
        "ci_config_path": "validation.yaml@lab/ci", "ci_project_id": 3, "ci_branch": "main",
        "ci_revision": "b" * 40, "ci_file_sha256": "a" * 64, "publisher_user_id": 20, "reviewer_user_id": 30,
        "authorization_public_key": key.public_key().public_bytes_raw().hex(), "tracking_config_sha256": "d" * 64,
        "reproduction_modes": ["exact input recovery"]}))
    project = Project.from_file(config)
    protocol = Protocol(revision="", evaluation_id="e" * 64, metric="PRIVATE_METRIC", metric_version="1",
                        units="PRIVATE_UNIT", direction="higher", min_replicates=1, input_type="immutable_file_manifest",
                        input_identity="d" * 64, baseline_code_sha="c" * 40).freeze()

    def group(value, code, snapshot):
        row = dict(code_sha=code, seed="1", snapshot_id=snapshot, input_manifest_id=protocol.input_identity,
                   value=value, run_url="https://example.invalid/PRIVATE_RUN", run_id="PRIVATE_RUN")
        return dict(count=1, submitted=1, mean=float(value), sample_sd=None, replicates=[row], excluded=[])

    report = {"schema_version": "researchflow.comparison.v1", "protocol": asdict(protocol),
              "status": "comparable", "blockers": [], "difference_candidate_minus_baseline": -1.0,
              "baseline": group(3, "c" * 40, "1" * 64), "candidate": group(2, "f" * 40, "2" * 64),
              "paired_differences": {"count": 1, "mean": -1.0, "sample_sd": None}, "extra": "PRIVATE_UNKNOWN"}
    report["candidate"]["excluded"] = [{"snapshot_id": "3" * 64, "reasons": ["PRIVATE_REASON"]}]
    report["candidate"]["submitted"] += 1
    evidence = [c * 64 for c in "123"]
    (root / "review.zip").write_bytes(b"PRIVATE_ARCHIVE")
    manifest = {
        "schema_version": MANIFEST_SCHEMA, "project_id": "lab", "policy_digest": project.digest,
        "mode": project.mode, "code_project_id": 1, "review_project_id": 2, "ready_for_authorization": True,
        "blockers": [], "science": {"motivation": "PRIVATE_MOTIVATION", "scope": "PRIVATE_SCOPE"},
        "code": {"clean": True, "candidate": "f" * 40, "tree": "e" * 40, "target_base": "b" * 40, "target_branch": "main"},
        "tested_code_shas": ["f" * 40], "baseline_code_shas": ["c" * 40], "research_repo_commit": "3" * 40,
        "scientific_checkpoint_id": "rcp-" + "a" * 16, "protocol_revision": protocol.revision,
        "review_bundle_sha256": sha(b"PRIVATE_ARCHIVE"), "evidence_snapshot_ids": evidence,
        "checkpoint_evidence": evidence, "evidence_refresh": {value: value for value in evidence},
        "input_manifest_ids": [protocol.input_identity], "reproduction_mode": protocol.reproduction_mode,
    }

    def sign():
        data = canonical(report)
        (root / "comparison.json").write_bytes(data)
        manifest["comparison_report_sha256"] = sha(data)
        digest = sha(canonical(manifest))
        (root / "manifest.json").write_bytes(canonical({"manifest": manifest, "manifest_sha256": digest}))
        grant = {"schema_version": AUTH_SCHEMA, "manifest_sha256": digest, "policy_digest": project.digest,
                 "reviewer_user_id": 30, "scientific_review_sha256": "5" * 64, "expires_at": "2001-01-01T00:00:00Z"}
        grant["signature"] = key.sign(canonical(grant)).hex()
        (root / "authorization.json").write_bytes(canonical(grant))
        return digest

    return SimpleNamespace(config=config, root=root, digest=sign(), sign=sign, report=report, manifest=manifest)


def test_signed_review_catalog_offline_redaction_and_no_extraction(ledger, tmp_path):
    catalog = tmp_path / "catalog.json"
    entry = {"type": "review", "path": "review", "manifest": ledger.digest, "config": "policy.json"}
    catalog.write_bytes(canonical({"schema_version": "trialweft.catalog.v1", "projects": {"audit": entry}}))
    (ledger.root / "ignored.md").symlink_to(tmp_path / "missing")
    files = {p.name: p.read_bytes() for p in ledger.root.iterdir() if p.is_file()}
    graph = KnowledgeGraph.build(catalog)
    assert graph.digest == KnowledgeGraph.build(catalog).digest
    assert {n["status"] for n in graph.nodes.values()} == {"historical"}
    assert graph.nodes["audit:review:" + ledger.digest]["digest"] == ledger.digest
    comparison, = [n for n in graph.nodes.values() if n["kind"] == "review_comparison"]
    assert "Candidate minus baseline -1.0" in comparison["text"] and "1 excluded" in comparison["text"]
    excluded = graph.nodes["audit:review_evidence:" + "3" * 64]
    assert "marked excluded" in excluded["text"]
    assert {"source": comparison["id"], "relation": "cites_snapshot", "target": excluded["id"]} in graph.edges
    assert portfolio(graph)["summary"]["studies"] == 0
    raw = canonical(graph.payload())
    assert b"PRIVATE_" not in raw and b"example.invalid" not in raw and b"policy.json" not in raw
    assert read_json(files["authorization.json"])["signature"].encode() not in raw
    assert {p.name: p.read_bytes() for p in ledger.root.iterdir() if p.is_file()} == files
    entry["documents"] = ["ignored.md"]
    catalog.write_bytes(canonical({"schema_version": "trialweft.catalog.v1", "projects": {"audit": entry}}))
    with pytest.raises(ValueError):
        KnowledgeGraph.build(catalog)


@pytest.mark.parametrize("failure", ["envelope", "pin", "policy", "signature", "comparison", "bundle",
                                     "symlink", "missing", "alias", "oversize"])
def test_wrong_policy_or_tampered_files(ledger, failure):
    root, digest, alias = ledger.root, ledger.digest, "verified"
    if failure == "envelope":
        envelope = read_json((root / "manifest.json").read_bytes())
        (root / "manifest.json").write_bytes(canonical({**envelope, "unsigned": True}))
    elif failure == "pin":
        digest = "0" * 64
    elif failure == "policy":
        policy = read_json(ledger.config.read_bytes())
        ledger.config.write_bytes(canonical({**policy, "review_branch": "other"}))
    elif failure == "signature":
        grant = read_json((root / "authorization.json").read_bytes())
        (root / "authorization.json").write_bytes(canonical({**grant, "signature": "a" * 128}))
    elif failure == "comparison":
        (root / "comparison.json").write_bytes(canonical({}))
    elif failure == "bundle":
        (root / "review.zip").write_bytes(b"changed")
    elif failure == "symlink":
        real = (root / "review.zip").rename(root / "other")
        (root / "review.zip").symlink_to(real)
    elif failure == "missing":
        (root / "authorization.json").rename(root / "unknown")
    elif failure == "alias":
        alias = "bad:alias"
    else:
        with (root / "manifest.json").open("ab") as handle:
            handle.truncate(2**20 + 1)
    with pytest.raises(ValueError) as caught:
        review_records(alias, root, ledger.config, digest)
    assert "PRIVATE_" not in str(caught.value)


@pytest.mark.parametrize("failure", ["code", "protocol", "evidence", "input", "mean", "seeds", "delta", "status"])
def test_signed_but_inconsistent_comparison(ledger, failure):
    row = ledger.report["candidate"]["replicates"][0]
    if failure == "code":
        row["code_sha"] = "a" * 40
    elif failure == "protocol":
        ledger.manifest["protocol_revision"] = "9" * 64
    elif failure == "evidence":
        row["snapshot_id"] = "8" * 64
    elif failure == "input":
        row["input_manifest_id"] = "7" * 64
    elif failure == "mean":
        ledger.report["candidate"]["mean"] = 0
    elif failure == "seeds":
        row["seed"] = "2"
    elif failure == "delta":
        ledger.report["difference_candidate_minus_baseline"] = 1
    elif failure == "status":
        ledger.report["status"] = "PRIVATE_UNKNOWN"
    with pytest.raises(ValueError, match="Cannot verify"):
        review_records("check", ledger.root, ledger.config, ledger.sign())
