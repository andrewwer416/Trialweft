"""Read candidate measurements from a private copy. No inferred experiment identities."""

from contextlib import closing
import csv
from datetime import datetime
import io
import json
import math
from pathlib import Path
import re
import sqlite3
import stat

from researchflow.hashing import DIGEST, read_file

from .graph_documents import _CREDENTIAL


SQLITE = frozenset({".sqlite", ".sqlite3", ".db"})
SUPPORTED = SQLITE | {".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".txt", ".log"}
_MAX_TEXT = 4 * 1024 * 1024
_MAX_DB = 64 * 1024 * 1024
_MAX_ROWS = 10000
_MAX_OBSERVATIONS = 1000
_MAX_ISSUES = 100
_MAX_COLUMNS = 128
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./@%:+-]{0,127}")
_COMMIT = re.compile(r"[0-9a-fA-F]{7,64}")
_PRIVATE = re.compile(
    r"password|passwd|token|secret|credential|api[_ -]?key|private[_ -]?key|access[_ -]?key|"
    r"authorization|bearer|cookie|://|(?:^|\s)(?:-p|-u|-H|--auth|--key|--user)(?:\s|=)|"
    r"(?:^|\s)[a-z_][a-z0-9_]*=|(?:^|\s)/(?:home|Users)/", re.I)
_WIDE = re.compile(
    r"(?:(?:eval|train|test|val|validation|mean|avg|episode|total)[_./]){0,3}"
    r"(?:reward|return|reward_mean|return_mean|loss|accuracy|precision|recall|f1|map|mrr|ndcg|"
    r"hit|hit_rate|score|ndvi|rmse|mae|mse|auc|success_rate|scan_seconds|latency_ms)"
    r"(?:(?:@|_at_)[0-9]+)?", re.I)
_LOG = re.compile(r"(?:^|[\s,;])([a-zA-Z_][\w./@-]{0,127})\s*[:=]\s*([^\s,;]+)")
_FIELDS = {
    "run": ("run", "run_id", "run_uuid"),
    "commit": ("commit", "git_sha", "git_commit", "commit_sha"),
    "command": ("command", "cmd", "run_command"),
    "branch": ("branch", "git_branch"),
    "script_sha256": ("script_sha256", "entrypoint_sha256"),
    "step": ("step", "global_step"),
    "seed": ("seed", "random_seed"),
    "metric": ("metric", "metric_name"),
}
_KNOWN = {k for names in _FIELDS.values() for k in names} | {"value", "metrics", "is_nan"}


class _Limit(Exception):
    pass


def _number(value):
    if type(value) in (int, float):
        return value if math.isfinite(value) else None
    if not isinstance(value, str) or len(value) > 100:
        return None
    s = value.strip()
    if not _NUMBER.fullmatch(s):
        return None
    if re.fullmatch(r"[+-]?[0-9]+", s):
        return int(s)
    result = float(s)
    if not math.isfinite(result) or (result == 0 and re.search("[1-9]", s.lower().split("e")[0])):
        return None
    return result


def _label(value):
    return (isinstance(value, str) and _LABEL.fullmatch(value)
            and not _PRIVATE.search(value) and not _CREDENTIAL.search(value))


def _unique(items):
    row = {}
    for key, value in items:
        normalized = key.strip().lower()
        if normalized in row:
            raise ValueError
        row[normalized] = (key, value)
    return row


def _json(raw):
    def obj(pairs):
        if len(pairs) > _MAX_COLUMNS:
            raise ValueError
        _unique(pairs)
        return dict(pairs)
    # Keep original decimal strings until type and range checks.
    return json.loads(raw, object_pairs_hook=obj, parse_float=str, parse_int=str)


