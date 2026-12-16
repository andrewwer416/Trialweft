"""Build a coherent offline library from a single inventory. No persistent service."""

from collections import Counter
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from researchflow.datasets import _rename_new
from researchflow.hashing import canonical, read_file, sha
from .graph_view import render
from .knowledge import KnowledgeGraph, _write_new
from .portfolio import portfolio


def _link(node, label):
    return f'<a href="knowledge.html#node={quote(node, safe="")}">{escape(label)}</a>'


def _page(graph, review, changes):
    counts = Counter(n["project"] for n in graph.nodes.values())
    projects = []
    studies = []
    for project in review["projects"]:
        alias = project["alias"]
        items = project["studies"]
        root = graph.nodes[alias + ":project:root"]
        projects.append(f'<li>{_link(root["id"], alias)}<span>{counts[alias]:,} nodes</span></li>')
        for study in items:
            decision = study["active"]
            label = decision["title"] if decision else study["title"]
            record = decision["id"] if decision else study["plan_id"]
            flags = []
            if study["review_due"]:
                flags.append("Review due")
            if study["violations"]:
                flags.append(f'{len(study["violations"])} above limit')
            status = " · ".join(flags) if flags else study["status"].capitalize()
            cls = "alert" if flags or study["status"] != "current" else "ok"
            studies.append(f'<article><small>{escape(alias)}</small><strong>{_link(record, label)}</strong>'
                           f'<span class="{cls}">{escape(status)}</span></article>')
    totals = review["summary"]
    summary = "".join(f'<div><b>{number:,}</b>{label}</div>' for number, label in [
        (len(projects), "Sources"), (totals["studies"], "Local studies"), (len(review["queue"]), "Need attention"),
        (len(graph.nodes), "Graph nodes"), (len(graph.edges), "Connections")])
    delta = ""
    if changes is not None:
        delta = (f'<p>Since the previous snapshot · {len(changes["added"]):,} nodes added, '
                 f'{len(changes["removed"]):,} removed, {len(changes["modified"]):,} modified. '
                 '<a href="changes.json">Inspect changes</a></p>')
    style = """*{box-sizing:border-box}body{margin:0;background:#f4f5ef;color:#15313a;font:16px/1.5 system-ui,sans-serif}
    header{background:#122e37;color:#fff}header>div,main{max-width:1110px;margin:auto;padding:28px 5%}
    header>div{padding-block:17px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px}
    header span{font-size:14px;color:#b8d5d1}h1,h2{font:normal 40px/1.14 Georgia,serif;margin:0 0 12px}
    h2{font-size:26px;margin-top:28px}a{color:#00695d;text-underline-offset:3px}a:hover{color:#a34a00}
    nav,.stats{display:flex;gap:12px;flex-wrap:wrap}nav a{padding:10px 16px;border-radius:8px;
    text-decoration:none;border:1px solid #00695d;font-weight:600}nav a:first-child{background:#00695d;color:white}
    .stats{margin:24px 0;font-size:14px;color:#52656a}.stats div{min-width:110px;flex:1;border-top:1px solid #bbc9c4;padding-top:10px}
    .stats b{display:block;color:#15313a;font-size:26px}article,li{background:white;padding:15px;display:flex;
    gap:12px;align-items:center;flex-wrap:wrap;overflow-wrap:anywhere;border:1px solid #d8dfdc;border-radius:9px;margin-bottom:6px}
    article strong{font-weight:600;flex:1;min-width:min(230px,100%)}small{width:115px;font-weight:bold;color:#52656a}
    .alert,.ok{font-weight:600;font-size:13px;border-radius:5px;background:#dbefe8;color:#00695d;padding:4px 9px}
    .alert{background:#ffead3;color:#8c4108}ul{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(250px,100%),1fr));gap:8px;padding:0}
    li{justify-content:space-between;margin:0;font-size:14px}li span,footer{font-size:13px;color:#52656a}
    footer{margin-top:32px;overflow-wrap:anywhere}p{max-width:75ch}"""
    section = '<h2>Local studies</h2>' + "".join(studies) if studies else ""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Research library · Trialweft</title>
<style>{style}</style><header><div><b>Trialweft</b><span>Private snapshot · {review["as_of_utc"]} UTC</span></div></header>
<main><h1>Research library</h1><p>Trace a finding to its sources or check the queue for work that needs attention.
Local decisions are exploratory. Rebuild the library to see new evidence.</p>
<nav><a href="knowledge.html">Explore the graph</a><a href="review.html">Review queue</a></nav>
<div class="stats">{summary}</div>{delta}{section}<h2>All sources</h2><ul>{"".join(projects)}</ul>
<footer>Keep this directory private. The snapshot contains unencrypted research data.<br>
Graph SHA-256 · {graph.digest}<br><a href="receipt.json">File inventory</a></footer></main></html>""".encode()


def refresh(catalog: Path, destination: Path, *, projects=None, previous=None, expected=None):
    """Stage graph, dashboard, changes and checksums together. Fail without replacing previous work."""
    output = Path(destination).absolute()
    if (output.exists() or not output.parent.is_dir() or ".trialweft" in output.parts
            or any(p.is_symlink() for p in (output, *output.parents))):
        raise ValueError("Choose a new library directory outside project metadata under an existing parent")
    if expected is not None and previous is None:
        raise ValueError("A previous digest requires a previous snapshot")
    old = KnowledgeGraph.load(previous, expected=expected) if previous else None
    graph = KnowledgeGraph.build(catalog, projects=projects)
    if old and old.aliases != graph.aliases:
        raise ValueError("Choose a previous snapshot with exactly the same project aliases")
    changes = old.changes(graph) if old else None
    with TemporaryDirectory(dir=output.parent) as name:
        stage = Path(name)
        graph.save(stage / "knowledge.json")
        _write_new(stage / "knowledge.html", render(graph))
        review = portfolio(graph, stage / "review.html")
        _write_new(stage / "review.json", canonical(review))
        if changes is not None:
            _write_new(stage / "changes.json", canonical(changes))
        _write_new(stage / "index.html", _page(graph, review, changes))
        files = {path.name: sha(read_file(path, limit=path.stat().st_size)) for path in sorted(stage.iterdir())}
        receipt = {"schema_version": "trialweft.library.v1", "graph_sha256": graph.digest,
                   "previous_sha256": old.digest if old else None, "as_of_utc": review["as_of_utc"],
                   "summary": review["summary"], "files": files}
        _write_new(stage / "receipt.json", canonical(receipt))
        _rename_new(name, output)
    return {**receipt, "receipt_sha256": sha(canonical(receipt)), "index": str(output / "index.html")}
