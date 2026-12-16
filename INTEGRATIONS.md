# Optional research integrations

Use the existing services in your organization. The `trialweft` CLI and Python package run locally without them. The original `researchflow` integration command is available with the `.[integrations]` or `.[mcp]` extra. Its project records and signed promotion workflow are separate from local exploratory notebooks. Check [prerequisites](README.md) before choosing an integration.

## GitLab

Configure `mode` as `existing` and supply your organization's HTTPS instance root in `gitlab_url`. The adapter uses that root for the v4 API, HTTPS Git and review links. For example, `https://git.example.org/tools/gitlab` becomes `https://git.example.org/tools/gitlab/api/v4` for API requests. Only promotion needs code, review and protected CI projects with the [specified settings](docs/phase2_promotion.md). The project never provisions or operates a GitLab server.

Use the [connection checks](docs/phase2_promotion.md) to verify protected projects and recover historical review evidence. See [offline review indexing](docs/graph_review.md).

## Enterprise GitLab Pages

Use [MndSite publishing](docs/publishing.md) with a dedicated GitLab destination and the [Pages job](docs/gitlab-pages-ci.yml). Site releases are separate from research promotion, signatures and formal approvals.

## MLflow and XScientist

For the web workspace, use [per-project MLflow connections](docs/tracking.md). The core viewer uses server profiles with its own read-only client. The following instructions cover the separate SDK integrations.

Choose existing MLflow experiments, an independent local XScientist research repository and a private evidence store. Keep operator settings outside worktrees. Configure authentication through the client environment. For a nonstandard internal CA, provide the certificate file where indicated. Use the pinned Python dependencies from the extra and check Git capabilities with `trialweft doctor` and `researchflow doctor --json`.

## CLI

Use an owned test repository and a running local or approved tracking endpoint. Supply credentials through the MLflow client environment, where applicable. The artifact collector supports the tracking server's same-origin MLflow HTTP proxy. Other artifact transports are reported as unsupported. The viewer route is configurable through the Python adapter.

```bash
researchflow doctor --json
researchflow snapshot --tracking-uri "$TRACKING_URI" --alias lab-tracking \
  --run-id "$RUN_ID" --store "$CAS" --metric score --artifact config.json --artifact result.json
researchflow import --repo "$RESEARCH" --store "$CAS" --snapshot "$SNAPSHOT_SHA256" \
  --attempt "$EXACT_ATTEMPT_ID" --hypothesis "$EXACT_HYPOTHESIS_ID" \
  --branch positive --expected-head "$FULL_RESEARCH_HEAD"
researchflow compare --store "$CAS" --inputs "$COMPARISON_INPUTS_JSON"
researchflow promotion plan --repo "$RESEARCH" --code-repo "$CODE" --store "$CAS" \
  --inputs "$COMPARISON_INPUTS_JSON" --context "$PROMOTION_CONTEXT_JSON" --bundle "$REVIEW_BUNDLE_ZIP" \
  --tracking-uri "$TRACKING_URI" --alias lab-tracking --candidate-sha "$FULL_CODE_SHA" \
  --target main --checkpoint "$FULL_RESEARCH_CHECKPOINT_COMMIT"
```

An attempt must carry the exact `source` identity and `hypothesis_id` in its native payload. Use the SDK to record and checkpoint it before calling import. The CLI prints JSON on stdout and bounded diagnostics on stderr. A successful `promotion plan` can carry publication blockers.

See the GitLab guide for configured GitLab planning, exact-digest authorization, recoverable draft publication, and protected validation. [GitLab promotion](docs/phase2_promotion.md)

### Configured MLflow discovery and snapshots

Use a credential-free tracking configuration to select existing experiments by exact `experiment_ids`, `experiment_names`, or both. Discovery returns bounded pages of source identities, parent links, allowlisted tags, and viewer URLs for active runs. Pass `next_page_token` as `--page-token` to continue. Snapshot collection follows child run pages up to 1,000 children and stops explicitly if an inventory exceeds the limit or repeats a cursor or identity.

```json
{
  "schema_version": "researchflow.tracking.v1",
  "uri": "https://tracking.example.invalid/mlflow",
  "alias": "lab-tracking",
  "experiment_names": ["existing-style/static"],
  "run_url": "{endpoint}/#/experiments/{experiment_id}/runs/{run_id}",
  "metrics": [{"name": "score", "fixed_step": 0}],
  "artifacts": ["result.json"],
  "tags": ["existing.owner"]
}
```

```bash
researchflow discover --tracking-config tracking.json --page-size 50
researchflow snapshot --tracking-config tracking.json --run-id "$RUN_ID" --store "$CAS"
```

The configuration also works with `promotion plan`. Snapshot flags can override the configured metric rules and selected artifacts. The alias identifies the tracking instance independently of the URL. Authentication uses the standard MLflow credential environment or local Basic credential configuration. Set `MLFLOW_TRACKING_SERVER_CERT_PATH` for an administrator-provided CA and use the same path in the optional `ca` field. For the artifact proxy, `artifact_proxy_path` can specify an absolute path on the tracking origin. The default extends the tracking URL path with `/api/2.0/mlflow-artifacts/artifacts`. The artifact client uses that origin and route for listing and download, verifies TLS for HTTPS, and disables redirects. Its supported credentials are Basic or bearer. Set `artifact_transport` to `disabled` to collect metadata with explicit unsupported artifact states. Direct filesystem or cloud artifact routes remain unsupported.

