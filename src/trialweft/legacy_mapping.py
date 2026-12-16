"""Human-declared interpretations of unrecognized, pinned records. No expressions or conversions."""

import csv
import io
import re
import sqlite3
from pathlib import Path

from researchflow.hashing import DIGEST, canonical, read_file, sha
from .graph_documents import _CREDENTIAL
from .knowledge import ALIAS
from .legacy import MAX_FILES, _check, _read, _safe_path
from .legacy_extract import (_Collector, _Limit, _MAX_COLUMNS, _MAX_TEXT, _json, _label, _sqlite, SQLITE)

SCHEMA = "trialweft.legacy-mappings.v1"
FORMATS = {"numbers", "pairs", "csv", "tsv", "jsonl", "sqlite"}
_FIELDS = {"value", "step", "run", "seed", "commit", "branch", "command", "timestamp", "script_sha256"}
_ELIGIBLE = SQLITE | {".txt", ".dat", ".out", ".log", ".csv", ".tsv", ".jsonl", ".ndjson", ".results"}
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")


def template(files):
    entries = []
    for f in files:
        ext = Path(f["path"]).suffix.lower()
        if not f["digest"] or f["observations"] or ext not in _ELIGIBLE:
            continue
        entries.append({"source": f["source"], "path": f["path"], "digest": f["digest"],
                        "format": "", "reviewer": "", "metric": "", "units": "", "basis": "", "table": "", "columns": {}})
    return {"schema_version": SCHEMA, "files": entries}


def _printable(value, limit):
    return isinstance(value, str) and value.isprintable() and len(value) <= limit and not _CREDENTIAL.search(value)


def load(path):
    if path is None:
        return {}
    doc, _ = _read(Path(path), SCHEMA)
    _check(set(doc) == {"schema_version", "files"} and isinstance(doc["files"], list)
           and len(doc["files"]) <= MAX_FILES, "Use a mapping template from an earlier review")
    result = {}
    for spec in doc["files"]:
        _check(isinstance(spec, dict) and set(spec) - {"reviewer"} == {"source", "path", "digest", "format", "metric",
               "units", "basis", "table", "columns"}, "Unexpected mapping fields")
        if spec["format"] == "":
            continue
        _check(isinstance(spec["source"], str) and ALIAS.fullmatch(spec["source"]) and _safe_path(spec["path"])
               and isinstance(spec["digest"], str) and DIGEST.fullmatch(spec["digest"]), "Invalid mapping source")
        suffix = Path(spec["path"]).suffix.lower()
        kind, fields = spec["format"], spec["columns"]
        _check(suffix in _ELIGIBLE and isinstance(kind, str) and kind in FORMATS and
               (kind == "sqlite") == (suffix in SQLITE), "Choose a supported text layout or a SQLite backup")
        _check(_printable(spec.get("reviewer", ""), 100), "Invalid reviewer name")
        _check(_label(spec["metric"]) and _printable(spec["units"], 80) and spec["units"].strip()
               and _printable(spec["basis"], 500) and spec["basis"].strip(),
               "Supply a metric, units (or unknown) and the basis for this interpretation")
        _check(isinstance(fields, dict) and fields.keys() <= _FIELDS and
               (not fields if kind == "numbers" else "value" in fields)
               and all(_printable(v, 128) and v.strip() for v in fields.values())
               and len({v.casefold() for v in fields.values()}) == len(fields),
               "Choose distinct original columns including value. Numbers accepts no columns.")
        if kind == "pairs":
            _check("command" not in fields and all(_IDENTIFIER.fullmatch(v) for v in fields.values()),
                   "Use simple keys and omit commands for single-token log fields")
        if kind == "sqlite":
            _check(isinstance(spec["table"], str) and _IDENTIFIER.fullmatch(spec["table"])
                   and all(_IDENTIFIER.fullmatch(v) for v in fields.values()), "Choose simple SQLite identifiers")
        else:
            _check(spec["table"] == "", "Table names apply only to SQLite")
        key = (spec["source"], spec["path"])
        _check(key not in result, "Duplicate mapping")
        result[key] = spec
    _check(result, "No enabled mappings. Specify a format for at least one file.")
    return result


class _Mapped(_Collector):
    def __init__(self, spec):
        super().__init__()
        self.spec = spec

    def project(self, where, row):
        fields = self.spec["columns"]
        if fields["value"] not in row:
            self.issue(where, "Mapped value missing")
            return
        self.record(where, [("metric", self.spec["metric"]),
                            *((k, row[v]) for k, v in fields.items() if v in row)])


def _text(path, kind, out):
    text = read_file(path, limit=_MAX_TEXT).decode("utf-8-sig")
    if "\x00" in text or any(len(line) > 128 * 1024 for line in io.StringIO(text, newline=None)):
        raise ValueError
    columns = out.spec["columns"]
    if kind in ("csv", "tsv"):
        rows = csv.reader(io.StringIO(text, newline=""), delimiter="," if kind == "csv" else "\t", strict=True)
        header = next(rows, [])
        if (not 1 <= len(header) <= _MAX_COLUMNS or len({v.strip().casefold() for v in header}) != len(header)
                or not set(columns.values()) <= set(header)):
            raise ValueError
        for record in rows:
            out.count()
            where = "line-" + str(rows.line_num)
            if len(record) != len(header):
                out.issue(where, "Column count differs from header")
                continue
            out.project(where, dict(zip(header, record)))
        return
    for pos, line in enumerate(io.StringIO(text, newline=None), 1):
        out.count()
        if not line.strip():
            continue
        where = f"line-{pos}"
        if kind == "numbers":
            out.record(where, [("metric", out.spec["metric"]), ("value", line.strip())])
        elif kind == "pairs":
            # Consume entire lines. Duplicate keys, free prose or quoted portions can hide a second job.
            fields = {}
            for pair in line.split():
                key, _, value = pair.partition("=")
                if (not _IDENTIFIER.fullmatch(key) or not value or key in fields or len(fields) >= _MAX_COLUMNS
                        or any(c in value for c in "\"'=,;")):
                    out.issue(where, "Expected distinct space-separated key=value pairs")
                    break
                fields[key] = value
            else:
                out.project(where, fields)
        else:
            try:
                row = _json(line)
                if not isinstance(row, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                out.issue(where, "Invalid JSON object")
                continue
            out.project(where, row)


def interpret(path, spec):
    out = _Mapped(spec)
    try:
        if spec["format"] == "sqlite":
            _sqlite(path, out, mapping=spec)
        else:
            _text(path, spec["format"], out)
    except _Limit as err:
        out.issue("file", str(err))
    except (ValueError, OSError, RecursionError, csv.Error, sqlite3.Error, OverflowError):
        raise ValueError("Cannot apply mapping. Check exact fields, format, encoding and size.") from None
    _check(out.observations, "Mapping produced no usable measurements. Inspect the original export.")
    digest = sha(canonical(spec))
    return {"observations": [{**r, "mapping_sha256": digest} for r in out.observations],
            "issues": out.issues}
