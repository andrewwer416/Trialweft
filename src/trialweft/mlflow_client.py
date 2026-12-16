"""Read-only MLflow REST access to operator-defined endpoints, without the SDK."""

from base64 import b64encode
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from pathlib import Path
import re
import ssl
import sys
from urllib.parse import urlsplit

from researchflow.hashing import SEGMENT, canonical, read_file, read_json, sha
from researchflow.models import RUN_IDS, matches

_PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_EXPERIMENT = re.compile(r"[0-9]{1,32}")
_PRIVATE = re.compile(
    r"token(?!s(?:$|[ _./-])|[ _./-](?:count|rate|length))|secret|passw(?:or)?d|credential|api[_-]?key|authorization|://",
    re.I,
)
_LIMIT = 4 * 1024 * 1024


def _require(ok):
    if not ok:
        raise ValueError("Invalid or out-of-scope MLflow data")


def _timestamp(value):
    if matches(re.compile("[0-9]{1,16}"), value):
        value = int(value)
    _require(type(value) is int and 0 <= value < 2**53)
    return value


def _fields(data, key, limit):
    values = data.get(key, [])
    _require(isinstance(values, list) and len(values) <= limit)
    _require(all(isinstance(v, str) and 0 < len(v) <= 250 and v.isprintable() for v in values))
    _require(len(set(values)) == len(values))
    return tuple(values)


def _profile(path):
    data = read_json(read_file(path, limit=32768))
    _require(isinstance(data, dict) and data.keys() <= {
        "uri", "experiment_ids", "param_keys", "tag_keys", "allow_http", "ca_file", "token_file", "basic_file"})
    uri = data.get("uri")
    _require(isinstance(uri, str) and uri.isascii() and uri.isprintable() and len(uri) <= 2048
             and not any(c in uri for c in " ?#@\\%"))
    parts = urlsplit(uri)
    _require(parts.hostname and parts.scheme in {"https", "http"} and parts.port != 0
             and not parts.netloc.endswith(":") and all(v not in {".", ".."} for v in parts.path.split("/")))
    _require(type(data.get("allow_http", False)) is bool)
    if parts.scheme == "http":
        _require(data.get("allow_http") and not {"ca_file", "basic_file", "token_file"}.intersection(data))
    experiments = _fields(data, "experiment_ids", 128)
    _require("experiment_ids" not in data or experiments)
    _require(all(matches(_EXPERIMENT, item) for item in experiments))

    def sibling(key, size):
        name = data[key]
        _require(matches(SEGMENT, name) and not name.endswith(".json"))
        return read_file(path.parent / name, limit=size).decode("ascii")

    context = None
    if "ca_file" in data:
        context = ssl.create_default_context(cadata=sibling("ca_file", 1024 * 1024))
    header, secrets = None, ()
    if "token_file" in data:
        _require("basic_file" not in data)
        token = sibling("token_file", 4096).rstrip("\r\n")
        _require(token and token.isprintable() and " " not in token)
        header, secrets = "Bearer " + token, (token,)
    elif "basic_file" in data:
        basic = sibling("basic_file", 4096).rstrip("\r\n")
        user, _, password = basic.partition(":")
        _require(user and password and basic.isprintable())
        encoded = b64encode(basic.encode()).decode()
        header, secrets = "Basic " + encoded, (password, encoded)
    return Profile(path.stem, uri.rstrip("/"), experiments, _fields(data, "param_keys", 32),
                   _fields(data, "tag_keys", 32), context, header, secrets)


def profiles(directory: Path | None) -> dict[str, "Profile"]:
    """Reread the trusted directory so additions and rotations need no restart."""
    if directory is None:
        return {}
    result = {}
    root = Path(directory).absolute()
    try:
        if any(p.is_symlink() for p in (root, *root.parents)):
            return {}
        for path in root.iterdir():
            if path.suffix == ".json" and matches(_PROFILE, path.stem):
                try:
                    result[path.stem] = _profile(path)
                except (OSError, ValueError, RecursionError):
                    continue
    except OSError:
        return {}
    return dict(sorted(result.items()))


