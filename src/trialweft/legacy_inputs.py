"""Private evidence hints, reviewer classifications and reusable, byte-verified inputs."""

from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from researchflow.hashing import read_file, sha
from .knowledge import ALIAS
from .legacy import BUNDLE, MAX_FILE, _check, _path, _read, _safe_path

INPUTS = {"parameters", "labels", "data", "code"}
REFERENCES = INPUTS | {"commands", "reference"}


def trace(files, pins, captures):
    from .legacy_links import analyze

    def read(item):
        directory = captures[pins[item["source"]]][0]
        raw = read_file(_path(Path(directory) / "objects" / item["digest"]), limit=MAX_FILE)
        _check(sha(raw) == item["digest"], "Evidence changed during inspection")
        return raw

    findings = analyze(files, read)
    for item in files:
        if item["digest"] and item["id"] in findings:
            item["trace"] = findings[item["id"]]


def classify(item, decision):
    """Return only reviewed context for the history. Unselected alternatives stay in the review."""
    role = decision.get("role", "unknown")
    _check(role in REFERENCES | {"results", "unknown"}, "Unknown file role")
    name = decision.get("version", "")
    _check(isinstance(name, str) and (not name or (
        role in INPUTS and item["digest"] and ALIAS.fullmatch(name) and _safe_path(name)
        and name not in {"legacy-history", "mlflow-history", "mlflow-evidence"})), "Choose a short, safe input name and an input role")
    trace = item.get("trace", {})
    links = trace.get("links", [])
    chosen = decision.get("bindings", {})
    _check(isinstance(chosen, dict) and set(chosen) <= {str(i) for i in range(len(links))},
           "Unknown reference")
    bindings = []
    for index, fid in sorted(chosen.items()):
        lead = links[int(index)]
        _check(fid in lead["candidates"] and fid != item["id"], "Choose a listed file for this reference")
        bindings.append({"path": lead["path"], "target": fid})
    reviewed = {}
    if role != "unknown":
        reviewed["role"] = role
    if role == "commands":
        reviewed["documented_commands"] = trace.get("commands", [])
    if bindings:
        reviewed["references"] = bindings
    if name:
        reviewed["version_name"] = name
    return reviewed


def save_versions(project, records, bundles, review, stage):
    """Only selected, explicitly named files cross into usable project inputs."""
    groups = defaultdict(list)
    for item in records:
        if item.get("version_name"):
            groups[item["version_name"]].append(item)
    if not groups:
        return {}
    _check(len(groups) <= 64, "Use at most 64 input versions per trajectory")
    archives = {}
    needed = {f["collection"] for rows in groups.values() for f in rows}
    for bundle in bundles:
        root = _path(bundle)
        _, digest = _read(root / "collection.json", BUNDLE)
        if digest in needed:
            archives[digest] = root
    _check(needed <= archives.keys(), "Supply the original collections for named input files")
    versions = {}
    for name, rows in groups.items():
        first = rows[0]
        _check(all((r["source"], r["role"]) == (first["source"], first["role"]) for r in rows),
               "Use one source and one role per named input in this trajectory")
        with TemporaryDirectory(dir=stage) as scratch:
            for item in rows:
                key = item["digest"]
                _check(_safe_path(item["path"]) and len(key) == 64 and all(c in "0123456789abcdef" for c in key),
                       "Invalid input path or digest")
                path = _path(archives[item["collection"]] / "objects" / key)
                _check(path.lstat().st_nlink == 1, "Linked input object refused")
                raw = read_file(path, limit=MAX_FILE)
                _check(sha(raw) == key, "Input object changed after review")
                target = Path(scratch) / item["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    output.write(raw)
            version = project.datasets.save(name, Path(scratch),
                metadata={"recovered_role": first["role"], "source": first["source"],
                          "collection_sha256": first["collection"], "review_sha256": review},
                message=f'Recovered {first["role"]} from {first["source"]}. Historical use unverified.')
        project.datasets.verify(version["id"])
        versions[name] = version["id"]
        for item in rows:
            item["input_version"] = version["id"]
    return versions
