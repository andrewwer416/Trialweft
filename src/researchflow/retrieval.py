"""Permission-scoped local search and historical Git blob recovery."""

from base64 import b64encode
from contextlib import closing
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import sqlite3

from ai_scientist.protocol.research_vcs import ResearchObjectError, validate_research_object
from ai_scientist.utils.privacy import redact_sensitive_text

from .adapters.mlflow import redact
from .adapters.xscientist import MARKER, OBJECT_ID, native_cli
from .compare import Protocol
from .git import local_objects
from .hashing import DIGEST, read_json, sha
from .mcp_config import Project
from .mcp_requests import RecoverCodeArgs, SearchProjectsArgs
from .models import COMMIT_IDS, RUN_IDS, matches

FIELDS = {
    "hypothesis": ("statement", "summary", "text", "description", "question", "rationale", "falsifier"),
    "research_plan": ("summary", "title", "objective", "description", "rationale"),
    "experiment_attempt": ("summary", "title", "description", "study_phase", "execution_status", "failure_reason"),
    "claim": ("statement", "summary", "scope_note", "limitations"),
    "evidence": ("statement", "summary", "description"),
}
GIT_FILE_MODES = {b"100644", b"100755"}
CHECKPOINT_ID = re.compile(r"rcp-[0-9a-f]{16}")
ID = re.compile(r"(?<![\w:-])(?:hist-[0-9a-f]{64}-rso-[0-9a-f]{16}|rso-[0-9a-f]{16}|rcp-[0-9a-f]{16}|sha256:[0-9a-f]{64}|"
                r"[0-9a-f]{64}|[0-9a-f]{40}|[0-9a-f]{32})(?![\w:-])")
WORD = re.compile(r"[^\W_]+")
CLAIM_EVIDENCE_RELATIONS = {"depends_on", "derived_from", "supports", "refutes"}
MAX_PROJECT_OBJECTS = 240
MAX_TOTAL_OBJECTS = 1000
MAX_PROJECT_NATIVE_BYTES = 4 * 1024 * 1024
MAX_NATIVE_OBJECT_BYTES = 128 * 1024
MAX_CODE_BYTES = 48 * 1024


class RetrievalError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TreeEntry:
    path: bytes
    mode: bytes
    kind: bytes
    oid: str
    size: int | None


@dataclass(frozen=True)
class Selection:
    project: Project
    ref: str
    checkpoint_id: str
    objects: dict[str, dict]

    def checkpoint(self) -> dict:
        return {"project_id": self.project.project_id, "ref": self.ref, "checkpoint_id": self.checkpoint_id}


def _project(projects: dict[str, Project], project_id: str) -> Project:
    if project_id not in projects:
        raise RetrievalError("project_denied", "This profile cannot access a requested project.")
    return projects[project_id]


def _tree(path: Path, ref: str, *paths: str, recursive: bool = False) -> list[TreeEntry]:
    opts = ("-r",) if recursive else ()
    data = local_objects(path, "ls-tree", "--full-tree", "--long", "-z", *opts, ref, "--", *paths, limit=256 * 1024)
    entries = []
    for row in data.split(b"\0")[:-1]:
        metadata, name = row.split(b"\t", 1)
        mode, kind, oid, size = metadata.split()
        entries.append(TreeEntry(name, mode, kind, oid.decode("ascii"), None if size == b"-" else int(size)))
    return entries


def _object_id(kind: str, data: bytes, oid: str) -> str:
    algorithm = "sha1" if len(oid) == 40 else "sha256"
    digest = hashlib.new(algorithm, usedforsecurity=False)
    digest.update(f"{kind} {len(data)}\0".encode("ascii"))
    digest.update(data)
    return digest.hexdigest()


