# Import a finished MLflow run

Install the optional `trialweft[integrations]` extra. Choose a local project and study with pinned datasets. The study defines the primary metric, direction and any candidate limits. Supply the exact upstream run ID, the local study ID, arm and seed. The command reads an existing run and records one exploratory attempt. It uses the tracker API and its same-origin artifact proxy. It writes only to private local storage.

Keep a credential-free tracking configuration in a trusted file outside the project. Use the MLflow client's environment for credentials and any private certificate authority. Use HTTPS except on loopback. Choose a stable alias and scope access to specific experiments by ID or name.

```json
{
  "schema_version": "researchflow.tracking.v1",
  "uri": "https://tracking.example.invalid",
  "alias": "lab",
  "experiment_ids": ["41"],
  "metrics": [{"name": "jitter", "fixed_step": 0}, {"name": "cost"}],
  "artifacts": ["results/report.txt"]
}
```

```bash
trialweft --project "$PROJECT" track "$PLAN_ID" candidate \
  --seed 11 --tracking-config "$TRACKING_CONFIG" --run-id "$MLFLOW_RUN_ID"
```

The SDK entry point is `trialweft.tracking.import_run(project, plan_id, arm, seed=11, tracking_config=path, run_id=run_id)`. The CLI returns the same receipt, including the local run ID, upstream source, selected metrics, snapshot SHA-256 and evidence dataset ID.

## Admission and provenance

- The observation must come from an allowed active run in the FINISHED state with start and end times. The adapter reads the evidence twice. A change between reads, missing or ambiguous selected value, incomplete provenance or inaccessible selected artifact blocks import. Each configured metric must have a finite selected value. Omitting `fixed_step` selects the last step. Include the exact primary name and every applicable candidate limit name.
- The upstream run must carry a full commit in `mlflow.source.git.commit`, a canonical integer `seed`, SHA-256 parameters `protocol_revision`, `evaluation_id`, `input_manifest_id`, and parameters `metric_version`, `metric_units` and `metric_direction`. Use `higher` or `maximize` for maximization, `lower` or `minimize` for minimization. If present, the parameters `arm`, `trialweft.arm` and `trialweft.plan_id` must agree with the requested binding.
- For imports within a study, Trialweft compares declared protocol, evaluation ID, metric version and units, budget, shared selection rules and code identity within each arm. Input manifests can vary by simulation seed. The local plan binding, actual execution, source commit and equivalence of local and upstream inputs remain assertions. The local attempt's environment and Git fields describe ingestion. Consult the snapshot for the original run. Independent reproduction and scientific review remain separate.
- The tracker must support artifact inventory through the proxy. Select up to eight files, each at most 1 MiB. Only selected files are copied. The bounded canonical snapshot also contains sanitized parameters, tags, observed metric histories, artifact inventory and source links. Keep the project private. Selected artifact bytes are copied verbatim without content filtering or execution.

## Retry and restore

Retry the identical command after a lost response. A stable repeat returns the original attempt with `reused` set to true. A changed source snapshot or occupied arm and seed fails closed. Project locking serializes imports with manual CLI observations. Avoid concurrent independent SDK writers. If an interruption leaves only the evidence dataset, retrying the same request reuses it. If the attempt itself is unfinished, inspect `study runs` and preserve it for reconciliation. A new study revision can record a fresh comparison.

Each import adds an immutable `mlflow-evidence` dataset to the project. Its ID is also saved in the attempt parameter `tracking_snapshot_dataset_id`. The dataset travels with the standard project handoff. Verify and restore it into a new directory to access `snapshot.json` and `artifacts/` offline.

```bash
trialweft --project "$PROJECT" dataset verify "$EVIDENCE_DATASET_ID"
trialweft --project "$PROJECT" dataset restore "$EVIDENCE_DATASET_ID" ./review
sha256sum ./review/snapshot.json
```

Compare the result against `snapshot_sha256` in the receipt. This checks the captured bytes only. No background process polls the tracker for later changes.

## Recheck an imported observation

Run these commands against the local project after restoring a copy or before reviewing an exploratory decision. The checks work offline with the base installation.

```bash
trialweft --project "$PROJECT" study compare "$PLAN_ID"
trialweft --project "$PROJECT" decision queue
```

Trialweft reopens each imported run's pinned evidence dataset. It verifies the snapshot and selected artifact bytes, reconstructs the selected metric values from the recorded histories, and checks the run source, study, arm, seed, asserted code, input manifest and metric rules. It also checks compatibility across imports in the study. A missing or inconsistent record blocks advancement and withholds the paired mean. A previously valid decision becomes stale in the queue. Its original evidence and rationale stay unchanged.

Handoff creation and verification repeat these checks across the project. A handoff that explicitly includes an interrupted import can preserve its verified starting record and dataset, but the unfinished run cannot support advancement. The project status command reports inventory counts only. Restore missing bytes from a trusted copy before trying again.

Calling `Run.bind_mlflow` in a local SDK experiment only records an external reference. Use `track` to capture the evidence dataset. The importer reserves `source="mlflow"` and `tracking_snapshot_dataset_id` in attempt parameters for captured runs. The endpoint digest identifies the configured source at collection time. Offline checks cannot establish the current state of the tracking server or independently certify that an asserted implementation ran.
