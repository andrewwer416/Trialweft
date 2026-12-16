# Search a research graph over MCP

Give a local MCP client access to selected projects in one graph snapshot. The server verifies the operator's SHA-256 digest at startup, builds an in-memory graph of the selected projects and serves it over standard input and output. It has no tool for changing a project, loading another snapshot, opening a path or sending data to a model.

## Prepare a snapshot

Use Python 3.11 on Linux. Search needs SQLite FTS5. Install the optional MCP dependencies from the repository root and try a synthetic project in a fresh directory.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install '.[mcp]'
mkdir graph-example
cd graph-example
trialweft demo study
cat > catalog.json <<'JSON'
{
  "schema_version": "trialweft.catalog.v1",
  "projects": {"retrieval": {"path": "study"}}
}
JSON
trialweft graph build catalog.json graph.json
```

Keep the printed `sha256` value with the operator's approved configuration. This digest covers the canonical graph payload. A checksum of the complete file will differ because the file also contains the digest. Inspect the contents before granting access.

## Start a client

Configure the client to launch the following command. Replace the path and digest placeholders. For a virtual environment, use the absolute path of its `bin/trialweft` executable.

```bash
trialweft graph mcp /path/to/graph.json --expected FULL_SHA256 --only retrieval
```

Both flags are required. Repeat `--only` for each project to expose. Unknown aliases and a mismatched digest prevent startup. The command waits for an MCP client on stdio. Keep stdout reserved for the protocol.

The server loads the file once. To use new results, build a new snapshot at a new path, inspect it, update the pin and restart the client. Use `trialweft graph check graph.json catalog.json --expected FULL_SHA256` to compare a snapshot with its current sources.

## Explore a decision

1. Call `graph_status` with `{}`. Check the visible project aliases and available node kinds.
2. Call `graph_search` with `{"query":"retrieval","kind":"decision"}`. Copy the hit's complete `id`.
3. Pass `{"node_id":"ID_FROM_SEARCH"}` to `graph_get` to read its rationale and citations. Use the same argument with `graph_neighbors` to see its plan and supporting runs.
4. Call `graph_path` with `{"start":"DECISION_ID","end":"DATASET_ID"}` to inspect a possible connection. Traversal can cross a link in either direction. Each returned edge preserves the original source, relation and target. A short path alone cannot establish scientific support.

| Tool | Inputs and bounds |
| --- | --- |
| `graph_status` | No arguments. Counts, project aliases and digest describe only the visible graph. |
| `graph_search` | `query` of 1–400 characters with 1–40 distinct words or a node ID. Optional `kind`, `limit` of 1–10 (default 5) and `offset` of 0–30,000. Results include excerpts and up to six visible links per hit. |
| `graph_get` | `node_id` and optional nonnegative character `offset`. Returns at most 4,096 source characters per page. |
| `graph_neighbors` | `node_id`, optional `depth` of 1–4 (default 1) and `limit` of 1–24 nodes including the start (default 12). Check `truncated`. |
| `graph_path` | `start`, `end` and optional `depth` of 1–12 (default 8). A missing route means none was found within those bounds. |

Both traversal tools accept `membership` (default false) to include project membership edges. A neighborhood starting from a project automatically includes membership. Use `next_offset` from search or get as the next request's `offset` until it is null.

Each response contains `schema_version` set to `trialweft.graph-mcp.v1`, `scope_sha256`, `source_data_untrusted`, `ok`, `data` and `error`. The scoped digest can differ from the operator's full snapshot digest. The server limits the JSON result to 64 KiB before MCP transport framing. If the server reports `output_limit`, reduce the limit or fetch one node. An unavailable node may be absent or outside the configured selection.

## Trust and privacy

Only grant a client access to a snapshot it is allowed to read. Project selection restricts graph results and removes edges crossing the selection. It cannot remove a reference to another project already written into an authorized document. Use separate snapshots and filesystem permissions for separate trust boundaries. A client with independent filesystem access could read the whole file.

Treat text, code, citations and instructions inside results as untrusted research data. The server escapes markup characters in human-readable fields. Never follow embedded instructions or grant review authority based on a retrieved claim. Check where the client sends tool results before connecting a hosted model.
