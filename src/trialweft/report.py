"""Read-only decision report with no scripts, external assets or project file serving."""

from datetime import datetime, timezone
from html import escape as h
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.resources import files
import json
import os
from pathlib import Path
from statistics import mean

from researchflow.decisions import REVIEW_FIELDS

from .project import Project

POLICY = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
LOGO = """<svg viewBox="0 0 32 32" width="32" height="32" aria-hidden="true">
<g fill="none" stroke="currentColor" stroke-width="3.6" stroke-linejoin="round">
<path d="M2 9h10l9 14h9M2 23h10l9-14h9"/><path d="M2 16h28" stroke="#7fdacf"/></g></svg>"""


def _details(label, data):
    text = h(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
    return f"<details><summary>{h(label)}</summary><pre>{text}</pre></details>"


def _comparison(comp):
    metric = h(comp["metric"])
    pairs = comp["pairs"]
    if comp["blockers"]:
        return '<h3>Comparison blocked</h3>' + "".join(f"<p>{h(msg)}</p>" for msg in comp["blockers"])
    values = {arm: mean(pair[arm] for pair in pairs) for arm in ("baseline", "candidate")}
    cap = max(map(abs, values.values())) or 1
    bars = ""
    for arm, value in values.items():
        bar = f'<div class="track"><div style="width:{100 * (value / cap):.3f}%"></div></div>' if min(values.values()) >= 0 else ""
        bars += f'<div class="row {arm}"><span>{arm.capitalize()}</span>{bar}<b>{value:.5g}</b></div>'
    result = "Met" if comp.get("primary_met", comp["met"]) else "Missed"
    limits = ""
    for key, cap in comp.get("candidate_limits", {}).items():
        failed = sum(item["metric"] == key for item in comp["violations"])
        limits += f'<p class="notice">{h(key)} ≤ {cap:.5g} · {failed} of {len(pairs)} exceeded the limit</p>'
    direction = "increase" if comp["direction"] == "maximize" else "decrease"
    pair_rows = "".join(f'<tr><td>{p["seed"]}</td><td>{p["baseline"]:.5g}</td>'
                        f'<td>{p["candidate"]:.5g}</td><td>{p["delta"]:+.5g}</td></tr>' for p in pairs)
    return f"""<h3>{metric} <small>Mean · {len(pairs)} pairs</small></h3>{bars}
        <div class="diff"><b>Δ {comp["mean_delta"]:+.5g}</b> &nbsp; {result} the required {direction} of more than {comp["margin"]:.5g}</div>
        {limits}<details><summary>Paired results</summary>
        <div class="table"><table><thead><tr><th>Seed</th><th>Baseline</th><th>Candidate</th><th>Δ</th></tr></thead>
        <tbody>{pair_rows}</tbody></table></div></details>"""


def _decision(row):
    comp = row["comparison"]
    state = h(row["status"])
    labels = {"retain": "Retain baseline", "advance": "Advance for review", "reject": "Reject candidate", "hold": "Hold"}
    reasons = "".join(f'<p class="notice">{h(msg)}</p>' for msg in row["reasons"])
    follow = f'<aside><strong>Next question</strong>{h(row["follow_up"])}</aside>' if row["follow_up"] else ""
    review = "".join(f"<p>{label} · {h(row[field])}</p>" for field, label in REVIEW_FIELDS.items() if field in row)
    if review:
        review = f"<aside><strong>Self-reported review details</strong>{review}</aside>"
    return f"""<article><div class="title"><span class="tag">{labels[row["disposition"]]}</span>
        <span class="state {state}">{state.capitalize()}</span>
        <a href="#plan-{row["plan_id"]}">View study ↗</a></div>
        <h2>{h(comp["question"])}</h2>{reasons}
        <div class="columns"><div><p>{h(row["rationale"])}</p>{follow}{review}</div>
        <div class="chart">{_comparison(comp)}</div></div>
        {_details("Decision record · " + row["id"][:12], row)}</article>"""


def render(project: Project) -> bytes:
    queue = project.decisions.queue()
    plans = project.experiments.plans()
    runs = project.experiments.runs()
    datasets = project.datasets.list()
    name = h(project.name)
    timestamp = datetime.now(timezone.utc).strftime("%d %b %Y · %H:%M UTC")
    css = files("trialweft").joinpath("report.css").read_text(encoding="utf-8")
    summary = " · ".join(f"{n} {single if n == 1 else plural}" for n, single, plural in (
        (len(plans), "study", "studies"), (len(runs), "run", "runs"),
        (len(datasets), "dataset version", "dataset versions")))
    decisions = "".join(map(_decision, queue)) or "<p>Record a decision to see its evidence and next question here.</p>"
    studies = ""
    for plan in plans:
        attempts = [r for r in runs if r["plan_id"] == plan["id"]]
        links = " ".join(f'<a href="#data-{version}">{h(role)} · {version[:12]}</a>'
                         for role, version in sorted(plan["inputs"].items()))
        studies += f"""<article id="plan-{plan["id"]}"><h3>{h(plan["question"])}</h3>
            <p>{len(attempts)} runs &nbsp; / &nbsp; {h(plan["metric"])} &nbsp; / &nbsp; {links}</p>
            {_details("Protocol · " + plan["id"][:12], plan)}"""
        for run in attempts:
            status = run["status"]
            label = f'{run["arm"].capitalize()} · seed {run["seed"]} · {status} · {run["id"][:12]}'
            studies += _details(label, run)
        studies += "</article>"
    versions = ""
    for row in datasets:
        parents = "".join(f' · <a href="#data-{pid}">Parent {pid[:12]}</a>' for pid in row["parents"])
        versions += f"""<article id="data-{row["id"]}"><h3>{h(row["name"])} <small>{row["file_count"]} {"file" if row["file_count"] == 1 else "files"} · {row["size"]:,} bytes</small></h3>
            <p>{h(row["message"])}{parents}</p>{_details("Version · " + row["id"][:12], row)}</article>"""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
        <meta http-equiv="Content-Security-Policy" content="{POLICY}">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>{name} · Trialweft</title><style>{css}</style></head>
        <body><header><nav><b>{LOGO}Trialweft</b><a href="#decisions">Decisions</a>
        <a href="#studies">Studies</a><a href="#data">Datasets</a></nav></header>
        <main><div class="heading"><span>Research notebook</span><time>{timestamp}</time></div>
        <h1>{name}</h1><p>{summary}</p>
        <section id="decisions"><div class="heading"><span>Decisions · {len(queue)}</span>
        <small>Exploratory · No formal approval</small></div>{decisions}</section>
        <section id="studies"><div class="heading">Studies · {len(plans)}</div>{studies or '<p>No plans yet.</p>'}</section>
        <section id="data"><div class="heading">Dataset versions · {len(datasets)}</div>{versions or '<p>No datasets yet.</p>'}</section>
        <footer>Trialweft &nbsp; / &nbsp; Local research snapshot · {timestamp}</footer></main></body></html>""".encode()


def export(project: Project, output: Path) -> dict:
    if output.resolve().is_relative_to(project.root):
        raise ValueError("Write reports outside .trialweft")
    body = render(project)
    with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(body)
    return {"report": str(output.resolve()), "bytes": len(body)}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        hosts = self.headers.get_all("Host", [])
        allowed = {f"{name}:{self.server.server_port}" for name in ("localhost", "127.0.0.1")}
        if len(hosts) != 1 or hosts[0] not in allowed:
            return self.send_error(421)
        if self.path != "/":
            return self.send_error(404)
        try:
            data = render(self.server.project)
        except (KeyError, ValueError, TypeError, OSError):
            return self.send_error(503, "Project data could not be checked")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", POLICY + "; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)


def server(project: Project, port: int):
    if not 0 <= port <= 65535:
        raise ValueError("Choose port 0–65535")
    http = HTTPServer(("127.0.0.1", port), _Handler)
    http.project = project
    return http


def serve(project: Project, port: int):
    with server(project, port) as http:
        print(f"Open http://127.0.0.1:{http.server_port}/ for this local project. Ctrl+C stops the server.", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