def read_checkpoint_objects(repo: Path, ref: str, kinds: tuple[str, ...], ids: tuple[str, ...] = ()) -> dict[str, dict]:
    """Read and validate bounded native object blobs directly at an exact Git tree."""
    roots = [f".xscientist/objects/{kind}" for kind in kinds]
    paths = [f"{root}/{identifier}.json" for root in roots for identifier in ids] if ids else roots
    entries = _tree(repo, ref, *paths, recursive=True)
    if len(entries) > MAX_PROJECT_OBJECTS:
        raise RetrievalError("inventory_limit", "A selected checkpoint exceeds the per-project search inventory limit.")
    expected = []
    for item in entries:
        name = item.path.decode("ascii", errors="replace")
        parts = name.split("/")
        if (len(parts) != 4 or parts[:2] != [".xscientist", "objects"] or parts[2] not in kinds
                or not parts[-1].endswith(".json") or not OBJECT_ID.fullmatch(parts[-1][:-5])
                or item.mode not in GIT_FILE_MODES or item.kind != b"blob" or item.size is None
                or not COMMIT_IDS.fullmatch(item.oid)):
            raise RetrievalError("invalid_native_object", "A selected checkpoint has an invalid native object entry.")
        if item.size > MAX_NATIVE_OBJECT_BYTES:
            raise RetrievalError("inventory_limit", "A selected native object exceeds the search byte limit.")
        expected.append((item, parts[2], parts[-1][:-5]))
    if not expected:
        return {}
    total_bytes = sum(item.size for item, _, _ in expected)
    if total_bytes > MAX_PROJECT_NATIVE_BYTES:
        raise RetrievalError("inventory_limit", "A selected checkpoint exceeds the native payload byte limit.")
    requests = "".join(f"{item.oid}\n" for item, _, _ in expected).encode("ascii")
    data = local_objects(repo, "cat-file", "--batch", input_bytes=requests,
                         limit=total_bytes + len(expected) * 100)
    offset, objects = 0, {}
    try:
        for item, expected_kind, expected_id in expected:
            header = f"{item.oid} blob {item.size}\n".encode("ascii")
            if not data.startswith(header, offset):
                raise ValueError
            start = offset + len(header)
            end = start + item.size
            blob = data[start:end]
            if data[end:end + 1] != b"\n" or _object_id("blob", blob, item.oid) != item.oid:
                raise ValueError
            obj = validate_research_object(read_json(blob))
            if obj["kind"] != expected_kind or obj["object_id"] != expected_id or expected_id in objects:
                raise ValueError
            objects[expected_id] = obj
            offset = end + 1
        if offset != len(data):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError, ResearchObjectError):
        raise RetrievalError("invalid_native_object", "A selected native object could not be verified locally.") from None
    return objects


def _select(project: Project, ref: str | None, kinds: tuple[str, ...], ids: tuple[str, ...] = ()) -> Selection:
    repo = project.worktree()
    try:
        if ref is None:
            ref = local_objects(repo, "rev-parse", "--verify", "HEAD^{commit}", limit=100).decode("ascii").strip()
        if not COMMIT_IDS.fullmatch(ref):
            raise ValueError
        checkpoint = native_cli("show", ref, "--repo", str(repo), local_objects_only=True)
        checkpoint_id = checkpoint["checkpoint"]["checkpoint_id"]
        if (checkpoint["commit"] != ref or checkpoint["checkpoint_hash_valid"] is not True
                or not matches(CHECKPOINT_ID, checkpoint_id)):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise RetrievalError("invalid_ref", "A requested native checkpoint could not be verified locally.") from None
    return Selection(project, ref, checkpoint_id, read_checkpoint_objects(repo, ref, kinds, ids))


def _source(obj: dict) -> str | None:
    source = obj["payload"].get("source")
    if isinstance(source, dict) and matches(RUN_IDS, source.get("run_id")):
        return source["run_id"]
    return None


def _evidence(obj: dict, objects: dict[str, dict]) -> list[dict]:
    if obj["kind"] == "evidence":
        return [obj]
    if obj["kind"] != "claim":
        return []
    targets = {edge["target"] for edge in obj["relations"] if edge["type"] in CLAIM_EVIDENCE_RELATIONS}
    return [objects[key] for key in sorted(targets) if key in objects and objects[key]["kind"] == "evidence"]


def _derivation(obj: dict) -> set[str]:
    return {edge["target"] for edge in obj["relations"] if edge["type"] == "derived_from"}


def _attempts(obj: dict, objects: dict[str, dict]) -> tuple[list[dict], bool]:
    if obj["kind"] == "experiment_attempt":
        return [obj], True
    lineage = [_derivation(item) for item in _evidence(obj, objects)]
    targets = set().union(*lineage)
    attempts = [objects[key] for key in sorted(targets) if key in objects and objects[key]["kind"] == "experiment_attempt"]
    return attempts, bool(lineage) and all(lineage) and len(attempts) == len(targets)


