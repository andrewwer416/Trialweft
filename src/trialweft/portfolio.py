"""Read-only review queue derived from the typed edges of one graph snapshot."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from researchflow.decisions import REVIEW_FIELDS, review_metadata

from .knowledge import KnowledgeGraph, _write_new


_ORDER = ("stale", "blocked", "hold", "undecided", "current")
_LABELS = {"stale": "Evidence changed", "blocked": "Blocked", "hold": "On hold",
           "undecided": "Needs a decision", "current": "Current"}
_NOTICE = ("This offline view reflects the supplied snapshot. Decisions are exploratory. "
           "Review details are self-reported. Names convey no verified identity or approval. "
           "Rebuild after changes. Older snapshots can lack review details, next steps, "
           "limitations and violations. Empty lists do not certify that checks passed.")


def _summary(studies):
    counts = Counter(s["status"] for s in studies)
    return {"studies": len(studies), "unresolved_studies": len(studies) - counts["current"],
            "active_decisions": sum(s["active"] is not None for s in studies),
            "reviews_due": sum(s["review_due"] for s in studies),
            "follow_ups": sum(bool(s["active"] and s["active"]["follow_up"]) for s in studies),
            "superseded_decisions": sum(len(s["superseded"]) for s in studies),
            "violations": sum(len(s["violations"]) for s in studies),
            "status_counts": {state: counts[state] for state in _ORDER}}


def portfolio(graph: KnowledgeGraph, output: Path | None = None) -> dict:
    """Summarize local plans by exact alias and identity. Optionally save private HTML."""
    today = datetime.now(timezone.utc).date().isoformat()
    links = defaultdict(list)
    projects = {alias: {"alias": alias, "title": graph.nodes[f"{alias}:project:root"]["title"],
                        "source": graph.nodes[f"{alias}:project:root"]["source"],
                        "studies": [], "native_plans": [], "documents": 0} for alias in graph.aliases}
    bindings = {}
    for edge in graph.edges:
        source, relation, target = edge["source"], edge["relation"], edge["target"]
        sender, receiver = graph.nodes[source], graph.nodes[target]
        if sender["project"] != receiver["project"]:
            continue
        links[source, relation, receiver["kind"]].append(receiver)
        if (sender["kind"], relation, receiver["kind"]) in {
                ("run", "attempts", "plan"), ("decision", "evaluates", "plan")}:
            if source in bindings:
                raise ValueError("A local run or decision cannot refer to multiple studies")
            bindings[source] = target
            links[target, None, sender["kind"]].append(sender)

    def details(parent, relation, kind):
        return [{"id": n["id"], "text": n["text"]} for n in links[parent, relation, kind]]

    def describe(node):
        key = node["id"]
        review = {}
        for field in REVIEW_FIELDS:
            values = links[key, "records_" + field, field]
            if len(values) > 1:
                raise ValueError(f"Ambiguous {field} for a decision")
            if values:
                review[field] = values[0]["text"]
        return {**node, **review_metadata(review), "follow_up": details(key, "records_follow_up", "follow_up"),
                "limitations": details(key, "has_limitation", "limitation"),
                "violations": details(key, "reports_violation", "violation"),
                "supersedes": [n["id"] for n in links[key, "supersedes", "decision"]]}

    studies = []
    for key, node in graph.nodes.items():
        group = projects[node["project"]]
        if node["kind"] in {"decision", "run"} and key not in bindings:
            raise ValueError("A local run or decision is missing its study in this project")
        if node["kind"] == "document":
            group["documents"] += 1
        if node["kind"] == "research_plan":
            group["native_plans"].append({k: node[k] for k in ("id", "title", "source", "status")})
        if node["kind"] != "plan":
            continue
        active, history = [], []
        for record in links[key, None, "decision"]:
            row = describe(record)
            if any(bindings.get(previous) != key for previous in row["supersedes"]):
                raise ValueError("Decision revisions must belong to the same study")
            (history if row["status"] == "superseded" else active).append(row)
        if len(active) > 1 or (history and not active):
            raise ValueError("Ambiguous decision history for a local plan")
        decision = active[0] if active else None
        status = decision["status"] if decision else "undecided"
        if status not in _ORDER:
            raise ValueError("Unknown local decision status")
        runs = links[key, None, "run"]
        # A stale decision records an older comparison. Never count its breaches
        # against a newer, as-yet unreviewed snapshot comparison.
        unreviewed = status in ("stale", "undecided")
        study = {"project": node["project"], "plan_id": key, "title": node["title"], "status": status,
                 "review_due": bool(decision and "review_on" in decision and decision["review_on"] <= today),
                 "source": node["source"], "protocol": node["text"],
                 "runs": dict(Counter(run["status"] for run in runs)),
                 "inputs": [{k: n[k] for k in ("id", "title", "digest")} for n in links[key, "uses", "dataset"]],
                 "active": decision, "superseded": history,
                 "assessment": "unreviewed" if unreviewed else "recorded",
                 "limitations": (details(key, "has_limitation", "limitation") if unreviewed else decision["limitations"]),
                 "violations": (details(key, "reports_violation", "violation") if unreviewed else decision["violations"])}
        group["studies"].append(study)
        studies.append(study)

    def priority(study):
        return _ORDER.index(study["status"]), not study["review_due"], study["project"], study["plan_id"]

    for group in projects.values():
        group["studies"].sort(key=priority)
        group["summary"] = _summary(group["studies"])
    queue = []
    for study in sorted(studies, key=priority):
        if study["status"] == "current" and not study["violations"] and not study["review_due"]:
            continue
        active = study["active"] or {}
        queue.append({**{k: study[k] for k in ("project", "plan_id", "status", "review_due")},
                      **{k: active[k] for k in REVIEW_FIELDS if k in active},
                      "follow_up": active.get("follow_up", []), "violations": len(study["violations"])})
    result = {"schema_version": "trialweft.portfolio.v1", "snapshot_sha256": graph.digest,
              "as_of_utc": today,
              "notice": _NOTICE, "summary": _summary(studies), "queue": queue, "projects": list(projects.values())}
    if output is not None:
        _write_new(Path(output), _render(result).encode("utf-8"))
    return result


_STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f2f6f5;color:#193539;font:16px/1.55 system-ui,sans-serif;
overflow-wrap:anywhere}main,header>div{max-width:68rem;margin:auto;padding:1.5rem}
header{background:#103d43;color:white}h1,h2,h3,h4,p{margin:.35rem 0 .75rem}h1{font-size:clamp(2rem,5vw,3rem)}
h2{margin-top:2rem}a{color:#006269;text-decoration-thickness:1.5px}header a{color:#b2eee3}
nav,.stats,.row{display:flex;gap:1rem;flex-wrap:wrap;align-items:baseline}.stats>div{flex:1 1 9rem}
.stats b{display:block;font-size:2rem;color:#a1e6d4}article,.panel{background:white;border:1px solid #c9d9d6;
padding:1.25rem;margin:.75rem 0;border-radius:.6rem}article:target{outline:3px solid #00766d}
.row{justify-content:space-between;padding:.65rem 0;border-bottom:1px solid #dce8e6}
.row:last-child{border:0}.status{font-size:.875rem;font-weight:bold;color:#784400;background:#fff0cf;
padding:.25rem .6rem;border-radius:.3rem}.current{color:#135a46;background:#dcf4e9}
small,summary{color:#426167}summary{cursor:pointer;font-weight:600}details{margin:1rem 0}
code{font-size:.85rem}section{scroll-margin-top:1rem}ul{padding-left:1.2rem}
aside{border-left:4px solid #bd570e;padding:.1rem 1rem;background:#fff7ee;margin:1rem 0}
:focus-visible{outline:3px solid #cb6314;outline-offset:3px}
@media print{body{background:white}article{break-inside:avoid}header,header a,.stats b{background:white;color:black}}
"""


