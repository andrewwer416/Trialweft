"""Version an entire approved data directory without interpreting its contents as results."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from importlib.resources import files
from string import Template

from researchflow.datasets import _inventory
from researchflow.hashing import canonical, sha
from .knowledge import ALIAS
from .legacy import _safe_path
from .legacy_intake import scan
from .legacy_inputs import INPUTS
from .report import LOGO


class InputError(ValueError):
    """User-facing validation feedback."""


def page(project, identity):
    resources = files("trialweft")
    script = resources.joinpath("inputs.js").read_text(encoding="utf-8")
    css = resources.joinpath("report.css").read_text(encoding="utf-8")
    html = Template(resources.joinpath("inputs.html").read_text(encoding="utf-8"))
    return html.substitute(logo=LOGO, project=escape(project.name), url="/projects/" + identity,
                           css=css, script=script).encode(), b64encode(sha256(script.encode()).digest()).decode()


def _inspect(folder):
    if (folder / "collection.json").exists() and (folder / "objects").exists():
        raise InputError("Use Recovery for collections. Choose a dedicated folder of original inputs.")
    try:
        rows, _, skipped = scan(folder)
    except ValueError:
        raise InputError("Use a smaller dedicated folder of up to 50,000 files and 100,000 entries.") from None
    skipped.pop("over 128 MiB", None)
    if skipped or not rows:
        reasons = ", ".join(f"{k} ({v})" for k, v in skipped.items()) or "empty folder"
        raise InputError("Use a separate folder containing only regular data files. Scan found " + reasons + ".")
    inventory = _inventory(folder)
    if {r["path"] for r in rows} != inventory.keys():
        raise InputError("Folder changed while scanning. Try again.")
    stamp = {name: info for name, (_, info) in inventory.items()}
    return {"count": len(rows), "bytes": sum(info[2] for info in stamp.values()),
            "examples": sorted(inventory)[:12], "stamp": sha(canonical(stamp))}, inventory


def dispatch(recovery, project, data):
    roots = recovery._sources()
    action = data["action"]
    if action == "list":
        versions = [{"id": r["id"], "name": r["name"]} for r in project.datasets.list()
                    if r["metadata"].get("recovered_role") in tuple(INPUTS)]
        return {"sources": {alias: root.name for alias, root in roots.items()}, "versions": versions}
    alias = data["source"]
    if alias not in roots or action not in ("scan", "save"):
        raise InputError("Select an available recovery folder.")
    summary, inventory = _inspect(roots[alias])
    if action == "scan":
        return summary
    if summary["stamp"] != data["stamp"]:
        raise InputError("The folder changed after the scan. Scan it again before saving.")
    name, role = data["name"], data["role"]
    if (not ALIAS.fullmatch(name) or not _safe_path(name) or role not in INPUTS or
            name in {"legacy-history", "mlflow-history", "mlflow-evidence"}):
        raise InputError("Choose a simple dataset name and a valid input role.")
    parent = data.get("parent", "")
    if parent:
        if project.datasets.get(parent)["metadata"].get("recovered_role") not in tuple(INPUTS):
            raise InputError("Choose a reusable input as the parent.")
        project.datasets.verify(parent)
    result = project.datasets.save(name, roots[alias], parents=[parent] if parent else [],
        message=f"Recovered {role} folder. Historical use unverified.",
        metadata={"source": alias, "recovered_role": role}, expected_inventory=inventory)
    project.datasets.verify(result["id"])
    return {"id": result["id"], "files": len(result["files"])}
