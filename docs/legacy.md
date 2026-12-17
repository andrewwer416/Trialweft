# Recover a project with incomplete records

Start with one question and a few files. You can recover a useful subset even when the original tracker is gone. Trialweft keeps four things distinct.

| Record | What it means |
| --- | --- |
| Collection | Exact bytes of each captured file, local Git ancestry where available, and reasons for omissions. |
| Review | Measurements extracted from the captured bytes, their original locations and possible conflicts. |
| Assignments | A person's interpretation of the files, rows and supporting material. |
| Recovered projects | One versioned historical dataset per chosen trajectory. You can query these alongside current research. |

**Many copies of the same project?** [Consolidate folders and collections](consolidation.md) through **Recovery** in the web workspace. The same guide covers `legacy plan`, `legacy combine` and `legacy apply --project-name` for a single project across trajectories.

**New to recovery?** Run the [two-machine walkthrough](legacy_walkthrough.md) first. It uses invented data and walks through a conflicting result, a preserved assignment and a partial import.

| Situation | Start here |
| --- | --- |
| Thousands of scattered files | [Survey before copying](survey.md) and [compare batches](reconcile.md) |
| Unclear input format or missing measurement labels | [Formats and limits](legacy_formats.md) and [reviewer mappings](mappings.md) |
| Multiple machines, branches or uncommitted scripts | [Compare code](reconstruction.md) and [recover historical versions](legacy_code.md) |
| Missing context or too many open questions | [Review guidance](legacy_advice.md) |

## 1. Make a small selection on each machine

Use the [local package prerequisites](../README.md), SQLite with FTS5 for graph search, and optionally Git with Linux `prlimit` for ancestry. There is no required tracker, SSH daemon, model, hosted account or database server. Use a private working directory outside the source trees. Choose a new name for each output.

```bash
umask 077
set -o noclobber
trialweft legacy discover /data/old-jobs cluster.json --alias cluster
```

Discovery inspects directory entries and proposes familiar filenames. It skips hidden paths, links and common sensitive names. **Read the catalog and edit the list before collecting anything.** A minimal catalog also works without discovery.

```json
{
  "schema_version": "trialweft.sources.v1",
  "sources": {
    "cluster": {
      "path": "/data/old-jobs",
      "files": ["scores.csv", "backup/rewards.sqlite", "job.sh", "notes.md"]
    }
  }
}
```

Paths in `files` are relative to the named root. A relative root resolves from the catalog. Put each repository root under its own alias to include its Git history. Collection captures all local branch names and bounded commit ancestry for that root. A folder without Git still works. Preserve any known missing filename in the list to document its absence. Export a **consistent database snapshot** first. See [accepted formats and extraction limits](legacy_formats.md). Use an explicit, reviewed export for a remote database. A series of unlabeled numbers cannot tell us what was measured.

```bash
trialweft legacy collect cluster.json cluster-copy --only cluster > cluster-receipt.json
```

Repeat on each host with unique aliases. A catalog can have several roots. Repeat `--only` to select local roots. Without a filter all roots must be available. Use your approved file transfer to bring the entire collection directory to one private review machine. Obtain the receipt digest independently. A digest protects against accidental changes relative to that receipt. It cannot authenticate the person who supplied it.

## 2. Check the evidence

In this Bash example, substitute the actual trusted digests for the variables. Repeat the collection and digest arguments in matching order for multiple machines.

```bash
trialweft legacy verify cluster-copy --expected "$CLUSTER_SHA"
trialweft legacy review review-dir cluster-copy laptop-copy \
  --expected "$CLUSTER_SHA" --expected "$LAPTOP_SHA" > review-receipt.json
REVIEW_SHA=$(python -c 'import json; print(json.load(open("review-receipt.json"))["sha256"])')
```

Open `review-dir/review.html` locally. The guided questions filter the files and suggest what to check. Look for repeated measurements and run labels, absent or abbreviated commits, dirty checkouts, conflicting branches, missing arguments and partial logs. Use the Git diagram to see merges and shared ancestors. Its preview shows up to 24 commits across four active lanes. The accompanying text lists the full captured history. A branch visible today is weak evidence of where a job ran months ago.

- A possible conflict means the same reported run, metric, seed and step have different values. Missing fields, separate environments, units or restarted jobs can explain it. No value wins automatically.
- Reported commands are text. A few common script and input arguments are checked against the selection. A missing path here may exist elsewhere. Trialweft does not run commands, load saved policies or reconstruct arbitrary shell expressions.
- Add `--previews` during review to include the first 1,600 characters of eligible text notes and scripts up to 256 KiB. Expand a measurement to see up to five other excerpts mentioning its full commit or a matching run token of at least four characters. Check the context before citing anything. The same label can mean different things in different folders. Short, punctuated or truncated references may be missed. Inspect the original privately for the full context. Previews stay in the review.
- For a portable checklist or optional small model ranking, use [guided advice](legacy_advice.md). The default review works offline. Only the explicit model option sends predefined issue categories, temporary question IDs and counts to a local service.

