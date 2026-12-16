"""Bounded, read-only inspection of the Phase 0 review ZIP."""

from datetime import datetime
from gzip import GzipFile
from io import BytesIO
from pathlib import Path
import stat
import struct
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from .adapters.xscientist import COMMIT_ID, native_cli
from .git import git
from .hashing import DIGEST, MAX_BLOB, read_file, read_json, safe_relative, sha
from .input_provenance import DVC_INPUT, STATIC_INPUT

MAX_ZIP = 16 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
MAX_MEMBER = 8 * 1024 * 1024
MAX_ENTRIES = 128
MANIFEST = "manifest.json"
NATIVE_BUNDLE = "native-reproduce.tar.gz"
GRAPH = "science-dag/research-dag.json"
REPORTS = (GRAPH, "science-dag/research-argument.json", "science-dag/research-dag.html")


def _members(archive: ZipFile) -> dict:
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES or sum(entry.file_size for entry in entries) > MAX_TOTAL:
        raise ValueError("Review ZIP exceeds member count or uncompressed size limits")
    files = {}
    folded = set()
    for entry in entries:
        name = entry.filename
        if (entry.orig_filename != name or entry.is_dir() or entry.flag_bits & 1
                or entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                or stat.S_IFMT(entry.external_attr >> 16) not in {0, stat.S_IFREG}):
            raise ValueError("Review ZIP contains an unsupported member")
        try:
            safe_relative(name)
        except ValueError:
            raise ValueError("Review ZIP contains an unsafe member name") from None
        if name.casefold() in folded:
            raise ValueError("Review ZIP contains ambiguous member names")
        if entry.file_size > (MAX_BLOB if name in (*REPORTS, MANIFEST) else MAX_MEMBER):
            raise ValueError("Review ZIP member exceeds size limit")
        files[name] = entry
        folded.add(name.casefold())
    for name in folded:
        parts = name.split("/")
        if any("/".join(parts[:i]) in folded for i in range(1, len(parts))):
            raise ValueError("Review ZIP contains ambiguous file and directory names")
    return files


def _review_json(data: bytes) -> dict:
    try:
        return read_json(data)
    except (ValueError, RecursionError):
        raise ValueError("Review ZIP contains invalid manifest or report JSON") from None


def _verify_input_dependencies(data: bytes, declared: dict[str, str]) -> None:
    manifest = _review_json(data)
    if not isinstance(manifest, dict):
        raise ValueError("Review ZIP has an invalid selected input manifest")
    fields = {STATIC_INPUT: (("dataset", "selected static input dataset"), ("split", "selected static input split")),
              DVC_INPUT: (("split", "selected DVC input split"), ("recovery_receipt", "selected DVC recovery receipt"))}
    for dependency, label in fields.get(manifest.get("type"), ()):
        digest = manifest.get(f"{dependency}_sha256")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("Review ZIP has an invalid selected input dependency digest")
        if declared.get(f"input-objects/{digest}") != digest:
            raise ValueError(f"Review ZIP is missing the {label}")


def _verify_reports(repo, research_commit: str, manifest: dict, reports: dict[str, bytes]) -> None:
    graph = _review_json(reports[GRAPH])
    if (not isinstance(graph, dict) or graph.get("commit") != research_commit
            or graph.get("ref") != research_commit or graph.get("graph_hash") != manifest["graph_hash"]):
        raise ValueError("Review ZIP DAG does not bind the selected checkpoint")
    timestamp = graph.get("generated_at")
    try:
        if not isinstance(timestamp, str) or datetime.fromisoformat(timestamp).isoformat() != timestamp:
            raise ValueError
    except ValueError:
        raise ValueError("Review ZIP has an invalid report timestamp") from None
    # Render the trusted pinned exporter in scratch. Compare the actual packaged
    # JSON and HTML bytes, leaving room only for the export clock to differ.
    with TemporaryDirectory(prefix="researchflow-report-") as scratch:
        export = repo.export_dag(Path(scratch), ref=research_commit, disclose_summaries=False)
        current = export["graph"]["generated_at"].encode()
        if export["graph"]["graph_hash"] != manifest["graph_hash"]:
            raise ValueError("Review ZIP graph differs from the exact native checkpoint")
        for name, key in zip(REPORTS, ("json", "argument", "html"), strict=True):
            expected = read_file(Path(export[key])).replace(current, timestamp.encode())
            if expected != reports[name]:
                raise ValueError("Review ZIP contains a report that differs from the exact native checkpoint")


