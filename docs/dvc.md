# Use an existing DVC 3 dataset offline

The `trialweft dvc` commands read a trusted Git registry where the data is already available locally. They work with the core package, Git and Linux `prlimit`. They never run DVC, load a DVC configuration, contact a remote or update the registry. The registry can be separate from your research project.

## Check, attach and recover

Use a registry checkout with a standard `dvc add data/spectra` output. Obtain the expected full commit ID from the data producer. For a new local example, the commands below create a small registry with a real DVC 3 installation. Skip this block if you already have a registry and a project.

```bash
work=$(mktemp -d)
registry="$work/registry"
project="$work/study"
git init "$registry"
(
    cd "$registry"
    dvc init
    mkdir -p data/spectra
    printf 'nm,intensity\n420,22\n' > data/spectra/a.csv
    printf 'nm,intensity\n527,31\n' > data/spectra/b.csv
    dvc add data/spectra
    git add data/spectra.dvc data/.gitignore
    git -c user.name=Demo -c user.email=demo@example.invalid commit -m 'Register two spectra'
)
rev=$(git -C "$registry" rev-parse HEAD)
trialweft init "$project"
```

With an existing checkout, set `registry`, `project`, `rev` and `work` explicitly. Use an alias like `optics` that uniquely identifies the registry in your lab. The commands below use Bash.

```bash
source_flags=(--registry "$registry" --alias optics --rev "$rev" --pointer data/spectra.dvc)
trialweft --project "$project" dvc check "${source_flags[@]}"
id=$(trialweft --project "$project" dvc attach spectra "${source_flags[@]}" \
    -m 'Two calibration samples' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
trialweft --project "$project" dataset verify "$id"
trialweft --project "$project" dvc recover "$id" "$work/recovered"
```

`check` reads the committed pointer and recomputes the DVC hash, size and file count from the actual output. The registry HEAD must equal the specified commit. The pointer must match the committed bytes, including line endings. Changes elsewhere in the worktree do not affect the check.

`attach` captures the checked bytes into the local project. It retains the original pointer text and SHA-256, output path and DVC checksum, registry alias and full commit in `metadata.dvc`. Use the resulting dataset ID as a study input, or pass `--parent ID` to the next attachment to record lineage. Allow temporary disk space for a full private staging copy in addition to any newly retained content.

`recover` works after the registry goes offline. It writes `data/spectra.dvc` and `data/spectra/` under a **new** directory. It verifies the local SHA-256 objects and recomputes the DVC checksum before publishing the result. Git metadata, DVC cache and credentials are excluded. Use `dataset restore` instead when you only need the input file or directory contents.

## Supported inputs and limits

- Use one conventional DVC 3 `.dvc` file with an output whose name is the pointer filename minus its last `.dvc` suffix. The pointer path is relative to the registry root. Absolute paths, traversal, hidden components and symlinks are rejected. Use simple ASCII names in the pointer path. Nested data files can have Unicode names.
- The reader accepts the plain one-output block emitted by DVC 3.67.1. It expects `outs`, `md5`, `size`, optional `nfiles` for directories, `hash: md5` and `path` in that order. Pointer size is limited to 4 KiB. Custom YAML, extra fields, commands, external imports, `dvc.yaml` stages, empty datasets and alternative hash formats are outside this profile.
- Every regular file under a directory output counts. Remove unrelated local files from a separate materialized copy if DVC ignores them. A failed check leaves the original source unchanged. Empty subdirectories and permission bits are outside the local dataset identity.
- MD5 is used for DVC compatibility. Trialweft stores immutable files and manifests by SHA-256. The alias and commit identify a user-selected source. The checks establish byte consistency with the supplied pointer, without authenticating the producer, independent reproduction or registry access by other users.
- A trusted user can create arbitrary metadata with the generic dataset API. For independent provenance checks, validate the original commit and pointer from an independently obtained registry and compare the resulting content hashes.

## Compatibility check

The offline rehearsal used DVC 3.67.1 and dvc-data 3.18.3 in an isolated network namespace. A CRLF file and a four-file directory containing nested, empty, binary and Unicode-named files passed capture and recovery. Running `dvc add` in separate scratch repositories on the recovered outputs reproduced both original pointers byte for byte. The test suite uses those pointer bytes with real local Git repositories.

```bash
.venv/bin/python -m pytest --noconftest tests/test_local_dvc.py -q
```
