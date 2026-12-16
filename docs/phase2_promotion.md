# Optional promotion through an existing GitLab instance

Use the organization's existing HTTPS instance URL in `gitlab_url`. Include its deployment prefix if present, for example `https://git.example.org/tools/gitlab`. The adapter appends `/api/v4`, repository paths and review links itself. Use the URL that directly serves the API without redirects. This workflow needs no additional GitLab instance or Trialweft service. The `researchflow` command and configuration keys remain stable for existing integrations.

Run `trialweft doctor --gitlab-url https://git.example.org/tools/gitlab` to check URL syntax offline. A live read-only promotion plan is the next check once the trusted project configuration and evidence are available. The local Trialweft notebook does not issue signed publication grants.


The configured promotion workflow binds a frozen science checkpoint, verified evidence, candidate commit and tree, target base, GitLab projects, and protected validation policy to one manifest digest. The existing `promotion plan` without a project configuration still produces its local dry-run preview.

## Trusted project configuration

Keep the project and tracking configurations, authorization, operation directory, and CI validator installation outside the code and research worktrees. Use operator-controlled permissions and keep the signing key separate from the publishing and CI runtimes. Configure three private GitLab projects for code, retained reviews, and external CI. Create a protected review ledger branch with scoped publication access and force push disabled. Retain and back up that branch so the commit-addressed links stay reachable. Give the separate reviewer identity access to the review project.

Configure the code project to require successful pipelines before merging, protect its target, and set its CI configuration path to the approved file in the external CI project. The named external ref must be that project's protected default branch. The coordinator confirms the actual protected branch head and hashes the config at the exact approved commit. Include a source-commit merge request pipeline in the external config. Its protected workflow should run ResearchFlow validation before candidate code tests and use an operator-owned ResearchFlow installation and operation receipts. The validation command expects the source commit checkout. Use the target and tree checks when configuring any separate merged-result validation.

Example `researchflow.gitlab-project.v1` configuration with illustrative identities and digest fields.

```json
{
  "schema_version": "researchflow.gitlab-project.v1",
  "mode": "existing",
  "project_id": "lab-project",
  "gitlab_url": "https://gitlab.example.invalid",
  "code_project_id": 21,
  "code_path": "lab/code",
  "review_project_id": 22,
  "review_path": "lab/private-reviews",
  "review_branch": "researchflow-reviews",
  "target_branch": "main",
  "ci_config_path": "promotion.yml@lab/protected-ci",
  "ci_project_id": 23,
  "ci_branch": "main",
  "ci_revision": "full-commit-id",
  "ci_file_sha256": "sha256-of-exact-ci-file-bytes",
  "publisher_user_id": 31,
  "reviewer_user_id": 32,
  "authorization_public_key": "raw-ed25519-public-key-as-hex",
  "tracking_config_sha256": "sha256-of-exact-mlflow-configuration-file-bytes",
  "reproduction_modes": ["exact input recovery"],
  "ca_path": "/operator/tls/gitlab-ca.pem",
  "transfer_git": "/usr/bin/git"
}
```

`ca_path` and `transfer_git` are optional. The transfer executable must support HTTPS. Older `sandbox` profiles keep their original mode and policy digest. XScientist still uses the pinned Git selected by the normal environment. Fixture mode only accepts loopback GitLab and MLflow endpoints and uses the local bare `fixture_git_remote` instead of HTTPS Git transport.

Set credentials through protected environment variables. `RESEARCHFLOW_GITLAB_READ_TOKEN` needs read access to all three projects. `RESEARCHFLOW_GITLAB_PUBLISH_TOKEN` needs the scoped review commit and code draft MR permissions. `RESEARCHFLOW_GITLAB_REVIEW_TOKEN` authenticates as the separately configured reviewer. `RESEARCHFLOW_GITLAB_PUSH_TOKEN` supplies the HTTPS Git credential for the code project. The expected publisher and reviewer identities are checked using GitLab's user endpoint. Give the protected CI job only the read credential needed to verify its policy and retained review evidence.

## Plan, publish, and observe

