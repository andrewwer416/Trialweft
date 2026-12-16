# Use readable dataset aliases when planning studies

Give a dataset revision a short name in an external JSON file. You choose when to change the mapping. Trialweft resolves an explicit `@name` to its full local dataset ID when the plan is created. All subsequent runs and comparisons read the ID from that immutable plan. Editing, moving or deleting the alias file leaves existing plans unchanged.

## Example

From an initialized project, capture a dataset and export its ID under an alias. Use a new output filename for each export.

```bash
id=$(trialweft dataset save labels labels.csv | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
trialweft pins export study-pins.json --pin current="$id"
trialweft pins check study-pins.json
trialweft study plan 'Does recall improve?' --metric recall \
  --pins study-pins.json --input evaluation=@current
```

Repeat `--pin NAME=ID` to include other aliases. Input roles accept direct IDs and aliases in the same command. If you change `current` to another ID and run the same planning command, the new plan will reference the replacement. To reproduce the original choice, use the earlier plan ID. A plan created using aliases has the same identity as one created with the equivalent full IDs and otherwise identical fields.

## File format

The following example shows the structure. Replace the illustrative ID with one from `trialweft dataset list` in your current project.

```json
{
  "schema_version": "trialweft.pins.v1",
  "aliases": {
    "current": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  }
}
```

Use a regular file outside the project's private `.trialweft` directory. The limit is 128 KiB and 1–512 aliases. Each name starts with an ASCII letter or digit and can contain letters, digits, underscores, hyphens and periods up to 64 characters total. Names match exactly and must remain distinct when lowercased. Every value must be a full lowercase SHA-256 dataset version ID. Duplicate keys, alias chains, linked files and extra fields are rejected.

`pins check` and `pins export` verify the stored bytes for every named version. Planning validates the mapping format and verifies the versions used by the study. Aliases are never discovered automatically. The mapping file is user-managed and excluded from the normal project handoff. Keep its revision history separately if reviewers need to understand the earlier names.

## Python

```python
from pathlib import Path
from trialweft import Project, pins

project = Project(".")
inputs = pins.resolve(project, {"evaluation": "@current"}, Path("study-pins.json"))
plan = project.experiments.plan("Does recall improve?", inputs=inputs, metric="recall")
```

Resolution uses local data only. To use a DVC output, first [attach the verified local dataset](dvc.md) and map its Trialweft ID.
