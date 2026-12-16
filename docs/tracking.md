# Connect an existing MLflow server

A Trialweft workspace can use several MLflow instances. Each project remembers its own connections and experiment selections. For example, an autonomy project can use experiment `1` on one server while a retrieval project uses experiment `1` on another. One project can also collect results from both.

Use the **browser** to recover historical results, including runs with missing code provenance. Use the [CLI study import](#import-a-finished-mlflow-run) when a run has enough evidence to support a paired study. Both paths read existing servers. Trialweft never starts MLflow or writes to it.

## Make a server available

Start with Trialweft 0.4.0b5 or newer. The browser uses the [MLflow REST API](https://mlflow.org/docs/latest/api_reference/rest-api.html) for experiment search, run search and run lookup. The core image includes this client. You need a tracking URL reachable **from the Trialweft container** and permission to read the experiments and runs. Inside the container, `localhost` refers to Trialweft itself.

For Docker Compose, create `mlflow-profiles/` beside the Compose file. This folder is ignored by Git and mounted read-only. Create it before the first start so your account owns it. To use an existing private directory instead, set `TRIALWEFT_MLFLOW_PROFILES=/srv/trialweft/profiles` in `.env` and apply that mount once. Keep any existing Compose overrides when upgrading.

```bash
git pull --ff-only
mkdir -p mlflow-profiles
docker compose up -d --build
```

For Python, start the viewer with `trialweft serve --workspace /srv/trialweft/projects --mlflow-profiles /srv/trialweft/profiles`. Keep profiles outside project, imports and workspace directories. Give the viewer account directory traversal, listing and file read access. Restrict write access to the operator.

Create one JSON file per existing server. File names such as `autonomy.json` and `retrieval.json` become the dropdown names. Use lowercase letters and digits, with hyphens and underscores allowed after the first character, up to 64 characters. Trialweft rereads the directory on each request. Select **Refresh list** to pick up changes without restarting Docker.

**Private LAN example** for `mlflow-profiles/autonomy.json` when your existing server accepts unauthenticated HTTP. Replace the host, port and experiment ID with yours.

```json
{
  "uri": "http://mlflow-rl:5000",
  "allow_http": true,
  "experiment_ids": ["1"]
}
```

**HTTPS example** for `mlflow-profiles/retrieval.json` with an internal CA and bearer authentication.

```json
{
  "uri": "https://tracking.example.org/mlflow",
  "ca_file": "company-ca.pem",
  "token_file": "retrieval.token",
  "experiment_ids": ["1", "41"],
  "param_keys": ["seed", "top_k"],
  "tag_keys": ["mlflow.source.git.commit"]
}
```

- Use the tracking base URL without credentials, query parameters, a UI fragment or the API suffix. Redirects are disabled. HTTP requires explicit consent and cannot use credential or CA files.
- For HTTPS, omit `ca_file` for standard trust. Otherwise supply a PEM CA bundle. Use `token_file` for one raw bearer token or `basic_file` for one `username:password` line. Omit both for anonymous access. Refer to regular files in the same folder by simple file name, without paths, symlinks or a `.json` suffix. These files stay on the server.
- Restrict `experiment_ids` to a nonempty list of up to 128 decimal strings. Omit the field to expose every discoverable experiment the account can read. Omit `param_keys` and `tag_keys` to exclude all parameters and tags. Each can list up to 32 exact keys.
- **Everyone with viewer access can use every available profile.** Project selections organize data within a trusted workspace. For separate access permissions, use separate workspaces and viewers with distinct profile folders. Limit network access and use [HTTPS with login](server.md#optional-https-with-compose) for private results. Use read-only MLflow credentials.

## Select experiments and import runs

1. Open a workspace project. On the read-only **Mounted** report, use **Import a copy** first. For a raw MLflow experiment, start with **+ New project** or use an existing project. No ZIP or Git checkout is required.
2. Open **Project settings**, select the **MLflow server**, then **Test & discover**. Check the experiments you want and choose **Save connection**. You can save up to 32 experiments per server from the first ten search pages (up to 500 upstream results). Use **More experiments** even if filtering leaves the first page empty.
3. Choose a **Connected experiment** and select **Browse runs**. Check finished runs and use **Import selected**, or **Sync this page** to check up to ten runs and skip unfinished ones. Use **Next runs** to continue. Sync is manual. If the list changes before syncing, browse again.
4. Select **View imported datasets**. Each finished run creates a version of `mlflow-history` with its name, times, latest finite metrics, approved metadata, server alias, endpoint digest, experiment ID and run ID. Open **Version** for details. Restore the dataset to read the full `snapshot.json`. The browser skips full time series and artifact downloads.
5. Switch projects and repeat with the appropriate server. **Disconnect** removes the selection and preserves imported history. Project handoffs carry the datasets. Credentials and connection settings stay behind. Back up the workspace including `.connections/` to retain selections, and protect the profiles separately.

A repeat import checks the endpoint and run ID, reuses identical results and flags changed snapshots while retaining the original. Retry interrupted batches safely. A changed endpoint under the same alias requires disconnecting and reconnecting. If a profile disappears, check JSON syntax, file names and container read permissions. For connection errors, check the hostname from inside Docker, the tracking base URL, the CA and MLflow access permissions.

Historical snapshots are **unverified**. They preserve results without guessing a Git commit, training command or study arm. Use [legacy reconstruction](legacy.md) to review other evidence. For a paired comparison, use the separate study import below.

## Import a finished MLflow run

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