def _code(obj: dict) -> dict | None:
    binding = obj["payload"].get("code")
    if not isinstance(binding, dict) or not matches(COMMIT_IDS, binding.get("sha")):
        return None
    authority = "run_assertion" if binding.get("authority") == "run_assertion" else "unknown"
    return {"sha": binding["sha"], "authority": authority, "attempt_id": obj["object_id"],
            "role": "recorded_attempt"}


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return redact(" ".join(value.replace("\0", " ").split()))[:800]


def _plan_authority(obj: dict, data: dict) -> str:
    if obj["state"] == "locked":
        try:
            Protocol(**data).validate()
            return "frozen_protocol"
        except (ValueError, TypeError):
            pass
    return "plan_assertion"


def _document(selection: Selection, obj: dict) -> tuple[dict, set[str], str, str]:
    kind, payload = obj["kind"], obj["payload"]
    attempts, lineage_complete = _attempts(obj, selection.objects)
    code = [binding for attempt in attempts if (binding := _code(attempt)) is not None]
    identifiers = {obj["object_id"], obj["content_hash"], obj["content_hash"].removeprefix("sha256:"),
                   selection.ref, selection.checkpoint_id}
    texts = []
    for key in FIELDS[kind]:
        value = payload.get(key)
        if isinstance(value, list):
            texts.extend(text for item in value[:6] if (text := _text(item)))
        elif text := _text(value):
            texts.append(text)
    protocol = payload.get("protocol")
    if kind == "research_plan" and isinstance(protocol, dict):
        if matches(DIGEST, protocol.get("revision")):
            identifiers.add(protocol["revision"])
        if matches(COMMIT_IDS, protocol.get("baseline_code_sha")):
            code.append({"sha": protocol["baseline_code_sha"], "authority": _plan_authority(obj, protocol),
                         "attempt_id": None, "role": "planned_baseline"})
        texts.extend(text for key in ("metric", "metric_version", "units", "reproduction_mode", "input_type")
                     if (text := _text(protocol.get(key))))
    for attempt in attempts:
        if run_id := _source(attempt):
            identifiers.add(run_id)
    if kind == "evidence" and obj["actor"]["authority"] == "recorder":
        marker = MARKER.fullmatch(payload.get("result") if isinstance(payload.get("result"), str) else "")
        if marker:
            identifiers.add(marker[1])
    identifiers.update(binding["sha"] for binding in code)
    title = texts[0] if texts else kind.replace("_", " ")
    body = " ".join([*texts[1:], kind.replace("_", " ")])
    evidence_ids = [item["object_id"] for item in _evidence(obj, selection.objects)]
    row = {**selection.checkpoint(), "object_id": obj["object_id"], "kind": kind, "state": obj["state"],
           "summary": title[:240], "evidence_ids": evidence_ids[:16], "attempt_ids": [item["object_id"] for item in attempts[:16]],
           "attempt_links_complete": lineage_complete, "lineage_links_truncated": max(len(evidence_ids), len(attempts)) > 16,
           "code_provenance": code}
    return row, identifiers, title, body


def _narrative_document(selection: Selection, record: dict) -> tuple[dict, set[str], str, str]:
    """A draft can be searched and cited, but it is never a source of code provenance."""
    draft = record["draft"]
    fields = ("motivation", "intervention", "observations", "interpretation", "assessment",
              "limitations", "next_steps")
    title = redact_sensitive_text(redact(record["summary"]))
    body = " ".join(["experiment narrative unverified draft", record["outcome"],
                     *(redact_sensitive_text(redact(draft[field])) for field in fields)])
    cited = {record["references"][alias] for alias in draft["citations"]}
    identifiers = {record["object_id"], record["ref"], selection.ref, selection.checkpoint_id,
                   *record["plan_ids"], *cited}
    evidence = sorted(key for key in cited if selection.objects.get(key, {}).get("kind") == "evidence")
    attempts = sorted(key for key in cited if selection.objects.get(key, {}).get("kind") == "experiment_attempt")
    row = {**selection.checkpoint(), "object_id": record["object_id"], "kind": "manuscript",
           "document_type": "experiment_narrative", "source_ref": record["ref"], "state": "draft",
           "verification": "unverified", "generator_mode": record["generator"]["mode"],
           "summary": title[:240], "evidence_ids": evidence[:16], "attempt_ids": attempts[:16],
           "attempt_links_complete": False, "lineage_links_truncated": max(len(evidence), len(attempts)) > 16,
           "code_provenance": []}
    return row, identifiers, title, body