class _Collector:
    def __init__(self):
        self.observations = []
        self.issues = []
        self.rows = 0

    def issue(self, locator, message):
        if len(self.issues) < _MAX_ISSUES - 1:
            self.issues.append(f"{locator}: {message}")
        elif len(self.issues) == _MAX_ISSUES - 1:
            self.issues.append("Additional issues omitted. Review the original file.")

    def count(self):
        self.rows += 1
        if self.rows > _MAX_ROWS:
            raise _Limit("Input row limit reached. Only a partial file was processed.")

    def record(self, locator, items, *, key_metric=False):
        if len(items) > _MAX_COLUMNS:
            self.issue(locator, "Too many fields")
            return
        try:
            row = _unique(items)
        except ValueError:
            self.issue(locator, "Repeated fields in one record")
            return
        values = {}
        for field, aliases in _FIELDS.items():
            supplied = [row[a][1] for a in aliases if a in row and row[a][1] not in (None, "")]
            if len(supplied) > 1:
                self.issue(locator, f"Ambiguous {field} aliases")
                return
            if supplied:
                values[field] = supplied[0]

        has_metric_fields = "metric" in values or "value" in row or "metrics" in row
        metrics = [(original, value) for original, value in row.values() if _WIDE.fullmatch(original)]
        if "metrics" in row:
            nested = row["metrics"][1]
            if isinstance(nested, dict):
                metrics.extend(nested.items())
            else:
                self.issue(locator, "Unsupported metrics container")
        if key_metric and "key" in row:
            if "metric" in values:
                self.issue(locator, "Ambiguous metric columns")
                return
            values["metric"] = row["key"][1]
        if "metric" in values and "value" in row:
            if "is_nan" in row and row["is_nan"][1] not in (False, 0, "0"):
                self.issue(locator, "Measurement marked invalid")
            else:
                metrics.append((values["metric"], row["value"][1]))
        elif "metric" in values or "value" in row:
            self.issue(locator, "Incomplete metric and value pair")
        if not metrics:
            if not has_metric_fields:
                self.issue(locator, "No recognized measurements")
            return

        identity = {"run": "", "commit": "", "command": "", "branch": "", "seed": None, "step": None}
        if "timestamp" in row:
            stamp = row["timestamp"][1]
            if isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.]\d{1,9})?(?:Z|[+-]\d\d:\d\d)?", stamp):
                try:
                    datetime.fromisoformat(stamp)
                    identity["reported_time"] = stamp
                except ValueError:
                    self.issue(locator, "Invalid timestamp")
        for field, value in values.items():
            if field == "metric":
                continue
            if field in ("step", "seed"):
                n = _number(value)
                if type(n) is not int or not -(2**63) <= n < 2**63:
                    self.issue(locator, f"Invalid {field} left unknown")
                    continue
                value = n
            elif field == "script_sha256":
                if not isinstance(value, str) or not DIGEST.fullmatch(value.lower()):
                    self.issue(locator, "Invalid script SHA-256 left unknown")
                    continue
                value = value.lower()
            elif field == "command":
                if (not isinstance(value, str) or not value.isprintable() or len(value) > 512
                        or _PRIVATE.search(value) or _CREDENTIAL.search(value)):
                    self.issue(locator, "Command withheld")
                    continue
            elif field == "commit":
                if not isinstance(value, str) or not _COMMIT.fullmatch(value):
                    self.issue(locator, "Invalid commit left unknown")
                    continue
                if len(value) not in (40, 64):
                    self.issue(locator, "Partial commit requires review")
            else:
                if field == "run" and type(value) is int:
                    value = str(value)
                if not _label(value):
                    self.issue(locator, f"Unsafe or unsupported {field} withheld")
                    continue
            identity[field] = value
        for index, (metric, raw) in enumerate(metrics, 1):
            position = f"{locator}/measurement-{index}"
            if not _label(metric):
                self.issue(position, "Unsafe or unsupported metric name")
                continue
            number = _number(raw)
            if number is None:
                self.issue(position, "Invalid or missing numeric value")
                continue
            if len(self.observations) >= _MAX_OBSERVATIONS:
                raise _Limit("Observation limit reached. Only a partial file was processed.")
            self.observations.append({**identity, "locator": position, "metric": metric, "value": number})


def _log_items(line):
    items = [(k, v) for k, v in _LOG.findall(line)
             if (k.lower() in _KNOWN or _WIDE.fullmatch(k)) and k.lower() not in _FIELDS["command"]]
    if items:
        prefix = line.split(None, 1)[0]
        if len(prefix) >= 19 and prefix[4] == "-" and prefix[10] == "T":
            items.append(("timestamp", prefix))
    return items


