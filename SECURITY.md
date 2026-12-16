# Handling private research

Trialweft is local software. Install from a trusted source, run as an unprivileged account and use a private workspace. Keep secrets, unreviewed downloads, signing keys and operator profiles separate from project files. Do not open untrusted Git worktrees, run code from retrieved evidence or execute model suggestions automatically.

- Anyone who can read a project, archive, review bundle, receipt, index, report or exported HTML may see its research contents. These files are unencrypted. Use separate snapshots and protected storage for each audience. A query filter or a loopback port does not implement user authorization.
- A digest verifies bytes against a separately trusted value. It cannot establish authorship or prove the underlying experiment ran as claimed. Only the configured signed review workflow verifies an authorization signature. Review expiry, policy and current GitLab state still matter.
- Use credentials from the operator's secret manager and trusted HTTPS services. Keep read, signing, publication and validation roles separate. Redaction is best effort. Inspect the actual payload before allowing a model or MCP client to receive it. An authorized client may forward everything it sees.
- Treat a downloaded dataset, retrieved text, plot, model output, HTML page and ZIP as untrusted input. Keep external services and optional runtimes patched according to your deployment policy. Keep the [viewer](docs/server.md) private to one researcher. Direct access requires HTTPS and one viewer password. It provides no per-user permissions, audit trail or protection against sustained attacks. Restrict incoming traffic to your workstation or VPN. Keep the key and password outside the project. On shared machines also use `--require-password` for loopback. Only serve trusted exports.
- Keep independent backups and original receipts. Verify a restore to new storage before retiring any source. Stop a transfer if source files are changing. Archive checks support one trusted operating environment and do not coordinate hostile concurrent writers.

## Reporting

If you discover credential exposure or data loss, contact the repository owner privately through the repository's confidential reporting channel or your organization's incident contact. Include the version, platform, affected operation and a synthetic reproduction. Keep actual data, access tokens, private URLs and identifying logs out of public issues. A public reporting address and support window have yet to be designated.
