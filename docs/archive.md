# Consolidate local research projects on a data volume

Use an archive to keep one recoverable snapshot of several Trialweft projects. Choose a private directory on an existing filesystem that your account can write to. A removable drive or mounted data volume works if it supports Linux atomic directory publication. All selected projects must belong to the same access boundary. The archive contains their research data in plaintext. Anyone with access can read all of it.

## Create, verify and restore

Start with a trusted `trialweft.catalog.v1` file. Paths resolve relative to the catalog location. A missing project type defaults to `trialweft`.

```json
{
  "schema_version": "trialweft.catalog.v1",
  "projects": {
    "lab": {"path": "./lab"},
    "field": {"type": "trialweft", "path": "./field"}
  }
}
```

Create a new directory on the target volume. Save the returned receipt separately with your other project records. This example uses Bash, assumes the volume is already available and refuses to overwrite a previous receipt.

```bash
set -o noclobber
umask 077
archive=/mnt/data/lab-001
trialweft archive create projects.json "$archive" > lab-001-receipt.json
digest=$(python3 -c 'import json; print(json.load(open("lab-001-receipt.json"))["sha256"])')
trialweft archive verify "$archive" "$digest"
trialweft archive restore "$archive" "$digest" field recovered-field
trialweft --project recovered-field status
```

Always use the original SHA-256 digest obtained separately. Do not calculate a replacement digest from a suspect archive. For a catalog that also contains standalone document collections or native XScientist projects, explicitly select local projects with `--only lab field` or repeated flags. A selected non-Trialweft entry stops creation. Unselected project paths are never opened.

## What is included

The archived unit is the verified Trialweft handoff. It covers the project name and private ignore file, all dataset manifests and referenced objects, experiment plans, attempts, outcomes and decisions. The command refuses incomplete runs and rejects evidence that fails handoff integrity checks. It rechecks source inventories before publishing. Pause active writers for a coordinated snapshot across projects.

Source code is retained only if it was captured as a dataset. Unregistered files, loose documents, caches, local logs, symlinks, catalog settings and graph snapshots stay outside the archive. A remote reference alone cannot recover the referenced data. Access permissions, retention policies and backups for external Git, DVC, MLflow or XScientist systems remain independent.

## Storage and integrity

- A canonical `manifest.json` binds each alias to its handoff inventory and original digest. The catalog may contain 1–64 aliases. The archive manifest must fit within 64 MiB.
- Each unique content digest corresponds to one regular file in `objects/`. Data is streamed. Copies are independent of the originals and restored workspaces. No hard links or symlinks are created.
- The receipt reports `logical_bytes` across all handoff files and `stored_bytes` across unique payloads. `saved_bytes` excludes the manifest and filesystem allocation overhead. With little shared content, a full archive may occupy more total space than separate project copies.
- Verification checks the supplied manifest digest, fixed record paths, each handoff inventory digest, the exact set of objects, file sizes and SHA-256 bytes. Restoration first verifies the entire archive. It copies the selected project into a private staging directory, opens it through the standard project reader, checks its handoff digest and then publishes a new directory. Existing destinations are refused.
- Each creation is a separate snapshot. Identical payloads are shared within one archive. Keep independent backups and test recovery. A checksum provides integrity relative to a trusted receipt. It cannot establish the scientific validity of the research.