### Comparison and promotion inputs

A frozen comparison protocol carries `baseline_code_sha`, `input_type`, and `input_identity`. Its revision is the SHA-256 of its canonical fields with `revision` set to the empty string. The comparator excludes replications that fail the frozen provenance checks and blocks the treatment delta. Each arm uses one implementation. The fixture preserves and reports failed and killed runs separately.

- `immutable_file_manifest` pins one manifest digest across eligible runs. The retained manifest and scoring configuration must bind the same evaluation split and dataset. The scoring configuration must also match the run's recorded metric version and integer seed. The fixture scorer reads and verifies the retained split before selecting the evaluation rows.
- `runtime_simulation` pins the scenario suite and common resolved simulator settings. Each run can have a different manifest digest. Its retained environment and policy artifacts must bind that exact run, its code and its seed. The shared settings digest excludes the seed and generator SHA, which are checked per run.

The `researchflow.evidence.v1` storage format and snapshot identity are unchanged. The reader validates source, lifecycle, provenance gaps, artifact bindings and metric selection against history. Fresh extraction records distinct gaps for missing identity fields and malformed full digest IDs or canonical integer seeds. The snapshot preserves sanitized source values. A comparison needs evidence recorded against the matching frozen revision, retained input material, and a full code identity. A finalized historical run with missing or malformed provenance is recorded as unverified context and cannot supply an eligible comparison replicate. If an older import already has a supporting or refuting relation, the retry stops for explicit reconciliation through native history and preserves that original checkpoint.

For promotion, `protocol_plan` in the context selects a locked native `research_plan` at the exact research Git commit. The native plan supplies the protocol. A copy in the comparison JSON must match it when supplied. The planner checks native evidence lineage back to the selected plan and derives the input manifest IDs from eligible evidence and the frozen static input. An older promotion context without a compatible native plan is rejected.

## Recover the review record

The native reproducibility bundle captures all advertised research refs and their evidence bytes. First verify it, then restore it to a new path. `reproduce` without execution materializes the referenced payloads in a separate directory. The review ZIP contains the exact original report files, the checkpoint and per-file SHA-256 digests. Promotion requires a supported `researchflow.review-bundle.v1` manifest and checks the exact member inventory, checksums, selected inputs and checkpoint. For a selected immutable file manifest, it also verifies the dataset and split bytes named by that manifest. It compares the packaged DAG JSON, argument JSON and HTML to the pinned native export for that commit, allowing only the export timestamp to differ. It also runs XScientist's native bundle verifier on the nested recovery payload in disposable scratch and checks that the selected commit is in the verified closure. Verification neither restores the workspace nor executes research code.

```bash
.venv/bin/xscientist research bundle verify "$NATIVE_BUNDLE" --json
.venv/bin/xscientist research bundle restore "$NATIVE_BUNDLE" --dest "$NEW_RESEARCH_WORKSPACE" --json
.venv/bin/xscientist research reproduce "$FULL_RESEARCH_CHECKPOINT_COMMIT" \
  --repo "$NEW_RESEARCH_WORKSPACE" --dest "$NEW_MATERIALIZED_WORKSPACE" --json
```

## Data contract

Snapshot identity is SHA-256 over compact UTF-8 JSON with sorted keys, native Python 3.11 finite number representations and no Unicode transformation. Histories order by step, then timestamp, then value for representation. Conflicting values at the selected step and time yield an explicit ambiguity. NaN and infinity carry a null numerical value plus an invalidity marker. Artifact names use bounded portable paths and the collector streams selected files up to 1 MiB each. Files are treated as bytes. Missing, oversize, uncollected and unsupported objects retain their explicit states. Credential-shaped fields, known credential values and URL credentials/query strings are redacted. Ingestion timestamps live in a separate envelope and integration tags are excluded from snapshot identity.

Imports bind the actual native tool receipt to a canonical snapshot, envelope and selected bytes. A serialized workspace writer and expected Git head guard new mutations. The versioned `researchflow.import-receipt.v1` output includes a stable operation ID and the exact origin checkpoint. A retry after the native commit reconstructs the receipt from that checkpoint and verified CAS bytes, including after a native bundle restore. Older binding envelopes retain their original IDs and report an unknown original request head and branch. An interrupted write with uncheckpointed changes stops with an explicit reconciliation error. Identical snapshots reachable only on another research branch require native history reconciliation. Refresh before promotion uses temporary storage and compares exact snapshot hashes.

## Other optional tools

- DVC-backed evaluation uses an exact registry commit, path, remote alias, native digest, evaluation split, dataset SHA-256 and a matching recovery receipt. Keep your existing storage and authentication. The local `dataset save` command does not contact DVC.
- For agent access, install `.[mcp]` and launch `researchflow mcp --config PATH --profile read-only` with an existing operator profile. Stdio runs locally.
- Model-assisted narratives require a compatible chat endpoint with JSON schema output. Set `RESEARCHFLOW_LLM_BASE_URL` including its API prefix, `RESEARCHFLOW_LLM_MODEL` and an optional `RESEARCHFLOW_LLM_API_KEY`. For remote use, HTTPS and `RESEARCHFLOW_LLM_ALLOW_REMOTE=1` are required. Enabling this sends selected scientific context and feedback to that endpoint. The template generator works offline.
