"""Read-only project, version and artifact views for the local ResearchFlow hub."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from ai_scientist.utils.privacy import redact_sensitive_text
from mlflow.exceptions import MlflowException

from .adapters.mlflow import Tracking, TrackingConfig, public_url, redact, safe_meta
from .adapters.xscientist import MARKER, native_cli, open_backend, read_native_bytes
from .git import local_objects
from .graph_labels import graph_labels
from .hub_ui import readable_graph
from .historical import read_history
from .hashing import MAX_BLOB, read_file, read_json, safe_relative
from .mcp_config import Config, Project, load_projects
from .models import COMMIT_IDS, EXPERIMENT_IDS, RUN_IDS, Snapshot, matches
from .project_map import ProjectMap
from .retrieval import GIT_FILE_MODES, _object_id, _tree, read_checkpoint_objects

OVERVIEW_READERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="overview")
MAX_CONFIGS = 128
RUN_PAGE_SIZE = 100
HISTORY_LIMIT = 50
MAX_CODE_FILES = 300
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _directories(root: Path) -> list[Path]:
    try:
        return [path for path in sorted(root.iterdir()) if not path.name.startswith(".")
                and not path.is_symlink() and path.is_dir()]
    except OSError:
        return []


def _text(value: object, limit: int = 240) -> str:
    if not isinstance(value, str):
        return ""
    text = redact(" ".join(value.split()))
    return redact_sensitive_text(text)[:limit]


def _scientific_text(value: object) -> str:
    return redact_sensitive_text(redact(value)).strip() if isinstance(value, str) else ""


def _scientific_entry(record: dict) -> dict:
    payload = record["payload"]
    statement = next((value for field in ("statement", "text", "question", "description", "summary", "title")
                      if (value := _scientific_text(payload.get(field)))), "")
    return {"id": record["object_id"], "statement": statement, "state": record["state"]}


def _narrative_views(path: Path, ref: str) -> list[dict]:
    """Only display checked draft fields. Keep prompts and private model settings out of hub views."""
    from .narratives import read_narratives

    views = []
    for record in read_narratives(path, ref):
        generator = record["generator"]
        draft = record["draft"]
        fields = ("motivation", "intervention", "observations", "interpretation", "assessment",
                  "limitations", "next_steps")
        views.append({
            **{key: record[key] for key in ("object_id", "ref", "plan_ids", "references", "outcome", "counts")},
            "previous_id": record.get("previous_id"),
            "summary": _scientific_text(record["summary"]),
            "origin": "AI-generated" if generator["mode"] == "llm" else "Template-generated",
            "model": _text(generator.get("model")),
            "draft": {key: _scientific_text(draft[key]) for key in fields},
            "citations": draft["citations"],
        })
    return views


def _date(milliseconds: int | None) -> str | None:
    if type(milliseconds) is not int:
        return None
    try:
        return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        return None


def _code_path(path: str) -> str:
    if (not path or len(path) > 400 or "\\" in path or not path.isprintable()
            or any(part.casefold() in {"", ".", "..", ".git"} for part in path.split("/"))):
        raise ValueError("Select a tracked Git file by its relative path.")
    return path


@dataclass(frozen=True)
class Entry:
    project: Project
    tracking: TrackingConfig | None
    title: str
    gitlab_url: str | None
    gitlab_code_shas: tuple[str, ...]

    def summary(self) -> dict:
        tracking_url = None
        if self.tracking:
            tracking_url = self.tracking.uri.rstrip("/") + "/"
            if len(self.tracking.experiment_ids) == 1 and not self.tracking.experiment_names:
                tracking_url += f"#/experiments/{self.tracking.experiment_ids[0]}"
        return {"id": self.project.project_id, "title": self.title, "description": self.project.project_id,
                "gitlab_url": self.gitlab_url, "gitlab_code_shas": list(self.gitlab_code_shas), "tracking_url": tracking_url}


class Catalog:
    def __init__(self, workspace: Path, demo_dir: Path):
        self.workspace = workspace.resolve(strict=True)
        self.demo_dir = demo_dir.resolve()

    def _configs(self) -> list[Path]:
        configs = [self.demo_dir.parent / "workspace" / "mcp.json", self.workspace / "mcp.json"]
        for directory in _directories(self.workspace):
            configs.extend(folder / "mcp.json" for folder in [directory, *_directories(directory)]
                           if (folder / "mcp.json").is_file())
        return list(dict.fromkeys(configs))[:MAX_CONFIGS]

    def _demo_project(self) -> tuple[str | None, str | None, tuple[str, ...]]:
        try:
            demo = read_json(read_file(self.demo_dir / "demo.json"))
            link = demo.get("gitlab_project_url")
            if link and public_url(link) == link and urlsplit(link).hostname in LOOPBACK:
                receipt = read_json(read_file(self.demo_dir.parent / "gitlab-project.json"))
                if receipt.get("url") == link:
                    hosted = tuple(sha for sha in (receipt.get("baseline_commit"), receipt.get("verified_main_commit"))
                                   if matches(COMMIT_IDS, sha))
                    return demo.get("project_id"), link, hosted
        except (OSError, AttributeError, TypeError, ValueError):
            pass
        return None, None, ()

    def _discover(self) -> tuple[dict[str, Entry], set[str]]:
        entries, ambiguous = {}, set()
        demo_id, demo_gitlab, hosted = self._demo_project()
        for path in self._configs():
            try:
                if path.resolve() != path or path.stat().st_mode & 0o022:
                    continue
                raw = read_file(path)
                definition = Config.model_validate(read_json(raw))
                profile = "read-only" if "read-only" in definition.profiles else next(iter(definition.profiles))
                projects = load_projects(path, profile)
            except (OSError, ValueError):
                continue
            for key, project in projects.items():
                if project.root != self.workspace and not project.root.is_relative_to(self.workspace):
                    continue
                tracking = TrackingConfig.from_bytes(project.tracking_bytes) if project.tracking_bytes else None
                folder = path.parent.name
                title = "Orbital telemetry" if key == demo_id else _text(folder.replace("-", " ").capitalize())
                if key in entries and entries[key].project != project:
                    ambiguous.add(key)
                entries.setdefault(key, Entry(project, tracking, title or key, demo_gitlab if key == demo_id else None,
                                               hosted if key == demo_id else ()))
        return {k: v for k, v in entries.items() if k not in ambiguous}, ambiguous

    def _directory(self):
        entries, ambiguous = self._discover()
        warnings = []
        if ambiguous:
            warnings.append("Some registrations share an ID. Give each workspace a unique ID to make it accessible.")
        try:
            groups = ProjectMap.load(self.workspace).projects
            if groups.keys() & (entries.keys() | ambiguous):
                raise ValueError("Project ID already registered.")
        except (OSError, ValueError, RecursionError):
            warnings.append("Check researchflow.projects.json and its permissions. Showing individual registrations.")
            groups = {}
        return entries, groups, warnings

    @staticmethod
    def _group_summary(key, group):
        return {"id": key, "title": _text(group.title), "description": _text(group.goals[0], 1200),
                "goals": [_text(goal, 1200) for goal in group.goals], "goal_source": _text(group.goal_source, 1200),
                "members": {member: _text(row.title) for member, row in group.trajectories.items()}}

    def index(self) -> tuple[list[dict], list[str]]:
        entries, groups, warnings = self._directory()
        cards = [self._group_summary(key, group) for key, group in groups.items()]
        members = {key for card in cards for key in card["members"]}
        for card in cards:
            if len(card["members"]) == 1 and (entry := entries.get(next(iter(card["members"])))):
                card.update(tracking_url=entry.summary()["tracking_url"], gitlab_url=entry.gitlab_url)
        cards.extend(entry.summary() for key, entry in entries.items() if key not in members)
        return sorted(cards, key=lambda card: (card["title"].casefold(), card["id"])), warnings

    def projects(self) -> list[dict]:
        return self.index()[0]

    def _entries(self) -> dict[str, Entry]:
        return self._discover()[0]

    def _entry(self, project_id: str) -> Entry:
        return self._entries()[project_id]

    def context(self, project_id: str) -> dict:
        """Resolve navigation by declared membership only. No registration grants new access."""
        entries, groups, _ = self._directory()
        for key, group in groups.items():
            if project_id == key or project_id in group.trajectories:
                result = self._group_summary(key, group)
                if project_id == key:
                    result["trajectories"] = self._overview(group, entries)
                else:
                    result["parent"] = group.trajectories[project_id].parent
                    result["children"] = [k for k, item in group.trajectories.items() if item.parent == project_id]
                return result
        return {}

    def _overview(self, group, entries):
        def inspect(key):
            item = group.trajectories[key]
            row = {"id": key, "title": _text(item.title), "parent": item.parent}
            entry = entries.get(key)
            if entry is None:
                return {**row, "warning": "Registration unavailable."}
            row.update(entry.summary(), title=_text(item.title), registered=True)
            try:
                path, exact = self._native_ref(entry, None)
                row["ref"] = exact["commit"]
                science, _, _ = self._science_at(path, row["ref"])
                row.update(science)
            except (KeyError, ValueError, OSError):
                row["warning"] = ("Questions and hypotheses unavailable at this checkpoint." if "ref" in row
                                  else "The research checkpoint could not be read.")
            if "ref" in row:
                try:
                    if drafts := _narrative_views(path, row["ref"]):
                        row["narrative"] = drafts[0]
                except (KeyError, ValueError, OSError):
                    row["narrative_warning"] = "Experiment narratives unavailable at this checkpoint."
                try:
                    row["history"] = [r for r in read_history(entry.project, row["ref"]) if r["current"]]
                except (KeyError, TypeError, ValueError, OSError):
                    row["narrative_warning"] = "Retrospective annotations unavailable."
            if entry.project.layout.code_repo:
                try:
                    head = local_objects(self._code_repo(entry), "rev-parse", "--verify", "HEAD^{commit}",
                                         limit=100).decode("ascii").strip()
                    if matches(COMMIT_IDS, head):
                        row["code_head"] = head
                except (OSError, ValueError):
                    row["code_warning"] = "Code head unavailable."
            return row

        rows = {row["id"]: row for row in OVERVIEW_READERS.map(inspect, group.trajectories)}
        for key, row in rows.items():
            parent_head = rows.get(row["parent"], {}).get("code_head")
            head = row.get("code_head")
            if head and parent_head:
                if parent_head == head:
                    row["code_relation"] = "Same code as parent"
                else:
                    try:
                        local_objects(self._code_repo(entries[key]), "merge-base", "--is-ancestor", parent_head,
                                      head, limit=100)
                        row["code_relation"] = "Extends parent code"
                    except (ValueError, OSError):
                        pass  # Independent or incomplete history is not proof of a relationship.
        return list(rows.values())

    @staticmethod
    def _native_ref(entry: Entry, ref: str | None) -> tuple[Path, dict]:
        path = entry.project.worktree()
        if ref is None:
            ref = local_objects(path, "rev-parse", "--verify", "HEAD^{commit}", limit=100).decode("ascii").strip()
        if not matches(COMMIT_IDS, ref):
            raise ValueError("Select an exact research commit.")
        try:
            kind = local_objects(path, "cat-file", "-t", ref, limit=20)
        except ValueError:
            raise KeyError(ref) from None
        if kind != b"commit\n":
            raise KeyError(ref)
        exact = native_cli("show", ref, "--repo", str(path), local_objects_only=True)
        if exact.get("commit") != ref or exact.get("checkpoint_hash_valid") is not True:
            raise KeyError(ref)
        return path, exact

    @staticmethod
    def _tracking(entry: Entry) -> tuple[Tracking, set[str]]:
        config = entry.tracking
        if config is None or urlsplit(config.uri).hostname not in LOOPBACK:
            raise ValueError("Run inspection requires a configured loopback MLflow service.")
        tracking = Tracking.from_config(config)
        experiments = tracking._experiments()
        if not experiments:
            raise ValueError("Run inspection requires explicit experiment scope.")
        return tracking, experiments

    @staticmethod
    def _summary(tracking: Tracking, run) -> dict:
        source = tracking._source(run.info)
        code = run.data.tags.get("mlflow.source.git.commit")
        return {"id": source["run_id"], "experiment_id": source["experiment_id"],
                "name": _text(run.info.run_name) or source["run_id"][:12],
                "status": _text(run.info.status, 35), "code_sha": code if matches(COMMIT_IDS, code) else None,
                "started_at": _date(run.info.start_time), "tracking_url": tracking.config.viewer(source)}

    def _runs(self, entry: Entry, token: str | None) -> tuple[list[dict], str | None]:
        if token is not None and (not isinstance(token, str) or len(token) > 2048):
            raise ValueError("The MLflow page token exceeds its size limit.")
        tracking, experiments = self._tracking(entry)
        runs = tracking.client.search_runs(sorted(experiments), max_results=RUN_PAGE_SIZE, page_token=token)
        visible = [self._summary(tracking, run) for run in runs
                   if run.info.experiment_id in experiments and run.info.lifecycle_stage == "active"]
        next_token = runs.token.decode("utf-8") if isinstance(runs.token, bytes) else runs.token
        return visible, next_token

    def science(self, entry: Entry, ref: str | None = None) -> dict:
        """Read scientific objects and native attempt counts at one exact checkpoint."""
        path, exact = self._native_ref(entry, ref)
        science, _, _ = self._science_at(path, exact["commit"])
        return science

    @staticmethod
    def _science_at(path: Path, ref: str) -> tuple[dict, dict | None, dict[str, set[str]]]:
        objects = read_checkpoint_objects(path, ref, ("question", "hypothesis"))
        try:
            attempts = read_checkpoint_objects(path, ref, ("experiment_attempt",))
        except (ValueError, OSError):
            # Preserve valid statements when the attempt inventory cannot be fully verified.
            attempts = None
        hypotheses = {identifier for identifier, obj in objects.items() if obj["kind"] == "hypothesis"}
        questions = [_scientific_entry(obj) for obj in objects.values() if obj["kind"] == "question"]
        links = {}
        counts = Counter()
        for identifier, attempt in (attempts or {}).items():
            linked = {edge["target"] for edge in attempt["relations"]
                      if edge["type"] == "depends_on" and edge["target"] in hypotheses}
            target = attempt["payload"].get("hypothesis_id")
            if isinstance(target, str) and target in hypotheses:
                linked.add(target)
            links[identifier] = linked
            counts.update(linked)
        items = []
        for identifier in sorted(hypotheses):
            obj = objects[identifier]
            entry = {**_scientific_entry(obj), "attempt_count": counts[identifier] if attempts is not None else None}
            for field in ("rationale", "falsifier"):
                if value := _scientific_text(obj["payload"].get(field)):
                    entry[field] = value
            items.append(entry)
        return {"ref": ref, "questions": questions, "hypotheses": items}, attempts, links

    @staticmethod
    def _lineage(path: Path, ref: str, alias: str, *, attempts: dict | None = None,
                 hypothesis_links: dict[str, set[str]] | None = None) -> dict:
        if attempts is None:
            attempts = read_checkpoint_objects(path, ref, ("experiment_attempt",))
        hypothesis_links = hypothesis_links or {}
        evidence = read_checkpoint_objects(path, ref, ("evidence",))
        lineage, by_attempt = {}, {}
        for attempt_id, obj in attempts.items():
            source = obj["payload"].get("source")
            if (not isinstance(source, dict) or source.get("tracking_instance_id") != alias
                    or not matches(RUN_IDS, source.get("run_id")) or not matches(EXPERIMENT_IDS, source.get("experiment_id"))):
                continue
            key = source["experiment_id"], source["run_id"]
            record = lineage.setdefault(key, {"attempt_ids": [], "evidence_ids": [], "snapshots": [],
                                              "hypothesis_ids": [], "attempt_codes": []})
            record["attempt_ids"].append(attempt_id)
            code = obj["payload"].get("code")
            if isinstance(code, dict) and matches(COMMIT_IDS, code.get("sha")):
                record["attempt_codes"].append((attempt_id, code["sha"]))
            record["hypothesis_ids"].extend(hypothesis_links.get(attempt_id, ()))
            by_attempt[attempt_id] = record
        for identifier, obj in evidence.items():
            result = obj["payload"].get("result")
            marker = MARKER.fullmatch(result) if isinstance(result, str) else None
            if obj["actor"]["authority"] != "recorder" or marker is None:
                continue
            for edge in obj["relations"]:
                if edge["type"] == "derived_from" and (record := by_attempt.get(edge["target"])):
                    record["evidence_ids"].append(identifier)
                    record["snapshots"].append(marker[1])
        return {key: {name: sorted(set(items)) for name, items in data.items()} for key, data in lineage.items()}

    @staticmethod
    def _binding(lineage: dict, summary: dict) -> dict:
        return lineage.get((summary["experiment_id"], summary["id"]),
                           {"attempt_ids": [], "evidence_ids": [], "snapshots": [], "hypothesis_ids": [], "attempt_codes": []})

    def project(self, project_id: str, *, ref: str | None = None, run_page: str | None = None) -> dict:
        entry = self._entry(project_id)
        path, exact = self._native_ref(entry, ref)
        native = open_backend(path)
        branches = [{"name": item["name"], "ref": item["commit"]} for item in native.branches()[:100]
                    if matches(COMMIT_IDS, item.get("commit"))]
        history = native.log(ref=exact["commit"], limit=HISTORY_LIMIT)
        checkpoints = [{"ref": row["commit"], "subject": _text(row["subject"]),
                        "checkpoint_id": (exact["checkpoint"]["checkpoint_id"] if row["commit"] == exact["commit"]
                                          else row.get("trailers", {}).get("Research-Checkpoint-Id")),
                        "stage": exact["checkpoint"]["stage"] if row["commit"] == exact["commit"] else None}
                       for row in history]
        warnings = []
        science = {"ref": exact["commit"], "questions": [], "hypotheses": []}
        attempts, hypothesis_links = None, None
        try:
            science, attempts, hypothesis_links = self._science_at(path, exact["commit"])
            if attempts is None:
                warnings.append("Attempt counts could not be verified at this checkpoint.")
        except (OSError, ValueError):
            science["science_unavailable"] = True
            warnings.append("Questions, hypotheses and attempt counts could not be verified at this checkpoint.")
        try:
            science["narratives"] = _narrative_views(path, exact["commit"])
        except (KeyError, ValueError, OSError):
            warnings.append("Experiment narratives unavailable at this checkpoint.")
        try:
            science["history"] = read_history(entry.project, exact["commit"])
        except (KeyError, TypeError, ValueError, OSError):
            warnings.append("Retrospective annotations unavailable.")
        try:
            runs, next_run_page = self._runs(entry, run_page) if entry.tracking else ([], None)
        except (MlflowException, OSError, ValueError):
            warnings.append("MLflow runs are unavailable for this project.")
            runs, next_run_page = [], None
        if runs:
            try:
                lineage = self._lineage(path, exact["commit"], entry.tracking.alias,
                                        attempts=attempts, hypothesis_links=hypothesis_links)
                for run in runs:
                    binding = self._binding(lineage, run)
                    run.update(attempt_ids=binding["attempt_ids"], evidence_ids=binding["evidence_ids"],
                               hypothesis_ids=binding["hypothesis_ids"])
            except (OSError, ValueError):
                science["links_unavailable"] = True
                warnings.append("Some runs could not be matched to native evidence at this checkpoint.")
        try:
            commits = self._commits(entry)
        except (OSError, ValueError):
            warnings.append("Code history is unavailable for this project.")
            commits = []
        return {**entry.summary(), **science, "branches": branches, "checkpoints": checkpoints,
                "runs": runs, "next_run_page": next_run_page, "warnings": warnings, "code_commits": commits}

    def _scoped_run(self, entry: Entry, run_id: str):
        if not matches(RUN_IDS, run_id):
            raise KeyError(run_id)
        try:
            tracking, experiments = self._tracking(entry)
            run = tracking.client.get_run(run_id)
        except MlflowException:
            raise KeyError(run_id) from None
        if (run.info.run_id != run_id or run.info.experiment_id not in experiments or run.info.lifecycle_stage != "active"):
            raise KeyError(run_id)
        return tracking, run

    @staticmethod
    def _artifact_prefix(tracking: Tracking, run) -> str:
        root = run.info.artifact_uri or ""
        prefix = f"{run.info.experiment_id}/{run.info.run_id}/artifacts"
        if tracking.config.artifact_transport != "same_origin_proxy" or root.rstrip("/") != f"mlflow-artifacts:/{prefix}":
            raise ValueError("The configured run uses an external or unsupported artifact store.")
        return prefix

    def run(self, project_id: str, run_id: str, *, ref: str | None = None) -> dict:
        entry = self._entry(project_id)
        tracking, run = self._scoped_run(entry, run_id)
        summary = self._summary(tracking, run)
        warnings = []
        inventory = {}
        research = {"research_ref": None, "attempt_ids": [], "evidence_ids": [], "retained_artifacts": [],
                    "hypotheses": [], "hypothesis_ids": []}
        try:
            repo, exact = self._native_ref(entry, ref)
            checkpoint = exact["commit"]
            research["research_ref"] = checkpoint
            science, attempts, hypothesis_links = {"hypotheses": []}, None, None
            try:
                science, attempts, hypothesis_links = self._science_at(repo, checkpoint)
            except (OSError, ValueError):
                research["science_unavailable"] = True
                warnings.append("The linked hypotheses could not be verified at this checkpoint.")
            binding = self._binding(self._lineage(repo, checkpoint, tracking.alias,
                                                 attempts=attempts, hypothesis_links=hypothesis_links), summary)
            hypothesis_ids = set(binding["hypothesis_ids"])
            research.update(attempt_ids=binding["attempt_ids"], evidence_ids=binding["evidence_ids"],
                            attempt_codes=binding["attempt_codes"],
                            hypothesis_ids=binding["hypothesis_ids"],
                            hypotheses=[row for row in science["hypotheses"] if row["id"] in hypothesis_ids])
            for snapshot_id in binding["snapshots"]:
                for item in self._retained_snapshot(repo, checkpoint, snapshot_id, summary, tracking.alias):
                    research["retained_artifacts"].append({"path": item["path"], "size": item["size"],
                         "sha256": item["sha256"], "snapshot_id": snapshot_id})
        except (OSError, ValueError):
            if not research.get("attempt_ids"):
                research["science_unavailable"] = True
                research["links_unavailable"] = True
            warnings.append("Some checkpoint-bound evidence could not be resolved for this run.")
        try:
            prefix = self._artifact_prefix(tracking, run)
            state, inventory = tracking._list(prefix)
            if state != "retained":
                raise ValueError("The run's artifact store is unavailable.")
        except (OSError, ValueError):
            warnings.append("Open this run in MLflow to inspect its artifact store.")
        values = safe_meta(run.data.params)
        params = {_text(key, 100): _text(value, 500) for key, value in sorted(values.items())[:100]}
        metrics = {_text(key, 100): value for key, value in sorted(run.data.metrics.items())[:100] if math.isfinite(value)}
        return {**summary, **research, "project_title": entry.title,
                "gitlab_url": entry.gitlab_url, "gitlab_code_shas": list(entry.gitlab_code_shas),
                "metrics": metrics, "parameters": params, "warnings": warnings,
                "artifacts": [{"path": path, "size": size, "downloadable": size is None or size <= MAX_BLOB}
                              for path, size in sorted(inventory.items())]}

    def artifact(self, project_id: str, run_id: str, path: str) -> tuple[bytes, str]:
        path = safe_relative(path)
        tracking, run = self._scoped_run(self._entry(project_id), run_id)
        prefix = self._artifact_prefix(tracking, run)
        state, inventory = tracking._list(prefix)
        if state != "retained" or path not in inventory:
            raise KeyError(path)
        size = inventory[path]
        if size is not None and size > MAX_BLOB:
            raise ValueError("Open this artifact in MLflow for downloads over 1 MiB.")
        state, data = tracking._download(run.info.artifact_uri, path)
        if state != "retained" or data is None or (size is not None and len(data) != size):
            raise ValueError("The artifact could not be read within the download limits.")
        return data, "application/octet-stream"

    @staticmethod
    def _retained_snapshot(repo: Path, ref: str, snapshot_id: str, summary: dict, alias: str) -> list[dict]:
        data = read_native_bytes(repo, f"researchflow/{snapshot_id}/{snapshot_id}", digest=snapshot_id, commit=ref)
        payload = Snapshot(data).payload
        expected = {"tracking_instance_id": alias, "experiment_id": summary["experiment_id"], "run_id": summary["id"]}
        if payload["source"] != expected:
            raise ValueError("The retained snapshot belongs to another run.")
        return [item for item in payload["artifacts"] if item["state"] == "retained"]

    def retained_artifact(self, project_id: str, run_id: str, ref: str, snapshot_id: str, path: str) -> tuple[bytes, str]:
        entry = self._entry(project_id)
        path = safe_relative(path)
        config = entry.tracking
        if config is None or not matches(RUN_IDS, run_id):
            raise KeyError(run_id)
        repo, exact = self._native_ref(entry, ref)
        checkpoint = exact["commit"]
        lineage = self._lineage(repo, checkpoint, config.alias)
        experiments = [experiment for (experiment, source_run), record in lineage.items()
                       if source_run == run_id and snapshot_id in record["snapshots"]
                       and (not config.experiment_ids or config.experiment_names or experiment in config.experiment_ids)]
        if len(experiments) != 1:
            raise KeyError(snapshot_id)
        selected = self._retained_snapshot(repo, checkpoint, snapshot_id,
                                           {"experiment_id": experiments[0], "id": run_id}, config.alias)
        item = next((item for item in selected if item["path"] == path), None)
        if item is None:
            raise KeyError(path)
        digest = item["sha256"]
        return read_native_bytes(repo, f"researchflow/{snapshot_id}/{digest}", digest=digest,
                                 commit=checkpoint), "application/octet-stream"

    def graph(self, project_id: str, ref: str, *, audit: bool = False) -> bytes:
        entry = self._entry(project_id)
        path, exact = self._native_ref(entry, ref)
        with TemporaryDirectory(prefix="researchflow-hub-graph-") as scratch:
            export = open_backend(path).export_dag(Path(scratch), ref=exact["commit"], disclose_summaries=False)
            native = read_file(Path(export["html"]), limit=8 * MAX_BLOB)
            if export["graph"]["commit"] != ref:
                raise ValueError("Unexpected research graph commit.")
            if audit:
                return native
            labels = graph_labels(path, ref, export["graph"], entry.tracking)
            manuscripts = {node["id"] for node in export["graph"]["nodes"] if node["kind"] == "manuscript"}
            narratives = {}
            if manuscripts:
                try:
                    narratives = {row["object_id"]: row["origin"] for row in _narrative_views(path, ref)
                                  if row["object_id"] in labels}
                except (KeyError, ValueError, OSError):
                    pass
                for key in manuscripts.difference(narratives):
                    labels.pop(key, None)
            context = self.context(project_id)
            title = context.get("members", {}).get(project_id, entry.title)
            try:
                history = [{"summary": row["summary"], "plan": row["plan_ids"][0], "id": row["object_id"],
                            "created": row["created"], "status": row["status"]}
                           for row in read_history(entry.project, ref) if row["current"]]
            except (KeyError, TypeError, ValueError, OSError):
                history = []
            return readable_graph(native, project_id, ref, title, labels, narratives, history)

    @staticmethod
    def _code_repo(entry: Entry) -> Path:
        if entry.project.layout.code_repo is None:
            raise ValueError("This project does not have a linked code repository.")
        return entry.project.path(entry.project.layout.code_repo)

    def _commits(self, entry: Entry) -> list[dict]:
        if entry.project.layout.code_repo is None:
            return []
        repo = self._code_repo(entry)
        data = local_objects(repo, "log", "--all", "--max-count=30", "--format=%H%x00%s", limit=64 * 1024)
        commits = []
        for line in data.decode("utf-8", "replace").splitlines():
            sha, _, subject = line.partition("\0")
            if matches(COMMIT_IDS, sha):
                commits.append({"sha": sha, "subject": _text(subject)})
        return commits

    def _code_commit(self, project_id: str, ref: str) -> tuple[Path, str]:
        if not matches(COMMIT_IDS, ref):
            raise KeyError(ref)
        repo = self._code_repo(self._entry(project_id))
        try:
            data = local_objects(repo, "cat-file", "commit", ref, limit=128 * 1024)
        except ValueError:
            raise KeyError(ref) from None
        if _object_id("commit", data, ref) != ref:
            raise KeyError(ref)
        subject = data.partition(b"\n\n")[2].partition(b"\n")[0].decode("utf-8", "replace")
        return repo, _text(subject)

    def code(self, project_id: str, ref: str) -> dict:
        repo, subject = self._code_commit(project_id, ref)
        entries = _tree(repo, ref, recursive=True)
        files = [{"path": row.path.decode("utf-8", "replace"), "size": row.size,
                  "downloadable": row.size is not None and row.size <= MAX_BLOB}
                 for row in entries if row.mode in GIT_FILE_MODES and row.kind == b"blob"]
        return {"sha": ref, "subject": subject, "files": files[:MAX_CODE_FILES], "truncated": len(files) > MAX_CODE_FILES}

    def code_file(self, project_id: str, ref: str, path: str) -> tuple[bytes, str]:
        path = _code_path(path)
        repo, _ = self._code_commit(project_id, ref)
        rows = _tree(repo, ref, path)
        if len(rows) != 1 or rows[0].path != path.encode("utf-8") or rows[0].mode not in GIT_FILE_MODES:
            raise KeyError(path)
        row = rows[0]
        if row.kind != b"blob" or row.size is None or row.size > MAX_BLOB:
            raise ValueError("The tracked file is unavailable within the download limits.")
        data = local_objects(repo, "cat-file", "blob", row.oid, limit=MAX_BLOB)
        if len(data) != row.size or _object_id("blob", data, row.oid) != row.oid:
            raise ValueError("The exact tracked file failed validation.")
        return data, "application/octet-stream"
