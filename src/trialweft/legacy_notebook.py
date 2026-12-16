"""Read bounded plain-text notebook outputs as claims without executing or rendering cells."""

from researchflow.hashing import read_file, read_json, sha
from .legacy_extract import _Collector, _Limit, _MAX_TEXT, _log_items, _json
from .graph_documents import _CREDENTIAL


def _lines(value):
    if isinstance(value, list) and all(isinstance(s, str) for s in value):
        value = "".join(value)
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError
    return value


def _output(output):
    if not isinstance(output, dict):
        raise ValueError
    if output.get("output_type") == "stream" and output.get("name") in ("stdout", "stderr"):
        return _lines(output.get("text"))
    if output.get("output_type") == "execute_result" and isinstance(output.get("data"), dict):
        plain = output["data"].get("text/plain")
        return None if plain is None else _lines(plain)
    return None


def _read_cells(cells, out):
    previous = None
    seen = set()
    for index, cell in enumerate(cells, 1):
        pos = f"cell-{index}"
        if not isinstance(cell, dict):
            out.issue(pos, "Malformed cell")
            continue
        if cell.get("cell_type") != "code":
            continue
        count = cell.get("execution_count")
        if type(count) is not int or not 0 < count <= 2**53-1:
            count = None
        else:
            if count in seen:
                out.issue(pos, "Repeated execution count")
            if previous is not None and count < previous:
                out.issue(pos, "Execution counts out of order")
            previous = count
            seen.add(count)
        outputs = cell.get("outputs")
        if not isinstance(outputs, list):
            out.issue(pos, "Missing output list")
            continue
        if outputs and count is None:
            out.issue(pos, "Stored output has no usable execution count")
        try:
            source = _lines(cell.get("source"))
            source_id = sha(source.encode()) if source else ""
        except ValueError:
            source_id = ""
        for number, output in enumerate(outputs, 1):
            marker = f"{pos}/output-{number}"
            out.count()
            try:
                text = _output(output)
            except ValueError:
                out.issue(marker, "Malformed notebook output")
                continue
            if text is None:
                out.issue(marker, "Rich, error or unsupported output skipped")
                continue
            if isinstance(output, dict) and "execution_count" in output and (
                    type(output["execution_count"]) is not int or output["execution_count"] != count):
                out.issue(marker, "Result and cell execution counts disagree")
            for i, line in enumerate(text.splitlines(), 1):
                where = f"{marker}/line-{i}"
                out.count()
                if not line.strip():
                    continue
                if len(line) > 128 * 1024 or _CREDENTIAL.search(line):
                    out.issue(where, "Long or sensitive notebook line skipped")
                    continue
                if line.lstrip().startswith(("{", "[")):
                    try:
                        data = _json(line)
                        if not isinstance(data, dict):
                            raise ValueError
                        items = list(data.items())
                    except (ValueError, RecursionError):
                        out.issue(where, "Invalid or unsupported JSON output")
                        continue
                else:
                    items = _log_items(line)
                if not items:
                    continue
                start = len(out.observations)
                try:
                    out.record(where, items)
                finally:
                    for row in out.observations[start:]:
                        row["notebook"] = {"execution_count": count, "saved_source_sha256": source_id}


def extract(path):
    out = _Collector()
    try:
        doc = read_json(read_file(path, limit=_MAX_TEXT))
        if not isinstance(doc, dict) or doc.get("nbformat") != 4 or not isinstance(doc.get("cells"), list):
            raise ValueError
        if len(doc["cells"]) > 2000:
            raise _Limit("Too many notebook cells. Export a smaller selection.")
        out.issue("file", "Stored notebook outputs may predate the saved code or depend on hidden state")
        _read_cells(doc["cells"], out)
    except _Limit as err:
        out.issue("file", str(err))
    except (OSError, RecursionError, ValueError, OverflowError):
        out.issue("file", "Unreadable notebook. Use a small version 4 notebook or a reviewed export.")
    return {"observations": out.observations, "issues": out.issues}
