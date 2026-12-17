# Trialweft

Trialweft is an MIT-licensed Python package for tracking research decisions. Keep the exact data behind a result, compare approaches on paired observations, and see why a baseline changed or stayed in place. The beta runs on your own machine. Search evidence across projects and take verified datasets, experiments and decisions with you. There is no hosted Trialweft account, backend, or subscription.

## Start here

| Goal | Guide |
| --- | --- |
| Install on Linux, check prerequisites and run a first study | [Setup](SETUP.md) |
| Open a project on a headless server from your browser | [Host at a server name and port](docs/server.md) |
| Practice reconstructing conflicting results from two machines | [Legacy adaptation walkthrough](docs/legacy_walkthrough.md) |
| Combine several checkouts, pipelines and result folders into one project | [Consolidation guide](docs/consolidation.md) |
| Recover parameter sweeps, labels and commands and start a new study | [Reuse recovered inputs](docs/recovered_inputs.md) |
| Bring an existing project into Trialweft | [Migration guide](docs/legacy.md) |
| Publish a research portfolio on Trialweft or enterprise GitLab Pages | [MndSite publishing](docs/publishing.md) |
| Choose an MLflow server per project and recover historical runs | [MLflow project settings](docs/tracking.md) |
| Connect existing GitLab, storage or model endpoints | [Integrations](INTEGRATIONS.md) · [Model catalog](docs/model_catalog.md) |

## Start a workspace with Docker

From the repository root on a trusted network, run

```bash
docker compose up -d
```

Open **http://myserver:15002/** using your server name or IPv4 address. Choose **+ New project** or **Import project**, then switch with the **Project** dropdown. Each project has a bookmarkable URL. Compose stores your projects in a persistent volume. The default HTTP setup allows anyone who can reach the port to read, create and import projects.

Select **Publishing** to group projects by program, choose individual records and write public summaries. Enable the [optional MndSite renderer](docs/publishing.md) for previews, versioned releases and GitLab Pages delivery.

