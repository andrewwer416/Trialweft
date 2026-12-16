# Find plausible code when every copy looks different

A file may have a timestamp, a command and a run label but no reliable connection to a checkout. Keep the questions separate. Can the code bytes be recovered? Which versions could fit the record? What independent evidence establishes that a particular job actually ran those bytes?

Try the [legacy walkthrough](legacy_walkthrough.md) to see how a new source can change a prior assessment. Then use the following steps to investigate the code.

## Collect more than a branch name

1. For a large archive, [survey the filenames and sizes](survey.md) and choose a small, coherent batch. Include scripts, configurations, scheduler receipts, terminal transcripts and notes you are authorized to review. Include scripts even when a newer checkout calls them something else. Keep original folders intact.
2. Run [collection](legacy.md) on each host with a separate source alias for each repository root. Add `--code` to compare selected paths with bounded local Git histories and record the source file modification times. For detached work or stashed edits, opt into [local HEAD and stash history](legacy_code.md) with `--reflog`. A folder with no repository can still supply exact working bytes. No pushes, fetches, checkouts or model calls are needed.
3. Bring the private bundles and independently trusted receipts to one review machine. Use one `--expected` digest per bundle. For approved material add `--previews` to inspect short text excerpts. This also enables literal script references from notes and flags some edited reports.

```bash
trialweft legacy review review-dir desk-bundle gpu-bundle field-bundle \
  --expected "$DESK_SHA" --expected "$GPU_SHA" --expected "$FIELD_SHA" --previews
```

## Read the evidence

Open `review-dir/review.html`. **Compare code across sources** groups identical SHA-256 bytes regardless of name or machine. Expand a version to see its known paths, local commits and working copies. “No match at this path” can occur on an uncommitted edit, a rename, a different checkout or incomplete history. There is no remote inspection to establish whether a commit was pushed.

Choose **Competing code** to find ambiguous measurements. Under a measurement, expand **Compare code candidates**. Each candidate has at least one explicit lead. Trialweft looks for script basenames in the recorded command and, when previews are enabled, near the exact run label in a sentence or line. If neither supplies a name, an exact reported commit can supply selected code or configuration files. A command mismatch remains visible. An unsupported invocation or truncated note can leave no leads.

- Shared names are weak evidence. An edited script on one host might have the same name as a different script on another. A name match says nothing about the working directory, imports or environment.
- A matching digest identifies identical inspected file bytes. A Git relation can establish that the bytes were present in a particular commit. Neither finding identifies the running process. Dirty changes outside the selection are unknown.
- Times are separate clues. File modification time is shown in UTC. A recognized ISO timestamp from a row or log is shown as reported. A missing offset stays missing. Git times describe commits. Copies, clock skew, rebuilds or later checkouts can change the apparent sequence. Times never rank or select a candidate.
- A single candidate can still be wrong. The display is bounded to 24 versions per observation. The full inspected inventory is in `review.json`. See [Git limits and recovery](legacy_code.md) for the file and history bounds.

Select an origin, a tentative position and an explanation for each version worth retaining. Several can remain possible. A position describes the selected origin. The notes and origin travel with that measurement when you [apply assignments](legacy.md). Only deliberate assessments enter the project graph as `code_hypothesis` records. A hypothesis never changes the reported commit, fills an unknown seed or turns a score into an experiment. Unassigned assessments remain in the downloaded choices. Protect those choices separately.

## Revisit and compare

Use **Show one file per digest** to inspect an archive with many backups. This filter never assigns or discards other paths. Similarly worded excerpts whose numeric values differ can appear under **Edited reports**. This heuristic compares normalized short text, so inspect the original files and their full context.

To recover an exact committed version use `legacy recover-code` against the pinned review and a repository containing the object. To recover an uncommitted script use `legacy restore` against its source collection. Compare the copies in a scratch directory. Treat recovered code as untrusted. A missing job snapshot or unrecorded one-off script can be irrecoverable.

When a new machine appears, create a new review, then use [revisit](legacy.md). A changed candidate set, inspected origins or relevant excerpt references can invalidate earlier choices even if the CSV is unchanged. Receipt changes or missing independent support can warrant further review. Nothing automatically promotes historical evidence.
