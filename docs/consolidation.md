# Bring several versions of one project together

If you have five copies of a detector, two result directories and a database from another machine, start with **one review**. Keep each checkout and each separate results folder intact. You can decide which measurements belong together after you see them side by side.

Use **Workspace → Recovery** for folders visible to the server. Use the [command line](#collect-on-several-machines-or-compare-git-history) on each original machine if you need local Git evidence. You can bring the resulting collections into the same web review.

To separate parameters and label maps from measurements, trace DOCX or text launch instructions, and pin files for a new study, see [From an old run to a new experiment](recovered_inputs.md).

## Decide what belongs together

| What you found | How to represent it |
| --- | --- |
| Two checkouts of the same repository, each with local edits | Give each folder a distinct source name, such as `desk` and `worker`. Keep the same relative paths in both. |
| A detached folder of metrics | Make it a third source. Leave the producing checkout unknown until you find evidence. |
| One detector used with two datasets or preprocessing pipelines | Use a single project such as **Detector**. Give each comparison you want to track separately a trajectory such as `dogs-v2-tiles` or `dogs-v2-full`. |
| Two objectives sharing code | Use distinct trajectories such as `cats` and `dogs`. A source can supply both, even in one CSV. |
| Two copies of the same report | Compare their bytes, inspect the context and defer the redundant copy if appropriate. Counting both can inflate the apparent number of trials. |

A **source** records where you found the evidence. A **trajectory** is your grouping of the results. It can span many sources. Neither a folder date nor a branch tip establishes which code generated a score. Record why you made a match and leave uncertain items open.

## Use the web interface

1. Put the folders under the server's recovery directory. Docker Compose uses `./recovery-sources` by default. To point it at an existing archive, set `TRIALWEFT_RECOVERY` to the host directory and run `docker compose up -d`. Compose mounts it read-only at `/recovery`. For a Python deployment set `TRIALWEFT_RECOVERY` to the directory the server can read. Keep a separate writable workspace.
2. Open **Workspace → Recovery** (`/recovery`). Find the immediate subfolders to compare and scan their metadata. The browser lists up to 2,000 source folders and can scan up to 64 together. Put loose files in their own subfolder. To reuse a collected bundle, give it a subfolder containing exactly `collection.json` and `objects/`. Keep the original receipt elsewhere.
3. Select individual raw files or entire pinned collections. Compare the displayed digest with your independent receipt. Name the new project. Start with metrics, configs, scripts and notes from one question. Prepare the review. The scan reads raw file metadata and existing collection manifests. Preparing the review copies selected raw bytes privately and extracts recognized measurements. Browser capture skips Git history. No model server is required.
4. In **Group results**, compare **Shared** (identical bytes elsewhere) and **Different** (different bytes at the same relative path in another source). Narrow by source, folder, dataset, pipeline or reported branch. The folder filter counts files directly in that folder.
5. Check **To fill** across all matching pages. Enter a trajectory and choose **Fill unassigned**. Existing choices and explicit deferrals stay in place. Inspect duplicates, conflicts and files without measurements individually. Use **Undo last fill** if the selection was too broad. Split a mixed file by assigning individual rows. Use `-` to defer a row even when the file has a default.
6. **Save draft** before leaving. Once you have assigned at least one item, choose **Create project** to put the reviewed trajectories in one new project. Use the graph to look up the historical evidence. Your current project and source repositories stay unchanged.

**Returning with another folder?** To continue an unfinished review, choose **Resume review**. To include more sources, scan the full set you want in a new review. Under **Carry choices from a saved review**, select the earlier draft or completed review. Keep the same source names. Check the changed and removed counts before creating another project. Trialweft carries choices for unchanged files forward and flags changes to run context, supporting files or identical copies. A repeated alias that now needs a digest suffix can require review again. The old project and draft remain available.

**After creation**, open **Trajectory summary** on the project for the first few measurements and gaps in each group. Follow **Explore graph** to search the recovery snapshot. It stays fixed when you add new studies to the project.

For example, a recorded command of `python detect.py --dataset dogs-v2 --pipeline tiles` lets you filter to `dogs-v2` and the tiles pipeline. The filters read simple literal `--dataset` or `--data` and `--pipeline` or `--config` values. Missing or ambiguous options stay unknown. Inspect notes and paths for clues before filling those rows. Trialweft never executes a recorded command.

## Collect on several machines or compare Git history

Run the commands from a new private working directory **outside** your inputs. Use fresh output names each time. The sample paths stand for your own folders. Keep receipts private and retain their original SHA-256 values for verification.

### Plan the selection

```sh
trialweft legacy plan sources.json \
  --source desk=/archive/detector-main \
  --source worker=/archive/detector-experiment \
  --source scores=/archive/loose-results
```

If your checkouts already share one parent, this alternative uses each immediate subdirectory as its own source.

```sh
trialweft legacy plan sources.json --parent /archive/checkouts \
  --include '*.csv' --include '*.py' --include '*.yaml' --exclude 'cache/*'
```

**Plan** writes an editable list of paths without opening the source files. By default it proposes known code, configuration, document and result formats. Repeated `--include` patterns replace that default. Exclusions win. Patterns are case-sensitive and `*` spans directory separators, so `*.csv` also finds nested files. Check the counts and skipped items. Inspect `sources.json` for sensitive files and remove unwanted entries and empty sources. Keep it in place because paths are relative to the catalog.

### Capture and review

Define the receipt helper once in your shell. If you already have collections, skip `collect` and use the multi-machine example below.

```sh
trialweft_receipt_sha() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["sha256"])' "$1"; }
trialweft legacy collect sources.json capture --code > capture-receipt.json
trialweft legacy combine review capture \
  --expected "$(trialweft_receipt_sha capture-receipt.json)" > review-receipt.json
```

- **Collect** copies selected files into a private collection and records hashes. Inspect the receipt for omissions. `--code` adds file times and compares selected working files with local Git versions. Use [`--reflog`](legacy_code.md) to include additional local history such as recent HEAD and stash entries. Run this at the original checkout when possible. A matching script alone cannot prove the full run environment.
- **Combine** verifies collections against the supplied digests and prepares a review. If you already have collections, skip planning and copying. For multiple machines, transfer each complete collection and its receipt separately. Use this alternative with one digest per collection in input order.

```sh
trialweft legacy combine review desk-copy worker-copy \
  --expected "$(trialweft_receipt_sha desk-receipt.json)" --expected "$(trialweft_receipt_sha worker-receipt.json)" \
  --label desk --label worker > review-receipt.json
```

Labels distinguish repeated source names. Without labels, combine adds a digest suffix to repeated aliases. Keep the original source names for restoring files. Include each collection only once. Keep labels stable for future reviews.

Open `review/review.html` locally and group the results as above. In this offline viewer use **Download decisions** and save `decisions.json` in your working directory. These are reconstruction choices only.

### Create the project and check the graph

```sh
trialweft legacy apply review decisions.json converted \
  --expected "$(trialweft_receipt_sha review-receipt.json)" --project-name 'Detector'
trialweft graph check converted/library/knowledge.json converted/catalog.json
trialweft graph search converted/library/knowledge.json accuracy --kind legacy_observation
```

**Apply** creates `converted/project` with a distinct `legacy-history` dataset version per trajectory. Each holds assigned observations and source references. Training datasets and raw files remain separate unless you explicitly [save reusable inputs](recovered_inputs.md). Open `converted/index.html` for the summary and keep `converted/migration.json` for the dataset IDs and deferred items. Omit `--project-name` to create independent projects under `converted/trajectories/` with a shared searchable graph.

## Keep the evidence and continue later

- A review can hold up to 64 sources, 512 files and 6,000 measurements. Files over 128 MiB are excluded. Narrow by question or use [survey](survey.md) for large archives. Use [reconcile](reconcile.md) across reviews to find duplicate files and contradictory results spanning batches. For unfamiliar formats see [measurement mappings](mappings.md).
- Keep the original folders, collections, trusted receipts and review choices. Compose sessions live under `/workspace/.recovery/<id>/`, including `review/`, `capture/` when raw files were selected, and `converted/` after creation. Protect these files like the original data. Read-only mounts do not prevent disclosure through a review.
- When another machine turns up, [revisit the previous review](legacy_walkthrough.md) to carry forward supported choices and inspect changes. A new review needs its own digest.
- The historical data remains unverified. Grouping results does not merge Git branches, isolate future code edits, reconstruct missing datasets, log successful runs or promote decisions. Use [separate working directories](trajectories.md) for ongoing code changes.