@dataclass(frozen=True)
class Profile:
    id: str
    uri: str
    experiment_ids: tuple[str, ...]
    _param_keys: tuple = field(repr=False)
    _tag_keys: tuple = field(repr=False)
    _context: ssl.SSLContext | None = field(repr=False)
    _header: str | None = field(repr=False)
    _secrets: tuple = field(repr=False)

    def _request(self, route, body=None):
        # http.client does not follow redirects or consult proxy or auth environment variables.
        parts = urlsplit(self.uri)
        headers = {"Accept": "application/json"}
        if self._header:
            headers["Authorization"] = self._header
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            if parts.scheme == "https":
                conn = HTTPSConnection(parts.hostname, parts.port, timeout=8, context=self._context)
            else:
                conn = HTTPConnection(parts.hostname, parts.port, timeout=8)
            try:
                conn.request("POST" if body is not None else "GET", parts.path + "/api/2.0/mlflow/" + route,
                             None if body is None else canonical(body), headers)
                response = conn.getresponse()
                status = response.status
                if status == 200:
                    raw = response.read(_LIMIT + 1)
            finally:
                conn.close()
        except (OSError, HTTPException, ValueError, OverflowError):
            raise ValueError("MLflow connection failed. Check server access and TLS trust.") from None
        if status != 200:
            raise ValueError(f"MLflow returned HTTP {status}. Check the server profile and access.")
        _require(len(raw) <= _LIMIT)
        try:
            data = read_json(raw)
        except (ValueError, RecursionError):
            raise ValueError("Invalid MLflow JSON response") from None
        _require(isinstance(data, dict))
        return data

    def _token(self, token):
        if token is not None:
            _require(isinstance(token, str) and token.isprintable() and 0 < len(token) <= 2048
                     and not any(s in token for s in self._secrets))
        return token

    def _page(self, key, size, token, **params):
        if token is not None:
            params["page_token"] = self._token(token)
        data = self._request(key + "/search", dict(params, max_results=size))
        entries = data.get(key, [])
        _require(isinstance(entries, list) and len(entries) <= size and all(isinstance(e, dict) for e in entries))
        cursor = data.get("next_page_token")
        next_token = self._token(None if cursor == "" else cursor)
        _require(not next_token or next_token != token)
        return entries, next_token

    def _label(self, value, limit=250):
        _require(isinstance(value, str))
        if (len(value) > limit or not value.isprintable() or _PRIVATE.search(value)
                or any(secret in value for secret in self._secrets)):
            return "[redacted]"
        return value

    def experiments(self, token=None):
        rows, token = self._page("experiments", 50, token)
        items = []
        for row in rows:
            key = row.get("experiment_id")
            _require(matches(_EXPERIMENT, key))
            if row.get("lifecycle_stage") == "active" and (not self.experiment_ids or key in self.experiment_ids):
                items.append({"id": key, "name": self._label(row.get("name", key))})
        return {"items": items, "next": token}

    def _scope(self, experiment_id):
        _require(matches(_EXPERIMENT, experiment_id)
                 and (not self.experiment_ids or experiment_id in self.experiment_ids))

    def _summary(self, run, experiment_id):
        _require(isinstance(run, dict) and isinstance(run.get("info"), dict))
        info = run["info"]
        key, status = info.get("run_id"), info.get("status")
        _require(matches(RUN_IDS, key) and info.get("experiment_id") == experiment_id
                 and info.get("lifecycle_stage") == "active"
                 and status in ("SCHEDULED", "RUNNING", "FINISHED", "FAILED", "KILLED"))
        return {"id": key, "name": self._label(info.get("run_name") or key), "status": status,
                "start_ms": _timestamp(info["start_time"]) if "start_time" in info else None}

    def runs(self, experiment_id, token=None):
        self._scope(experiment_id)
        rows, token = self._page("runs", 10, token, experiment_ids=[experiment_id])
        return {"items": [self._summary(row, experiment_id) for row in rows], "next": token}

    def _values(self, rows, allowed=None):
        _require(isinstance(rows, list))
        values = {}
        for row in rows:
            _require(isinstance(row, dict) and isinstance(row.get("key"), str))
            key, value = row["key"], row.get("value")
            if (allowed is not None and key not in allowed) or self._label(key) == "[redacted]":
                continue
            _require(key and key not in values and len(values) < 512)
            if allowed is None:
                if value in ("NaN", "Infinity", "-Infinity"):
                    continue
                _require(type(value) in (int, float) and abs(value) <= sys.float_info.max)
                values[key] = value
            else:
                values[key] = self._label(value, 1024)
        return values

    def snapshot(self, experiment_id, run_id):
        self._scope(experiment_id)
        _require(matches(RUN_IDS, run_id))
        run = self._request("runs/get?run_id=" + run_id).get("run")
        summary = self._summary(run, experiment_id)
        _require(summary["id"] == run_id and summary["status"] == "FINISHED")
        end = _timestamp(run["info"].get("end_time"))
        _require(summary["start_ms"] is not None and end >= summary["start_ms"])
        data = run.get("data", {})
        _require(isinstance(data, dict))
        return {"schema_version": "trialweft.mlflow-history.v1",
                "source": {"id": self.id, "experiment_id": experiment_id, "run_id": run_id,
                           "endpoint_sha256": sha(self.uri.encode())},
                "name": summary["name"], "status": "FINISHED", "start_ms": summary["start_ms"], "end_ms": end,
                "metrics": self._values(data.get("metrics", [])),
                "params": self._values(data.get("params", []), self._param_keys),
                "tags": self._values(data.get("tags", []), self._tag_keys)}
