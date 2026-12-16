"""Read-only MLflow metadata and bounded downloads from its HTTP artifact proxy."""

import math
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from string import Formatter
from urllib.parse import quote, urlsplit, urlunsplit

import mlflow
import requests
from mlflow import MlflowClient
from mlflow.exceptions import MlflowException
from mlflow.utils.credentials import read_mlflow_creds

from ..hashing import MAX_BLOB, Store, canonical as canonical_payload, read_file, read_json, safe_relative
from ..models import (ALIASES, COMMIT_IDS, EVIDENCE_SCHEMA, EXPERIMENT_IDS, MAX_METRIC_HISTORY, RUN_IDS,
                      TERMINAL, Artifact, Snapshot, Source, identity_gaps, matches, metric_observation, viewer_url)

SECRET_FIELD = re.compile(r"token|secret|password|credential|api[_-]?key|authorization", re.I)
URL = re.compile(r"https?://[^\s<>\"']+")
REAL_TAGS = ("mlflow.parentRunId", "mlflow.runName", "mlflow.source.git.commit",
             "optuna.study_name", "optuna.trial_number", "fixture.failure_reason")
MAX_LISTED = 256
MAX_SELECTED = 8
MAX_METRICS = 32
MAX_CHILDREN = 1000
DEFAULT_VIEWER = "{endpoint}/#/experiments/{experiment_id}/runs/{run_id}"
TRACKING_SCHEMA = "researchflow.tracking.v1"


def public_url(value: str) -> str:
    """Remove user info, query and fragment regardless of parameter names."""
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("Expected an HTTP(S) URL")
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))


def redact(value: str, *, secrets: tuple = ()) -> str:
    for secret in (*secrets, *(os.getenv(key) for key in ("MLFLOW_TRACKING_TOKEN", "MLFLOW_TRACKING_PASSWORD",
                                                        "MLFLOW_TRACKING_USERNAME"))):
        if secret and secret in value:
            return "[redacted]"
    try:
        return URL.sub(lambda match: public_url(match.group()), value)
    except ValueError:
        return "[redacted URL]"


def safe_meta(mapping: dict, *, secrets: tuple = ()) -> dict:
    return {k: "[redacted]" if SECRET_FIELD.search(k) else redact(v, secrets=secrets) for k, v in mapping.items()}


@dataclass(frozen=True)
class MetricRule:
    name: str
    fixed_step: int | None = None

    def __post_init__(self):
        if (not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 250
                or (self.fixed_step is not None and type(self.fixed_step) is not int)):
            raise ValueError("Invalid MLflow metric selection rule")

    def extract(self, metrics) -> dict:
        points = []
        for metric in metrics:
            value = metric.value
            points.append({"step": metric.step, "time_ms": metric.timestamp,
                           "value": value if math.isfinite(value) else None,
                           "invalid": None if math.isfinite(value) else str(value)})
        return metric_observation(points, self.fixed_step)


