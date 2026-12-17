"""Private, read-only overview of one reviewed historical migration."""

from html import escape
from urllib.parse import quote


_STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f3f5ef;color:#17363d;font:15px/1.5 system-ui,sans-serif;
overflow-wrap:anywhere}header{background:#112e37;color:white}main,header>div{margin:auto;max-width:1170px;
padding:28px 4%}header>div,.line,nav{display:flex;align-items:center;justify-content:space-between;
gap:10px;flex-wrap:wrap}header>div{padding-block:15px}header b{font-size:21px;letter-spacing:-.7px}
header span{color:#bededa}main{padding-bottom:50px}h1,h2,h3{font:normal 38px/1.14 Georgia,serif;
letter-spacing:-.03em;margin:8px 0}h2{font-size:27px;margin-top:26px}h3{font-size:25px;margin:0}
p,ol{max-width:82ch;color:#405b60;margin:8px 0}ol{padding-left:22px}li{margin-bottom:6px}
a,summary{color:#00695f;font-weight:600;text-underline-offset:3px;cursor:pointer}
a:hover,summary:hover{color:#a04d13}a:focus-visible,summary:focus-visible{outline:3px solid #d98d36}
small{font-size:12px;font-weight:700;letter-spacing:1px;text-transform:uppercase;color:#006e61}
nav{justify-content:flex-start;margin:18px 0}nav a{border:1px solid #aec9c3;border-radius:8px;
padding:9px 15px;background:#fff;text-decoration:none}nav a:first-child{background:#00695f;color:white}
.stats,.cards{display:grid;gap:16px}.stats{grid-template-columns:repeat(4,1fr);margin:23px 0 15px}
.stats div{border-top:1px solid #acbfb7;padding:8px 0;color:#456466}.stats b{display:block;font-size:28px;color:#17363d}
.gaps{background:#fff2db;color:#774610;padding:13px 16px;border-radius:9px}.cards{grid-template-columns:repeat(auto-fit,minmax(min(100%,410px),1fr))}
article{min-width:0;background:white;padding:20px;border:1px solid #d1dcd7;border-radius:13px}
article p,details,footer{font-size:14px}article .line a{font-size:14px}
.entry{border-top:1px solid #d1dcd7;padding:12px 0}.entry b{font-size:17px}
.meta,footer{color:#496166;font-size:13px}details{margin-top:8px}
aside{background:#e0ede7;border-radius:12px;margin-top:20px;padding:18px 22px}
aside h2{margin-top:0}footer{margin-top:20px}code{font-size:12px;user-select:all}
@media(max-width:650px){.stats{grid-template-columns:1fr 1fr;gap:8px}h1{font-size:32px}
article,aside{padding:16px}nav a{font-size:14px;padding:8px 10px}}
"""


def _text(value, limit=240):
    text = str(value)
    return escape(text if len(text) <= limit else text[:limit - 1] + "…")


def _entry(file, row):
    parts = ['<div class="entry">']
    if row:
        run = row["run"] or "Unknown run"
        branch = row["branch"] or "unknown"
        commit = row["commit"] or "unknown"
        seed = row["seed"] if row["seed"] is not None else "unknown"
        step = row["step"] if row["step"] is not None else "unknown"
        parts.append(f'<b>{_text(row["metric"])} = {_text(row["value"])}</b>'
                     f'<p>{_text(run)} · Seed {_text(seed)} · Step {_text(step)}<br>'
                     f'Reported branch <strong>{_text(branch)}</strong> · Commit <code>{_text(commit, 12)}</code></p>')
    else:
        parts.append("<b>File reference</b>")
    location = f'{file["source"]} / {file["path"]}'
    if row:
        location += " · " + row["locator"]
    parts.append(f'<div class="meta">{_text(location)}</div>')
    if "interpretation" in file:
        mapping = file["interpretation"]
        parts.append(f'<p>Reviewer-defined metric · {_text(mapping["units"])} · {_text(mapping["basis"])}</p>')
    if row:
        for assessment in row.get("assessments", [])[:4]:
            origin = assessment["origin"]
            parts.append(f'<p>Code hypothesis · {_text(assessment["position"])} · {_text(origin["source"])} / '
                         f'{_text(origin["path"])} · {_text(assessment["note"])}</p>')
    annotation = row.get("annotation") if row else None
    if annotation:
        parts.append(f'<p>Reviewer · {_text(annotation["note"])}</p>')
        if annotation["reference"]:
            ref = annotation["reference"]
            parts.append(f'<p>Support · {_text(ref["source"])} / {_text(ref["path"])}</p>')
    issues = file["issues"] + (row["issues"] if row else [])
    if issues:
        shown = "".join(f"<li>{_text(issue)}</li>" for issue in issues[:6])
        parts.append(f'<details><summary>Review flags ({len(issues)})</summary><ul>{shown}</ul>'
                     + ("More flags in the graph." if len(issues) > 6 else "") + "</details>")
    return "".join(parts) + "</div>"


def _card(name, files, project, graph):
    count = sum(len(f["observations"]) for f in files)
    node = "recovered:dataset:" + project["dataset"] if project["path"] == "project" else name + ":project:root"
    url = graph + "#node=" + quote(node, safe="")
    measurements = "1 observation" if count == 1 else f"{count:,} observations"
    references = "1 file reference" if len(files) == 1 else f"{len(files):,} file references"
    parts = [f'<article><div class="line"><h3>{_text(name)}</h3><a href="{url}">Open in graph ↗</a></div>',
             f'<p>{measurements} · {references}</p>']
    shown = 0
    for file in files:
        if shown == 6:
            break
        if file["reviewer_note"]:
            parts.append(f'<p>File note · {_text(file["reviewer_note"])}</p>')
        for row in (file["observations"] or [None])[:6 - shown]:
            parts.append(_entry(file, row))
            shown += 1
    remaining = sum(max(1, len(f["observations"])) for f in files) - shown
    if remaining:
        parts.append(f"<p>Showing the first six entries. See {remaining:,} more in the graph.</p>")
    parts.append(f'<details><summary>Project and dataset</summary><p><code>{_text(project["path"])}</code></p>'
                 f'<p>Dataset SHA-256<br><code>{_text(project["dataset"])}</code></p>'
                 f'<p>Project SHA-256<br><code>{_text(project["project_sha256"])}</code></p></details></article>')
    return "".join(parts)


def render(receipt: dict, groups: dict, *, workspace=False) -> bytes:
    """Render only assigned records. Deferred rows contribute counts and no content."""
    files = [file for group in groups.values() for file in group]
    rows = [r for file in files for r in file["observations"]]
    deferred = receipt["deferred"]
    pending = sum("observation" in item for item in deferred)
    pending_rows = "1 deferred observation" if pending == 1 else f"{pending:,} deferred observations"
    files_left = len(deferred) - pending
    pending_files = "1 deferred file" if files_left == 1 else f"{files_left:,} deferred files"
    totals = ((len(groups), "Trajectories"), (len({file["id"] for file in files}), "Distinct assigned files"),
              (len(rows), "Assigned observations"), (len(deferred), "Deferred items"))
    stats = "".join(f"<div><b>{count:,}</b>{title}</div>" for count, title in totals)
    missing = " · ".join(f'{sum(r[k] in ("", None) for r in rows):,} missing {label}'
                         for k, label in (("run", "run ID"), ("seed", "seed"), ("commit", "commit"),
                                          ("command", "command")))
    arrangement = ("Each trajectory has a separate historical dataset in " + _text(receipt["project_name"]) + "."
                   if "project_name" in receipt else "Each trajectory has a separate project.")
    graph = "knowledge" if workspace else "library/knowledge.html"
    links = ('<a href="/recovery">All reviews</a><a href="/">Workspace</a>' if workspace else
             '<a href="library/index.html">Research library</a><a href="migration.json">Migration receipt</a>')
    cards = "".join(_card(name, groups[name], receipt["projects"][name], graph) for name in sorted(groups))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Recovered research · Trialweft</title><style>{_STYLE}</style></head>
<body><header><div><b>Trialweft</b><span>Private migration summary</span></div></header>
<main><small>Historical · Unverified</small><h1>Recovered research</h1>
<p>{arrangement} Reported measurements and branch names remain unverified.
These records cannot establish how the experiments ran or authorize a promotion.</p>
<nav><a href="{graph}">Explore the graph</a>{links}</nav>
<div class="stats">{stats}</div>
<div class="gaps"><b>Provenance gaps in assigned observations</b><br>{missing}<br>
A present field can still be wrong. Inspect the review flags before relying on a result.</div>
<h2>Trajectories</h2><div class="cards">{cards}</div>
<aside><h2>Next steps</h2><ol>
<li>Revisit the original review for {pending_rows} and {pending_files}.
Keep the source collections and their receipts.</li>
<li>Verify each command, code revision, dataset and evaluation protocol against independent records.
Record your evidence before changing assignments.</li>
<li>Use isolated code directories and separate outputs for each trajectory. Start a new, versioned study
to test any result you want to rely on.</li></ol></aside>
<footer>Review SHA-256 · <code>{_text(receipt["review_sha256"])}</code><br>
This page contains private historical data. Keep the entire migration directory protected.</footer></main></body></html>""".encode()
