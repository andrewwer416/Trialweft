# Trialweft 0.4.0b8

- [Trace commands and reuse historical inputs](docs/recovered_inputs.md). Review file roles, Word and text instructions, Python references, missing paths and ambiguous matches locally.
- Preserve selected code, parameters, label maps and datasets as verified versions. Version whole data folders separately from the measurement review.
- Plan a fresh paired study in the workspace. Download its pinned files, study plan and [DVC 3 pointers](docs/dvc.md#export-a-version-for-dvc) without connecting a registry.
- [Rebuild the viewer](SETUP.md#docker-compose-quick-start) with the same workspace. Enable tracing on a new review to inspect older files. Existing drafts remain available.

# Trialweft 0.4.0b7

- [Combine old project folders and collections](docs/consolidation.md) in **Recovery**. Scan selected sources, compare folders, group results by dataset and pipeline, save drafts and carry supported choices into a later review.
- Create one project with separate historical datasets per trajectory, a summary and a searchable graph. Existing notebooks and Git checkouts stay unchanged.
- Use `legacy plan` for multiple folders, `legacy combine` for collections with repeated aliases, and `legacy apply --project-name` for a single project. The default CLI conversion still creates independent projects.
- [Rebuild once](SETUP.md#docker-compose-quick-start) to mount `./recovery-sources` or `TRIALWEFT_RECOVERY` read-only. Only stage inputs that every viewer may inspect and copy.

# Trialweft 0.4.0b6

- [Build and publish research sites](docs/publishing.md) from the web workspace. Select projects, group them into programs, choose records and review the generated pages. Publish locally, release a ZIP or submit a reviewed build to enterprise GitLab Pages.
- Use saved versions to roll back a site. Publishing a report has no effect on research promotion or approval.
- The [optional Compose override](compose.publishing.yaml) runs MndSite offline in a separate container. GitLab publishing requires an authenticated viewer, a server-side profile and an existing project with a [Pages job](docs/gitlab-pages-ci.yml).

# Trialweft 0.4.0b5

- [Connect different MLflow servers to each project](docs/tracking.md). Test connections, choose experiments, browse runs, import selected runs or manually sync one page. Historical results stay unverified. Disconnecting preserves the evidence.
- Add or rotate server profiles without restarting Docker. Anyone who can access the workspace can use its approved profiles. Keep the viewer private.
- An unreadable imports directory now shows a warning while the notebook remains available. A read-only workspace disables writes.
- [Rebuild once](SETUP.md#docker-compose-quick-start) to pick up the new Compose mount and viewer. Keep the same workspace volume.

# Trialweft 0.4.0b4

[Manage several projects in the browser](docs/server.md#display-your-own-project). Create a notebook, import a verified copy from a ZIP or server folder, and switch projects by URL. The default Compose deployment now allows writes to a new persistent workspace. Anyone who can reach its HTTP port can read, create and import projects. Keep it private or enable HTTPS with login. Existing project mounts stay read-only.

[Compose runtime settings](docs/container_build.md) support a prebuilt image, configurable build context and optional pip configuration and CA secrets. To upgrade an existing checkout, rebuild the image once. Keep the existing Compose project name and HTTPS settings.

# Trialweft 0.4.0b3

Run `docker compose up -d` on a trusted network and open `http://myserver:15002/`. The default report uses synthetic data. [Mount an existing project read-only](docs/server.md#display-your-own-project) or [enable HTTPS and password login](docs/server.md#optional-https-with-compose).

The CLI still defaults to loopback. Using `--host` without certificates now exposes unauthenticated HTTP. Existing HTTPS commands continue to require login. Check network access before serving private reports.

# Trialweft 0.4.0b2

[Host a project on your own server](docs/server.md) and open it by name and port from your browser. Direct access uses HTTPS and a viewer password. The default listener remains on loopback. Use `--local-port` for SSH forwarding when ports differ. A private password file supports unattended startup.

The read-only viewer can also display a graph library, a legacy review or a model picker. Downloads stay on the browser machine. No project schema changes are required.

# Trialweft 0.4.0b1

This MIT-licensed Linux and Python 3.11 beta adds [large archive surveys](docs/survey.md), [code recovery](docs/legacy_code.md) and [competing explanations for historical results](docs/reconstruction.md). The [walkthrough](docs/legacy_walkthrough.md) covers conflicting results and partial migration. Old collections still work. Use a new collection with `--code` to compare source versions. Use `--reflog` on the original worktree to include recent local checkout and stash history. Code matches never establish that a job ran.

[Explicit mappings](docs/mappings.md) let you revisit previously unrecognized measurements in text files and SQLite snapshots. Mapped rows keep the reviewer’s basis and remain unverified.

[Cross-batch checks](docs/reconcile.md) surface repeated or conflicting labels and copied files across separately pinned reviews. Opt in to [saved notebook output extraction](docs/legacy_formats.md) with `--notebooks`. Each measurement stays linked to its cell. An identical script hash cannot establish what ran in the kernel.

An optional [model catalog and offline picker](docs/model_catalog.md) selects endpoints and reasoning variants independently for four tasks. A vLLM model list requires an explicit API base. Inspect route fingerprints with `trialweft models show`. The normal installation needs no catalog or hosted Trialweft service. Keep private profiles outside your project. Follow the original endpoint and data sharing checks before enabling inference.

# Trialweft 0.3.0b1

This MIT-licensed beta adds [guided recovery](docs/legacy.md) of distributed research without a tracking server. Review offline, cite supporting files, split mixed results by trajectory and revisit decisions after collecting more evidence. Search unverified historical measurements alongside normal projects. [Optional model assistance](docs/legacy_advice.md) ranks questions locally.

[Git history and isolated code snapshots](docs/trajectories.md) help separate concurrent work. External output directories, environments, data services and checkpoints remain under the operator's control. Imported rows do not count as verified experiments or satisfy promotion requirements. Preserve private source collections in addition to project archives.

Install into a fresh Python 3.11 environment. Existing notebooks require no schema conversion. Regenerate derived graphs with the new package to include historical records. Keep the previous environment and verified backups for rollback. This is a local release candidate for lab evaluation.

# Trialweft 0.2.0b1

This MIT-licensed beta targets individual researchers and controlled lab evaluations on Linux with Python 3.11. It includes the local package and the existing ResearchFlow integration commands. It requires no hosted Trialweft service. No automatic publication, telemetry service or cloud account is part of the core workflow.

## What to try

1. Run the [two-project example](docs/knowledge.md). Ask which decisions retained a baseline and follow a measurement back to the versioned input.
2. Try [dataset aliases](docs/pins.md), [study revisions](docs/local_workflow.md) and the [review queue](docs/portfolio.md). An advancement remains exploratory. Optional owner and reviewer names are self-reported.
3. Make a [verified archive](docs/archive.md) on a separate volume. Check it against the original receipt and restore a project to a new directory.
4. Connect only the [optional integrations](INTEGRATIONS.md) your lab uses. Existing tracking, data, GitLab and model services can have separate endpoints or storage locations. XScientist access currently uses a local repository or trusted mirror.

## Upgrade and recovery

Keep the old environment and make verified handoffs before switching. Install the new wheel in a fresh environment and run `trialweft doctor`. Open a copy of the project, verify the original digest and compare status and decisions. Existing alpha records require no in-place migration. The beta adds optional plan lineage and review fields. Use the original backup with the earlier package if you need to roll back. Preserve newer writes separately. Rebuild derived graph snapshots to pick up new fields. A previous HTML export never updates itself.

## Release boundaries

- Use trusted local filesystems with working locks, hard links and atomic no-replace directory publication. Shared concurrent editing across machines, remote job scheduling and cluster-wide access control are outside this beta.
- Verify eligibility and freshness at decision time. A benchmark threshold does not confer scientific approval. A local advance cannot directly authorize a GitLab publication.
- The graph supports bounded lexical retrieval and explicit relationships. It can miss synonyms and unsupported formats. Indexing, verification and rebuilding can require substantial I/O. Model citations require human verification.
- The distribution excludes private receipts, live credentials, datasets, model weights and simulator support assets. Follow the cited terms for external materials. Pin the intended upstream inputs before replicating a study.
