# Set up Trialweft

## Docker Compose quick start

To open Trialweft from another computer, install Docker Engine with the Compose plugin on the server. From the repository root on a trusted network, run

```bash
docker compose up -d
```

Visit **http://myserver:15002/** using the server name or IPv4 address that works from your computer. Expect the **Evidence retrieval** demo. No certificate, password or Python install is needed on this path. HTTP is unencrypted and anyone who can reach the port can read, create and import projects. Use a trusted network.

**Upgrading?** Run `git pull --ff-only`, `mkdir -p mlflow-profiles recovery-sources` and `docker compose up -d --build` once. Keep your HTTPS override active if you use it.

1. Select **+ New project** to create a notebook or **Import project** to upload a Trialweft ZIP or copy a listed server project.
2. Use the **Project** dropdown to switch instantly. Bookmark the selected project's URL to reopen it directly. No restart or configuration change is needed.
3. Open **Use this project from the CLI** for the project location and a status command. Docker keeps your projects in a persistent volume.

**Already have old repositories or results?** Use [Recovery](docs/consolidation.md) for raw folders or previous collections. Put each source in its own subfolder of `recovery-sources/` beside the Compose file, or set `TRIALWEFT_RECOVERY` to an approved parent folder and run `docker compose up -d` once. The viewer needs read and directory access. Only stage material everyone with access to the viewer may read. Open **Recovery → Scan selected folders**, choose the evidence and name the new project. Add more folders later without restarting.

**Continuing an old experiment?** [Trace its commands and save reusable inputs](docs/recovered_inputs.md) from Recovery. Use **Version a data folder** for dedicated datasets. Open **Plan a study & export DVC** on the project to pin inputs for a new idea. Only the optional registry step needs DVC.

