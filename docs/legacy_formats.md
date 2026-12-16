# What can be recovered from old result files?

Trialweft reads measurements from selected, private file copies. It does not run an old command, import a project module, query a live tracker or infer which result was final. A recovered row describes what a file reports. It cannot prove execution, comparability or approval.

Keep the original export and its hash. A row's locator is meaningful only against that exact file version. CSV and TSV locators use the physical line where the record ends. Text and JSON Lines use the source line. JSON uses the record position. SQLite uses the table and the scan position in the immutable copy. Positions start at one. A measurement number distinguishes multiple readings in one record. Re-exporting a table or changing column order can change positions.

## Formats

| Source | Accepted shape |
| --- | --- |
| CSV or TSV | Header row with unique field names followed by rows of the same width. Standard quoting is supported. |
| JSON | One object, an array of objects or an object containing only a `records` array. A row may contain a `metrics` object of named numeric values. No recursive discovery. |
| JSON Lines | One object per nonblank line in `.jsonl` or `.ndjson`. A torn final record is flagged. Earlier complete rows remain visible. |
| Text | `.log` or `.txt` with explicit unquoted fields such as `run_id=orbit-07 step=96 seed=7 reward=1.5`. A colon can replace the equals sign. Keep all metadata on the same line. No command is reconstructed from log text. |
| SQLite | `.sqlite`, `.sqlite3` or `.db` containing ordinary tables with recognized fields. A table named `metrics` can use `key` instead of `metric`. An `is_nan` flag on a long-form measurement prevents treating a placeholder as a result. |

For database inputs, obtain a **consistent standalone export** on the owning system first. Use the database's own snapshot or backup facility. Export selected tables as CSV if a standalone copy is unsuitable. Never discard a WAL or journal file to force a conversion. SQLite copies with sidecars or a WAL-mode header are refused. The adapter opens an immutable read-only URI with trusted schema disabled, allows only its bounded read queries, and skips views, virtual tables, generated and hidden columns. Use simple ASCII table names containing letters, digits or underscores, beginning with a letter or underscore. A SQL dump is never executed.

If the source uses different column names or records one number per line, see [reviewer-defined mappings](mappings.md).

## Fields

For the broadest compatibility, export one measurement per row.

```csv
run_id,metric,value,step,seed,commit,command,branch
orbit-07,reward,1.1,64,7,,python train.py --seed 7,main
orbit-07,reward,1.5,96,7,,python train.py --seed 7,main
```

Use `metric` and `value` for custom measurements. `metric_name` also works. JSON can use `{"run_id":"r8","metrics":{"recall_at_20":0.81,"latency_ms":87}}`. Common wide columns include `reward`, `return`, `loss`, `accuracy`, `precision`, `recall`, `f1`, `map`, `mrr`, `ndcg`, `hit_rate`, `score`, `ndvi`, `rmse`, `mae`, `mse`, `auc`, `success_rate`, `scan_seconds` and `latency_ms`. Common prefixes such as `train_`, `eval/` and `mean_` and cutoffs such as `@10` and `_at_20` are accepted. Other numeric columns are ignored. Use explicit metric names for domain-specific formats.

Optional identity fields are `run_id` (`run`, `run_uuid`), `step` (`global_step`), `seed` (`random_seed`), `commit` (`git_sha`, `git_commit`, `commit_sha`), `command` (`cmd`, `run_command`) and `branch` (`git_branch`). Supply one spelling per field. Unknown strings remain empty. Unknown steps and seeds remain null. A seven-character or longer abbreviated hexadecimal commit can be retained for review. Only an exact matching captured Git object can anchor a history lookup.

Missing values, booleans, nonfinite numbers, units attached to a numeric string and unlabelled lists require review. Steps and seeds require signed 64-bit integers. Repeated rows and conflicting values are preserved individually. A seed, metric or branch from another line never fills a gap. Keep source-level context about units, resets, evaluation splits and code changes. Export a separate corrected file when a mapping is defensible and retain the original evidence.

## Limits and privacy

Use UTF-8 text, up to 4 MiB per extraction and 128 Ki characters per line. SQLite extraction accepts up to 64 MiB and 64 tables. The per-file bounds are 128 columns per record, 10,000 input rows, 1,000 measurements and 100 issue messages. Additional limits apply to SQLite instructions and individual records. A warning about a partial file means the retained measurements may be incomplete. Split large exports into smaller, separately hashed files.

Run, branch and metric labels use short ASCII identifiers. The extractor withholds suspicious labels and commands. Credential detection is best effort. Collection can retain complete bytes, including unrelated database tables. Review and sanitize any material before collecting it. Restrict both the collection and the resulting report to authorized readers.

## Saved notebook output

Add `--notebooks` to `legacy review` to inspect explicitly selected Jupyter version 4 files up to 4 MiB and 2,000 cells. Without that flag, notebooks remain references. Stored plain-text execution results and stdout or stderr streams can contain named log fields or one complete JSON object per line. Markdown, cell source, rich displays, tracebacks and attachments do not supply measurements. No kernels run. Do not assume that a saved output is current. Treat notebooks as private because a raw collection still holds the complete selected file.

A locator identifies the cell, output, line and measurement. The execution counter can reset, be absent or disagree with another cell. Trialweft flags those cases. A saved source digest covers the UTF-8 bytes of the stored cell source after joining Jupyter text chunks. It can help locate an identical standalone file, regardless of name. Edits, hidden state, imports and external data can still make the result irreproducible.

## Script identities

If a recorded row has an exact 64-digit hexadecimal `script_sha256` or `entrypoint_sha256`, a review of collections made with `--code` compares it with inspected script bytes across machines. This identifies corresponding bytes even after a rename. A script hash is a separate claim from a Git commit. When the two disagree, investigate working copies and partial inventories. An absent commit stays unknown. The review also retains supported ISO date-time strings in `timestamp` and leading ISO timestamps on named log lines. No identity is inferred from a clock reading.