def _verify_native_bundle(repo, research_commit: str, nested: bytes) -> None:
    # Give the native verifier the original compressed bytes only after bounding
    # their expansion. Its subprocess and Git use a private temporary directory.
    try:
        with GzipFile(fileobj=BytesIO(nested)) as source:
            remaining = MAX_TOTAL
            while chunk := source.read(64 * 1024):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Nested native bundle exceeds decompressed size limit")
    except (OSError, EOFError, zlib.error):
        raise ValueError("Nested native bundle is not a valid gzip archive") from None
    with TemporaryDirectory(prefix="researchflow-native-verify-") as scratch:
        root = Path(scratch)
        bundle = root / NATIVE_BUNDLE
        bundle.write_bytes(nested)
        try:
            verified = native_cli("bundle", "verify", str(bundle), cwd=root, bounded_verify=True)
        except (OSError, ValueError) as exc:
            detail = str(exc) if type(exc) is ValueError and str(exc).startswith("XScientist ") else ""
            suffix = f" ({detail})" if detail else ""
            raise ValueError(f"Nested native bundle failed XScientist verification{suffix}") from None
    manifest = verified.get("manifest") or {}
    closure = manifest.get("closure") or {}
    if (verified.get("schema_version") != "xscientist.research-bundle-verification.v1"
            or verified.get("ok") is not True or manifest.get("complete") is not True
            or manifest.get("profile") not in {"reproduce", "audit"}
            or closure.get("version") != 1 or closure.get("scope") != "all-advertised-refs"):
        raise ValueError("Nested native bundle lacks a verified complete recovery closure")
    for ref in closure["refs"]:
        tip = ref["object"]
        if not COMMIT_ID.fullmatch(tip):
            continue
        if tip == research_commit:
            return
        # The native receipt verifies the ref and all its ancestors. Resolve an
        # ancestor only through the same immutable ref object in the local repo.
        try:
            git(repo.path, "--no-replace-objects", "merge-base", "--is-ancestor", research_commit, tip)
        except ValueError:
            continue
        return
    raise ValueError("Selected commit is outside the verified native bundle closure")


def verify_review_bundle(path: Path, repo, *, research_commit: str, checkpoint: str,
                         input_ids: set[str]) -> str:
    """Return the digest of the same bounded archive bytes that were inspected."""
    data = read_file(path, limit=MAX_ZIP)
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError("Review bundle must be a supported ZIP archive")
    reports = {}
    nested = b""
    try:
        with ZipFile(BytesIO(data)) as archive:
            files = _members(archive)
            if MANIFEST not in files:
                raise ValueError("Review ZIP is missing its manifest")
            manifest = _review_json(archive.read(files[MANIFEST]))
            required = {"schema_version", "research_commit", "checkpoint", "graph_hash", "files"}
            if (not isinstance(manifest, dict) or manifest.keys() != required
                    or manifest["schema_version"] != "researchflow.review-bundle.v1"
                    or not isinstance(manifest["graph_hash"], str)
                    or not manifest["graph_hash"].startswith("sha256:")
                    or not DIGEST.fullmatch(manifest["graph_hash"].removeprefix("sha256:"))):
                raise ValueError("Review ZIP has an invalid or unsupported manifest")
            if manifest["research_commit"] != research_commit or manifest["checkpoint"] != checkpoint:
                raise ValueError("Review ZIP manifest does not match the selected research commit and checkpoint")
            declared = manifest["files"]
            if not isinstance(declared, dict) or declared.keys() != files.keys() - {MANIFEST}:
                raise ValueError("Review ZIP members do not match the manifest inventory")
            if not {*REPORTS, NATIVE_BUNDLE} <= declared.keys():
                raise ValueError("Review ZIP is missing native reports or the recovery bundle")
            input_members = {f"input-objects/{sid}": sid for sid in input_ids}
            if any(declared.get(name) != digest for name, digest in input_members.items()):
                raise ValueError("Review ZIP is missing a selected input manifest")
            for name, digest in declared.items():
                if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                    raise ValueError("Review ZIP manifest contains an invalid member digest")
                member = archive.read(files[name])
                if len(member) != files[name].file_size or sha(member) != digest:
                    raise ValueError("Review ZIP member failed its size or SHA-256 check")
                if name in REPORTS:
                    reports[name] = member
                elif name == NATIVE_BUNDLE:
                    nested = member
                elif name in input_members:
                    _verify_input_dependencies(member, declared)
    except (BadZipFile, EOFError, struct.error, zlib.error, RuntimeError):
        # Bad ZIP headers, CRCs and compression data.
        raise ValueError("Review ZIP has corrupt or unsupported content") from None
    _verify_reports(repo, research_commit, manifest, reports)
    _verify_native_bundle(repo, research_commit, nested)
    return sha(data)
