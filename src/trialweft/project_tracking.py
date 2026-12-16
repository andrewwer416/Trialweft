"""Private project bindings and immutable historical observations from MLflow."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, TemporaryDirectory

from researchflow.hashing import DIGEST, MAX_BLOB, canonical, read_file, read_json, sha
from researchflow.models import RUN_IDS, matches

from .mlflow_client import profiles
from .project import Project

_SETTINGS = "trialweft.project-mlflow.v1"
_HISTORY = "trialweft.mlflow-history.v1"
_DATASET = "mlflow-history"
_PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_EXPERIMENT = re.compile(r"[0-9]{1,32}")
_FIELDS = {
    "settings": set(), "experiments": {"id", "token"}, "save": {"id", "experiments"},
    "remove": {"id"}, "runs": {"id", "experiment", "token"},
    "import": {"id", "experiment", "runs"}, "sync": {"id", "experiment", "token", "page"},
}


def _ids(values, pattern, limit):
    if (not isinstance(values, list) or not 1 <= len(values) <= limit
            or not all(matches(pattern, v) for v in values) or len(set(values)) != len(values)):
        raise ValueError(f"Select 1–{limit} distinct valid IDs")
    return values


def _endpoint(profile):
    return sha(profile.uri.rstrip("/").encode())


@contextmanager
def _locked(project):
    # Share the project lock with CLI imports. Network calls happen outside it.
    descriptor = os.open(project.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _load(path):
    if path.parent.is_symlink():
        raise ValueError("Unsafe project connection directory")
    try:
        doc = read_json(read_file(path))
    except FileNotFoundError:
        return {}
    if (not isinstance(doc, dict) or doc.get("schema_version") != _SETTINGS
            or not isinstance(doc.get("connections"), dict)):
        raise ValueError("Invalid MLflow project settings")
    for key, item in doc["connections"].items():
        if (not matches(_PROFILE, key) or not isinstance(item, dict)
                or not matches(DIGEST, item.get("endpoint_sha256"))):
            raise ValueError("Invalid MLflow project binding")
        _ids(item.get("experiments"), _EXPERIMENT, 32)
    return doc["connections"]


def _save(path, connections):
    data = canonical({"schema_version": _SETTINGS, "connections": connections})
    if len(data) > MAX_BLOB:
        raise ValueError("Project connections exceed the 1 MiB settings limit")
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temp.unlink(missing_ok=True)


def _available(profile, binding):
    return bool(profile and binding and _endpoint(profile) == binding["endpoint_sha256"]
                and (not profile.experiment_ids or set(binding["experiments"]) <= set(profile.experiment_ids)))


def _settings(approved, connections):
    return {"profiles": [{"id": key, "uri": item.uri} for key, item in sorted(approved.items())],
            "connections": [{"id": key, "experiments": item["experiments"],
                             "available": _available(approved.get(key), item)}
                            for key, item in sorted(connections.items())]}


def _validate_selection(profile, experiments):
    remaining = set(experiments)
    token = None
    for _ in range(10):
        page = profile.experiments(token)
        remaining.difference_update(row["id"] for row in page["items"])
        if not remaining:
            return
        token = page["next"]
        if not token:
            break
    raise ValueError("Select accessible experiments from the first 500 results")


def _require_selected(profile, experiment, binding):
    if (not matches(_EXPERIMENT, experiment) or not _available(profile, binding)
            or experiment not in binding["experiments"]):
        raise ValueError("Select a saved experiment from an available project connection")


def _history(project):
    history = {}
    for row in project.datasets.list(_DATASET):
        metadata = row["metadata"]
        if metadata.get("schema_version") != _HISTORY:
            continue
        source = metadata.get("source")
        if (not isinstance(source, dict) or not matches(_PROFILE, source.get("id"))
                or not matches(DIGEST, source.get("endpoint_sha256"))
                or not matches(RUN_IDS, source.get("run_id"))
                or not matches(_EXPERIMENT, source.get("experiment_id"))
                or not matches(DIGEST, metadata.get("snapshot_sha256"))
                or metadata.get("status") != "historical_unverified"):
            raise ValueError("Invalid MLflow history record")
        key = source["endpoint_sha256"], source["run_id"]
        if key in history:
            raise ValueError("Conflicting MLflow history for the same source run")
        history[key] = row
    return history


def _record(project, snapshots, result):
    """Preserve the first version per endpoint/run, also across alias changes and handoffs."""
    history = _history(project)
    with TemporaryDirectory(dir=project.path) as scratch:
        path = Path(scratch) / "snapshot.json"
        for snapshot in snapshots:
            source = snapshot["source"]
            previous = history.get((source["endpoint_sha256"], source["run_id"]))
            if previous:
                prior = previous["metadata"]
                # A new local alias does not represent a new upstream measurement.
                adjusted = {**snapshot, "source": {**source, "id": prior["source"]["id"]}}
                files = project.datasets.get(previous["id"])["files"]
                if (len(files) != 1 or files[0]["path"] != "snapshot.json"
                        or files[0]["sha256"] != prior["snapshot_sha256"]):
                    raise ValueError("Invalid MLflow history snapshot")
                project.datasets.verify(previous["id"])
                match = prior["snapshot_sha256"] == sha(canonical(adjusted))
                result["reused" if match else "changed"] += 1
                continue
            data = canonical(snapshot)
            path.write_bytes(data)
            metadata = {key: snapshot[key] for key in ("schema_version", "source", "name", "start_ms", "end_ms", "metrics")}
            metadata.update(status="historical_unverified", snapshot_sha256=sha(data))
            project.datasets.save(_DATASET, path, metadata=metadata,
                                  message=f"Unverified MLflow history · {source['id']} · {source['run_id']}")
            result["imported"] += 1
    return result


class ProjectTracking:
    def __init__(self, root: Path, profiles_dir: Path | None):
        self.root = root.resolve()
        self.profiles_dir = profiles_dir

    def dispatch(self, project: Project, action: str, data: dict) -> dict:
        if (project.path.parent != self.root or not matches(RUN_IDS, project.path.name)
                or project.path.is_symlink() or project.root.is_symlink()):
            raise ValueError("Select a workspace project to configure MLflow")
        if (not isinstance(action, str) or action not in _FIELDS or not isinstance(data, dict)
                or set(data) - _FIELDS[action]):
            raise ValueError("Invalid MLflow request")
        token = data.get("token")
        if token is not None and (not isinstance(token, str) or not 1 <= len(token) <= 2048):
            raise ValueError("Invalid MLflow page token")

        path = self.root / ".connections" / (project.path.name + ".json")
        approved = profiles(self.profiles_dir)
        if action == "settings":
            return _settings(approved, _load(path))
        key = data.get("id")
        if not matches(_PROFILE, key) or (action != "remove" and key not in approved):
            raise ValueError("Choose a server profile approved for this workspace")
        if action in {"save", "remove"}:
            if action == "save":
                experiments = _ids(data.get("experiments"), _EXPERIMENT, 32)
                _validate_selection(approved[key], experiments)
            with _locked(project):
                connections = _load(path)
                if action == "remove":
                    connections.pop(key, None)
                else:
                    endpoint = _endpoint(approved[key])
                    if key in connections and endpoint != connections[key]["endpoint_sha256"]:
                        raise ValueError("Endpoint changed. Remove the old connection before saving again")
                    connections[key] = {"endpoint_sha256": endpoint, "experiments": experiments}
                _save(path, connections)
            return _settings(approved, connections)

        profile = approved[key]
        if action == "experiments":
            return profile.experiments(token)
        experiment = data.get("experiment")
        _require_selected(profile, experiment, _load(path).get(key))
        if action == "runs":
            return profile.runs(experiment, token)

        result = {"imported": 0, "reused": 0, "changed": 0, "skipped": 0, "next": None}
        if action == "sync":
            page = profile.runs(experiment, token)
            if "page" in data and data["page"] != [run["id"] for run in page["items"]]:
                raise ValueError("The runs on this page changed. Browse runs again before syncing.")
            result["next"] = page["next"]
            runs = [run["id"] for run in page["items"] if run["status"] == "FINISHED"]
            result["skipped"] = len(page["items"]) - len(runs)
            if not runs:
                return result
        else:
            runs = data.get("runs")
        snapshots = []
        for run in _ids(runs, RUN_IDS, 10):
            item = profile.snapshot(experiment, run)
            if (item.get("schema_version") != _HISTORY or item.get("status") != "FINISHED"
                    or item.get("source") != {"id": key, "experiment_id": experiment, "run_id": run,
                                              "endpoint_sha256": _endpoint(profile)}):
                raise ValueError("MLflow returned an unexpected run identity or status")
            snapshots.append(item)
        with _locked(project):
            _require_selected(profile, experiment, _load(path).get(key))
            return _record(project, snapshots, result)
