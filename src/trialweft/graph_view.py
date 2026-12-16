"""Export a self-contained, offline graph viewer. Render all source content as text."""

from base64 import b64encode
import hashlib
from importlib.resources import files
from pathlib import Path

from researchflow.hashing import canonical
from .knowledge import KnowledgeGraph, _write_new


def render(graph: KnowledgeGraph) -> bytes:
    resources = files("trialweft")
    template = resources.joinpath("graph_view.html").read_text(encoding="utf-8")
    script = resources.joinpath("graph_view.js").read_text(encoding="utf-8")
    digest = b64encode(hashlib.sha256(script.encode()).digest()).decode()
    data = canonical({**graph.payload(), "sha256": graph.digest}).decode()
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return template.replace("@@HASH@@", digest).replace("@@SCRIPT@@", script).replace("@@DATA@@", data).encode()


def export(graph: KnowledgeGraph, path: Path) -> dict:
    data = render(graph)
    _write_new(path, data)
    return {"viewer": str(path.resolve()), "bytes": len(data), **graph.stats()}
