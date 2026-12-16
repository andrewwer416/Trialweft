# Host Trialweft on a headless server

Run Trialweft where your project lives. From your laptop open **https://lab.example.org:15002/**, sign in and refresh to see new runs, datasets and decisions. Your laptop needs only a browser. No SSH session or Trialweft account is needed for direct access.

This is a read-only viewer for one researcher on a private network or VPN. Anyone with the viewer password can read the whole displayed report. Continue to run experiments, import evidence and apply decisions with the server CLI.

## Start the server

1. [Install Trialweft](../SETUP.md) on the Linux server. Check `trialweft --version` for 0.4.0b2 or newer. To update an earlier Git checkout, run `git pull --ff-only` in the checkout and repeat the source install in a fresh environment. Keep the same project directory.
2. Choose a name your laptop resolves to a reachable server IPv4 address. Allow the selected TCP port from your workstation or VPN under your network policy. Trialweft leaves DNS and firewall settings alone.
3. Use a PEM certificate chain valid for that name and trusted by your browser, plus its matching private key readable by the service account. Keep the key outside the repository and project. If you have no certificate, [use SSH forwarding](#ssh-forwarding) to try the viewer immediately.

On the server replace the example hostname, project directory and certificate paths. The project directory contains `.trialweft`. For the setup example, use `"$work/retrieval"` in the same shell as the demo.

```bash
trialweft --project /srv/studies/retrieval serve \
  --host lab.example.org --port 15002 \
  --cert /etc/trialweft/fullchain.pem --key /etc/trialweft/server.key
```

Set a unique viewer password when prompted. Use 16–256 printable ASCII characters without spaces. In the browser enter the **full HTTPS URL** printed by Trialweft. The username is **trialweft**. Use the password you just chose. Stop the foreground viewer with Ctrl+C.

- **Different network interfaces.** By default Trialweft resolves `--host` on the server and listens on that address. If only your laptop resolves the name, or the server resolves it to loopback, add `--bind 192.0.2.10` with the server's actual private IPv4 address. Use `--bind 0.0.0.0` only if you intend to listen on every IPv4 interface. Keep `--host lab.example.org` for the browser.
- **Hostname without a port.** HTTPS uses 443 by default. If your organization already provides an HTTPS gateway, it can publish the viewer at the root of a dedicated hostname. Configure its upstream to use HTTPS, verify the certificate and send the exact upstream Host including the viewer port and the viewer Authorization header. Keep the viewer private and run Trialweft unprivileged.
- **Access control.** Direct connections require HTTPS and a login. [HTTP Basic credentials](https://datatracker.ietf.org/doc/html/rfc7617#section-4) depend on transport encryption. Do not bypass certificate warnings or expose this personal viewer to the public internet.

## Keep running after logout

For Linux with a systemd user manager, use the following example. Adapt all paths and the hostname. Use the absolute path from `command -v trialweft` in the activated environment. Ensure the service can read the certificate, private key and project without an interactive prompt. Stop the foreground viewer first.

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
| Connection refused or timed out | Check the service status and `ss -ltn 'sport = :15002'` on the server. Verify the address, name resolution, VPN and allowed TCP port from the laptop. |
| Certificate error | Use the exact hostname covered by the certificate. Check its chain, expiry and your browser's trust settings. |
| HTTP 421 | The browser's hostname or port differs from the configured one. Use the printed URL. |
| Repeated login prompt | Use username `trialweft`. A password file takes precedence over `TRIALWEFT_VIEWER_PASSWORD`, which also enables login on loopback. Restart after rotating secrets. |
| HTTP 503 | Trialweft could not validate the project. Run `trialweft --project /srv/studies/retrieval status` as the same account and check access to project files. |