def search_projects(projects: dict[str, Project], args: SearchProjectsArgs) -> dict:
    from .historical import read_history
    from .narratives import read_narratives

    chosen = args.checkpoints or {name: None for name in projects}
    # Decide the entire scope before opening any native checkpoints or computing rank.
    allowed = {name: _project(projects, name) for name in sorted(chosen)}
    checkpoints, documents = [], []
    for name, project in allowed.items():
        selection = _select(project, chosen[name], tuple(FIELDS))
        checkpoints.append(selection.checkpoint())
        # Only checked narrative drafts enter the index, never arbitrary manuscripts.
        narratives = read_narratives(project.worktree(), selection.ref)
        history = read_history(project, selection.ref)
        size = len(selection.objects) + len(narratives) + len(history)
        if size > MAX_PROJECT_OBJECTS or len(documents) + size > MAX_TOTAL_OBJECTS:
            raise RetrievalError("inventory_limit", "The selected search scope exceeds the combined inventory limit.")
        documents.extend(_document(selection, obj) for obj in selection.objects.values())
        documents.extend(_narrative_document(selection, row) for row in narratives)
        for record in history:
            evidence = [record["references"][a] for a in record.get("draft", {}).get("citations", [])
                        if a.startswith("E")]
            attempts = record["attempt_ids"]
            item = {**selection.checkpoint(), "object_id": record["object_id"], "kind": "annotation",
                    "document_type": "historical_narrative", "state": record["status"], "current": record["current"],
                    "source_ref": record["ref"], "verification": "unverified", "created": record["created"],
                    "summary": record["summary"][:240], "evidence_ids": evidence[:16], "attempt_ids": attempts[:16],
                    "lineage_links_truncated": max(len(evidence), len(attempts)) > 16, "code_provenance": []}
            ids = {record["object_id"], selection.ref, *record["plan_ids"], *attempts, *evidence}
            body = " ".join([record["title"], record["status"], "retrospective unverified",
                             record.get("next_steps", ""), *(str(v) for v in record.get("draft", {}).values())])
            documents.append((item, ids, record["summary"], body))
    raw_query = args.query.casefold()
    identifiers = set(ID.findall(raw_query))
    exact = {index: sorted(ids & identifiers) for index, (_, ids, _, _) in enumerate(documents) if ids & identifiers}
    words = list(dict.fromkeys(WORD.findall(raw_query)))[:20] if not ID.fullmatch(raw_query) else []
    scores = {}
    if words and documents:
        with closing(sqlite3.connect(":memory:")) as index:
            index.execute("PRAGMA temp_store=MEMORY")
            try:
                index.execute("CREATE VIRTUAL TABLE corpus USING fts5(title, body)")
            except sqlite3.OperationalError:
                raise RetrievalError("fts_unavailable", "Cross-project text search requires local SQLite FTS5.") from None
            index.executemany("INSERT INTO corpus(rowid,title,body) VALUES (?,?,?)",
                              ((key, doc[2].casefold(), doc[3].casefold()) for key, doc in enumerate(documents)))
            expression = " OR ".join(f'"{word}"' for word in words)
            scores = dict(index.execute("SELECT rowid, bm25(corpus, 3.0, 1.0) FROM corpus WHERE corpus MATCH ?",
                                        (expression,)))

    def rank(key):
        row = documents[key][0]
        return (key not in exact, scores.get(key, 0.0), row["project_id"], row["ref"], row["object_id"])

    ranked = sorted(exact.keys() | scores.keys(), key=rank)
    window = ranked[args.offset:args.offset + args.limit]
    results = []
    for key in window:
        row = documents[key][0]
        matches = exact.get(key, [])
        code = sorted(row["code_provenance"], key=lambda binding: binding["sha"] not in matches)
        results.append({**row, "match": "exact_identifier" if key in exact else "keyword",
                        "matched_identifiers": matches, "code_provenance": code[:16],
                        "code_provenance_truncated": len(code) > 16})
    next_offset = args.offset + len(window)
    return {"schema_version": "researchflow.cross-project-search.v1", "checkpoints": checkpoints,
            "items": results, "total_matches": len(ranked), "next_offset": next_offset if next_offset < len(ranked) else None,
            "source_data_untrusted": True}