def _notes(label, rows):
    if not rows:
        return ""
    items = "".join(f'<li>{escape(row["text"])}</li>' for row in rows)
    return f"<aside><strong>{label}</strong><ul>{items}</ul></aside>"


def _decision(row):
    return (f'<h4>{escape(row["title"])}</h4><p>{escape(row["text"])}</p>'
            f'<small>{escape(row["source"])}</small>')


def _study(study, anchor):
    row = study["active"]
    status = study["status"]
    badge = f'<span class="status {status}">{_LABELS[status]}</span>'
    runs = " · ".join(f"{n} {escape(name)}" for name, n in study["runs"].items()) or "No runs"
    inputs = "".join(f'<li>{escape(n["title"])} <code>{escape(n["digest"])}</code></li>' for n in study["inputs"])
    parts = [f'<article id="{anchor}"><div class="row">{badge} <small>{runs}</small></div>',
             f'<h3>{escape(study["title"])}</h3><small>{escape(study["source"])}</small>']
    if row:
        review = [f"{label} · {escape(row[key])}" for key, label in REVIEW_FIELDS.items() if key in row]
        if review:
            heading = "Review due" if study["review_due"] else "Review details"
            parts.append(f'<aside><strong>{heading} · self-reported</strong><p>{"<br>".join(review)}</p></aside>')
        parts.append(_notes("Recorded next step", row["follow_up"]))
        if status == "stale":
            parts.append(_notes("Reasons to revisit the recorded decision", row["limitations"]))
    label = "Unreviewed comparison" if study["assessment"] == "unreviewed" else "Recorded comparison"
    parts.append(_notes(f"{label} · Limitations", study["limitations"]))
    parts.append(_notes(f"{label} · Candidate limit violations", study["violations"]))
    if row:
        parts.append(f'<details><summary>{escape(row["title"])}</summary>{_decision(row)}</details>')
    parts.append(f'<details><summary>Protocol and {len(study["inputs"])} input versions</summary>'
                 f'<p>{escape(study["protocol"])}</p><ul>{inputs}</ul></details>')
    if study["superseded"]:
        previous = "".join(_decision(old) for old in study["superseded"])
        parts.append(f'<details><summary>Superseded decisions ({len(study["superseded"])})</summary>{previous}</details>')
    return "".join(parts) + "</article>"


