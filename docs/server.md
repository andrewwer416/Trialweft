# Host Trialweft on a headless server

## Start with Docker Compose

On a server with Docker Engine and the Compose plugin, run this from the Trialweft repository root. The first build needs access to the Python 3.11 slim image and the setuptools package. No Python installation on the host, TLS certificate, password, SSH tunnel or hostname setting is required for this workflow.

```bash
docker compose up -d
```

Open **http://myserver:15002/** on your computer. Use the server's existing short name, a name like `myserver.local`, or the server's IPv4 address in place of `myserver`. The name must resolve on **your computer**. The default page shows **Evidence retrieval**, a synthetic study bundled with the image. Select **Paired results** to check the report.

**Use a trusted network.** The default publishes TCP 15002 on all IPv4 interfaces. HTTP has no login or encryption. Anyone who can connect can read, create and import projects. Restrict the [published port](https://docs.docker.com/engine/network/port-publishing/) to your workstation or private network before importing private data. [HTTPS with login](#optional-https-with-compose) is available on the same port.

Use **+ New project** or **Import project** in the toolbar. Switch between notebooks with **Project**. Each selection gets its own URL, so opening a second project in another tab leaves the first tab alone. No Compose changes or restarts are needed to manage projects. Use [the study planner](recovered_inputs.md) to pin new inputs. Use the CLI or SDK to record outcomes and decisions.

If upgrading a previous checkout, run `git pull --ff-only` and `docker compose up -d --build` once. Keep any HTTPS override active. See [container configuration](container_build.md) for private pip indexes, custom CAs, build contexts and deploying a prebuilt image.

## Recover older experiments

Use [Recovery](consolidation.md) for old checkouts, detached results and folders from `legacy collect`. Compose mounts `./recovery-sources` read-only at `/recovery`. Create this directory on the host before the first start so you can populate it. To choose a different parent, set `TRIALWEFT_RECOVERY` in `.env` and recreate the service. With Python, export that variable before starting `trialweft serve --workspace DIR`. Grant the viewer read access to the files and search access to the directories. Keep the source parent separate from the workspace, imports, credentials and build context.

Anyone with viewer access can inspect source names, choose files for capture, read evidence, edit drafts and create projects. Keep this location private and monitor free space in the workspace. Repeated captures consume disk space even if an earlier review selected the same files. Keep the original collections for verification and restoration.

## Display your own project

### Create and switch

Select **+ New project**, enter a name and choose **Create project**. The project starts with an empty research notebook. Select **Use this project from the CLI** for its location and a ready-to-run status command. In the dropdown, the eight characters after each name identify a particular copy, so two projects can share a title.

The first entry marked **Mounted** is the read-only demo or an existing project supplied by `TRIALWEFT_PROJECT`. Refresh that entry to see changes from the host. The other entries are independent workspace projects. Bookmark any project's URL to reopen it directly.

### Import a ZIP from your computer

Select **Import project**, choose a ZIP and select **Import copy**. Use a ZIP containing exactly one Trialweft project, including its hidden `.trialweft` directory, at the root or one folder below. To make a portable ZIP on the source machine, run the following outside the project with fresh output names.

```bash
umask 077
trialweft --project /srv/studies/retrieval handoff study-copy
python3.11 -m zipfile -c study.zip study-copy
```

Transfer `study.zip` privately to your browser machine. For an independent integrity check, enter the `sha256` from the original handoff receipt in **Handoff SHA-256**. Trialweft checks the records, referenced dataset bytes and project relationships before publishing the new copy. The optional digest checks the entire handoff against the expected inventory.

Uploads support stored or deflated ZIPs up to 128 MiB, 256 MiB expanded, 8,192 entries and a 2 MiB ZIP directory. Finish running experiments before importing. The copy contains Trialweft handoff records and referenced data. Keep original repositories, archives, legacy collections and unrelated files separately. For raw results without a Trialweft project, follow [legacy adaptation](legacy.md) first, then import a recovered trajectory.

### Copy from the server

**Import project** also lists the current mount and projects from an optional server folder. Select a source and choose **Import copy**. This avoids a browser upload for larger projects. Copies do not track later changes to the source.

To make a folder of projects available, set `TRIALWEFT_IMPORTS=/srv/studies` once in `.env` and apply it with `docker compose up -d`. Use a trusted directory on the Docker host. Each immediate subdirectory containing `.trialweft` is a candidate. For example, `/srv/studies/retrieval/.trialweft` and `/srv/studies/ranking/.trialweft` appear separately. Refresh the page after adding directories. The mount is read-only. Every viewer with access can copy the listed projects.

### Publish selected research

Use [Publishing](publishing.md) in the workspace toolbar. A published workspace site uses the same login and access as the viewer. The editor, saved previews and ZIPs are available to all viewers. Keep confidential sites on a restricted instance.

### Connect MLflow per project

Follow the [MLflow profile guide](tracking.md) to list existing servers. Choose **Project settings** on a workspace project to test a connection, save experiment selections and import historical runs. Anyone with viewer access can use the configured profiles. Back up `/workspace/.connections/` with the workspace to preserve selections.

### Storage and backups

Compose stores created and imported projects in the persistent `workspace` volume under `/workspace/<project-id>`. Recreating the container or running `docker compose down` retains them. **Do not run `docker compose down -v` if you want to keep named volumes.** Back up the volume or individual projects before moving deployments. Keep the same Compose project name when switching to a [prebuilt image](container_build.md#deploy-an-existing-image).

For direct CLI access from the host, you can instead configure an existing private writable directory with `TRIALWEFT_WORKSPACE` before first use. Changing that setting later selects a different directory and does not migrate your projects. Use local disk with Linux file locking, hard links and atomic rename support.

### Optional host settings


Other optional settings for `.env` follow. Only set the ones you need.

| Setting | Default | When to change it |
| --- | --- | --- |
| `TRIALWEFT_PROJECT` | Synthetic demo | Select one existing live project by its absolute directory. This mount stays read-only. |
| `TRIALWEFT_WORKSPACE` | Named volume | Use an absolute path to a private writable directory on the host for managed copies. |
| `TRIALWEFT_IMPORTS` | Empty volume | List projects under a trusted read-only parent directory for server imports. |
| `TRIALWEFT_MLFLOW_PROFILES` | `./mlflow-profiles` | Mount a dedicated read-only folder of [MLflow server profiles](tracking.md). |
| `TRIALWEFT_HOST` | Short names, single-label `.local` names and IPv4 addresses | Set an exact browser name such as `research.example.org` to use a full domain name. Omit the scheme and port. |
| `TRIALWEFT_BIND` | `0.0.0.0` | Limit publishing to one server IPv4 interface. Use `127.0.0.1` for access from the server itself. |
| `TRIALWEFT_PORT` | `15002` | Choose another free port above 1024 and use the same port in the browser. |
| `TRIALWEFT_UID` and `TRIALWEFT_GID` | `1000` and `1000` | Match the project owner's numeric user and group IDs on standard Linux Docker. Check with `id -u` and `id -g` as that user. With rootless Docker, use `0` for both to read a project owned by the daemon user. Keep project permissions private. |

After editing `.env`, apply changes with `docker compose up -d`. Use `docker compose ps` and `docker compose logs --tail 30 trialweft` to check startup. Stop with `docker compose down`. For a source update, run `git pull --ff-only` followed by `docker compose up -d --build`. For HTTPS, use the two-file command below for updates too.

## Optional HTTPS with Compose

Use this option for a private server with a browser-trusted certificate and a viewer login. Prepare a dedicated private directory outside the repository and project containing

- `fullchain.pem` with the PEM certificate chain for the browser hostname.
- `server.key` with the matching PEM private key, readable without a prompt.
- `viewer-password` with one unique password of 16–256 printable ASCII characters without spaces. Use file mode 600. Keep the key private too.

The container user needs read access to these files. Set the following in `.env`, substituting your hostname and directory.

```dotenv
TRIALWEFT_HOST=research.example.org
TRIALWEFT_TLS_DIR=/srv/trialweft-tls
```

```bash
docker compose -f compose.yaml -f compose.https.yaml up -d
```

Open **https://research.example.org:15002/** and sign in as **trialweft** using the viewer password. The override switches the listener to HTTPS. Keep using both files for every `up` command. Running plain `docker compose up -d` switches back to unauthenticated HTTP. To keep HTTPS selected on Linux, set `COMPOSE_FILE=compose.yaml:compose.https.yaml` in `.env` and use the ordinary commands. Restart the container after replacing certificate or password files.

## Run directly with Python

[Install Trialweft](../SETUP.md) 0.4.0b5 or newer on the server. To manage multiple projects without Docker on a trusted network, run

```bash
trialweft serve --workspace "$HOME/trialweft-projects" --host 0.0.0.0 --port 15002
```

Optionally add `--imports /srv/studies` to list server copies. For a single read-only report, omit `--workspace` and run

```bash
trialweft --project /srv/studies/retrieval serve --host 0.0.0.0 --port 15002
```

Use **http://myserver:15002/** as above. Omitting `--host` keeps the CLI on loopback. For a specific browser hostname use `--host research.example.org`. If the server resolves it differently, add `--bind` with the server's private IPv4 address.

For direct HTTPS with a password, use the certificate paths for your server.

```bash
trialweft --project /srv/studies/retrieval serve \
  --host lab.example.org --port 15002 \
  --cert /etc/trialweft/fullchain.pem --key /etc/trialweft/server.key
```

Set a unique viewer password when prompted and sign in as **trialweft** at the printed HTTPS URL. Network password login requires HTTPS to protect [HTTP Basic credentials](https://datatracker.ietf.org/doc/html/rfc7617#section-4). Stop foreground commands with Ctrl+C.

## Keep running after logout

Compose already runs in the background. For direct Python HTTPS on Linux with a systemd user manager, use the following example. Adapt all paths and the hostname. Use the absolute path from `command -v trialweft` in the activated environment. Ensure the service can read the certificate, private key and project without an interactive prompt. Stop the foreground viewer first.

Create a private password file once on the server. The example uses Bash and refuses to overwrite an existing file. An approved secret manager can instead supply a private one-line file.

```bash
mkdir -p "$HOME/.config/trialweft" "$HOME/.config/systemd/user"
(
  umask 077
  set -C
  read -rsp 'New viewer password (16–256 characters, no spaces): ' password
  printf '\n'
  printf '%s\n' "$password" > "$HOME/.config/trialweft/viewer-password"
)
```

Save this unit as `~/.config/systemd/user/trialweft.service`. The example assumes the source checkout is in `~/Trialweft`.

```ini
[Unit]
Description=Trialweft project viewer

[Service]
ExecStart=%h/Trialweft/.venv/bin/trialweft --project /srv/studies/retrieval serve --host lab.example.org --port 15002 --cert /etc/trialweft/fullchain.pem --key /etc/trialweft/server.key --password-file %h/.config/trialweft/viewer-password
Restart=on-failure
RestartSec=10
UMask=0077
NoNewPrivileges=yes

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now trialweft.service
systemctl --user status trialweft.service
loginctl show-user "$USER" -p Linger
```

For startup at boot and operation after the last logout, check for `Linger=yes`. If permitted, [enable lingering](https://man7.org/linux/man-pages/man1/loginctl.1.html) with `loginctl enable-linger "$USER"`. This affects all user services on that account. Otherwise use your administrator's service manager.

After changing the password file or renewing the certificate, run `systemctl --user restart trialweft.service`. After editing the unit, run `systemctl --user daemon-reload` before restarting. To stop and disable it, use `systemctl --user disable --now trialweft.service`.

## Choose what to display

Use one source per listener. Keep the same server options after `serve`. For example, to host the graph instead of a project, run

```bash
trialweft serve --library /srv/studies/library \
  --host lab.example.org --port 15002 \
  --cert /etc/trialweft/fullchain.pem --key /etc/trialweft/server.key
```

| Source | What appears at the root URL |
| --- | --- |
| `trialweft --project /srv/studies/retrieval serve` | Live report. Reload the browser to recheck the project. |
| `trialweft serve --library /srv/studies/library` | [Graph explorer and review queue](knowledge.md) from a `graph refresh` directory, plus its receipt and optional change summary. |
| `trialweft serve --html review-dir/review.html` | One [legacy review](legacy.md). |
| `trialweft serve --html model-setup/index.html` | One [model picker](model_catalog.md). |

Serve only trusted exports generated with your installed version. The viewer reads exports at startup. Restart it after regenerating them. A single HTML export has no access to adjacent files. Graph pages can contain evidence from every included project.

**Browser files stay on your laptop.** Downloaded decisions and selections are never applied automatically. Transfer the reviewed file into a private working directory on the server before running the corresponding CLI command with the original receipt digest. For example, from the laptop, with a fresh destination filename,

```bash
scp ~/Downloads/decisions.json user@lab.example.org:/srv/review-work/decisions.json
```

## SSH forwarding

This alternative needs only existing [SSH forwarding](https://man.openbsd.org/ssh.1#L) permission. It works with 0.4.0b1 when the ports match. On the server run

```bash
trialweft --project /srv/studies/retrieval serve --port 15002
```

On your laptop run

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:15002:127.0.0.1:15002 user@lab.example.org
```

Keep both terminals open and visit **http://127.0.0.1:15002/** on your laptop. Stop each command with Ctrl+C. Other users on either machine may be able to reach a loopback port. On shared hosts use `--require-password` with 0.4.0b2. If the laptop port is busy, add `--local-port 18002` on the server and use the new SSH command and browser URL it prints. For a busy server port use `--port 0` to pick a free one.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Only the demo appears | Use **Project** to switch or **Import project** to add a copy. If the toolbar is missing, rebuild the updated image and use the workspace Compose command. |
| ZIP rejected | Use a fresh handoff ZIP with the hidden metadata directory. For large studies use a server copy. |
| Permission denied or restarting container | Check the mount path and numeric IDs above. Inspect `docker compose logs --tail 30 trialweft`. |
| Connection refused or timed out | Check the service status and `ss -ltn 'sport = :15002'` on the server. Verify the address, name resolution, VPN and allowed TCP port from the laptop. |
| Certificate error | Use the exact hostname covered by the certificate. Check its chain, expiry and your browser's trust settings. |
| HTTP 421 | Check the port. For a full domain name set `TRIALWEFT_HOST` in Compose or `--host` in the CLI. |
| Repeated login prompt | Use username `trialweft`. A password file takes precedence over `TRIALWEFT_VIEWER_PASSWORD`, which also enables login on loopback. Restart after rotating secrets. |
| Server imports unavailable | Give the container user read and directory traversal access to `TRIALWEFT_IMPORTS` and its project folders. No write permission is needed. Refresh after fixing access. |
| Creation and imports paused | Give the container user read, write and directory traversal access to `TRIALWEFT_WORKSPACE`. Readable projects remain viewable. Check the numeric IDs in the logs. |
| HTTP 503 | Trialweft could not validate the project. Run `trialweft --project /srv/studies/retrieval status` as the same account and check access to project files. |
