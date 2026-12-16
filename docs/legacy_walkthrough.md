# Adapt a legacy project in stages

This walkthrough starts with one old results file. A second machine turns up later, with a conflicting score for the same run. You will review both versions, keep one independent result and carry its assignment into a new review.

Run the blocks in order in **one Bash session** after [setup](../SETUP.md). The example uses four invented measurements and the core CLI. You need SQLite FTS5 for the search step. Nothing connects to a server or runs old research code.

## 1. Capture the first machine

```bash
umask 077
lab="$(mktemp -d "$HOME/trialweft-recovery.XXXXXXXX")"
cd "$lab"
mkdir desk worker
printf 'run,step,seed,score\nrun-17,5,1,0.81\n' > desk/scores.csv
printf 'run,step,seed,score\nrun-18,5,1,0.72\n' > desk/other.csv
trialweft legacy discover desk desk.json --alias desk
cat desk.json
```

Check that the catalog selects only the two CSV files. On a real machine, remove private or unrelated paths before collecting. Review bundles contain the original file bytes. The following helper reads the digest returned by each operation.

```bash
pin() { python -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$1"; }
trialweft legacy collect desk.json desk-copy > desk-receipt.json
trialweft legacy verify desk-copy --expected "$(pin desk-receipt.json)"
trialweft legacy review first desk-copy --expected "$(pin desk-receipt.json)" > first-receipt.json
printf 'Open %s/first/review.html\n' "$lab"
```

## 2. Record tentative assignments

On a headless server, run `trialweft serve --html first/review.html` with your [server options](server.md#choose-what-to-display). Save the browser download on your computer, then transfer it back to the server as `$lab/first-choices.json`. Stop the viewer with Ctrl+C before continuing.

In the browser enter `baseline` in **File trajectory** for both files. Choose **Download decisions** and save the file as `first-choices.json` in the directory printed above, alongside `first`.

For a **terminal-only alternative**, run this block instead of downloading choices. It labels only the two named files in this synthetic review. Use individual review for real records.

```bash
python - <<'PY'
import json
from pathlib import Path
choices = json.loads(Path("first/assignments.json").read_text())
for item in choices["files"]:
    if item["source"] == "desk" and item["path"] in {"scores.csv", "other.csv"}:
        item["trajectory"] = "baseline"
with open("first-choices.json", "x") as output:
    json.dump(choices, output, indent=2)
PY
```

## 3. Add the second machine

```bash
printf 'run,step,seed,score\nrun-17,5,1,0.64\nrun-19,5,1,0.69\n' > worker/results.csv
trialweft legacy discover worker worker.json --alias worker
cat worker.json
```

Confirm the catalog contains only `results.csv`. For separate physical hosts, collect on the worker, bring the whole bundle to your review machine and obtain a trusted receipt separately. Keep aliases stable. The order of the digests below matches the order of the bundles.

```bash
trialweft legacy collect worker.json worker-copy > worker-receipt.json
trialweft legacy verify worker-copy --expected "$(pin worker-receipt.json)"
trialweft legacy review combined desk-copy worker-copy \
  --expected "$(pin desk-receipt.json)" --expected "$(pin worker-receipt.json)" > combined-receipt.json
trialweft legacy revisit first first-choices.json combined draft.json \
  --prior "$(pin first-receipt.json)" --expected "$(pin combined-receipt.json)" > changes.json
cat changes.json
```

Open `combined/review.html`. For remote review, serve that page with `--html` and copy `draft.json` and `changes.json` to your browser machine first. Load `draft.json` under **How to record a reconstruction** and `changes.json` under **Review changes since a previous collection**. Select **Conflicting results** and search for `run-17`.

- The two scores of 0.81 and 0.64 might be retries or separate experiments. Keep both originals. File dates cannot resolve this.
- The assignment for `desk/other.csv` survives because the evidence for `run-18` stayed the same.
- `desk/scores.csv` needs attention because another record now shares the same labels. The new `worker/results.csv` also needs review. Its other row can be assigned separately when evidence supports that choice.

## 4. Import only the supported subset

For this exercise use the draft unchanged after checking it. To use your own revised choices, download them and substitute that filename for `draft.json`.

```bash
trialweft legacy apply combined draft.json recovered --expected "$(pin combined-receipt.json)" > migration.json
trialweft graph check recovered/library/knowledge.json recovered/catalog.json
trialweft graph search recovered/library/knowledge.json run-18 --kind legacy_observation
trialweft --project recovered/trajectories/baseline status
printf 'Open %s/recovered/index.html\n' "$lab"
```

Expect one historical observation in the baseline project and zero completed experiment runs. The other three measurements stay deferred. Keep both collections, reviews, receipts, choices and any original repositories. The project archive alone cannot restore all of these.

## Adapt this process to your lab

| What you find | Next step |
| --- | --- |
| Thousands of files and copies | [Survey](survey.md) before collecting. [Reconcile](reconcile.md) across separate reviews. |
| Several checkouts, renamed code or only local edits | Collect with [`--code` or `--reflog`](legacy_code.md) at each repository root. [Compare hypotheses](reconstruction.md) without executing scripts. |
| A database, notebook, incomplete log or unlabeled numbers | Check the [supported formats](legacy_formats.md) and document any [manual interpretation](mappings.md). Leave missing facts unknown. |
| Two objectives in the same file or on simultaneous branches | [Assign rows separately](legacy.md#3-split-by-objective), then use [independent code copies](trajectories.md) and separate output directories. |
| Too many gaps to prioritize | Use [guided questions](legacy_advice.md) offline. Model ranking is optional. |
| Ready to run again | Create a [new paired study](local_workflow.md) with pinned inputs. Historical scores cannot authorize a promotion. |
