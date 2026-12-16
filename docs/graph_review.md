# Search a signed GitLab review offline

Use this source to connect a previously fetched review to other projects in a private knowledge graph. It needs `trialweft[integrations]`, a locally trusted GitLab project policy and the exact manifest SHA-256 from an independently trusted record. Indexing uses no GitLab client, access token or network connection.

If the review is still on GitLab, first use the **separate online** command below with a read token, an exact review repository commit and a new output directory. Skip this step for an existing local copy.

```sh
trialweft gitlab fetch-review --project-config policy.json \
    --commit "$REVIEW_COMMIT" --manifest "$MANIFEST_SHA256" retained-review
```

Create a private `catalog.json` and replace the placeholder with the full 64-character lowercase manifest digest. The paths resolve relative to the catalog. Keep the policy and catalog under your control. A policy supplied by an untrusted source could select the wrong signing key.

```json
{
  "schema_version": "trialweft.catalog.v1",
  "projects": {
    "historical": {
      "type": "review",
      "path": "retained-review",
      "config": "policy.json",
      "manifest": "REPLACE_WITH_TRUSTED_MANIFEST_SHA256"
    }
  }
}
```

```sh
trialweft graph build catalog.json graph.json
trialweft graph search graph.json "candidate" --kind review_comparison
trialweft graph neighbors graph.json "historical:review:$MANIFEST_SHA256"
trialweft graph check graph.json catalog.json
```

Use `graph build` with a new output path to refresh a snapshot. `graph check` verifies local sources again. Neither command checks the current GitLab branch, project visibility, CI status or merge state.

## What the review establishes

The adapter reads four fixed files in the review directory. It verifies the manifest envelope and its policy binding, checks the pinned digest and validates the historical Ed25519 signature in `authorization.json`. An expired authorization can establish a past signature. **This gives no present authority to publish, approve or merge.** Every review node carries the status `historical`.

The signed hashes must match `comparison.json` and the opaque bytes of `review.zip`. The adapter never interprets or extracts archive members. It accepts a comparable ResearchFlow v1 report and cross-checks the frozen protocol, code identities, inputs, evidence snapshots, counts, aggregate values and paired differences where applicable. This checks consistency within the supplied record. It does not rerun the experiment, inspect the underlying inputs, or establish that the candidate improved the science.

| Graph kind | Information retained |
| --- | --- |
| `review` | Manifest identity, policy and authorization digests, baseline and candidate commits |
| `review_comparison` | Eligible and excluded counts, means, sample standard deviations and candidate minus baseline |
| `review_protocol` | Frozen revision, design, evaluation digest, recognized direction and reproduction mode |
| `review_checkpoint` | Reported checkpoint and research commit |
| `review_bundle` | Hash of the retained archive |
| `review_input` | Input manifest identities |
| `review_evidence` | Submitted snapshot identities, arms and eligibility |

Check the retained comparison for the exact metric, units and reasons for exclusions before interpreting a difference. The adapter omits free text, URLs, actor names, raw signatures and credentials. It disallows document selection under this project type. Store graph snapshots privately because measurements and identifiers may themselves be sensitive. Historical reviews remain outside the [local decision queue](portfolio.md).