## 3. Split by objective

Choose names like `cats` and `dogs` for separate questions. Use the file default for a single objective. For a mixed CSV or database, expand its measurements and override individual rows. Blank file defaults defer work. A dash on a row defers it even when the file has a default. File notes follow every selected group from that file. A row note belongs to one observation. Cite an optional captured file to record the supporting path, collection and hash. Notes cannot change the reported value, code or seed.

For a [headless server](server.md#choose-what-to-display), run `trialweft serve --html review-dir/review.html` with your server options, then open the printed URL on your computer. Transfer your downloaded `decisions.json` back to the working directory on the server before applying it. The viewer never submits your changes.

Use **Download decisions** to save a private JSON file. Reload it under **How to record a reconstruction**. The browser keeps unsaved changes only in memory. Alternatively, copy `review-dir/assignments.json`, edit `trajectory` and `note`, and map observation IDs to names or `-` in `overrides`. Optional `annotations` maps observation IDs to objects like `{"note":"Possibly a restart","support":""}`, where support can be a captured file ID. Preserve every original file entry. Check all choices before applying.

```bash
trialweft legacy apply review-dir decisions.json converted --expected "$REVIEW_SHA"
trialweft graph search converted/library/knowledge.json reward --kind legacy_observation
trialweft graph check converted/library/knowledge.json converted/catalog.json
```

Open `converted/index.html`. Each assigned group has a new project under `converted/trajectories`. Its `legacy-history` dataset contains the assigned rows, source references and flags. Raw files stay in the original collections, since a single database may include other trajectories. Search the combined graph by run, revision, reviewer context or measurement. Matching source digests connect projects through `same_bytes`. Include the projects in an existing [catalog](knowledge.md) to search them alongside current work. For full-text search over selected documentation add a reviewed document source separately.

**Historical observations remain unverified.** Applying assignments creates no successful runs, decision approvals, GitLab promotions or XScientist checkpoints. Retain the migration receipt, choices, pinned review, collections and original repositories separately from any [project archive](archive.md). To recover one original file to a new path, use its exact inventory name.

```bash
trialweft legacy restore cluster-copy cluster scores.csv recovered.csv --expected "$CLUSTER_SHA"
```

## 4. Incorporate newly recovered files

Collect a new snapshot of changed sources. Combine it with any still applicable collections in a new review. Keep stable aliases and retain the previous review. With the new digest in `NEXT_SHA`, create a draft.

```bash
trialweft legacy revisit review-dir decisions.json review-next draft.json \
  --prior "$REVIEW_SHA" --expected "$NEXT_SHA" > changes.json
```

Inspect `needs_review`, `changes` and `removed` in `changes.json`. The explanations in `changes` include up to eight previously seen paths for newly encountered files with identical bytes. A possible move never transfers a decision automatically. If only the filesystem time changed, `mtime_changes` lists the old and new values and the choice stays in the draft. Check any explanations you based on file dates yourself. Changed files, recorded Git history, related sets of reported run rows, duplicate groups and changed supporting references can invalidate previous choices. The draft leaves affected files blank. This check cannot detect changes in scientific meaning outside the recorded evidence. In `review-next/review.html`, open **Review changes since a previous collection** and load your trusted `changes.json`. The **Needs review again** and **Changed file times** filters show affected paths. The report is a navigation aid. It must reference this exact review but its contents are not authenticated by the browser. Load the draft separately under **How to record a reconstruction**, check all choices and apply to a fresh destination. The old notebooks stay intact. Never use a new reconstruction to overwrite subsequent experiments.

## 5. Get back to reproducible research

Use [separate code copies](trajectories.md), immutable dataset versions and separate mutable outputs. Record a clean [new study](local_workflow.md) with exact inputs, code, environment, comparison rules and failure criteria. For spacecraft RL retain the simulator version, reset conditions, scenario seeds and reward terms. For retrieval retain the corpus, queries, relevance labels, chunking and index settings. For spectra preserve instrument, units, band definitions, calibration and processing level. Compare new runs only after those choices are explicit.

## Handling limits

Work with authorized, stable files and trusted Git metadata. Stop writers or use a snapshot. Inventory checks cannot freeze a fleet or protect against an actively changing filesystem. Collections and HTML are unencrypted. Name filters and limited credential checks cannot sanitize binaries, databases, large files or arbitrary free text. Scrub sensitive exports before selection. Keep different access boundaries in separate reviews. Graph filters and aliases do not grant or enforce access.

Discovery visits at most 20,000 entries. A review accepts up to 64 collections, 64 distinct sources, 512 selected paths, 128 MiB per captured file and 6,000 extracted measurements. JSON inventory files are limited to 32 MiB each. Text and database extraction have [smaller limits](legacy_formats.md). At most 64 distinct trajectory names can be applied. For larger histories use coherent batches, preserve stable source IDs in your own crosswalk and check across batches for related runs. Run [cross-review reconciliation](reconcile.md) to uncover conflicts between batches.
