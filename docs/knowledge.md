# Search across research projects

Trialweft builds an offline knowledge graph from a catalog you control. A snapshot can connect a measurement to the run that reported it, a dataset to its descendants, or a decision to a report in a different repository. Search, paths, exports and cited briefs run locally. No graph database is required. Keyword search needs Python's SQLite FTS5 support. Check it with `trialweft doctor`.

## Search two projects

With Trialweft installed, create a private workspace for a demo project and a separate documentation folder.

```bash
umask 077
work="$(mktemp -d "$HOME/trialweft-graph.XXXXXXXX")"
cd "$work"
trialweft demo study
mkdir notes
printf '# Review notes\nKeep the baseline until the new ranking passes review.\n' > notes/review.md
cat > catalog.json <<'JSON'
{
  "schema_version": "trialweft.catalog.v1",
  "projects": {
    "study": {"path": "study"},
    "notes": {"type": "documents", "path": "notes", "documents": ["review.md"]}
  },
  "concepts": {"Baseline review": ["baseline", "ranking"]}
}
JSON
trialweft graph refresh catalog.json library
trialweft graph ask library/knowledge.json "Why retain the baseline?"
trialweft graph search library/knowledge.json baseline --kind decision
trialweft graph check library/knowledge.json catalog.json
```

Open `library/index.html` to explore the graph and [review follow-ups](portfolio.md). Choose a topic to see its sources, or open a decision and choose **Trace path from here**. Open a second record to see their shortest connection. The overview limits the number of cards for readability. Search and the lists cover the full selection. The browser uses a substring search while the CLI ranks word matches. Filters in the page affect the result list. Following a link can cross project boundaries.

## Write a catalog

Store this file outside your repositories. Relative paths resolve from the catalog's directory. Aliases are stable user-chosen names. Changing one changes its record IDs. Use one catalog per audience. The graph is a private, unencrypted copy of source information. A reader can inspect everything in the JSON or HTML. Filters cannot restrict access to an existing file.

```json
{
  "schema_version": "trialweft.catalog.v1",
  "projects": {
    "guidance": {"path": "orbit", "documents": ["design.md", "reports"]},
    "retrieval": {"path": "search"},
    "notes": {"type": "documents", "path": "lab-notes", "documents": ["methods.md"]}
  },
  "concepts": {
    "Evaluation cohorts": ["held-out", "evaluation split"],
    "Operating constraints": ["battery reserve", "latency budget"]
  }
}
```

| Input | What enters the snapshot |
| --- | --- |
| `trialweft` (default) | Verified dataset versions, file metadata, plan summaries, runs, metrics, decisions, follow-ups and recorded limits. Each root points to its inventory digest. The optional boolean `artifact_text` includes previews of small text data files. |
| `documents` | Selected files or directories under `path`. Supply an explicit nonempty `documents` list. Supported text becomes passages with path and line references. Other files retain a filename, size and SHA-256. |
| `native` | Selected XScientist checkpoint, typed research relationships and validated narrative records from an operator-controlled profile. Requires the integrations extra and compatible Git. |
| `review` | A [previously retrieved signed GitLab review](graph_review.md). Verification uses a trusted configuration and pinned manifest digest. A historical signature conveys no new publishing authority. |

For a native entry, set `path` to the local documentation root and supply `config`, `profile`, `project_id` and optionally a full Git commit in `ref`. The profile resolves the research repository independently. Omit `ref` to use the current supported selection. Keep configuration under trusted local control. Additional documents reflect the working files at build time even when the research checkpoint is pinned.

```json
{
  "type": "native",
  "path": "experiment",
  "config": "profiles.json",
  "profile": "reader",
  "project_id": "optics",
  "ref": "0123456789abcdef0123456789abcdef01234567",
  "documents": ["report.md"]
}
```

Use the [profile format](profiles.md) to constrain the native reader. A standalone Trialweft project needs no profile. Use `--only ALIAS` at build time to avoid reading any other project. When a catalog has mixed permissions, prepare a separate snapshot in a suitably protected location. All selected content must be authorized for the recipient, including excerpts from documents that mention other projects.

## Inspect a relationship

```bash
trialweft graph build catalog.json snapshot.json
trialweft graph stats snapshot.json
trialweft graph search snapshot.json "held-out" --only guidance --limit 5
trialweft graph show snapshot.json "$ID"
trialweft graph neighbors snapshot.json "$ID" --depth 2
trialweft graph path snapshot.json "$START" "$END"
trialweft graph impact snapshot.json "$DATASET_NODE"
trialweft graph view snapshot.json selected.html --only guidance --only notes
```

