# Contributing to Trialweft

Use Linux, Python 3.11 and Git. Build from a source checkout. Keep experiments and private operator settings outside the source tree.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest --noconftest -q tests/test_local_*.py
```

Use new temporary directories and synthetic inputs. Cover both a successful operation and a failure that must preserve the previous record. Include migration or compatibility tests for changes to record formats. Local decisions must remain exploratory. Never publish data, create a merge request or call a model as a side effect of a local test.

For packaging, use `python -m build` with the Python build frontend installed. Run the same tests in a clean environment against the built wheel. Inspect both archives for unexpected files before release. Keep receipts, credentials, operator paths, private datasets and downloaded models out of distributions.

Use the organization's private reporting channel for potential credential exposure or data loss. Include a minimal synthetic reproduction without actual secrets or research data. Rotate exposed credentials with their owner.

## Optional regression tests

With an isolated, disposable Linux environment, compatible Git, and no production credentials, install `.[mcp,test]` and run the adapter tests. The tracking test starts a temporary loopback MLflow instance. Keep outbound networking disabled in the test environment.

```bash
export MLFLOW_DISABLE_TELEMETRY=true
python -m pytest -q tests/test_trialweft_*.py
```

Set up protected CI variables and protected publication jobs outside this code project. The included CI job builds and checks artifacts and never publishes them. Before public distribution, review the package name, ownership and licensing of contributed code, the reporting channel, third-party notices and the contents of both archives. Publish from a reviewed source tree containing only release material.