@dataclass(frozen=True)
class TrackingConfig:
    uri: str
    alias: str
    experiment_ids: tuple[str, ...] = ()
    experiment_names: tuple[str, ...] = ()
    run_url: str = DEFAULT_VIEWER
    ca: str | None = None
    metrics: tuple[MetricRule, ...] = ()
    artifacts: tuple[str, ...] = ()
    artifact_transport: str = "same_origin_proxy"
    artifact_proxy_path: str | None = None
    tags: tuple[str, ...] = ()

    @classmethod
    def from_file(cls, path: Path) -> "TrackingConfig":
        return cls.from_bytes(read_file(path))

    @classmethod
    def from_bytes(cls, data: bytes) -> "TrackingConfig":
        config = read_json(data)
        if not isinstance(config, dict) or config.pop("schema_version", None) != TRACKING_SCHEMA:
            raise ValueError("Unsupported MLflow tracking configuration schema")
        for field in ("experiment_ids", "experiment_names", "artifacts", "tags"):
            if field in config:
                values = config[field]
                if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                    raise ValueError(f"MLflow configuration requires a list of strings for {field}")
                config[field] = tuple(values)
        try:
            rules = config.pop("metrics", [])
            if not isinstance(rules, list):
                raise TypeError
            return cls(metrics=tuple(MetricRule(**rule) for rule in rules), **config)
        except TypeError:
            raise ValueError("Invalid MLflow tracking configuration fields") from None

    def __post_init__(self):
        if not matches(ALIASES, self.alias) or not isinstance(self.uri, str) or public_url(self.uri) != self.uri:
            raise ValueError("Tracking requires an alias and a credential-free endpoint")
        viewer_url(self.uri)
        if (not isinstance(self.run_url, str) or not self.run_url
                or not isinstance(self.artifact_transport, str)
                or self.artifact_transport not in {"same_origin_proxy", "disabled"}
                or (self.ca is not None and (not isinstance(self.ca, str) or not self.ca))):
            raise ValueError("Invalid MLflow viewer, CA, or artifact transport configuration")
        if self.artifact_proxy_path is not None:
            if not isinstance(self.artifact_proxy_path, str) or not self.artifact_proxy_path.startswith("/"):
                raise ValueError("MLflow artifact proxy requires a same-origin absolute path")
            safe_relative(self.artifact_proxy_path[1:])
        if (len(self.experiment_ids) + len(self.experiment_names) > 32
                or any(not matches(EXPERIMENT_IDS, identifier) for identifier in self.experiment_ids)
                or any(not name.strip() or len(name) > 250 for name in self.experiment_names)):
            raise ValueError("Invalid MLflow experiment selectors")
        if (len(self.metrics) > MAX_METRICS or len({rule.name for rule in self.metrics}) != len(self.metrics)
                or len(self.artifacts) > MAX_SELECTED or len(self.tags) > 32
                or any(not safe_relative(path) for path in self.artifacts)
                or any(not tag.strip() or len(tag) > 250 for tag in self.tags)):
            raise ValueError("Invalid MLflow evidence selection")
        self.viewer({"tracking_instance_id": self.alias, "experiment_id": "0", "run_id": "0" * 32})

    def viewer(self, source: Source) -> str:
        allowed = {"endpoint", *source}
        try:
            for _, field, format_spec, conversion in Formatter().parse(self.run_url):
                if field is not None and (field not in allowed or format_spec or conversion):
                    raise ValueError
            return viewer_url(self.run_url.format(endpoint=self.uri.rstrip("/"), **source))
        except ValueError:
            raise ValueError("Unsafe MLflow viewer URL template") from None