def recover_code(projects: dict[str, Project], args: RecoverCodeArgs) -> dict:
    project = _project(projects, args.project_id)
    path = args.file
    if ("\\" in path or not path.isprintable()
            or any(part.casefold() in {"", ".", "..", ".git"} for part in path.split("/"))):
        raise RetrievalError("invalid_code_path", "Use a literal relative tracked file path.")
    selection = _select(project, args.ref, ("experiment_attempt", "evidence"), (args.object_id,))
    obj = selection.objects.get(args.object_id)
    if obj is None:
        raise RetrievalError("object_not_found", "Select an attempt or evidence object at this exact checkpoint.")
    if obj["kind"] == "evidence":
        ids = tuple(sorted(key for key in _derivation(obj) if OBJECT_ID.fullmatch(key)))
        if len(ids) > 16:
            raise RetrievalError("inventory_limit", "Recovery requires at most 16 linked attempt records.")
        if ids:
            selection.objects.update(read_checkpoint_objects(project.worktree(), args.ref, ("experiment_attempt",), ids))
    attempts, lineage_complete = _attempts(obj, selection.objects)
    if obj["kind"] == "evidence" and not lineage_complete:
        raise RetrievalError("code_lineage_unresolved", "The selected evidence lacks a fully resolved attempt lineage.")
    bindings = [_code(attempt) for attempt in attempts]
    if not bindings or any(binding is None for binding in bindings):
        raise RetrievalError("code_provenance_missing", "The selected object does not establish an exact recorded implementation.")
    commits = {binding["sha"] for binding in bindings}
    if len(commits) != 1:
        raise RetrievalError("code_provenance_ambiguous", "The selected evidence records more than one implementation.")
    commit = next(iter(commits))
    if project.layout.code_repo is None:
        raise RetrievalError("code_unavailable", "The project has no configured local code repository.")
    repo = project.path(project.layout.code_repo)
    try:
        kind = local_objects(repo, "cat-file", "-t", commit, limit=20)
        if kind != b"commit\n":
            raise ValueError
        record = local_objects(repo, "cat-file", "commit", commit, limit=128 * 1024)
        prefix, tree = record.split(b"\n", 1)[0].split(b" ", 1)
        if prefix != b"tree" or not COMMIT_IDS.fullmatch(tree.decode("ascii")) or _object_id("commit", record, commit) != commit:
            raise ValueError
        entries = _tree(repo, commit, path)
    except (OSError, ValueError):
        raise RetrievalError("code_unavailable", "The recorded implementation is unavailable in the configured local code repository.") from None
    if len(entries) != 1 or entries[0].path != path.encode("utf-8"):
        raise RetrievalError("code_path_not_found", "The file is not tracked at the recorded implementation.")
    entry = entries[0]
    if entry.mode not in GIT_FILE_MODES or entry.kind != b"blob" or entry.size is None:
        raise RetrievalError("unsupported_code_path", "Recovery requires one regular tracked file.")
    if entry.size > MAX_CODE_BYTES:
        raise RetrievalError("code_file_too_large", "The tracked file exceeds the bounded recovery size.")
    try:
        content = local_objects(repo, "cat-file", "blob", entry.oid, limit=MAX_CODE_BYTES)
        if len(content) != entry.size or _object_id("blob", content, entry.oid) != entry.oid:
            raise ValueError
    except (OSError, ValueError):
        raise RetrievalError("code_unavailable", "The recorded code blob could not be verified locally.") from None
    return {"schema_version": "researchflow.code-recovery.v1", **selection.checkpoint(), "object_id": args.object_id,
            "code_commit": commit, "tree": tree.decode("ascii"), "code_provenance": bindings, "source_data_untrusted": True,
            "file": {"path": path, "mode": entry.mode.decode("ascii"), "git_blob": entry.oid, "size": len(content),
                     "sha256": sha(content), "encoding": "base64", "content": b64encode(content).decode("ascii")}}
