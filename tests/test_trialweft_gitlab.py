"""Exercise the read-only GitLab commands against a synthetic signed ledger."""

from contextlib import nullcontext
import io
import json
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from researchflow.adapters.gitlab import Project
from researchflow.hashing import canonical, sha
from researchflow.publication import AUTH_SCHEMA, MANIFEST_SCHEMA
from trialweft import gitlab
from trialweft.cli import main

BASE = "https://git.example.invalid/tools"
COMMIT = "a" * 40
CI = "b" * 40
TIP = "c" * 40
POLICY = b"mock-ci"
CIBLOB = "projects/3/repository/files/validation.yaml/raw"
LEDGER = "projects/2/repository/branches/ledger"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    config = tmp_path / "gitlab.json"
    config.write_bytes(canonical({
        "schema_version": "researchflow.gitlab-project.v1", "mode": "existing", "project_id": "lab",
        "gitlab_url": BASE, "code_project_id": 1, "code_path": "science/code", "review_project_id": 2,
        "review_path": "science/reviews", "review_branch": "ledger", "target_branch": "main",
        "ci_config_path": "validation.yaml@science/ci", "ci_project_id": 3, "ci_branch": "main",
        "ci_revision": CI, "ci_file_sha256": sha(POLICY), "publisher_user_id": 20, "reviewer_user_id": 30,
        "authorization_public_key": key.public_key().public_bytes_raw().hex(), "tracking_config_sha256": "d" * 64,
        "ca_path": "/fixture/trust.pem", "reproduction_modes": ["exact input recovery"]}))
    project = Project.from_file(config)
    routes = {
        "projects/1": dict(id=1, visibility="private", path_with_namespace=project.code_path,
                           http_url_to_repo=project.git_remote, only_allow_merge_if_pipeline_succeeds=True,
                           ci_config_path=project.ci_config_path),
        "projects/2": dict(id=2, visibility="private", path_with_namespace=project.review_path),
        "projects/3": dict(id=3, visibility="private", path_with_namespace=project.ci_path, default_branch="main"),
        "projects/1/repository/branches/main": dict(name="main", protected=True, commit={"id": TIP}),
        LEDGER: dict(name="ledger", protected=True, commit={"id": COMMIT}),
        "projects/3/repository/branches/main": dict(name="main", protected=True, commit={"id": CI}),
        CIBLOB: POLICY,
    }
    zip_data = io.BytesIO()
    with ZipFile(zip_data, "w") as archive:
        archive.writestr("keep-packaged.txt", b"never extracted")
    files = {"review.zip": zip_data.getvalue(), "comparison.json": canonical({"example": True})}
    evidence = "d" * 64
    manifest = {
        "schema_version": MANIFEST_SCHEMA, "project_id": "lab", "policy_digest": project.digest,
        "mode": project.mode, "code_project_id": 1, "review_project_id": 2, "ready_for_authorization": True,
        "blockers": [], "science": {"motivation": "Synthetic example", "scope": "test"},
        "code": {"clean": True, "candidate": TIP, "tree": "e" * 40, "target_base": CI, "target_branch": "main"},
        "tested_code_shas": [TIP], "research_repo_commit": "3" * 40, "scientific_checkpoint_id": "rcp-" + "a" * 16,
        "protocol_revision": "2" * 64, "review_bundle_sha256": sha(files["review.zip"]),
        "comparison_report_sha256": sha(files["comparison.json"]), "evidence_snapshot_ids": [evidence],
        "checkpoint_evidence": [evidence], "evidence_refresh": {evidence: evidence},
        "input_manifest_ids": ["9" * 64], "reproduction_mode": "exact input recovery",
    }
    digest = sha(canonical(manifest))
    files["manifest.json"] = canonical({"manifest": manifest, "manifest_sha256": digest})
    grant = {"schema_version": AUTH_SCHEMA, "manifest_sha256": digest, "policy_digest": project.digest,
             "reviewer_user_id": 30, "scientific_review_sha256": "5" * 64, "expires_at": "2001-01-01T00:00:00Z"}
    grant["signature"] = key.sign(canonical(grant)).hex()
    files["authorization.json"] = canonical(grant)

    monkeypatch.setenv("RESEARCHFLOW_GITLAB_READ_TOKEN", "only-for-testing")
    for role in ("PUBLISH", "REVIEW"):
        monkeypatch.delenv(f"RESEARCHFLOW_GITLAB_{role}_TOKEN", raising=False)
    calls = []

    def request(method, url, **kwargs):
        assert method == "GET" and kwargs["json"] is None
        assert not kwargs["allow_redirects"] and kwargs["verify"] == project.ca_path
        assert kwargs["headers"]["PRIVATE-TOKEN"] == "only-for-testing"
        assert url.startswith(f"{BASE}/api/v4/")
        path = url.removeprefix(f"{BASE}/api/v4/")
        calls.append(path)
        if path.startswith("projects/2/repository/files/"):
            prefix = f"projects/2/repository/files/review%2F{digest}%2F"
            assert path.startswith(prefix) and path.endswith("/raw")
            assert kwargs["params"] == {"ref": COMMIT}
            data = files.get(path[len(prefix):-4])
        else:
            assert kwargs["params"] == ({"ref": CI} if path == CIBLOB else None)
            data = routes[path]
        body = data if isinstance(data, bytes) else canonical(data)
        return nullcontext(SimpleNamespace(status_code=404 if data is None else 200, headers={},
                                           iter_content=lambda size: [body]))

    monkeypatch.setattr("researchflow.adapters.gitlab.requests.request", request)
    return SimpleNamespace(config=config, calls=calls, routes=routes, files=files, digest=digest,
                           output=tmp_path / "recovered", project=project)


