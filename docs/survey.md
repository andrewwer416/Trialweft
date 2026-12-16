# Survey a large archive before copying files

Use `trialweft legacy survey` on each machine when you have more files than you can review at once. It reads directory entries and file metadata. It never reads source file contents, computes content hashes, queries Git or opens databases. Run it in the archive's trust boundary. Filenames, folder structure and timestamps may themselves be sensitive.

## Try two selections together

Choose an approved directory on the machine holding your files. Run a separate survey at each repository root to retain its local history during later collection. This example assumes at least 76 files are proposed. If only one catalog is generated, collect just that one and omit the second bundle from review.

```bash
umask 077
trialweft legacy survey /data/old-jobs gpu-survey --alias gpu --batch-size 75
```

Open `gpu-survey/index.html` offline. Review the proposed paths and their sizes in `gpu-survey/survey.json`. Repeated filenames are flagged after case folding and Unicode normalization. Each path remains separate. Neither a matching name nor a matching timestamp establishes that two files contain the same data.

Inspect each proposed `sources.json` and remove anything that should stay private. Include only files you are authorized to copy. Unfamiliar formats such as FITS, HDF5, Parquet, extensionless files and model checkpoints can appear as candidates. Their contents may remain unparsed and may contain sensitive data. Even a collection with zero recognized measurements may contain complete files. The suggested paths are relative to each catalog's directory. Keep it in place or adjust its root path if you move it.

```bash
trialweft legacy collect gpu-survey/gpu-0001/sources.json first-bundle
trialweft legacy collect gpu-survey/gpu-0002/sources.json second-bundle
trialweft legacy review combined-review first-bundle second-bundle
```

Open `combined-review/review.html`. Both aliases represent the same machine. A run label repeated across these selections may reflect a single job. Review related selections together where possible. You can also collect one catalog on its own. For real migrations, retain each receipt and pin the collection digests during [review](legacy.md).

## Budget and limits

- The default catalog size is 200 files. Choose 1 to 512 with `--batch-size`. Use distinct aliases of at most 59 characters across surveys. The generated suffixes follow sorted relative paths. The same input produces the same groups. New files can shift later groups, so retain reviewed catalogs for repeat collection.
- The report records the proposed bytes per catalog and overall, without discounting possible duplicates. It records modification times in nanoseconds since the Unix epoch. These times can reflect a restore or copy. The survey digest covers the metadata report. It says nothing about the contents of files later collected or edits to a catalog.
- Hidden, sensitive and unsupported path names, links, special files, recognized SQLite sidecars and databases with such companions are skipped. A skipped directory counts once. Export a consistent database backup first. Regular files over 128 MiB appear in the table with an exclusion reason. Prepare a smaller export for collection.
- Choose a specific project directory. The survey rejects broad roots including the filesystem root, top-level directories and your home directory. It stops without publishing a partial survey above 100,000 entries, 50,000 eligible or oversized regular files, 16 MiB of candidate path data, 2,000 catalogs or a 32 MiB metadata report. Narrow the root or increase the batch size if catalog count is the constraint.
- One review allows 64 collections, 64 distinct source aliases, 512 total paths and 6,000 observations. A single large file can exceed extraction limits. Split large exports into coherent subsets. Keep a record of which selections belong to each machine and check related runs across reviews yourself. Conflicts are evaluated within one review.

When batches are reviewed separately, [check the pinned reviews together](reconcile.md) for shared bytes, repeated measurements and conflicting values.
