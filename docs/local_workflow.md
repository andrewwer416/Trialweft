# Local workflow

Run commands from the project directory or put `--project PATH` before the command. Results are JSON. Use full IDs from those results. Keep credentials and confidential values out of command arguments and notes.

## Data

```bash
trialweft init --name "Calibration study"
trialweft dataset save spectra ./measurements -m "Original observations"
trialweft dataset save corrected ./processed --parent "$RAW_ID" --metadata processing.json
trialweft dataset list
trialweft dataset diff "$RAW_ID" "$CORRECTED_ID"
trialweft dataset verify "$RAW_ID"
trialweft dataset restore "$RAW_ID" ./restored
```

Use a new destination under an existing directory. The source can be a file or a nonempty directory of regular files. Hidden names in a tree, links, special files and paths overlapping project metadata are rejected. Only relative file names and bytes are captured. Permissions, empty directories and timestamps are excluded. Restore streams verified bytes into new files.

Use multiple `--parent` flags to describe derivations. Save the transformation script, calibration and split as versions too. Metadata is a JSON object for details such as units or instrument settings. Trialweft records the lineage you provide. It cannot infer whether a script used a particular file. Unchanged bytes deduplicate within a project. The manifest limit is 32 MiB.

## Paired studies

```bash
trialweft study plan "Can calibration reduce error?" --input raw="$RAW_ID" \
  --input corrected="$CORRECTED_ID" --metric error --direction minimize \
  --margin 0.005 --seed 11 --seed 22 --max invalid_samples=0
trialweft study list
trialweft study observe "$PLAN" baseline --seed 11 --metric error=0.021
trialweft study observe "$PLAN" candidate --seed 11 --metric error=0.012 --metric invalid_samples=0
trialweft study runs "$PLAN"
trialweft study compare "$PLAN"
```

The first comparison stays blocked until both observations for seed 22 arrive. Use one seed per independent unit. Each supplied seed requires exactly one completed run per arm. Without a seed list the study uses all observed seeds, so a complete pair can pass before other runs arrive. Declare seeds for a fixed design. Use `--settings FILE` to freeze additional settings, for example the scoring implementation, metric units, baseline and stopping rule.

The mean difference is candidate minus baseline. The directional gain must strictly exceed the margin. Every candidate run must also meet every inclusive `--max` ceiling. A missing required measurement blocks comparison. Failed, duplicate and incomplete attempts remain visible. Use a revised plan with an explicit retry or replication identifier in settings to start a new comparison after a failed attempt. There is no statistical significance or scientific verification claim.

Manual entries capture the project checkout at entry time. The Python SDK records the working directory or `code_dir` at run start, the available Git SHA and dirty status, Python version, platform, parameters and failure type. A missing Git identity stays unknown. `run.bind_mlflow(alias, experiment_id, run_id)` records a caller-supplied reference without contacting the tracker. The caller is responsible for loading the pinned inputs. Keep full dependency locks, large outputs and code snapshots as explicit dataset versions where needed.

## Decisions

```bash
trialweft decision record "$PLAN" hold --rationale "Waiting for the second pair" --follow-up "Repeat on seed 22"
trialweft decision queue
trialweft decision show "$DECISION"
```

Choose `hold`, `retain`, `reject` or `advance`. Only a complete passing comparison can advance. Record a revision with `--supersedes "$DECISION"`. The queue rechecks the underlying evidence and marks changed results stale. A newer dataset version alone leaves a pinned decision intact. Checks run on demand. Plans, individual attempt records and decisions each have a 1 MiB limit. This beta is for small paired studies. Rechecking large datasets reads all pinned bytes.

## Portable handoff

```bash
trialweft handoff ../review-copy
trialweft --project ../review-copy verify "$DIGEST"
```

Use a new directory outside the original project. Save the returned `sha256` separately as `DIGEST` and verify the copy before further edits. Copy the entire destination including its hidden `.trialweft` directory. A handoff includes all local dataset versions and their bytes, plans, attempts, outcomes and decisions. It excludes unrelated files, external MLflow artifacts and Git checkouts unless explicitly captured as data. Review sensitivity before sharing. Digest verification checks byte integrity against the supplied receipt. It does not authenticate authorship.

For a killed job with no final outcome, `handoff --include-unfinished DEST` preserves its incomplete state. The receipt reports the unfinished count. A later outcome on the original machine will change its digest. Use a new handoff for the updated project.

## Revise or replicate a study

```bash
trialweft study show "$PLAN"
printf '%s\n' '{"margin":0.01,"seeds":[31,32,33]}' > protocol-changes.json
trialweft study revise "$PLAN" --changes protocol-changes.json --reason "Repeat with a larger margin on new seeds"
trialweft study history "$NEW_PLAN"
trialweft study diff "$PLAN" "$NEW_PLAN"
```

Supply a JSON object of complete replacement fields. Unspecified fields carry over. Replacing `inputs`, `settings` or `candidate_limits` replaces that entire mapping. The other allowed keys are `question`, `metric`, `direction`, `margin` and `seeds`. A null seeds field removes the fixed cohort. Inspect the new plan before running. The SDK equivalents are `project.experiments.revise(plan_id, reason=..., changes=...)`, `.history(plan_id)` and `.diff(left_id, right_id)`.

For a fresh replication of the same protocol, omit the changes file and supply a unique reason, for example a replication number. The parent ID and reason enter the content identity. Identical revision requests return the same plan. Earlier attempts and decisions remain attached to the original. New attempts start with an empty comparison. Follow `revises` in the graph to see design history. It does not imply that the revision invalidated prior evidence.

For a new study that uses a moving dataset name, resolve it with [explicit pins](pins.md). The saved inputs always contain exact version IDs. For a tracker-backed attempt use [MLflow import](tracking.md).

## Schedule a review

Add `--owner`, `--reviewer`, `--review-on YYYY-MM-DD` or `--trigger` to `decision record` when useful. These are optional declarations. They confer no authority. Review dates are UTC calendar dates. Rebuild a [portfolio](portfolio.md) to surface due dates. There is no background notification service.