class Tracking:
    def __init__(self, uri: str, alias: str, *, ca: str | None = None, run_url: str = DEFAULT_VIEWER,
                 config: TrackingConfig | None = None):
        self.config = config or TrackingConfig(uri, alias, ca=ca, run_url=run_url)
        uri, alias, ca = self.config.uri, self.config.alias, self.config.ca
        host = urlsplit(uri).hostname
        if uri.startswith("http:") and host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("HTTP tracking is restricted to loopback")
        if os.getenv("MLFLOW_TRACKING_INSECURE_TLS", "").lower() in {"true", "1", "yes"}:
            raise ValueError("TLS verification is required")
        if ca and os.environ.get("MLFLOW_TRACKING_SERVER_CERT_PATH") != ca:
            raise ValueError("Configure the MLflow CA with MLFLOW_TRACKING_SERVER_CERT_PATH")
        self.uri = uri.rstrip("/")
        self.alias = alias
        self.ca = ca or os.getenv("MLFLOW_TRACKING_SERVER_CERT_PATH") or True
        parts = urlsplit(self.uri)
        proxy_path = self.config.artifact_proxy_path or f"{parts.path}/api/2.0/mlflow-artifacts/artifacts"
        self.artifact_endpoint = urlunsplit((parts.scheme, parts.netloc, proxy_path, "", ""))
        self.client = MlflowClient(tracking_uri=self.uri)

    @classmethod
    def from_config(cls, config: TrackingConfig) -> "Tracking":
        return cls(config.uri, config.alias, config=config)

    def _experiments(self) -> set[str]:
        identifiers = set(self.config.experiment_ids)
        for name in self.config.experiment_names:
            experiment = self.client.get_experiment_by_name(name)
            if (experiment is None or experiment.lifecycle_stage != "active"
                    or not matches(EXPERIMENT_IDS, experiment.experiment_id)):
                raise ValueError("Configured MLflow experiment is missing or inactive")
            identifiers.add(experiment.experiment_id)
        return identifiers

    def _source(self, info) -> Source:
        if not matches(EXPERIMENT_IDS, info.experiment_id) or not matches(RUN_IDS, info.run_id):
            raise ValueError("Unsupported MLflow source identity")
        return {"tracking_instance_id": self.alias, "experiment_id": info.experiment_id, "run_id": info.run_id}

    def _tags(self, mapping: dict, secrets: tuple) -> dict:
        allowed = {*REAL_TAGS, *self.config.tags}
        return safe_meta({key: value for key, value in mapping.items()
                          if key in allowed and not key.startswith("researchflow.")}, secrets=secrets)

    def discover(self, *, page_size: int = 50, page_token: str | None = None) -> dict:
        if (type(page_size) is not int or not 1 <= page_size <= 100
                or (page_token is not None and (not isinstance(page_token, str) or len(page_token) > 2048))):
            raise ValueError("Invalid MLflow discovery page size or token")
        try:
            experiments = self._experiments()
            if not experiments:
                raise ValueError("MLflow discovery requires configured experiments")
            runs = self.client.search_runs(sorted(experiments), max_results=page_size, page_token=page_token)
        except MlflowException:
            raise ValueError("MLflow discovery failed or was denied") from None
        output = []
        secrets = read_mlflow_creds()
        for run in runs:
            source = self._source(run.info)
            if source["experiment_id"] not in experiments or run.info.lifecycle_stage != "active":
                raise ValueError("MLflow discovery returned a run outside the configured experiments")
            tags = self._tags(run.data.tags, secrets)
            parent = tags.get("mlflow.parentRunId")
            output.append({"source": source, "run_url": self.config.viewer(source), "status": run.info.status,
                           "parent_run_id": parent if matches(RUN_IDS, parent) else None, "tags": tags})
        return {"schema_version": "researchflow.discovery.v1", "runs": output, "next_page_token": runs.token}

    def _children(self, source: Source) -> list[str]:
        run_id, experiment = source["run_id"], source["experiment_id"]
        children, used_tokens = set(), set()
        token = None
        while True:
            page = self.client.search_runs([experiment], f"tags.`mlflow.parentRunId` = '{run_id}'",
                                           max_results=100, page_token=token)
            for item in page:
                child = self._source(item.info)
                child_id = child["run_id"]
                if child["experiment_id"] != experiment or child_id == run_id or child_id in children:
                    raise ValueError("Inconsistent MLflow child run inventory")
                children.add(child_id)
            if len(children) > MAX_CHILDREN or (page.token and len(children) == MAX_CHILDREN):
                raise ValueError("MLflow child run inventory exceeds 1000 runs")
            if not page.token:
                return sorted(children)
            if not page or page.token in used_tokens:
                raise ValueError("Inconsistent MLflow child run pagination")
            used_tokens.add(page.token)
            token = page.token

    def _list(self, prefix: str) -> tuple[str, dict]:
        pending = [None]
        listed = {}
        seen = set()
        while pending:
            parent = pending.pop()
            query = prefix if parent is None else f"{prefix}/{parent}"
            state, data = self._proxy_get(self.artifact_endpoint, params={"path": query})
            if state != "retained":
                return ("denied" if state == "denied" else "unavailable"), {}
            try:
                inventory = read_json(data)
                entries = inventory.get("files", [])
                if not isinstance(entries, list):
                    raise ValueError
            except (AttributeError, ValueError, RecursionError):
                raise ValueError("Invalid MLflow artifact inventory") from None
            for entry in entries:
                try:
                    name = safe_relative(entry["path"])
                    is_dir = entry["is_dir"]
                    size = entry.get("file_size")
                    if matches(EXPERIMENT_IDS, size):
                        size = int(size)
                    if ("/" in name or type(is_dir) is not bool
                            or (size is not None and (type(size) is not int or size < 0))):
                        raise ValueError
                except (KeyError, TypeError, ValueError):
                    raise ValueError("Invalid MLflow artifact listing entry") from None
                path = name if parent is None else safe_relative(f"{parent}/{name}")
                if path in seen:
                    raise ValueError("Inconsistent artifact listing")
                seen.add(path)
                if len(seen) > MAX_LISTED:
                    raise ValueError("MLflow artifact inventory exceeds configured bounds")
                if is_dir:
                    pending.append(path)
                else:
                    listed[path] = size
        return "retained", listed

    def _download(self, root: str, path: str) -> tuple[str, bytes | None]:
        if not root.startswith("mlflow-artifacts:/") or root.startswith("mlflow-artifacts://"):
            return "unsupported_transport", None
        prefix = safe_relative(root.removeprefix("mlflow-artifacts:/").strip("/"))
        target = self.artifact_endpoint + "/" + quote(f"{prefix}/{path}")
        return self._proxy_get(target)

    def _proxy_get(self, target: str, *, params: dict | None = None) -> tuple[str, bytes | None]:
        token = os.getenv("MLFLOW_TRACKING_TOKEN")
        username, password = read_mlflow_creds()
        auth = (username, password) if username and password else None
        headers = {"Authorization": f"Bearer {token}"} if token and auth is None else {}
        headers["Accept-Encoding"] = "identity"
        try:
            with requests.get(target, params=params, auth=auth, headers=headers, verify=self.ca,
                              allow_redirects=False, stream=True, timeout=(3, 5)) as response:
                if response.status_code != 200:
                    return {401: "denied", 403: "denied", 404: "missing"}.get(
                        response.status_code, "unavailable"), None
                chunks = bytearray()
                deadline = time.monotonic() + 10
                for chunk in response.iter_content(16_384):
                    if len(chunks) + len(chunk) > MAX_BLOB:
                        return "oversized", None
                    if time.monotonic() > deadline:
                        return "unavailable", None
                    chunks.extend(chunk)
                return "retained", bytes(chunks)
        except requests.RequestException:
            return "unavailable", None

    def snapshot(self, run_id: str, store: Store, *, metrics: tuple[MetricRule, ...] | None = None,
                 selected: tuple[str, ...] | None = None, verify_repeat: bool = True) -> Snapshot:
        if not matches(RUN_IDS, run_id):
            raise ValueError("Expected a complete MLflow run ID")
        metrics = self.config.metrics if metrics is None else metrics
        if len(metrics) > MAX_METRICS or len({rule.name for rule in metrics}) != len(metrics):
            raise ValueError("Invalid MLflow metric selection")
        requested = {safe_relative(path) for path in (self.config.artifacts if selected is None else selected)}
        if len(requested) > MAX_SELECTED:
            raise ValueError("Too many selected artifacts")
        try:
            experiments = self._experiments()
            payload = self._read(run_id, store, metrics, requested, experiments)
            # MLflow does not expose a transactional snapshot across these APIs.
            if verify_repeat and canonical_payload(payload) != canonical_payload(
                self._read(run_id, store, metrics, requested, experiments)
            ):
                raise ValueError("MLflow changed while extracting evidence")
        except MlflowException:
            raise ValueError("MLflow read failed or was denied") from None
        return Snapshot.seal(payload, store)

    def _read(self, run_id, store, rules, requested, experiments):
        run = self.client.get_run(run_id)
        if run.info.lifecycle_stage != "active":
            raise ValueError("MLflow run is deleted or unavailable")
        source = self._source(run.info)
        if source["run_id"] != run_id or (experiments and source["experiment_id"] not in experiments):
            raise ValueError("MLflow run is outside its requested source or configured experiments")
        children = self._children(source)
        artifact_root = run.info.artifact_uri or ""
        proxied = (self.config.artifact_transport == "same_origin_proxy"
                   and artifact_root.startswith("mlflow-artifacts:/")
                   and not artifact_root.startswith("mlflow-artifacts://"))
        inventory_state, listed = (self._list(safe_relative(artifact_root.removeprefix("mlflow-artifacts:/").strip("/")))
                                   if proxied else ("unsupported_transport", {}))
        if inventory_state != "retained":
            listed = dict.fromkeys(requested)
        artifacts: list[Artifact] = []
        for path in sorted(requested | listed.keys()):
            size = listed.get(path)
            digest = None
            if path not in listed:
                state = "missing"
            elif path not in requested:
                state = "uncollected"
            elif size is not None and size > MAX_BLOB:
                state = "oversized"
            elif inventory_state != "retained":
                state = inventory_state
            else:
                state, data = self._download(artifact_root, path)
                if data is not None:
                    if size is not None and size != len(data):
                        raise ValueError("Artifact size changed while collecting evidence")
                    digest, size = store.put(data), len(data)
            artifacts.append({"path": path, "state": state, "sha256": digest, "size": size})
        observed = {}
        for rule in rules:
            history = self.client.get_metric_history(run_id, rule.name)
            if len(history) > MAX_METRIC_HISTORY:
                raise ValueError("Metric history exceeds configured bounds")
            observed[rule.name] = rule.extract(history)
        secrets = read_mlflow_creds()
        params = safe_meta(run.data.params, secrets=secrets)
        tags = self._tags(run.data.tags, secrets)
        code = tags.get("mlflow.source.git.commit", "")
        parent = tags.get("mlflow.parentRunId")
        gaps = list(identity_gaps(params).values())
        if parent is not None and (not matches(RUN_IDS, parent) or parent == run_id):
            parent = None
            gaps.append("invalid parent run identity")
        if inventory_state != "retained":
            gaps.append("artifact inventory unavailable on unsupported transport" if not proxied else
                        f"artifact inventory {inventory_state}")
        gaps.extend(f"{path['path']} {path['state']}" for path in artifacts
                    if path["state"] not in {"retained", "uncollected"})
        gaps.extend(f"{name}: {obs['gap']}" for name, obs in observed.items() if obs["gap"])
        if not matches(COMMIT_IDS, code):
            code = None
            gaps.append("missing full code identity")
        inputs = []
        if run.inputs:
            for dataset in run.inputs.dataset_inputs:
                inputs.append({"name": redact(dataset.dataset.name, secrets=secrets),
                               "digest": redact(dataset.dataset.digest, secrets=secrets),
                               "origin_type": dataset.dataset.source_type,
                               "tags": safe_meta({tag.key: tag.value for tag in dataset.tags}, secrets=secrets)})
        return {"schema_version": EVIDENCE_SCHEMA, "source": source, "run_url": self.config.viewer(source),
                "mlflow_client_version": mlflow.__version__, "params": params, "tags": tags,
                "execution_status": run.info.status, "start_ms": run.info.start_time,
                "end_ms": run.info.end_time, "parent_run_id": parent,
                "child_run_ids": children,
                "code": {"sha": code, "authority": "run_assertion" if code else "unknown"},
                "inputs": sorted(inputs, key=canonical_payload), "metrics": observed,
                "artifacts": artifacts, "gaps": sorted(gaps), "complete": not gaps,
                "evidence_state": "recorded" if run.info.status in TERMINAL
                else "provisional", "verification": "unverified"}