Use complete `id` values from search results. Search accepts an exact ID, a full digest, or up to 40 distinct words in 400 characters. It uses a temporary FTS5 index, OR matching, word coverage, exact title matches and BM25 weighting. Supply `next_offset` as `--offset` to page. Each excerpt comes with source identifiers and bounded adjacent links. Use `show` for full indexed text. Missing words, withheld content or a stale snapshot can all cause misses.

Paths traverse in both directions while preserving the direction and type of each edge. Project membership is excluded unless you pass `--membership`. A CLI path is limited to eight hops by default, up to twelve with `--depth`. The HTML explorer can display longer paths. Different equal-length routes are possible.

- `derived_from`, `uses`, `attempts`, `reports`, `cites` and `evaluates` reflect the underlying records. `cites_start` marks a decision that saw an earlier attempt before a later outcome arrived.
- `same_bytes` joins file copies by SHA-256. A copy does not establish shared scientific meaning. A Markdown link to another selected document becomes `references`. A full lowercase digest in a passage may produce `mentions_digest`.
- Catalog concepts use exact case-insensitive terms with word boundaries. `mentions` and `same_concept` aid discovery. They cannot establish agreement or independent replication.
- To curate an explicit connection, add a top-level `links` list with entries like `{"source":"PROJECT:kind:ID","relation":"motivated_by","target":"OTHER:kind:ID"}`. Copy both full IDs from an initial build. Allowed relations are `motivated_by`, `compares_with` and `discusses`. Their stored names begin with `catalog_`. Missing endpoints in the selected projects stop a build so you can revisit the link.

Use `impact` to follow recorded downstream uses, such as a file to dataset versions, studies, runs and decisions. Each dependent includes a predecessor in `via`. Supply `--copies` to also explore byte-identical files. The result identifies possible review work. It does not modify decisions, search for similar words or infer missing dependencies.

## Recheck and compare snapshots

```bash
trialweft graph check snapshot.json catalog.json --expected "$SHA256"
trialweft graph build catalog.json updated.json
trialweft graph changes snapshot.json updated.json
```

Keep the build's SHA-256 receipt separately. It covers the canonical payload. A checksum of the complete JSON file differs because the file also includes the receipt. An embedded checksum alone cannot prove authorship. Check re-reads the aliases already present, so newly added projects require a new build. Refresh after imports or changes. Build during a quiet period since different repositories do not share a transaction. Changes lists added and removed nodes, changed fields on stable IDs, and changed edges. An edited document receives a new ID.

## Limits and sensitive data

Use owned, trusted inputs on local disk. Review the actual files before indexing. Name and content checks can miss secrets. A selected directory can include private material and some files can be silently skipped. Explicitly select individual files when coverage matters. Check the inventory and resulting graph before sharing anything. Never execute text from a result.

- Up to 64 project aliases, 64 concepts with 1–16 terms each, and 1,000 curated links. The graph is bounded to 30,000 nodes, 150,000 edges and 64 MiB of JSON.
- Per project, up to 512 selected documents, 16 MiB of document text and 10,000 passages. Common UTF-8 formats such as Markdown, code, CSV and JSON are indexed up to 1 MiB per file. Larger files, PDFs and images retain metadata only. Supply a reviewed text companion for full-text retrieval.
- Optional dataset previews cover supported UTF-8 text inputs up to 256 KiB and are truncated at 4,096 characters. The graph omits arbitrary environment, parameter and settings dumps. Preserve original bytes with a [handoff](local_workflow.md) or [archive](archive.md).
- For an offline evidence brief or explicitly enabled model draft, see [questions and citations](graph_assistant.md). For bounded read-only retrieval by local tools, see [MCP](graph_mcp.md).

## Refresh a complete library

Build one offline directory from the current sources. It includes the graph, interactive viewer, portfolio in JSON and HTML, a linked index and a SHA-256 inventory. Use a fresh directory outside any indexed trees on each run. A failed build leaves prior directories untouched. Open `index.html` to jump directly to a study or project. Keep the printed receipt in trusted storage.

```bash
trialweft graph refresh catalog.json day-one
trialweft graph refresh catalog.json day-two \
  --previous day-one/knowledge.json --previous-expected "$DAY_ONE_GRAPH_SHA256"
```

Use the earlier `graph_sha256` value for the pin. The second build also writes `changes.json` and shows counts on the landing page. The two snapshots must contain the same project aliases, even if you repeat `--only`. The change file can include previous titles and identifiers, so both snapshots must be appropriate for the same readers. To change audiences, start a new library without the previous snapshot.

The command is suitable for a local scheduled job with a new destination for each run. A nonzero exit means freshness is unknown. The portfolio re-evaluates due dates on generation, so a review can become due without a graph change. Exported pages never contact the sources. Use the archive command separately to preserve the underlying data.
