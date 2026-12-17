# From an old run to a new experiment

A CSV can be a parameter sweep, a label map, a training set or a results table. Decide how the file was used before counting measurements. Trialweft can suggest roles and show matching paths locally. It requires no model endpoint, Git server, DVC installation or tracker for this workflow.

## Find the evidence

1. [Mount an approved archive](consolidation.md) and open **Recovery**. Select related source folders and scan them. Start with the scripts, instructions, small inputs and reports for one research question.
2. Select **Trace commands and file references** before **Prepare review**. This optional scan includes command excerpts in the private review. Exclude secrets first. Existing drafts retain their original analysis. Start a fresh review to enable tracing on older evidence.
3. Filter by **Documented commands**, **File references**, **Missing paths** or **Possible inputs**. Inspect each proposed role. For example, a Word paragraph might contain `python detect.py --config params.yaml --labels labels.csv --dataset images.tif`. Trialweft can display the paragraph number, look for the script and named files across selected sources, and flag an absent image.
4. Under **Inspect file references**, choose a candidate only when the evidence supports it. Compare source names and digests. Leave ambiguous references unresolved. Assign both ends of a selected link to the same trajectory. If the source is split across trajectories, each needs the linked file. Save your draft and return later as needed.

A link is a reviewer hypothesis. Matching a filename cannot prove a particular job used those bytes. Use the file note to explain your reasoning. A changed candidate or source can require review again when [carrying choices forward](consolidation.md).

## Choose what travels into the project

Choose a **File role** and enter a **File trajectory** for each input. For a detector study, a useful first pass might look like this.

| File | Role | Reusable input name | Outcome |
| --- | --- | --- | --- |
| `sweep.csv`, `params.yaml` | Parameters / sweep | `detector-settings` | One input version containing both files |
| `labels.csv` | Label map | `classes` | A distinct version of the mapping |
| `detect.py` | Code | `detector` | An exact script copy for inspection |
| `instructions.docx` | Run instructions | — | Documented commands with their locations in the historical graph |
| `scores.csv` | Results | — | Assigned historical observations |
| `notes.md` | Reference | — | Source reference with any reviewer note |

**A blank input name keeps a reference only.** To retain the actual bytes, name the input. Use letters, digits, dots, dashes or underscores, starting with a letter or digit. Give files the same input name to group them within one source, role and trajectory. Relative paths are preserved. Use distinct names for independent versions from different sources. Keep previously collected bundles mounted until you create the project so Trialweft can recheck the original objects.

Only Results and Unclassified use the measurement parser's rows at conversion. Check unclassified files before bulk assignments. A reference or input role excludes apparent measurements, even if a parameter is named `reward`. Clear conflicting row edits before changing a file's role. Split mixed-purpose files into reviewed exports if necessary. Changing roles does not rewrite the original review or erase its initial flags.

Choose **Create project**. Reusable inputs are verified by SHA-256. The history contains source references and reviewed links. The original review and collections remain separate. Unverified history does not count as a successful run.

## Add large datasets or later revisions

From a saved workspace project, choose **Version a data folder**. This works even without a historical review. Put each dedicated dataset directly under the recovery parent. Keep it separate from mixed repositories, credentials and collections.

- Choose the folder and select **Scan folder**. Review the count, bytes and sample paths. Inspect all files at the source before proceeding. This path copies every file without scanning contents for credentials.
- Choose the dataset name and role. Select a parent only when the new version derives from the earlier one. **Save verified version** stores an immutable input in this project. Repeating unchanged bytes and metadata reuses the ID.
- A changed folder requires a new scan. Existing versions and study pins remain intact. Later versions can use the same dataset name.
- Folder capture accepts up to 50,000 files and 100,000 entries, subject to the manifest size limit. The 512-file review limit and 128 MiB per-file evidence limit do not apply here. Hidden files, links, unsafe names, database sidecars and other skipped entries block the entire folder capture. Prepare a separate clean export instead of modifying the original.

## Start a new study

Open **Plan a study & export DVC**. Select the exact input versions and give each a distinct role. Historical summaries are excluded from input selection. Enter a question, metric, direction, margin and paired seeds. For example, ask whether tiled inference improves accuracy with seeds 11, 22 and 33. Creating the plan pins those versions and starts with zero runs.

Use **Download study inputs and DVC pointers** on the study card. Extract the ZIP in a private scratch directory. Read `study.json` for the plan and the mapping from roles to paths and version IDs. The `data/` directory includes the files, DVC 3 pointers and an ignore file. A single input is also available via **Download DVC ZIP** in the planner. Allow temporary workspace space for restored files plus the ZIP. Anyone with access to this viewer can download project data.

The export is ready for [registration with DVC](dvc.md#export-a-version-for-dvc). Registry commits, cache population and remote uploads are separate operator actions. Inspect scripts and dependencies before running anything. Keep original inputs unchanged and use separate working directories for new code and outputs. Run paired comparisons in your environment and [record fresh observations](local_workflow.md#paired-studies). Trialweft never launches recovered commands.

## Offline recovery

Add `--trace` to `legacy review` or `legacy combine`. Use the [original collection receipts](consolidation.md) for verification. After downloading your choices, provide `--collection` once per original collection that contains named inputs.

```sh
trialweft legacy combine review capture --trace --expected "$CAPTURE_SHA256"
trialweft legacy apply review decisions.json converted --expected "$REVIEW_SHA256" \
  --project-name Detector --collection capture
```

The migration receipt lists input IDs per trajectory. Use the CLI [dataset and study commands](local_workflow.md) with `--project converted/project`.

## Trace coverage

Trialweft reads simple launch lines in TXT, Markdown, RST, logs, shell files and ordinary DOCX body paragraphs. It also reads reported commands in measurements. Literal paths in common Python reads and matching imports can suggest dependencies. YAML inspection checks field names without constructing objects. It never follows arbitrary paths found inside a document. Dynamic paths, shell expansion, complex commands, renamed files and undocumented environments may remain unresolved.

The scan is bounded to 32 MiB across selected files. Limits include 512 KiB per text or table file, 128 KiB per Python source, and 2 MiB per DOCX with a 1 MiB main XML part. At most 16 commands and 32 links per file, 1,024 commands and 4,096 links per review, and eight candidates per path are shown. Treat missing matches as gaps in the inspected selection.