def test_read_only_check(lab, capsys):
    assert main(["gitlab", "check", "--project-config", str(lab.config)]) == 0
    stdout = capsys.readouterr().out
    result = json.loads(stdout)
    assert result["read_only"] and not result["publication_authorized"]
    assert result["policy_digest"] == lab.project.digest and result["target_sha"] == TIP
    assert set(lab.calls) == set(lab.routes) and "only-for-testing" not in stdout


@pytest.mark.parametrize("failure", ["unprotected", "pipeline", "visibility", "path", "type", "ci"])
def test_check_fails_closed(lab, failure):
    if failure == "unprotected":
        lab.routes[LEDGER]["protected"] = False
    elif failure == "pipeline":
        lab.routes["projects/1"]["only_allow_merge_if_pipeline_succeeds"] = False
    elif failure == "visibility":
        lab.routes["projects/2"]["visibility"] = "internal"
    elif failure == "path":
        lab.routes["projects/2"]["path_with_namespace"] = "other/reviews"
    elif failure == "type":
        lab.routes["projects/2"]["id"] = 2.0
    else:
        lab.routes[CIBLOB] = b"changed"
    with pytest.raises(ValueError):
        gitlab.check(lab.config)


def test_fetch_historical_signature_without_extracting(lab, capsys):
    args = ["gitlab", "fetch-review", "--project-config", str(lab.config), "--commit", COMMIT,
            "--manifest", lab.digest, str(lab.output)]
    assert main(args) == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["read_only"] and not result["publication_authorized"] and result["signature"] == "historical"
    assert result["bundle_sha256"] == sha(lab.files["review.zip"]) and "only-for-testing" not in output
    assert {p.name: p.read_bytes() for p in lab.output.iterdir()} == lab.files
    assert len(lab.calls) == 5
    assert main(args) == 2 and len(lab.calls) == 5


@pytest.mark.parametrize("failure", ["manifest", "comparison", "signature", "bundle", "missing", "identity", "extra"])
def test_invalid_review_leaves_no_partial_files(lab, failure):
    if failure == "identity":
        lab.routes["projects/2"]["visibility"] = "public"
    elif failure == "manifest":
        data = json.loads(lab.files["manifest.json"])
        data["manifest"]["science"]["scope"] = "changed"
        lab.files["manifest.json"] = canonical(data)
    elif failure == "extra":
        lab.files["manifest.json"] = canonical({**json.loads(lab.files["manifest.json"]), "unsigned": "text"})
    elif failure == "signature":
        grant = json.loads(lab.files["authorization.json"])
        grant["scientific_review_sha256"] = "6" * 64
        lab.files["authorization.json"] = canonical(grant)
    elif failure == "missing":
        lab.files.pop("comparison.json")
    else:
        lab.files["review.zip" if failure == "bundle" else "comparison.json"] += b"changed"
    before = set(lab.output.parent.iterdir())
    with pytest.raises(ValueError):
        gitlab.fetch_review(lab.config, COMMIT, lab.digest, lab.output)
    assert set(lab.output.parent.iterdir()) == before


def test_invalid_targets_rejected_before_requests(lab):
    alias = lab.output.parent / "alias"
    alias.symlink_to(lab.output.parent)
    for ref, digest, path in [("main", lab.digest, lab.output), (COMMIT, "ab", lab.output),
                              (COMMIT, lab.digest, alias / "recovery")]:
        with pytest.raises(ValueError):
            gitlab.fetch_review(lab.config, ref, digest, path)
    assert not lab.calls
