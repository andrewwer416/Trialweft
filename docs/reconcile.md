# Check for disagreements across reviews

[Large surveys](survey.md) keep each collection manageable. Separate batches can hide conflicting measurements. Use `legacy reconcile` to compare the pinned reviews before counting independent results. Work within one authorized audience. The combined report can expose names, labels and measurements across all included projects.

## Compare two or more reviews

Run this in a private working directory. Use the trusted review digests from each original `legacy review` receipt. Supply one digest per directory in matching order.

```bash
umask 077
trialweft legacy reconcile comparison desk-review worker-review \
  --expected "$DESK_REVIEW_SHA" --expected "$WORKER_REVIEW_SHA" > comparison-receipt.json
PIN=$(python -c 'import json; print(json.load(open("comparison-receipt.json"))["sha256"])')
trialweft legacy find comparison --expected "$PIN" --run orbit-07
trialweft legacy find comparison --expected "$PIN" --digest "$FILE_SHA" --limit 20 --offset 20
```

Open `comparison/index.html` for counts and sample cases. The receipt binds the input reviews and the full `findings.jsonl` index. A lookup verifies that index, including pages beyond your query. Each reference contains a review digest, file ID, source alias, path and file digest. Measurement cases also retain the original row locator, value, reported commit, branch and command digest where applicable. Raw commands, note previews and script bytes stay in the private source reviews and collections.

- A conflict groups a reported run, metric, seed and step across at least two different reviews when the numeric values differ. A repeat is a matching group with one value. Missing seeds and steps can coincide. Different jobs can reuse names. There is no automatic choice of a winning result.
- The same bytes can appear under different paths and dates. A matching digest can identify a backup, a copied input or an intentionally shared script. It does not confer independent confirmation.
- Check each original review for units, interpretation rules, data versions, command and missing fields. Anonymous measurements stay counted separately. The comparison never infers run IDs from row position or file dates.
- Exact run lookup searches only cross-review cases. Digest lookup searches only source files shared across reviews. Empty results can also mean there was just one review with that label or digest. These commands do not edit choices, notebooks or source evidence.

## Include many batches

A private JSON review set can replace positional arguments. Use safe relative paths below the manifest's directory, with one entry per distinct review. Replace the placeholders with full original digests.

```json
{
  "schema_version": "trialweft.review-set.v1",
  "reviews": [
    {"path":"desk-review","sha256":"DESK_REVIEW_SHA"},
    {"path":"worker-review","sha256":"WORKER_REVIEW_SHA"}
  ]
}
```

```bash
trialweft legacy reconcile comparison-all --manifest review-set.json
```

The limits are 2,000 reviews, 100,000 file entries, 250,000 observations, 512 MiB of review JSON, 256 MiB of output index and 64 MiB per group. The comparison holds metadata in memory. Allow spare memory for large groups. Use smaller sets when a batch exceeds the bounds. Keep a single review per capture when counting results, since successive snapshots can reference the same evidence.