```bash
common=(--project-config "$PROJECT_CONFIG" --tracking-config "$TRACKING_CONFIG"
        --repo "$RESEARCH_REPO" --code-repo "$CODE_REPO" --store "$CAS"
        --inputs "$COMPARISON_INPUTS" --context "$PROMOTION_CONTEXT" --bundle "$REVIEW_ZIP")

.venv/bin/researchflow promotion plan "${common[@]}" \
  --candidate-sha "$CANDIDATE" --target main --checkpoint "$SCIENCE_COMMIT" > "$PLAN"

.venv/bin/researchflow promotion publish "${common[@]}" \
  --plan "$PLAN" --authorization "$GRANT" --operations "$OPERATIONS"

.venv/bin/researchflow promotion observe --project-config "$PROJECT_CONFIG" \
  --operations "$OPERATIONS" --manifest-sha256 "$MANIFEST_SHA256"
```

The operator reviews the exact digest shown in the plan and obtains the independent scientific review receipt before signing. A ready plan remains a proposal. The authorization file contains `schema_version` set to `researchflow.promotion-authorization.v1`, `manifest_sha256`, `policy_digest`, `reviewer_user_id`, the `scientific_review_sha256` digest of the independent review receipt, and `expires_at` as a timezone-aware ISO 8601 timestamp. Add the hex Ed25519 `signature` over the canonical compact UTF-8 JSON of those six fields with sorted keys. Publish verifies the policy, signature, and authorization expiry before any external write and recomputes the plan against live evidence. An expired grant cannot initiate or resume a publication write.

Publication creates the digest-addressed manifest, signed authorization, comparison, Markdown index, and recovery ZIP atomically on the review branch. It reads those exact files at their Git commit through the reviewer identity before transferring the candidate. Git creates `researchflow/<manifest_sha256>` with an expected-absent ref lease that prevents overwriting a branch created concurrently. An existing ref at the exact reviewed SHA can be reused. GitLab draft creation starts after the reviewer verification and candidate push. The operation receipt records the immutable links, source SHA, numeric project and MR IID, and draft state.

Retry with the same plan and grant after a failure. The coordinator can recover an existing opened draft only when its source, target, and commit-addressed review description match the approved operation. An interrupted or ambiguous draft POST leaves a pending intent. If GitLab still shows no matching request, explicitly reconcile the remote outcome before retrying with `--confirm-mr-absent`. This option checks the list again and records the confirmation before attempting another POST. Scientific evidence and remote refs are preserved on a failure or stale plan.

## Protected validation

Give the protected validator read access to the trusted configuration and operation receipts. Invoke it with the digest approved by the operator and the IID from the GitLab MR job. The IID lets validation proceed when GitLab schedules the job before the publisher has recorded the new MR response.

```bash
researchflow promotion validate --project-config "$PROJECT_CONFIG" \
  --operations "$OPERATIONS" --manifest-sha256 "$MANIFEST_SHA256" \
  --code-repo "$CI_PROJECT_DIR" --mr-iid "$CI_MERGE_REQUEST_IID"
```

Validation reads the immutable review manifest, checks the signed authorization and retained comparison and ZIP bytes, and checks the MR links, remote source, protected target and external CI ref. A clean checkout must have the reviewed source SHA and tree. A moving branch or inaccessible proof causes a nonzero exit. Observe is read-only in GitLab and saves separate content-addressed local MR, pipeline, approval and merge observations. A failed, stale, or unknown state supplies no approval or merge authority.

Verify how the deployment enforces validation against the current target at merge time. Use an enforced merged-results or merge-train workflow where supported, with a validator that checks the reviewed source and target identities. For a deployment using detached MR pipelines, require a fresh run of the protected validator against the live target before a human authorizes merge. GitLab can keep displaying an earlier successful pipeline after the target moves. Check the deployment's pre-merge policy on the organization's instance. [GitLab merge request pipelines](https://docs.gitlab.com/ci/pipelines/merge_request_pipelines/)

## Read-only connection and recovery

With the integrations extra installed, supply only the configured read credential through the environment. Use the same trusted project configuration that governed the signed review. Project settings and mode participate in its policy digest.

```bash
trialweft gitlab check --project-config "$PROJECT_CONFIG"
trialweft gitlab fetch-review --project-config "$PROJECT_CONFIG" \
  --commit "$REVIEW_COMMIT" --manifest "$MANIFEST_SHA256" recovered-review
```

The first command checks the existing private projects, protected refs and pinned CI settings. The second reads the ledger at an exact commit and checks the manifest, historical authorization signature, comparison digest and bundle digest. It writes verified files into a new local directory and leaves the ZIP closed. A prior signature can have expired. Neither command authorizes a new publication, proves the current target still matches, or merges code. Use a protected storage location and inspect the [review graph guide](graph_review.md) to index selected fields.