To connect existing MLflow servers, add [server profiles](docs/tracking.md#make-a-server-available) and choose **Project settings** on a workspace project. Every viewer can use every configured profile.

See [ZIP and server imports](docs/server.md#display-your-own-project), [optional HTTPS](docs/server.md#optional-https-with-compose) and [separate Compose runtime and build settings](docs/container_build.md) for ports, Artifactory and CA certificates.

## Before you start

**Local notebook and SDK** require Linux, Python 3.11 and a private writable directory on a filesystem supporting hard links, file locking and Linux `renameat2` with no replacement. Use local disk for the project. Plan for a copy of each unique input file plus space for restore and handoff. Git is optional for automatic commit and working tree capture. The base wheel has no third-party runtime dependencies.

| Optional capability | What you need beforehand |
| --- | --- |
| [Recover scattered research](docs/legacy.md) | Python SQLite, local disk for private file copies, and optionally Git with Linux `prlimit` for branch history. A local browser opens the review. |
| [Cross-project knowledge graph](docs/knowledge.md) | SQLite FTS5 for search. A local browser for the optional standalone explorer. No external database or inference service. |
| [Portable archive](docs/archive.md) | A private local or mounted data volume with Linux atomic directory operations. Allow space for the unencrypted archive and recovered projects. |
| Existing ResearchFlow workspaces | Install `.[integrations]`. This adds XScientist 0.1.5, MLflow 3.11.1 and cryptography 46.0.7. XScientist runs locally. Use Git supporting `worktree list --porcelain -z` and `merge-tree --write-tree` (tested with 2.51.2). |
| Read MLflow runs | An existing tracking URI, read access, configured experiment IDs or names, and the relevant CA trust. To collect artifacts, enable the same-origin MLflow HTTP artifact proxy. Metadata-only imports can disable artifact transport. |
| DVC-backed evaluation | The [offline DVC 3 adapter](docs/dvc.md) needs only a pinned Git checkout, materialized file or directory, Git and Linux prlimit. A DVC client and remote access are needed only to obtain missing data. |
| GitLab promotion | An existing enterprise GitLab HTTPS URL, API and HTTPS Git access, authorized projects, and the [required review and CI settings](docs/phase2_promotion.md). |
| MCP | Install `.[mcp]` for the integrations and pinned MCP SDK. Use an operator-controlled project profile and a stdio client. |
| [Model catalog and picker](docs/model_catalog.md) | Optional trusted JSON file or direct catalog endpoint. Separate models and thinking variants for four components. Existing single-provider settings work without a catalog. |
| AI-assisted drafts | Optional OpenAI-compatible chat completions endpoint supporting JSON schema. Graph drafts require the integrations extra. [Remote calls](docs/graph_assistant.md) require explicit opt-in and HTTPS. Core operations need no model or API key. |

## Try a complete study

Clone the repository and install in a fresh environment. If you already have a checkout or unpacked source distribution, start in its root and skip the first two commands. Building from source requires setuptools 80.9.0. For an offline install, use the built wheel with `pip install --no-index /path/to/trialweft-0.4.0b8-py3-none-any.whl` instead of the source install.

```bash
git clone https://github.com/andrewwer416/Trialweft.git
cd Trialweft
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install .
trialweft demo
trialweft --project trialweft-demo decision queue
trialweft --project trialweft-demo report retrieval.html
```

Open `retrieval.html` locally. The synthetic study saves two versions of a ranking dataset, restores the selected version and evaluates four paired queries. The candidate finds more complete evidence in its retrieval pool but returns both required documents in the top two on only two queries. The baseline succeeds on three. Expand **Paired results** to inspect the difference.

For a live view on this machine, run `trialweft --project trialweft-demo serve` and open the printed URL. Reload to recheck the project. Stop with Ctrl+C.

For remote access without Docker, [run the CLI viewer on the server](docs/server.md#run-directly-with-python) or [forward a local port over SSH](docs/server.md#ssh-forwarding).

## Recover an older project

For several checkouts of the same code, open **Recovery** from the workspace and [group results by dataset and pipeline](docs/consolidation.md). Review each source, save drafts and build one searchable project with separate historical records for each trajectory.

Start with the [two-machine walkthrough](docs/legacy_walkthrough.md). Add a second collection to a partly reviewed project, investigate contradictory scores and keep only the supported assignments. The [full guide](docs/legacy.md) covers multi-host collection, trajectory assignment, review and conversion into searchable historical datasets.

- [Survey large archives](docs/survey.md) before copying anything. [Check for conflicts between batches](docs/reconcile.md).
- [Interpret missing labels](docs/mappings.md) and [extract saved notebook output](docs/legacy_formats.md).
- [Recover scripts from working copies, commits and local stashes](docs/legacy_code.md). [Compare competing explanations](docs/reconstruction.md).
- [Keep parallel work isolated](docs/trajectories.md). Historical rows remain unverified and cannot authorize promotions.

## Search a library

Follow the [graph quick start](docs/knowledge.md) to connect projects and documentation, search for a decision, and inspect the evidence behind it. The graph runs offline. Keep its files private.

| Goal | Guide |
| --- | --- |
| Save versions, revise an experiment and review a decision | [Local workflow](docs/local_workflow.md) · [Named dataset pins](docs/pins.md) |
| Bring existing experiments into a local study | [Read MLflow](docs/tracking.md) · [Capture DVC inputs](docs/dvc.md) |
| Query several projects and follow dependencies | [Graph catalog](docs/knowledge.md) · [Review queue](docs/portfolio.md) · [MCP](docs/graph_mcp.md) |
| Consolidate artifacts on a separate data volume | [Archive, verify and restore](docs/archive.md) |
| Review a change through existing GitLab | [Prerequisites and protected checks](docs/phase2_promotion.md) · [Signed review records](docs/graph_review.md) |

## Run your own experiment

```python
from pathlib import Path
from trialweft import Project

project = Project.init("retrieval-study")
source = project.path / "labels.txt"
source.write_text("query-11,passage-a\nquery-22,passage-b\n")
labels = project.datasets.save("labels", source, message="First evaluation set")
plan = project.experiments.plan(
    "Does reranking improve recall?",
    inputs={"evaluation": labels["id"]},
    metric="recall",
    seeds=[11, 22],
    candidate_limits={"latency_ms": 100},
)
for seed, before, after in [(11, 0.6, 0.8), (22, 0.7, 0.7)]:
    for arm, score in [("baseline", before), ("candidate", after)]:
        with project.experiments.run(plan["id"], arm, seed=seed) as run:
            run.log_metric("recall", score)
            run.log_metric("latency_ms", 85)
print(project.decisions.compare(plan["id"]))
```

The numbers above are illustrative. In your runner, wrap the actual evaluation in the context manager. `Project("retrieval-study")` reopens it. Record the decision after inspecting the result. A new protocol, a changed dataset, or different settings get a new content identity.

See the [local workflow](docs/local_workflow.md) for CLI operations, limitations and recovery.

## Connect existing infrastructure

The local notebook produces exploratory decisions. Advancing a candidate here records interest in further review. It grants no engineering approval. The optional `researchflow` command retains the original MLflow, XScientist and GitLab integrations and existing record formats. Those operations require their own evidence and authorization. Local studies do not sync or publish automatically.

Check optional capabilities with `trialweft doctor`. Validate an existing GitLab base URL offline with `trialweft doctor --gitlab-url https://git.example.org/tools/gitlab`. The same URL goes in `gitlab_url` in your trusted project settings. No additional GitLab installation is required.

[Release notes](RELEASE_NOTES.md) · [Integration reference](INTEGRATIONS.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [License](LICENSE)
