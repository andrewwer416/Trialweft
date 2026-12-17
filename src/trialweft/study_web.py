"""Pin reviewed inputs for a new paired comparison in a managed project."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from importlib.resources import files
import re
from string import Template

from researchflow.hashing import DIGEST

from .graph_documents import _CREDENTIAL
from .report import LOGO
from .viewer import POLICY


class StudyError(ValueError):
    """Validation feedback suitable for display in the workspace."""


def _url(identity):
    if not isinstance(identity, str) or not re.fullmatch("[a-f0-9]{32}", identity):
        raise StudyError("Open a saved workspace project.")
    return "/projects/" + identity


def _history(row):
    return row["name"] in {"legacy-history", "mlflow-history"} or "legacy_schema" in row["metadata"]


def _version(row, url):
    version = row["id"]
    name = escape(row["name"])
    n = row["file_count"]
    caption = f'{n:,} {"file" if n == 1 else "files"} · {row["size"]:,} bytes'
    export = f'<a download href="{url}/datasets/{version}/dvc.zip">Download DVC ZIP</a>'
    if _history(row):
        title = escape(str(row["metadata"].get("trajectory") or row["metadata"].get("name") or name)[:128])
        return f'''<div class="version"><div><b>{title}</b> · {name}
            <small>{caption} · {version[:12]}</small></div>{export}</div>'''
    role = row["metadata"].get("recovered_role")
    if role not in ("data", "parameters", "labels", "code"):
        role = name if name[0].isalnum() else "input" + name
    source = row["metadata"].get("source")
    if isinstance(source, str) and source:
        caption += " · " + escape(source[:128])
    message = escape(row["message"][:240])
    return f'''<div class="version">
        <div><label class="choose"><input type="checkbox" value="{version}"><b>{name}</b>
          <code>{version[:12]}</code></label><small>{caption}</small>
          <details><summary>Version details</summary><p>{message}</p><code>{version}</code></details></div>
        <label>Input role<input type="text" value="{role}" maxlength="128" required disabled
          aria-label="Role for {name} {version[:12]}"></label>{export}</div>'''


def page(project, identity):
    """Return a private standalone page and the exact CSP hash of its script."""
    url = _url(identity)
    resources = files("trialweft")
    script = resources.joinpath("study.js").read_text(encoding="utf-8")
    digest = b64encode(sha256(script.encode()).digest()).decode()
    css = resources.joinpath("report.css").read_text(encoding="utf-8")
    template = Template(resources.joinpath("study.html").read_text(encoding="utf-8"))
    versions, history = [], []
    for row in sorted(project.datasets.list(), key=lambda r: (r["name"].casefold(), r["id"])):
        (history if _history(row) else versions).append(_version(row, url))
    html = template.substitute(
        policy=POLICY + f"; script-src 'sha256-{digest}'; connect-src 'self'",
        logo=LOGO, css=css, script=script, project=escape(project.name), url=url,
        versions="".join(versions) or "<p>No reusable inputs yet. Save a dataset version to begin.</p>",
        search_hidden="hidden" if len(versions) < 8 else "",
        history="".join(history), history_hidden="" if history else "hidden",
        disabled="" if versions else "disabled")
    return html.encode(), digest


def create(project, data):
    """Only the project URL selects the experiment store and input namespace."""
    url = _url(project.path.name)
    fields = {"question", "metric", "direction", "margin", "seeds", "inputs"}
    if not isinstance(data, dict) or data.keys() != fields:
        raise StudyError("Reload the study page and complete all fields.")
    inputs = data["inputs"]
    if not isinstance(inputs, dict) or not 1 <= len(inputs) <= 128:
        raise StudyError("Choose 1–128 named input versions.")
    if any(not isinstance(text, str) or _CREDENTIAL.search(text)
           for text in (data["question"], data["metric"], *inputs)):
        raise StudyError("Use plain text without credentials or private URLs.")
    # Browser clients send decimal strings to preserve every signed 64-bit seed.
    raw = data["seeds"]
    if not isinstance(raw, list) or not raw or any(
            type(s) is not int and not (isinstance(s, str) and re.fullmatch(r"-?[0-9]{1,19}", s)) for s in raw):
        raise StudyError("Specify a list of integer seeds for the paired study.")
    seeds = [int(s) for s in raw]
    if len(set(seeds)) != len(seeds) or any(not -(2**63) <= s < 2**63 for s in seeds):
        raise StudyError("Use distinct signed 64-bit integers for the paired seeds.")
    if any(not isinstance(v, str) or not DIGEST.fullmatch(v) for v in inputs.values()):
        raise StudyError("Choose an exact version from this project.")
    for version in set(inputs.values()):
        try:
            dataset = project.datasets.get(version)
        except (ValueError, OSError):
            raise StudyError("A selected version is unavailable. Reload and check this project.") from None
        if _history(dataset):
            raise StudyError("Choose reusable input files. Historical summaries are unverified evidence.")
    try:
        plan = project.experiments.plan(data["question"], inputs=inputs, metric=data["metric"],
                                        direction=data["direction"], margin=data["margin"], seeds=seeds)
    except (ValueError, OSError):
        raise StudyError("Check the input files and margin. Begin role and metric names with a letter or digit "
                         "and use simple labels such as images or test_accuracy.") from None
    return {"id": plan["id"], "url": url + "#plan-" + plan["id"]}


def export_inputs(project, identity, folder):
    """Build verified role directories for a new run in a private staging directory."""
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from researchflow.hashing import canonical
    from . import dvc

    plan = project.experiments.get_plan(identity)
    data = folder / "data"
    data.mkdir(mode=0o700, parents=True)
    index, names = {}, set()
    for i, (role, version) in enumerate(sorted(plan["inputs"].items()), 1):
        name = role
        if not dvc._output_name(name) or name.casefold() in names:
            name = f"input-{i}"
            while name.casefold() in names:
                name += "_"
        names.add(name.casefold())
        with TemporaryDirectory(dir=folder.parent) as temp:
            part = Path(temp) / "version"
            receipt = dvc.export(project, version, part, name=name)
            for key in ("path", "pointer"):
                (part / receipt[key]).rename(folder / receipt[key])
            index[role] = {key: receipt[key] for key in ("id", "path", "pointer", "pointer_sha256", "size", "nfiles")}
    (data / ".gitignore").write_text("".join(f"/{Path(r['path']).name}\n" for r in index.values()), encoding="ascii")
    (folder / "study.json").write_bytes(canonical({"schema_version": "trialweft.study-inputs.v1",
                                                  "plan": plan, "inputs": index}))
    (folder / "README.txt").write_text(
        "These copies are pinned to the plan in study.json. Review all code before use.\n"
        "Keep the input folders unchanged. Put new experiments and outputs in a separate directory.\n"
        "Run the baseline and candidate on each planned seed and record fresh measurements.\n"
        "The .dvc pointers describe the local files. No registry, cache or remote was updated.\n",
        encoding="utf-8")
