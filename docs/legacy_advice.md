# Guided review of incomplete experiments

Run this after `trialweft legacy review`. Use the digest printed by that step and a fresh output filename. Replace the sample aliases with source aliases in your own review.

```bash
trialweft legacy advise review-dir questions.json \
  --expected "$REVIEW_SHA256" --only orbit --only worker
python -m json.tool questions.json
```

The base command runs offline. It checks the review digest, limits questions to the aliases selected with repeated `--only` flags and writes a separate JSON file. It never edits assignments or the source history. The original review may already flag relationships to unselected files. For strict separation, create separate reviews for separate audiences. Keep both the review and advice private.

Each question includes an issue category, a next step, an affected record count and up to five example references. A count can include both file and measurement records. It is not a count of independent experiments. For example, conflicting rewards at the same seed and step prompt a check of units, restart boundaries and job receipts. Shared ancestry prompts a check of the objective, actual checkout and invocation. A shared ancestor alone cannot establish which branch emitted a result.

The following lookup shows the path and row locator for each example using the pinned review. Keep command output local.

```python
import hashlib
import json
from pathlib import Path

advice = json.loads(Path("questions.json").read_bytes())
raw = Path("review-dir/review.json").read_bytes()
if hashlib.sha256(raw).hexdigest() != advice["review_sha256"]:
    raise ValueError("Review changed")
files = {f["id"]: f for f in json.loads(raw)["files"]}
for question in advice["questions"]:
    print(question["id"], question["question"], question["next_step"])
    for ref in question["examples"]:
        f = files[ref["file_id"]]
        rows = {r["id"]: r["locator"] for r in f["observations"]}
        print(ref["source"], f["path"], rows.get(ref.get("observation_id"), "file"))
```

Use the original review to inspect every affected row. Document the evidence behind each assignment. If two runs cannot be distinguished, keep both measurements separate and defer classification. A missing commit, command or seed stays unknown until you have a supporting source.

## Optional local model

Install the integrations extra and use an approved, already-running OpenAI-compatible chat completions service on loopback with strict JSON schema support. A small instruction model can prioritize a handful of issue categories. Substitute the actual model name, port and API prefix. Inject `RESEARCHFLOW_LLM_API_KEY` through your secret manager only if needed by that endpoint.

```bash
(
  unset RESEARCHFLOW_LLM_ALLOW_REMOTE RESEARCHFLOW_LLM_API_KEY
  export RESEARCHFLOW_LLM_BASE_URL=http://127.0.0.1:8000/v1
  export RESEARCHFLOW_LLM_MODEL=local-model
  trialweft legacy advise review-dir priorities.json \
    --expected "$REVIEW_SHA256" --only orbit --only worker --model
)
```

Each call makes at most one request with no redirects or tools. The local model receives temporary question IDs, predefined category names and counts. It receives no project aliases, paths, review text, file IDs, commits, commands, metric names or measurement values. Counts can still reveal sensitive information. Verify how the service handles requests. The adapter accepts only numeric loopback hosts and maps HTTP localhost to IPv4 loopback. Remote inference settings for other features cannot enable a remote provider here.

A valid `model_suggestion.priority` contains one to three distinct question IDs from this advice file. They are local to this selection. A model can suggest an order, never supply facts, assign trajectories or resolve conflicts. The complete deterministic list stays available in every case.

| `model_status` | Meaning |
| --- | --- |
| `not_requested` | Deterministic questions only. |
| `unverified` | Inspect the model's suggested starting points. |
| `install_trialweft_integrations` | The optional model client is missing. |
| `local_provider_or_validation_failure` | No suggestion was accepted. Check endpoint, model, authentication and schema support. |
