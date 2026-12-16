# Review studies across projects

Use a private [knowledge graph](knowledge.md) to see which comparisons need attention. The review reads one saved snapshot offline. It never reruns experiments, changes decisions, or promotes artifacts.

```sh
trialweft graph build catalog.json snapshot.json
trialweft graph review snapshot.json --output review.html
```

Open `review.html` locally. Follow a queue entry to its project and study, then expand the decision, protocol, input versions or history. The standalone page needs no network connection or scripts. Use a new path for each export. The file is private to its owner on POSIX systems and existing files are never overwritten. Keep the JSON printed to stdout and the HTML private. Both may include sensitive research questions, notes and measurements.

For a narrower review, provide one `--only` per project alias. Set `SNAPSHOT_SHA256` to the full snapshot digest obtained through a trusted channel. The optional `--expected` flag checks it before filtering. The report's `snapshot_sha256` identifies the **selected graph**, so it can differ from the original digest.

```sh
trialweft graph check snapshot.json catalog.json --expected "$SNAPSHOT_SHA256"
trialweft graph review snapshot.json --expected "$SNAPSHOT_SHA256" \
    --only study --only notes --output selected.html
```

Only `graph check` in this example reads the source projects again. Rebuild to a fresh path after any changes. A snapshot can show a decision as current even after new runs have arrived elsewhere. Earlier graphs may lack review details, structured next steps, limitations and violations. Rebuild them before relying on these fields. An empty list cannot establish that checks passed.

## Schedule another review

Record the next step and the person responsible when making a decision. For example, replace the project directory and plan ID with your own.

```sh
trialweft --project studies/retrieval decision record PLAN_ID retain \
    --rationale "The candidate lost recall on short questions." \
    --follow-up "Repeat the comparison with more short questions." \
    --owner "Casey" --reviewer "Riley" --review-on 2028-02-29 \
    --trigger "Revisit sooner if the corpus changes."
```

The same optional arguments are available in Python as `owner`, `reviewer`, `review_on`, `trigger` and `follow_up` on `project.decisions.record`. Use up to 120 printable characters for each name and 512 for the trigger. Supply a valid UTC calendar date in `YYYY-MM-DD` format. The trigger describes a condition for a person to monitor. Trialweft does not evaluate it or send reminders.

Review details are self-reported. Trialweft never authenticates these names or treats them as approval. Choose names or aliases suitable for everyone who can read the decision, reports, graph and any exported excerpts. To reschedule, record a new decision on the same plan with `--supersedes DECISION_ID` and repeat every field you want to keep. The earlier record stays intact. Omitted fields have no value on the new revision.

The portfolio checks the **active** decision's review date against today's UTC date whenever you run `graph review`. A review is due on or after that date. Run the command again for an updated queue and export a fresh HTML page. Time alone never changes the stored decision, graph digest or scientific comparison.

## Read the queue

The review groups local studies by exact project alias and plan ID. Even identical plans in different projects stay separate. Each study lists its run counts, input dataset digests, active decision and superseded history. Active means the latest decision in that study. It can still require attention. The queue uses this order.

| Status | What to review |
| --- | --- |
| `stale` | Evidence changed. Inspect the recorded reasons, then compare against the newer evidence. |
| `blocked` | Resolve recorded problems such as missing pairs or duplicate attempts. |
| `hold` | Revisit the rationale and any recorded next step. |
| `undecided` | No decision was recorded. Check the available comparison before deciding. |
| `current` | Listed in the queue when a review is due or the recorded comparison contains candidate limit violations. |

The first four statuses count as unresolved. Within each status, due reviews appear first. A current decision to retain the baseline can correctly coexist with candidate violations. The report counts each recorded instance of a candidate metric exceeding its configured maximum, including repeated observations in a blocked comparison. It does not count superseded breaches again or infer violations from prose. Native research plans and documents appear separately and do not contribute local studies.

For stale and undecided studies, the graph builder captures an **unreviewed** comparison of the evidence available at build time. Its limitations and violations appear at the study level. A stale decision's original comparison and reasons to revisit it remain under `active`. For other studies the study-level assessment comes from the recorded decision. These comparisons support exploratory review. They do not establish deployment readiness.

## Consume the JSON

```python
from pathlib import Path
from trialweft.knowledge import KnowledgeGraph
from trialweft.portfolio import portfolio

graph = KnowledgeGraph.load(Path("snapshot.json"))
report = portfolio(graph)
for item in report["queue"]:
    print(item["project"], item["plan_id"], item["status"], item["violations"],
          item.get("owner"), item.get("review_on"), item["review_due"], item["follow_up"])
```

The `trialweft.portfolio.v1` result contains `summary`, `queue`, `projects`, `notice`, `as_of_utc` and `snapshot_sha256`. The summary counts active decisions with due dates reached (`reviews_due`) and with recorded next steps (`follow_ups`). Match a queue entry's fully qualified `plan_id` to a study under `projects[].studies`. Inspect `active.follow_up` when a decision exists and `assessment`, `limitations` and `violations` for its study.

Each study and queue entry has a `review_due` flag. Decision revisions and queue entries include any recorded `owner`, `reviewer`, `review_on` and `trigger`. The graph uses `records_owner`, `records_reviewer`, `records_review_on`, `records_trigger`, `records_follow_up`, `has_limitation` and `reports_violation` edges from decisions. Unreviewed comparisons attach their limitations and violations directly to plans.