def _render(report):
    studies = {s["plan_id"]: s for p in report["projects"] for s in p["studies"]}
    anchors = {key: f"study-{i}" for i, key in enumerate(studies)}
    navigation = "".join(f'<a href="#project-{i}">{escape(group["alias"])}</a>'
                         for i, group in enumerate(report["projects"]))
    stats = "".join(f'<div><b>{report["summary"][field]}</b>{label}</div>' for field, label in (
        ("studies", "Local studies"), ("unresolved_studies", "Unresolved"),
        ("active_decisions", "Active decisions"), ("superseded_decisions", "Superseded"),
        ("reviews_due", "Reviews due"), ("follow_ups", "Next steps"), ("violations", "Limit violations")))
    parts = [f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Review queue · Trialweft</title>
<style>{_STYLE}</style></head><body><header><div><strong>Trialweft / Research portfolio</strong>
<h1>Review queue</h1><p>As of {report["as_of_utc"]} UTC</p><div class="stats">{stats}</div><p>{_NOTICE}</p>
<nav aria-label="Jump to project">{navigation}</nav></div></header><main>
<section id="queue"><h2>Studies needing attention</h2><div class="panel">"""]
    for entry in report["queue"]:
        key = entry["plan_id"]
        label = _LABELS[entry["status"]]
        if entry["review_due"]:
            label += f' · Review due {entry["review_on"]}'
        if "owner" in entry:
            label += f' · {escape(entry["owner"])}'
        if entry["violations"]:
            label += f' · {entry["violations"]} above limit'
        parts.append(f'<div class="row"><a href="#{anchors[key]}">{escape(entry["project"])} · '
                     f'{escape(studies[key]["title"])}</a><strong>{label}</strong></div>')
    if not report["queue"]:
        parts.append("<p>No local studies in this snapshot match the queue criteria.</p>")
    parts.append("</div></section>")
    for i, project in enumerate(report["projects"]):
        parts.append(f'<section id="project-{i}"><h2>{escape(project["title"])} · {escape(project["alias"])}</h2>'
                     f'<small>{escape(project["source"])}</small>')
        for study in project["studies"]:
            parts.append(_study(study, anchors[study["plan_id"]]))
        if not project["studies"]:
            parts.append("<p>No Trialweft studies in this selection.</p>")
        if project["native_plans"]:
            items = "".join(f'<li>{escape(p["title"])} · {escape(p["status"])}<br><small>{escape(p["source"])}</small></li>'
                            for p in project["native_plans"])
            parts.append(f'<details><summary>Native plans outside the local queue</summary><ul>{items}</ul></details>')
        parts.append(f'<p>{project["documents"]} selected documents · <a href="#queue">Return to queue</a></p></section>')
    parts.append(f'<footer>Selected snapshot SHA-256 <code>{report["snapshot_sha256"]}</code></footer></main></body></html>')
    return "".join(parts)
