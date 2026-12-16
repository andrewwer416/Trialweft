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


def render(report, template):
    from .legacy_advice import _questions
    from .legacy_mapping import template as mapping_template
    prompts = _questions(report, report["collections"], include_files=True)
    resources = files("trialweft")
    page = resources.joinpath("legacy_view.html").read_text(encoding="utf-8")
    script = resources.joinpath("legacy_view.js").read_text(encoding="utf-8")
    digest = b64encode(sha256(script.encode()).digest()).decode()
    data = canonical([_display(report), template, prompts, mapping_template(report["files"])]).decode().replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return page.replace("@@HASH@@", digest).replace("@@CODE@@", script).replace("@@PAYLOAD@@", data).encode()