def _text(data, suffix, out):
    text = data.decode("utf-8-sig")
    if "\x00" in text:
        raise ValueError
    if any(len(line) > 128 * 1024 for line in io.StringIO(text, newline=None)):
        raise _Limit("Long text line. Split the file into shorter records.")
    if suffix in (".csv", ".tsv"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter="," if suffix == ".csv" else "\t", strict=True)
        header = next(reader, [])
        if not header or len(header) > _MAX_COLUMNS or any(not key.strip() for key in header):
            raise ValueError
        _unique((name, None) for name in header)
        for row in reader:
            out.count()
            if not row:
                continue
            where = f"line-{reader.line_num}"
            if len(row) != len(header):
                out.issue(where, "Column count differs from the header")
                continue
            out.record(where, list(zip(header, row)))
        return
    if suffix == ".json":
        doc = _json(text)
        if isinstance(doc, dict) and set(doc) == {"records"} and isinstance(doc["records"], list):
            doc = doc["records"]
        for index, record in enumerate(doc if isinstance(doc, list) else [doc], 1):
            out.count()
            if isinstance(record, dict):
                out.record(f"record-{index}", list(record.items()))
            else:
                out.issue(f"record-{index}", "Expected an object")
        return
    for index, line in enumerate(io.StringIO(text, newline=None), 1):
        out.count()
        where = f"line-{index}"
        if not line.strip():
            continue
        if suffix in (".jsonl", ".ndjson"):
            try:
                record = _json(line)
                if not isinstance(record, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                out.issue(where, "Invalid JSON object")
                continue
            out.record(where, list(record.items()))
        else:
            items = _log_items(line)
            if items:
                out.record(where, items)


def _sqlite(path, out, *, mapping=None):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_DB or info.st_nlink != 1:
        raise ValueError
    with path.open("rb") as f:
        if f.read(16) != b"SQLite format 3\x00":
            raise ValueError
        f.seek(18)
        if f.read(2) != b"\x01\x01" or any(Path(str(path) + ext).exists() for ext in ("-wal", "-journal", "-shm")):
            raise _Limit("Use a clean SQLite backup in rollback journal mode")
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 256 * 1024)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, _MAX_COLUMNS)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 65536)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        def authorize(action, name, argument, database, source):
            if source is None and (action in (sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT)
                                   or (action == sqlite3.SQLITE_PRAGMA and name == "table_xinfo")):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        db.set_authorizer(authorize)
        remaining = iter(range(5000))
        db.set_progress_handler(lambda: int(next(remaining, None) is None), 1000)
        tables = db.execute("SELECT name,sql FROM sqlite_schema WHERE type='table' ORDER BY name LIMIT 65").fetchall()
        if len(tables) > 64:
            raise _Limit("Too many SQLite tables. Export selected measurements.")
        for name, schema in tables:
            if mapping and mapping["table"] != name:
                continue
            if name.startswith("sqlite_"):
                continue
            if (not _label(name) or not re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", name)
                    or not schema or not schema.upper().startswith("CREATE TABLE ")):
                out.issue("database", "Nonstandard or virtual table skipped")
                continue
            columns = db.execute(f'PRAGMA table_xinfo("{name}")').fetchall()
            if any(col[6] for col in columns):
                out.issue(name, "Generated or hidden columns skipped with table")
                continue
            key_metric = name.lower() == "metrics"
            selected = [col[1] for col in columns if col[1].lower() in _KNOWN or _WIDE.fullmatch(col[1])
                        or (key_metric and col[1].lower() == "key")]
            if mapping:
                selected = list(mapping["columns"].values())
                if not set(selected) <= {col[1] for col in columns}:
                    raise ValueError
            if not selected:
                out.issue(name, "No recognized columns")
                continue
            projection = ",".join(f'"{key}"' for key in selected)
            cursor = db.execute(f'SELECT {projection} FROM "{name}" NOT INDEXED')
            for index, row in enumerate(cursor, 1):
                out.count()
                where = f"table-{name}/row-{index}"
                if mapping:
                    out.project(where, dict(zip(selected, row)))
                else:
                    out.record(where, list(zip(selected, row)), key_metric=key_metric)


def extract(path: Path, *, suffix: str) -> dict:
    """Extract explicitly named values from a reviewed, stable, regular file copy."""
    out = _Collector()
    suffix = suffix.lower()
    try:
        if suffix in SQLITE:
            _sqlite(Path(path), out)
        elif suffix in SUPPORTED:
            _text(read_file(Path(path), limit=_MAX_TEXT), suffix, out)
        else:
            out.issue("file", "Unsupported observation format")
    except _Limit as err:
        out.issue("file", str(err))
    except (ValueError, OSError, RecursionError, csv.Error, sqlite3.Error, OverflowError):
        out.issue("file", "Unreadable, malformed or oversized input. Review before use.")
    if not out.observations and not out.issues:
        out.issue("file", "No recognized measurements")
    return {"observations": out.observations, "issues": out.issues}
