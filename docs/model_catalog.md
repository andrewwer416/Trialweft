# Pick models by task

The normal single-provider setup continues to work. You can enable a catalog in one shell or process without editing a project or changing another researcher's settings. A model can be on a different host from GitLab, storage or MLflow. Your existing provider or an operator can supply the catalog as JSON. Fetch it from a trusted internal endpoint or use a file.

## Use the default settings

```bash
unset TRIALWEFT_MODEL_PROFILE
trialweft models setup --mode default
```

The command reports the default mode and whether an override is present. A child process cannot unset variables in its parent shell. With no profile, the existing environment or local provider configuration applies. Normal offline work requires no model. Install the [integrations extra](../README.md) to call a model.

## Use a catalog

Choose a new directory. The following exercise uses the [sample catalog](../examples/model-catalog.json) in the source release. The addresses illustrate endpoint configuration. Replace them with actual approved services before inference.

```bash
umask 077
trialweft models setup model-setup --mode catalog \
  --catalog examples/model-catalog.json > setup-receipt.json
```

To use a network catalog, substitute a direct HTTPS URL such as `https://models.example.org/catalog.json`. HTTP is available on loopback. If the catalog needs a bearer credential, inject `TRIALWEFT_CATALOG_TOKEN` securely into the setup process and add `--auth`. This is a separate credential from model API keys. No redirects, URL credentials, query strings or remote plain HTTP are accepted.

If the service already exposes a vLLM-style `/v1/models` response containing a `data` array of objects with `id` fields, use the following setup in a new directory. Set the API prefix independently so discovery can supply only model IDs. Replace these example URLs with your approved endpoints. Omit `--key-env` for unauthenticated inference. Add `--auth` only if the discovery service requires a catalog token.

```bash
trialweft models setup model-setup --mode catalog \
  --catalog https://models.example.org/v1/models \
  --api-base https://models.example.org/v1 \
  --key-env LAB_MODEL_API_KEY > setup-receipt.json
```

Use the richer catalog format below to supply per-model endpoints and variants. A model overriding a credentialed provider endpoint must supply its own explicit key variable or an empty `key_env` for no authentication.

For a [headless server](server.md#choose-what-to-display), use `trialweft serve --html model-setup/index.html` with your server options. Transfer the downloaded `selections.json` back to the server before configuring the profile.

1. Open `model-setup/index.html` in a browser. The page works offline. Inspect the endpoint, model ID and key variable displayed for each choice. All components start off.
2. Choose a model and variant for each desired component. A variant may change reasoning effort, thinking or both. Use only options your server and chosen model support. The word **default** means that model's catalog defaults.
3. Download `selections.json` and place it beside the setup directory. The file records indexes, variant names and the catalog fingerprint. Reload it in the same picker to edit your choices.
4. Generate a new private profile and enable it for this process. The original receipt pins the exact catalog ordering.

```bash
PIN=$(python -c 'import json; print(json.load(open("setup-receipt.json"))["sha256"])')
trialweft models configure model-setup selections.json profile.json --expected "$PIN"
trialweft models show profile.json
export TRIALWEFT_MODEL_PROFILE="$PWD/profile.json"
```

Run `trialweft models show` to see active profile routes without reading credentials or contacting a server. A successful catalog draft or question ranking records the effective thinking and reasoning options and a `model_route_sha256` fingerprint. Compare this with the inspected route. The fingerprint covers the normalized endpoint, model ID and options. It excludes credentials and cannot tell you which underlying weights a server actually loaded.

Settings are read when a component requests inference. Keep the file at its absolute, canonical path with mode `0600` and owned by the account running Trialweft. Keep it outside repositories. Treat the endpoint and the name of the credential it can receive as one authorization decision. Inspect both before activation. A model profile contains no resolved credentials. Disabled components do not fall back to another provider. To refresh, download a new snapshot to a new directory and choose again. Changes in a catalog cannot silently switch an active profile.

| Component | What it controls | Network boundary |
| --- | --- | --- |
| Reconstruction | [Review question priority](legacy_advice.md) from fixed categories and counts | Loopback only |
| Graph answers | [Draft answers](graph_assistant.md) using explicitly scoped graph excerpts | Loopback, or approved HTTPS origin with remote opt-in on each call |
| Experiment notes | Native ResearchFlow narrative drafts | Loopback or explicitly enabled HTTPS |
| Historical advice | Native historical research drafts | Loopback only |

The HTTP loopback names are `localhost`, `127.0.0.1` and `[::1]`. The two local-only tasks require literal loopback IPs for HTTPS. A profile cannot authorize remote inference. The existing `RESEARCHFLOW_LLM_ALLOW_REMOTE=1` policy and any per-request origin, project and digest checks still apply. Configuration does not start a server, probe model capabilities or send prompts.

## Catalog shapes

Use a JSON list, an object containing `models`, or the provider/model subset of an OpenCode-style JSON object. A provider can set defaults. A model may override them.

```json
{
  "provider": {
    "lab": {
      "options": {"baseURL": "https://inference.example.org/v1", "apiKey": "{env:LAB_MODEL_API_KEY}"},
      "models": {
        "lab/analyst": {
          "name": "Analysis",
          "variants": {
            "quick": {"thinking": false},
            "review": {"thinking": true, "reasoningEffort": "high"}
          }
        }
      }
    }
  }
}
```

- A flat row may use `name`, `id` or `model_id`, `endpoint` or `base_url`, `key_env`, `thinking` and `reasoning_levels` such as `["low","high"]`. Each listed level creates a variant. The aliases `modelName`, `modelId`, `modelEndpoint` and `reasoningLevels` are supported. A model mapping can use its key as the ID. An endpoint is an API prefix or its full chat completions path.
- The client forwards only `reasoning_effort` and `chat_template_kwargs.enable_thinking` from these options. A disabled variant is omitted. Supported effort names are `none`, `minimal`, `low`, `medium`, `high` and `xhigh`. The provider must accept the selected settings and strict structured chat responses.
- Key references use dedicated uppercase names ending in `_API_KEY` or matching `TRIALWEFT_*_TOKEN`, excluding the catalog token. Do not supply inline API keys. Untrusted catalog owners could request a sensitive credential by name. Use an environment with only the approved inference credentials.
- Catalogs are limited to 1 MiB, 512 models and 64 variants per model including the default. Supply strict JSON. Comments, arbitrary provider plugins, tools, free-form request bodies and dynamic URL interpolation are outside this adapter. A model list containing only IDs also needs a shared endpoint or an endpoint per row.
