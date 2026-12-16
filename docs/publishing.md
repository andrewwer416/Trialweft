# Publish a research site

Use **Publishing** in the web toolbar to curate a read-only site from several workspace projects. A site can be organized by team, research program or topic. Build and inspect a private preview before you release it. Each build is a snapshot. Later experiments stay in Trialweft until you select and publish a new version.

## Enable the renderer once

From the Trialweft checkout on your server, keep your current workspace, Compose project name and existing overrides. For a private network with the default HTTP viewer, run

```bash
git pull --ff-only
mkdir -p pages-profiles
docker compose -f compose.yaml -f compose.publishing.yaml up -d --build
```

Open **http://myserver:15002/publishing**. To keep using `docker compose up -d` on Linux, set `COMPOSE_FILE=compose.yaml:compose.publishing.yaml` in `.env`. If you already set `COMPOSE_FILE`, add `:compose.publishing.yaml` to the list, preserving private pip and CA overrides. For an HTTPS viewer, include [compose.https.yaml](server.md#optional-https-with-compose) as well. Use the same list for later updates. The basic Trialweft image alone can save drafts and display previously rendered sites.

The optional [MndSite](https://github.com/kotulc/mndsite/tree/73e9bc3a7afcf1d9bf3487dc27b79a161e772398) worker uses a pinned source commit, Node 22 and its npm lockfile. Its first **image build** requires access to Docker Hub, Debian packages, GitHub and npm. The core image's pip and offline settings affect only Python dependencies. On an isolated network, build the images on an approved machine with the same Compose project name, transfer them through your normal image process and use `up -d --no-build`. The worker runs offline, without access to the workspace, operator profiles or Docker socket. It shares only a job volume with Trialweft. Allow up to 3 GiB for this container.

If you installed the Python package directly, the viewer reads `TRIALWEFT_RENDER_QUEUE` and `TRIALWEFT_PAGES_PROFILES` from its process environment. The queue must be a private directory shared with the worker at `/render`, using compatible numeric IDs. Never let other applications or users submit files there. Use the Compose deployment for the preconfigured isolation.

## Configure and preview

1. Create or import projects in the workspace. For the demo, select **Import project**, choose **Current mount**, then **Import copy**. Mounted projects remain read-only.
2. Open **Publishing**. Choose **New site** or a saved site. Give it a stable ID such as `research`, a title, an introduction, a theme and a destination. Use separate site IDs for different audiences.
3. Check a project, enter a program name and write a public summary. Projects with the same program appear together. Select the individual studies, decisions and dataset versions to include. Start with one program and one decision to see the format.
4. **Save draft** persists the selection. **Build preview** saves and renders it in a new directory. Only one build runs at a time. The editor can be reopened while it finishes.
5. Inspect the landing page, program links, project pages and decision register. Use **Full screen** for a wider review. The preview disables scripts and adjusts links for its private URL. The released site includes interactive search, filters, themes and navigation. **Download ZIP** lets you inspect the exact build, including its search indexes.
6. Verify the destination, audience and version. Select the publish button and confirm the archive digest. Trialweft uses the reviewed bytes without rebuilding. A change to the destination profile requires another build.

| Destination | What confirmation does |
| --- | --- |
| This workspace | Updates `/sites/research/` for site ID `research`. It uses the viewer's existing access policy. On default HTTP, anyone who can reach the port can use the editor and read all versions. |
| Static ZIP | Records the release and downloads an archive for the root of a static website. Serve the extracted directory over HTTP or HTTPS so absolute URLs work. |
| GitLab | Commits `trialweft-pages.zip` to an approved project and branch. Check the GitLab pipeline for deployment status. |

**Version history** keeps the destination and timestamp for every completed build. To roll back, preview an older build and publish it again. The publication log records the new release. A rollback leaves Git history intact. Prior versions may remain accessible in backups, repository history and CI artifacts. Back up `/workspace/.publications/` with the rest of the workspace. Manage one writable Trialweft viewer per workspace.

## Connect enterprise GitLab Pages

Use the enterprise's existing GitLab installation. The following steps are specific to this integration.

1. Choose a dedicated Pages project with an existing branch such as `trialweft-pages`, a container runner and Pages enabled. Use **one Pages project per independent site**. Each publish replaces the previous archive on that branch. Decide who can read the repository, CI artifacts and [Pages site](https://docs.gitlab.com/user/project/pages/pages_access_control/). For confidential material, verify the Pages access controls before the first publish.
2. Install the [sample CI job](gitlab-pages-ci.yml) in the destination branch's `.gitlab-ci.yml` through your usual review process. The sample uses [GitLab 17.10 or later](https://docs.gitlab.com/ci/yaml/#pagespublish), a `deploy` stage and a Python 3.11 image. Match the branch name in its rule and use your approved image mirror if required. Reserve `trialweft-pages.zip` and `trialweft-public/`. Trialweft does not edit CI configuration, create branches or change project visibility.
3. Use a [project access token](https://docs.gitlab.com/user/project/settings/project_access_tokens/) with the `api` scope. Limit it to the destination project and a role allowed to write to that branch. Keep the token in a private single-line file on the Trialweft host. The viewer communicates directly over HTTPS with the GitLab API.
4. Enable a password-protected Trialweft viewer. For Compose follow the [HTTPS setup](server.md#optional-https-with-compose) and use the combined files below. Direct Python viewers on loopback can also use `--require-password`. Anonymous HTTP continues to support local sites and ZIPs. Everyone with the shared viewer login can use all configured destinations. Use separate deployments for separate access boundaries.

```dotenv
COMPOSE_FILE=compose.yaml:compose.publishing.yaml:compose.https.yaml
TRIALWEFT_HOST=research.example.org
TRIALWEFT_TLS_DIR=/srv/trialweft-tls
TRIALWEFT_PAGES_PROFILES=/srv/trialweft-pages
```

Apply mount or listener changes with `docker compose up -d --build`. The default profiles folder is `pages-profiles/` beside the Compose file. Use a dedicated directory outside the checkout for real credentials. Restrict write access to operators and grant read and directory traversal access to the viewer account.

Create `lab.json` in the profiles folder. Use the enterprise base URL, including a relative installation path if applicable. Omit `/api/v4`. Copy the exact Pages URL from the destination project. Trialweft builds its path into the site, including any group or project prefix.

```json
{
  "uri": "https://gitlab.example.org",
  "project_id": 142,
  "branch": "trialweft-pages",
  "pages_url": "https://research.pages.example.org/portfolio/",
  "token_file": "lab.token",
  "ca_file": "enterprise.pem"
}
```

Use a simple lowercase profile name. Both referenced files must be regular files in the same directory. Omit `ca_file` for standard certificate trust. Never put a token in the JSON or browser. Profiles and tokens reload without a restart.

In **Publishing**, refresh the saved draft and select **GitLab · lab**. Use **Check GitLab connection** to verify the project and branch are readable. Save, preview and confirm. The publication log shows the commit ID and Pages link. A commit receipt confirms submission only. Check **Build → Pipelines** in GitLab for the Pages job and verify the resulting site.

## What leaves the workspace

- The generated pages include selected project names, program labels, public prose, selected titles and record summaries. Studies show current aggregate comparisons. Decisions show the recorded disposition and comparison. Dataset versions show the digest, size and file count. Historical MLflow results retain an unverified label.
- Raw files, source code, individual runs, private notes, decision rationales, operator profiles and credentials stay out of the site. Review titles and summaries for sensitive content. The editor accepts plain text and uses fixed templates. There is no arbitrary Markdown, MDX, script or attachment upload.
- [MndSite's shared assets can be copied even when a page is a draft](https://github.com/kotulc/mndsite/blob/73e9bc3a7afcf1d9bf3487dc27b79a161e772398/docs/features/content-pipeline.md). Each build starts with a fresh selection and disables external search and deploy notifications. All content shipped in the ZIP, including client bundles and search indexes, is readable by the destination audience.
- Sites support up to 50 projects and 300 records per build. The worker accepts at most 8 MiB of compressed source and 16 MiB expanded. Static output is limited to 4,096 files, 16 MiB compressed and 48 MiB expanded. Allow for base64 overhead at the API proxy. A maximum-size archive needs about 22 MiB of request capacity. Monitor workspace storage as each build retains a ZIP.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Build disabled | Select a workspace project. Check `docker compose ps`, the publishing override and shared volume permissions. |
| Preview fails or times out | Inspect `docker compose logs --tail 30 mndsite`. Check memory, disk and the 180-second compilation limit. Try a smaller selection. |
| No GitLab option | Check viewer login, profile file names, the token and optional PEM permissions. Save before refreshing the list. |
| GitLab refuses the update | Check the project ID, protected branch permissions and existing archive history. Trialweft refuses to replace an unrelated file and uses the [last file commit](https://docs.gitlab.com/api/commits/) for updates. |
| Commit succeeded but Pages has not changed | Check the rule, branch, pipeline and Pages URL. If the bytes are unchanged, Trialweft reuses the previous commit. Retry the GitLab job for that commit. |
