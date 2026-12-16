# Read an existing XScientist checkpoint

Install the integrations extra and use the compatible Git described in the [prerequisites](../README.md). The reader expects an existing local XScientist repository and can read an authorized local mirror. This release has no separate XScientist server protocol. If your research store lives elsewhere, arrange a trusted local checkout with the relevant objects before building. Choose the full commit using the original repository or its receipts.

Keep this example configuration in an operator-controlled file outside the configured Git worktrees. Replace the absolute workspace root and the relative directories. Each research repository must be a separate Git worktree root. Keep the content store outside those worktrees. Use stable project IDs across profile and catalog files.

```json
{
  "schema_version": "researchflow.mcp-config.v1",
  "workspace_root": "/work/research",
  "projects": {
    "optics": {"research_repo": "science/optics", "store": "evidence/optics"}
  },
  "profiles": {
    "reader": {"projects": ["optics"]}
  }
}
```

Use the chosen profile and project in the [graph catalog](knowledge.md). For an offline graph, the tracking configuration can be omitted. The reader can include validated annotations from an existing authorized historical record and checkpoint manuscripts. These remain unverified drafts. It reads selected fields and typed relationships. It does not change branches, query the tracker, or run code from the repository.

A profile constrains source selection at build time. Snapshot files contain materialized data. To grant a client access to a selected set of projects, build a separate snapshot and use the [graph MCP server](graph_mcp.md).
