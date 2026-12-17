"""Self-contained migration review. Source strings are always rendered as text."""

from base64 import b64encode
from hashlib import sha256
from importlib.resources import files
import re

from researchflow.hashing import canonical


# Index literal references from opt-in excerpts only. Reused labels are leads, never assignments.
_TOKEN = re.compile(r"[A-Za-z0-9_./@%:+-]+")
_FULL_COMMIT = re.compile(r"[A-Fa-f0-9]{40}(?:[A-Fa-f0-9]{24})?")


def _display(report):
    index = {}
    for position, source in enumerate(report["files"]):
        for token in _TOKEN.findall(source.get("preview", "")):
            label = token.rstrip(".:")
            if len(label) >= 4:
                key = label.lower() if _FULL_COMMIT.fullmatch(label) else label
                index.setdefault(key, set()).add(position)
    files = []
    for position, source in enumerate(report["files"]):
        rows = []
        for r in source["observations"]:
            # JavaScript cannot represent every 64-bit step or seed as a number.
            row = {k: str(v) if type(v) is int else v for k, v in r.items()}
            leads = {}
            for name in ("commit", "run"):
                term = r[name]
                if name == "commit":
                    if not _FULL_COMMIT.fullmatch(term):
                        continue
                    term = term.lower()
                elif _FULL_COMMIT.fullmatch(term):
                    term = term.lower()
                for i in sorted(index.get(term, ())):
                    if i != position and (i in leads or len(leads) < 5):
                        leads.setdefault(i, []).append(name)
            row["leads"] = [[i, " and ".join(labels)] for i, labels in leads.items()]
            rows.append(row)
        files.append({**source, "observations": rows})
    return {**report, "files": files}


def _script(managed):
    resources = files("trialweft")
    script = resources.joinpath("legacy_view.js").read_text(encoding="utf-8")
    if managed:
        script += "\n" + resources.joinpath("recovery_review.js").read_text(encoding="utf-8")
    return script


def script_hash(managed):
    return b64encode(sha256(_script(managed).encode()).digest()).decode()


def render(report, template, *, managed=None):
    from .legacy_advice import _questions
    from .legacy_mapping import template as mapping_template
    prompts = _questions(report, report["collections"], include_files=True)
    resources = files("trialweft")
    page = resources.joinpath("legacy_view.html").read_text(encoding="utf-8")
    script = _script(bool(managed))
    digest = script_hash(bool(managed))
    payload = [_display(report), template, prompts, mapping_template(report["files"])]
    if managed:
        payload.append(managed)
        page = (page.replace("script-src ", "connect-src 'self'; script-src ")
                .replace("Historical review · Offline", "Historical review · Workspace")
                .replace("The apply command creates a separate notebook per trajectory by default. Use --project-name to keep them in one notebook.", "Each trajectory gets its own historical dataset in one new project.")
                .replace("Download your choices before closing this page.", "Save your draft before leaving.")
                .replace("Download your choices before leaving.", "Save a draft or download your choices before leaving.")
                .replace('<div id="stats">', """<section id="recovery-actions">
<div class="row"><a href="/recovery">← Recovery</a><strong id="review-name"></strong>
<button id="draft" class="quiet">Save draft</button><button id="finish">Create project</button></div>
<p role="status" id="saved"></p></section><div id="stats">"""))
    data = canonical(payload).decode().replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return page.replace("@@HASH@@", digest).replace("@@CODE@@", script).replace("@@PAYLOAD@@", data).encode()
