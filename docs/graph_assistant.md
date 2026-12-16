# Ask a question across projects

Use `trialweft graph ask` to find a compact set of records behind a decision. By default, it reads a local graph with SQLite FTS5 and returns cited excerpts. It does not inspect model settings or issue a network request.

## Prepare a graph

Use Linux, Python 3.11 and SQLite with FTS5. The base package supports offline search. From the repository root, build a synthetic retrieval study in a fresh directory.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install .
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
trialweft graph ask graph.json "Why was the baseline retained?" --only retrieval
```

For the synthetic retrieval study, the first source is the decision to keep the baseline. The second is the plan. Check the decision's rationale against the plan's primary metric. The candidate improved the retrieval pool but placed all required documents in the top two results for fewer queries.

Omit `--only` to search all projects offline, or repeat it to compare selected projects. For example, use this query with a catalog containing two retrieval studies.

```bash
trialweft graph ask graph.json "What changed recall after reranking?" \
  --only lexical --only graph
```

## Read the evidence

Each result includes a stable node ID, project, kind, status, source citation, digest when available, and an exact excerpt of up to 640 characters from the **indexed node text**. That text may be a redacted description or a generated summary. Check `excerpt_offset` and `text_truncated` before quoting. Use the ID to inspect the node and its neighbors.

```bash
trialweft graph show graph.json NODE_ID
trialweft graph neighbors graph.json NODE_ID
```

Search considers keywords and exact node identities. It ranks each project separately, with a separate pool for runs, metrics, attempts, artifacts and documents. Concept nodes appear only for an exact ID. Selection favors exact matches, more query words, and summaries such as decisions. Each matching project contributes one result before any receives a second, up to 12 total. `truncated` indicates when this total cap drops one of those candidates. `projects_without_hits` lists selected projects with no candidates. Each result includes up to four links within the selected graph, excluding project membership links.

Labels such as `S1` are local to a single response. Keep the selected graph digest (`scope_sha256`), node ID and source when saving a citation. The digest can differ from the full snapshot digest when projects are filtered. A keyword match cannot establish scientific support. Check contradictory observations, protocols and comparison units before drawing a conclusion.

## Request an optional draft

For inference, install the integrations extra from the repository root in your active environment with `python -m pip install '.[integrations]'`. Use an approved OpenAI-compatible chat completions endpoint that accepts strict JSON schema output. The model service can run separately from storage, MLflow and XScientist. Graph queries read only the local snapshot.

Run the commands below from the directory containing the graph. Replace `FULL_GRAPH_SHA256` with the full `sha256` printed by a trusted graph build. This value covers the canonical graph payload. A checksum of the whole file or a filtered `scope_sha256` can differ. Review the selected records offline before sending any data. Every inference request requires `--model`, `--expected` and at least one `--only`.

### Loopback service

Substitute your local model name and port. This example assumes a local service without authentication. Use separate environments for local and remote credentials.

```bash
(
  unset RESEARCHFLOW_LLM_ALLOW_REMOTE RESEARCHFLOW_LLM_API_KEY
  export RESEARCHFLOW_LLM_BASE_URL=http://127.0.0.1:15004/v1
  export RESEARCHFLOW_LLM_MODEL=local-model
  trialweft graph ask graph.json "Why was the baseline retained?" \
    --only retrieval --expected FULL_GRAPH_SHA256 --model
)
```

Without `--remote-origin`, connections are limited to `127.0.0.1` and `::1`. HTTP `localhost` maps to `127.0.0.1`. Verify how the local service handles data, including any calls it makes upstream. If it requires authentication, load its own `RESEARCHFLOW_LLM_API_KEY` from your secret manager in place of unsetting that variable.

When no `RESEARCHFLOW_LLM_*` variables are set, a private `~/.config/researchflow/narrative.json` may supply the loopback defaults. Its fields are `base_url` (of the form `http://127.0.0.1:PORT/v1`), `model` and optional boolean `use_local_key`. Setting that boolean to true reads the key from the adjacent `narrative.key`. Both files must be regular files owned by the current user with mode `0600`. Any `RESEARCHFLOW_LLM_*` environment setting replaces the entire file configuration.

### Separate enterprise inference service

Use only an approved HTTPS service with a certificate trusted by Python and valid for the configured host. Confirm authorization to share each selected project's excerpts with that service. Use a dedicated process environment because the remote opt-in also applies to other ResearchFlow model features. Have your secret manager inject `RESEARCHFLOW_LLM_API_KEY` as the raw API credential if required. Keep credentials out of the URL, graph, question and command line.

Replace the example hostname, port, API prefix and model ID below. The operator configures the base URL and sets `RESEARCHFLOW_LLM_ALLOW_REMOTE=1`. The caller must separately approve that exact origin on **each** call.

```bash
(
  export RESEARCHFLOW_LLM_BASE_URL=https://inference.example.invalid:8443/team/v1
  export RESEARCHFLOW_LLM_MODEL=approved-model
  export RESEARCHFLOW_LLM_ALLOW_REMOTE=1
  trialweft graph ask graph.json "Why was the baseline retained?" \
    --only retrieval --expected FULL_GRAPH_SHA256 --model \
    --remote-origin https://inference.example.invalid:8443
)
```

The example sends a single POST to `/team/v1/chat/completions`. Use a bare lowercase HTTPS origin with the exact host and optional port. Omit paths, trailing slashes, user information, queries and fragments from the flag. An explicit `:443` must appear on both sides if present on either. The flag cannot redirect an operator-configured request to a different server. The client connects directly without proxy forwarding, redirects, retries or tools.

## Review the response

The model receives the question and selected labels, project aliases, kinds, titles, statuses and excerpts. The request omits graph links, citation fields, digests and full source records. Redaction cannot guarantee that every sensitive detail is removed. The returned offline evidence may also contain private text.

The `draft` contains an interpretation, limitations, follow-up, retrieved source labels, configured model name and prompt digest. All drafts are unverified. Validation checks JSON shape and citation membership. It cannot establish that a cited excerpt entails an interpretation or detect all instructions embedded in source material. Treat the excerpts and draft as untrusted data. Never use model text to authorize publication or deployment.

| `model_status` | Meaning |
| --- | --- |
| `not_requested` | The command returned offline evidence only. |
| `no_evidence` | No matching record was available. The model received no request. |
| `unverified` | Inspect the draft against the cited excerpts and original records. |
| `install_trialweft_integrations` | Install the optional dependencies for model access. |
| `local_provider_or_validation_failure` | Check loopback configuration, authentication and structured output support. A remote URL without per-call approval also gives this result. |
| `remote_provider_or_validation_failure` | Check both opt-ins, exact HTTPS origin, TLS trust, authentication and structured output support. |

An unavailable model or rejected response leaves the retrieved evidence intact. Invalid citations, digits in draft prose, markup or oversized responses can trigger validation failure. Provider error bodies are withheld. An invalid graph digest, missing required selection or malformed origin stops the command before inference.
