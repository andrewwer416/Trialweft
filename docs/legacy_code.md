# Which code could have produced an old result?

A training directory can contain scripts copied from several branches, including changes that were never committed. Add `--code` to [legacy collection](legacy.md) to compare selected working files with the same paths in local Git history. Run collection at each repository root under a separate alias.

```bash
trialweft legacy collect cluster.json cluster-copy --only cluster --code > cluster-receipt.json
```

Check the file selection first. Include the launch script, training code, configuration and any version pins. Include missing filenames when known. Keep a private copy of each original repository. A collection includes the selected current bytes and only **digests** of historical versions.

## Reading the evidence

In `cluster-copy/collection.json`, open `sources.cluster.code`. The field `head` records the local checkout's commit at collection when available. An empty string means no usable current commit. Each entry in `files` carries the working SHA-256 digest and all matching commit IDs in the inspected history. The comparison uses exact bytes at the same relative path, including line endings.

| Status | Interpretation |
| --- | --- |
| `head` | The file matches the checked-out commit. Older or parallel revisions may have identical bytes. |
| `elsewhere` | The file matches at least one inspected commit, with no observed match at HEAD. Check whether HEAD was available. |
| `no_match` | No match was found in the inspected commits. Untracked work, renames, checkout filters, missing paths and skipped versions can all explain this. |
| `unavailable` | The working bytes or usable history were unavailable. Check file, code and history issues. |

The `commits` array gives the full ID, recorded parents, UTC committer time and a map from selected paths to SHA-256 digests. Missing entries may indicate absent or skipped paths. Follow parent IDs to understand merges. Commit times depend on the writer's clock and may change in a rebase. They cannot establish when a job ran. Git branch names in the enclosing history show present-day reachability.

For example, a launcher may match both the cat and dog branches while the selected detector matches only a cat revision. Intersect their candidate lists and compare the surviving revisions with the job manifest, environment, dataset and logs. An empty intersection can mean the directory was assembled after the fact. Document the ambiguity and leave the run unassigned if needed. Even a single candidate cannot establish which code ran. Use [isolated copies](trajectories.md) for follow-up work.

## Recover work outside the current branches

A detached checkout or a stash can contain the only remaining version of an experiment. On an authorized copy of the original worktree, use the following command instead of the first collection command. Include missing paths in your selection, especially any known untracked script names. A fresh clone usually lacks the original local records.

```bash
trialweft legacy collect cluster.json recovered-copy --only cluster --reflog > local-receipt.json
```

This includes `--code`. It separately inspects up to 64 recent HEAD reflog entries and 8 retained stashes, including their second and third parents when present. For an ordinary Git stash these parents can hold staged changes and untracked files. Up to 32 additional revisions per source are compared with the selected paths, with a separate 32 MiB blob budget. The original code status and matching commit list still describe the normal history window. Inspect `code.local_history` in the collection and **Compare code across sources** in the review for the additional versions. Use the same `recover-code` command below with the recorded commit ID.

Trialweft does not apply or drop stashes. The additional inventory includes IDs, parents, times and selected digests. Reflog messages and authors stay out of the collection. Keep even the metadata private. Local records can expire and their objects can be pruned. No expired objects are reconstructed, and there is no scan of arbitrary unreachable Git objects. A record in a reflog cannot establish that any job used it.

## Coverage and limits

- Comparison covers selected `.py`, `.sh`, `.bash`, `.ps1`, `.ipynb`, `.r`, `.jl`, `.m`, `.sql`, `.c`, `.cpp`, `.h`, `.rs`, `.js`, `.ts`, `.yaml`, `.yml`, `.toml`, `.ini`, `.cfg` and `.json` files, plus `Makefile`, `Dockerfile` and `requirements.txt`. Add paths manually if discovery misses them.
- Per source, the first 32 eligible paths in lexical order are compared, with JSON last. The first 128 commits in the captured topological order are inspected, reserving one slot for HEAD if present in that history. Earlier parents can lie beyond this window. Use smaller selections when an inventory approaches the collection size limit.
- Regular historical blobs up to 2 MiB each and 32 MiB combined are checked, counting identical Git objects once. Links, submodules and directories are skipped. A failed Git read can leave the entire comparison unavailable. Check `issues` for omissions before interpreting a result.
- Only local Git data is read. No checkout, script execution, filter invocation, remote fetch or LFS download is needed. LFS pointers compare as stored. Keep the source stable and use trusted repository metadata. Matching ignores permissions and cannot detect renamed paths, reconstruct missing content or verify a remote collector's claims.

## Compare recovered files privately

Suppose the cluster catalog selected `src/train.py` and your review lists two plausible revisions. Retrieve the collected working bytes and a historical version to separate new files. Use the original collection digest for `restore` and the review digest for `recover-code`. Set `COMMIT` to a full commit ID listed for this path under `sources.cluster.code.commits` in the collection.

```bash
trialweft legacy restore cluster-copy cluster src/train.py captured.py --expected "$CLUSTER_SHA"
trialweft legacy recover-code review-dir cluster /data/old-jobs "$COMMIT" src/train.py historical.py --expected "$REVIEW_SHA"
diff -u historical.py captured.py
```

`restore` can recover a captured untracked or modified file even after the source machine disappears. The original filesystem modification time, when collected, is an additional clue. Copying files can change it. `recover-code` needs a local Git repository that still has the requested commit. A local copy with the same objects works. Trialweft checks the exact path in that commit, verifies the Git blob and compares the bytes to the pinned historical SHA-256. It writes a new private, non-executable file outside the repository, review and metadata. No branch is changed. If the repository or object is gone, a digest alone cannot recover its contents. Treat old code and diffs as potentially sensitive.