**Publishing a site?** Add `compose.publishing.yaml` to your Compose files once. Open **Publishing** in the toolbar to curate, preview and release a research portfolio. See the [publishing guide](docs/publishing.md) for the renderer and [enterprise GitLab Pages](docs/publishing.md#connect-enterprise-gitlab-pages) setup. The optional renderer image has its own Node and npm build dependencies.

**Using MLflow?** Put one [JSON profile per existing server](docs/tracking.md#make-a-server-available) in `mlflow-profiles/`. Open **Project settings → Test & discover** to choose experiments for the selected project. Changes to profile files take effect without a restart. Everyone who can reach the viewer can use its profiles. The browser needs no extra Python packages.

See [project imports and storage](docs/server.md#display-your-own-project), [optional HTTPS](docs/server.md#optional-https-with-compose) and [port, prebuilt image, build context and private pip configuration](docs/container_build.md).

If Docker reports “failed to solve”, see [build diagnostics](docs/container_build.md#diagnose-a-failed-build) and [building without a package index](docs/container_build.md#build-without-a-package-index).

## Python CLI setup

Use the CLI to create projects, run experiments and apply decisions. The following example saves two dataset versions, compares a retrieval baseline with a candidate and generates an offline report.

## 1. Check the machine

Use Bash on Linux with **Python 3.11**, `venv`, `pip` and the Python SQLite module. Choose a private directory on local disk. Trialweft uses hard links, file locking and Linux atomic directory renames. Allow space for a copy of your inputs and any restored datasets.

```bash
python3.11 -c 'import sqlite3, sys, venv; print(sys.version, sqlite3.sqlite_version)'
```

## 2. Install one way

**From GitHub** use Git to download the source. If you already have a checkout or an unpacked source archive, skip this block.

```bash
git clone https://github.com/andrewwer416/Trialweft.git
cd Trialweft
```

**From the source directory** run these commands in the directory containing `pyproject.toml`. The build needs access to `setuptools==80.9.0` through pip or an approved package mirror.

```bash
umask 077
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

**From a downloaded wheel, including offline machines** open a fresh shell in the directory containing the wheel. Verify the file against a trusted checksum before installation. The core wheel has no third-party runtime dependencies.

```bash
umask 077
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --no-index ./trialweft-0.4.0b8-py3-none-any.whl
```

Keep this environment active for the following commands. In a later shell, return to the installation directory and run `source .venv/bin/activate`.

## 3. Verify the install and run the example

```bash
python -m pip check
trialweft --version
trialweft doctor
work="$(mktemp -d "$HOME/trialweft-study.XXXXXXXX")"
trialweft demo "$work/retrieval"
trialweft --project "$work/retrieval" decision queue
trialweft --project "$work/retrieval" report "$work/retrieval.html"
printf 'Open %s in a browser\n' "$work/retrieval.html"
```

Expect version `0.4.0b8` and a demo disposition of `retain`. In the HTML report, open **Paired results**. The baseline retrieved both required documents in the first two positions on three of four queries. The candidate did so on two. The decision and the data behind it are in `$work/retrieval/.trialweft/`.

The example creates a fresh workspace outside the source tree. Keep its printed path. Reports and project data can contain sensitive material. Store them privately and [back them up](docs/archive.md).

### View the project on a headless server

For a direct CLI launch on a trusted network, stop any Compose listener on the same port and run this in the demo shell.

```bash
trialweft --project "$work/retrieval" serve --host 0.0.0.0 --port 15002
```

On your computer, open **http://myserver:15002/** using your server's name or IPv4 address. Keep this port private. Stop with Ctrl+C. Without `--host`, the CLI stays on loopback. See [other server options](docs/server.md#run-directly-with-python).

## 4. Choose your next step

**Start a project.** These commands use the workspace from step 3 and create a separate study. Substitute your own data file when ready.

```bash
trialweft init "$work/my-study" --name "First study"
printf 'query,score\nq1,0.8\nq2,0.6\n' > "$work/scores.csv"
trialweft --project "$work/my-study" dataset save scores "$work/scores.csv" -m "Initial evaluation"
trialweft --project "$work/my-study" dataset list
```

Copy the dataset ID into your [experiment plan](docs/local_workflow.md). Save another version when the data changes. Use [independent code copies](docs/trajectories.md) for parallel objectives and separate their writable output folders.

**Try the research graph.** Connect the two projects you just made. Graph search needs `sqlite_fts5` set to `true` in the doctor output.

```bash
cat > "$work/catalog.json" <<'JSON'
{
  "schema_version": "trialweft.catalog.v1",
  "projects": {"retrieval": {"path": "retrieval"}, "study": {"path": "my-study"}}
}
JSON
trialweft graph refresh "$work/catalog.json" "$work/library"
trialweft graph check "$work/library/knowledge.json" "$work/catalog.json"
trialweft graph ask "$work/library/knowledge.json" "Why did we retain the baseline?"
```

Open `$work/library/index.html` locally. On a server use `trialweft serve --library "$work/library"` with the same [server options](docs/server.md#choose-what-to-display). See [building a graph across your own projects](docs/knowledge.md).

**Adapt an older project.** Try the [two-machine walkthrough](docs/legacy_walkthrough.md) in a new shell with the environment activated. The [migration guide](docs/legacy.md) covers real projects. Start with a [survey](docs/survey.md) on each machine. Check the file list before copying anything. Git and Linux `prlimit` are needed to compare [code versions](docs/legacy_code.md). A project without a tracker or Git history can still supply files, notes and measurements.

## 5. Add existing services only when needed

From the source directory, run `python -m pip install '.[integrations]'` for the optional adapters and model inference, or `python -m pip install '.[mcp]'` to include MCP as well. These extras need additional packages. See the [dependency list](README.md#before-you-start). Run `trialweft doctor` again after installation.

| Capability | Supply before using it |
| --- | --- |
| Data storage | A private local project directory. A separate mounted volume can hold [archives](docs/archive.md). For [DVC](docs/dvc.md), materialize the pinned input on the machine doing the evaluation. |
| MLflow | An existing [tracking URI and experiment permissions](docs/tracking.md). Artifact imports use the same-origin HTTP proxy. |
| XScientist | A trusted local Git repository or mirror. Both Git capability checks in `trialweft doctor` must pass. Run `researchflow doctor --json` for the native checks. |
| GitLab promotion | Your enterprise HTTPS instance root, including any path prefix, plus [review and protected CI settings](docs/phase2_promotion.md). Check URL syntax offline with `trialweft doctor --gitlab-url https://git.example.org/tools/gitlab`. This does not verify permissions. |
| Model selection | An approved chat endpoint and optionally a [JSON catalog or vLLM model list](docs/model_catalog.md). The picker works offline. Keep profiles outside repositories. Run `trialweft models show` to check active routes. |

Storage, tracking, GitLab and inference can use separate machines. Trialweft runs locally and does not provision services. See [integration commands](INTEGRATIONS.md) for the existing ResearchFlow workflow.

## Common first-run issues

- **Wrong Python or command missing.** Run `python --version` and `command -v trialweft` in the activated environment. If the environment was created with another Python version, use a fresh directory and Python 3.11.
- **Optional packages show null or Git checks show false.** These are expected on some core installations. Only add the capabilities needed for your task.
- **Output already exists.** Use a fresh output name or rerun step 3 to create another workspace. Trialweft protects existing reports and project directories.
- **Graph search unavailable.** Use a Python 3.11 build with SQLite FTS5 and confirm with `trialweft doctor`.
- **Upgrading an existing lab.** Keep the old environment and a verified archive. Install in a new environment, test a restored copy and regenerate derived graphs. See [release notes](RELEASE_NOTES.md).
