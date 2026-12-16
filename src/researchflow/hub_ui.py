"""Render the loopback hub with escaped markup and ordinary browser links."""

from datetime import datetime, timezone
from html import escape
from importlib.resources import files
import json
import re
from urllib.parse import quote, urlencode, urlsplit


STYLE = """
:root{color-scheme:light;--ink:#18263b;--muted:#4b5b70;--line:#d9e1eb;--paper:#fff;
--base:#f1f4f8;--link:#174e9d;--nav:#111e32;--accent:#19685e}
*{box-sizing:border-box}body{margin:0;background:var(--base);color:var(--ink);
font:1rem/1.55 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
a{color:var(--link);text-decoration-thickness:.075em;text-underline-offset:.19em}
a:hover{text-decoration-thickness:.14em}:focus-visible{outline:3px solid #286ee5;outline-offset:4px}
.skip{position:absolute;left:.65rem;top:.65rem;padding:.5rem 1rem;transform:translateY(-180%);z-index:2;
background:var(--paper);border-radius:.3rem}.skip:focus{transform:none}
.masthead{background:var(--nav);color:#fff;border-bottom:3px solid #65c2ad}
.frame{max-width:80rem;margin:auto;padding-inline:clamp(1rem,4vw,3rem)}
.top{min-height:4rem;display:flex;align-items:center;justify-content:space-between;gap:1.5rem;flex-wrap:wrap}
.brand{font-weight:750;font-size:1.17rem;letter-spacing:-.025em;color:#fff;text-decoration:none}
.brand::before{content:"";display:inline-block;background:#72d1bb;border-radius:50%;width:.63rem;height:.63rem;
margin-right:.55rem;vertical-align:.1em}
.top nav{display:flex;gap:1.45rem}.top nav a{color:#e3ecf8;font-size:.92rem}
main{padding-block:clamp(1.65rem,4vw,3.1rem) 4rem}.crumb{color:var(--muted);font-size:.9rem;margin-bottom:1.15rem}
.crumb a{margin-right:.3rem}.crumb span{margin-left:.3rem}
h1,h2,h3,p{margin-top:0}h1,h2,h3{line-height:1.2}
h1{font-size:clamp(2rem,5vw,3.2rem);letter-spacing:-.055em;margin-bottom:.6rem;overflow-wrap:anywhere}
h2{font-size:1.36rem;letter-spacing:-.025em;margin-bottom:.35rem}h3{font-size:1.13rem;margin-bottom:.32rem}
p{margin-bottom:.8rem}.muted,.sub{color:var(--muted)}.sub{max-width:50rem;font-size:1.07rem}
.hero{margin-bottom:1.65rem}.actions{display:flex;gap:.6rem 1.35rem;flex-wrap:wrap;margin-top:.9rem}
.actions a{white-space:normal}.pane{padding:1.1rem 1.25rem;background:var(--paper);border:1px solid var(--line);
border-radius:.75rem;margin:1.05rem 0}.pane h2{margin-bottom:.65rem}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,19rem),1fr));gap:.9rem;
list-style:none;padding:0;margin:.7rem 0 0}
.project{height:100%;padding:1rem 1.15rem;background:var(--paper);border:1px solid var(--line);
border-radius:.75rem;overflow-wrap:anywhere}.project:hover{border-color:#8198b7}
.project h2{font-size:1.14rem}.project h2 a{text-decoration:none}.project h2 a:hover{text-decoration:underline}
.project p{font-size:.91rem;color:var(--muted);margin:.55rem 0 0}
.project .services{display:flex;gap:.95rem;flex-wrap:wrap;margin-top:.8rem;font-size:.85rem}
.search{display:flex;gap:.6rem;align-items:end;flex-wrap:wrap;margin-bottom:1.4rem}.search label{display:block;font-size:.9rem;
font-weight:650;margin-bottom:.25rem}.search input{height:2.65rem;width:min(70vw,24rem);max-width:100%;
padding:.5rem .7rem;border:1px solid #8293ab;border-radius:.42rem;color:var(--ink);background:#fff;font:inherit}
button,.button{height:2.65rem;display:inline-flex;align-items:center;justify-content:center;
padding:.5rem .9rem;border:1px solid #204d87;border-radius:.42rem;background:#214e8e;color:white;
font:inherit;font-weight:650;text-decoration:none;cursor:pointer}
button:hover,.button:hover{background:#183d72}.count{color:var(--muted);font-size:.91rem}
.split{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(0,1fr);gap:1rem}.split .pane{margin-top:0}
.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:.46rem}
table{width:100%;border-collapse:collapse;text-align:left;font-size:.91rem}
th,td{text-align:left;vertical-align:top;padding:.61rem .7rem;border-bottom:1px solid var(--line)}
thead th{background:#f3f6fa;color:#374a62;font-size:.82rem;font-weight:680;white-space:nowrap}
tbody tr:last-child>*{border-bottom:0}tbody tr:nth-child(even){background:#fafbfd}tbody th{font-weight:600}
.numbers{font-variant-numeric:tabular-nums}.idrow{display:flex;gap:.4rem .9rem;flex-wrap:wrap}
code,pre{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}code{font-size:.83em;overflow-wrap:anywhere}
pre{font-size:.86rem;white-space:pre-wrap;overflow-wrap:anywhere;overflow:auto;max-height:34rem;
padding:1rem;background:#f3f6fa;border:1px solid var(--line);border-radius:.4rem}
.flag{display:inline-block;padding:.12rem .46rem;background:#e9edf5;color:#3b4e68;font-size:.8rem;
white-space:nowrap;border-radius:.4rem}.flag.good{background:#e0f2eb;color:#15584c}
.flag.problem{background:#f8e9ea;color:#852832}.flag.live{background:#eaf1fd;color:#194b8d}
.warn{padding:.65rem 1rem;border-left:3px solid #a16319;background:#fff7e9;margin:1rem 0}
.warn ul{padding-left:1.2rem;margin:.35rem 0}.small{font-size:.88rem}.compact{margin:.35rem 0;padding-left:1.18rem}
.compact li+li{margin-top:.5rem}.jump{font-size:.9rem;margin-bottom:1rem}
.bar{display:flex;gap:.8rem;align-items:baseline;justify-content:space-between;flex-wrap:wrap}
.pane,.hero,.crumb{overflow-wrap:anywhere}.goals{border-left:4px solid var(--accent)}
.goals p{margin:.8rem 0 0}details.goals{padding-left:.8rem;font-size:.94rem;margin:1rem 0}
summary{color:var(--link);cursor:pointer;font-weight:600}summary+ol{margin-top:.55rem!important}
.explore{display:grid;grid-template-columns:minmax(17rem,31%) minmax(0,1fr);gap:1rem;align-items:start}
.tree{position:sticky;top:.6rem;max-height:calc(100vh - 1.2rem);overflow:auto;font-size:.88rem}
.tree ul{list-style:none;margin:0;padding:0}.tree ul ul{border-left:1px solid #bdd4d7;padding-left:.7rem;margin-left:.12rem}
.tree li{margin-top:.42rem}.tree a{display:inline-block;text-decoration:none}
.tree a:hover{text-decoration:underline}.tree>ul>li>a{font-weight:650}
.tree ul ul ul ul ul ul ul ul ul ul ul ul{padding:0;border:0;margin-left:0}
.explore .pane{margin-top:0}.study h3{font-size:1.25rem;margin:.22rem 0 .55rem}
.study h4{font-size:.92rem;color:var(--accent);margin:.6rem 0 0}
.study .compact{margin-bottom:1rem}.study .flag{margin-right:.4rem}
.versions{border-top:1px solid var(--line);color:var(--accent)}.versions .actions{margin-top:.55rem}
.hypothesis{border-top:1px solid var(--line);padding-top:.9rem}.hypothesis p{margin-top:.4rem}
.narrative{border-top:1px solid var(--line);padding:.9rem 0}
.narrative summary{padding:.3rem 0}.narrative dt{font-weight:650;color:var(--accent)}
.narrative dd{margin:0 0 .85rem;white-space:pre-wrap}.narrative .idrow{margin-top:.65rem}
.narrative>summary{font-size:1.05rem}
.study:target,.hypothesis:target,.narrative:target{outline:2px solid var(--accent);outline-offset:2px}
article[id],section[id]{scroll-margin-top:1rem}.bar .search{margin:0 0 .7rem}
@media(max-width:54rem){.explore{display:block}.tree{position:static;max-height:18rem}}
@media(max-width:49rem){.split{grid-template-columns:1fr;gap:0}.top nav{gap:.85rem}.pane{padding:.85rem}
th,td{padding:.48rem .52rem}}
"""


def text(value: object) -> str:
    return escape("" if value is None else str(value), quote=True)


def link(url: str, label: object) -> str:
    return f'<a href="{text(url)}">{text(label)}</a>'


def external_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 2000 or "\\" in value or any(char.isspace() for char in value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.query:
        return None
    return value


def external(value: object, label: str) -> str:
    url = external_url(value)
    return link(url, label) if url is not None else ""


def project_path(project_id: str) -> str:
    return f"/projects/{quote(project_id, safe='')}/"


def run_path(project_id: str, run_id: str) -> str:
    return f"{project_path(project_id)}runs/{quote(run_id, safe='')}/"


def artifact_path(project_id: str, run_id: str, path: str) -> str:
    return f"{run_path(project_id, run_id)}artifacts/{quote(path, safe='/')}"


def retained_path(project_id: str, run_id: str, snapshot_id: str, path: str) -> str:
    return f"{run_path(project_id, run_id)}retained/{quote(snapshot_id, safe='')}/{quote(path, safe='/')}"


def code_path(project_id: str, commit: str) -> str:
    return f"{project_path(project_id)}code/{quote(commit, safe='')}/"


def with_ref(path: str, ref: str) -> str:
    return f"{path}?{urlencode({'ref': ref})}"


def layout(title: str, body: str, trail: tuple[tuple[str, str], ...] = ()) -> bytes:
    breadcrumb = ""
    if trail:
        previous = " / ".join(link(path, label) for path, label in trail)
        breadcrumb = f'<nav class="crumb" aria-label="Breadcrumb">{previous} / <span aria-current="page">{text(title)}</span></nav>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>{text(title)} · ResearchFlow</title><style>{STYLE}</style></head>
<body><a class="skip" href="#main">Skip to content</a><header class="masthead"><div class="frame top">
<a class="brand" href="/">ResearchFlow</a><nav aria-label="Main">{link("/", "Projects")}{link("/demo/", "Demo archive")}</nav>
</div></header><main class="frame" id="main" tabindex="-1">{breadcrumb}{body}</main></body></html>""".encode()


def _actions(*items: str) -> str:
    values = [item for item in items if item]
    return f'<div class="actions">{"".join(values)}</div>' if values else ""


def _warnings(warnings: list) -> str:
    if not warnings:
        return ""
    rows = "".join(f"<li>{text(item)}</li>" for item in warnings)
    return f'<aside class="warn" aria-label="Source availability"><ul>{rows}</ul></aside>'


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]], label: str) -> str:
    headings = "".join(f'<th scope="col">{text(title)}</th>' for title in headers)
    data = "".join(f'<tr><th scope="row">{row[0]}</th>'
                   + "".join(f"<td>{cell}</td>" for cell in row[1:]) + "</tr>" for row in rows)
    return (f'<div class="scroll" tabindex="0" role="region" aria-label="{text(label)}">'
            f"<table><thead><tr>{headings}</tr></thead><tbody>{data}</tbody></table></div>")


def _section(name: str, title: str, body: str, note: str = "") -> str:
    subtitle = f'<p class="muted small">{text(note)}</p>' if note else ""
    return f'<section class="pane" id="{name}"><h2>{text(title)}</h2>{subtitle}{body}</section>'


def _flag(status: object) -> str:
    classes = {"FINISHED": "good", "FAILED": "problem", "KILLED": "problem", "RUNNING": "live", "SCHEDULED": "live"}
    flag = str(status or "Unknown")
    return f'<span class="flag {classes.get(flag.upper(), "")}">{text(flag)}</span>'


def _code(value: object) -> str:
    return f"<code>{text(value)}</code>" if value else "—"


def code_link(sha: object, url: object, project_id: str, known_remote: list[str] | None = None) -> str:
    base = external_url(url)
    if not isinstance(sha, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
        return _code(sha)
    local = f'<a href="{text(code_path(project_id, sha))}">{_code(sha)}</a>'
    if base and not urlsplit(base).fragment and (known_remote is None or sha in known_remote):
        return f'{local} <span class="small">{link(base.rstrip("/") + "/-/commit/" + sha, "GitLab")}</span>'
    return local


def _date(value: object) -> str:
    if type(value) is int:
        try:
            value = datetime.fromtimestamp(value / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        except (ValueError, OSError, OverflowError):
            value = "—"
    return text(value or "—")


def _size(value: object) -> str:
    if type(value) is not int or value < 0:
        return "—"
    return f"{value:,} B" if value < 1024 else f"{value / 1024:,.1f} KiB"


def _trail(context: dict | None) -> tuple:
    root = (("/", "Projects"),)
    return root + ((project_path(context["id"]), context["title"]),) if context else root


def _member(context: dict | None, key: str, fallback: str) -> str:
    return context["members"][key] if context else fallback


def _goals(group: dict, *, compact: bool = False) -> str:
    items = "".join(f"<li>{text(goal)}</li>" for goal in group["goals"])
    source = f'<p class="small muted">{text(group["goal_source"])}</p>' if group.get("goal_source") else ""
    body = f'<ol class="compact">{items}</ol>{source}'
    if compact:
        return f'<details class="goals"><summary>Current project goals</summary>{body}</details>'
    return f'<section class="pane goals" id="goals"><h2>Project goals</h2>{body}</section>'


def _attempt_count(row: dict) -> str:
    count = row["attempt_count"]
    if count is None:
        return "Attempt count unavailable"
    return f'{count} native {"attempt" if count == 1 else "attempts"}'


def _hypotheses(rows: list[dict], *, linked: bool = False) -> str:
    if not rows:
        note = "No hypothesis linked to this run" if linked else "No hypotheses recorded"
        return f'<p class="muted">{note} at this checkpoint.</p>'
    items = []
    for index, row in enumerate(rows, 1):
        label = "" if linked else f"<b>H{index}</b>"
        detail = "".join(f'<p class="small"><b>{label}</b> {text(row[key])}</p>'
                         for key, label in (("rationale", "Rationale"), ("falsifier", "Falsifier")) if row.get(key))
        attempts = "" if linked else _attempt_count(row)
        items.append(f'<article class="hypothesis" id="{text(row["id"])}"><div class="idrow small muted">'
                     f'{label} {_flag(row["state"])} {_code(row["id"])} {attempts}</div>'
                     f'<p>{text(row["statement"] or "Statement unavailable.")}</p>{detail}</article>')
    return "".join(items)


def _science(project: dict) -> str:
    if project.get("science_unavailable"):
        return _section("science", "Research questions and hypotheses", "Unavailable for this checkpoint.")
    questions = "".join(f'<p>{text(row["statement"] or "Question text unavailable.")} '
                        f'{_flag(row["state"])} {_code(row["id"])}</p>' for row in project["questions"])
    return _section("science", "Research questions and hypotheses",
                    (questions or '<p class="muted">No question recorded at this checkpoint.</p>')
                    + _hypotheses(project["hypotheses"]), f'Selected research commit {project["ref"]}')


def _narratives(project_id: str, project: dict) -> str:
    records = project.get("narratives", [])
    if not records:
        return ""
    # Only link runs the selected tracker and checkpoint agree on. Unavailable IDs stay visible.
    runs = {identifier: run for run in project.get("runs", [])
            for identifier in run.get("attempt_ids", []) + run.get("evidence_ids", [])}
    sections = (("motivation", "Motivation"), ("intervention", "What changed"),
                ("observations", "Recorded observations"), ("interpretation", "Possible explanation"),
                ("assessment", "Hypothesis assessment"), ("limitations", "Limitations"),
                ("next_steps", "Suggested next steps"))
    drafts = []
    for index, record in enumerate(records):
        draft, counts = record["draft"], record["counts"]
        fields = "".join(f'<dt>{label}</dt><dd>{text(draft[key])}</dd>' for key, label in sections)
        metadata = [record["origin"], record["model"], f'Execution {record["outcome"]}',
                    f'{counts["attempts"]} attempts', f'{counts["failed"]} failed',
                    f'{counts["evidence"]} evidence records']
        source = with_ref(project_path(project_id), record["ref"])
        citations = []
        for alias in record["citations"]:
            identifier = record["references"][alias]
            run = runs.get(identifier)
            target = (link(with_ref(run_path(project_id, run["id"]), record["ref"]), run["name"] or run["id"])
                      if run else "—")
            citations.append((text(alias), _code(identifier), target))
        table = _table(("Citation", "Native object", "Run at source checkpoint"), citations, "Narrative citations")
        previous = record.get("previous_id")
        revision = (link(source + "#narrative-" + previous, "Previous draft") if previous else "")
        plans = ", ".join(_code(item) for item in record["plan_ids"])
        drafts.append(f"""<details class="narrative" id="narrative-{text(record['object_id'])}"{' open' if not index else ''}>
<summary>{text(record["summary"])}</summary>
<div class="idrow small">{_flag("Unverified draft")} {text(" · ".join(filter(None, metadata)))}</div>
<dl>{fields}</dl>
<details{' open' if len(citations) <= 5 else ''}><summary>Cited sources ({len(citations)})</summary>{table}</details>
<div class="small muted idrow"><span>Draft {_code(record["object_id"])}</span><span>Plans {plans}</span></div>
{_actions(link(source, "Source checkpoint " + record["ref"][:10]), revision)}</details>""")
    return _section("narratives", "Experiment narratives", "".join(drafts),
                    "Newest drafts appear first. Each assessment requires review. Run links use the draft’s source checkpoint and live MLflow metadata.")


def _trajectory_card(row: dict, group: dict, filtered: bool) -> str:
    key = row["id"]
    base = project_path(key)
    ref = row.get("ref")
    destination = with_ref(base, ref) if ref else base
    title = link(destination, row["title"]) if row.get("registered") else text(row["title"])
    parent = row["parent"]
    base_project = project_path(group["id"]) if filtered else ""
    origin = link(base_project + "#trajectory-" + parent, group["members"][parent]) if parent else text(group["title"])
    body = _warnings([row[k] for k in ("warning", "code_warning", "narrative_warning") if row.get(k)])
    if "questions" in row:
        questions = "".join(f'<p>{text(q["statement"] or "Question text unavailable.")}</p>' for q in row["questions"])
        items = []
        for h in row["hypotheses"]:
            items.append(f'<li>{text(h["statement"] or "Statement unavailable.")}'
                         f'<div class="small muted">{_flag(h["state"])} '
                         f'{link(destination + "#" + h["id"], _attempt_count(h))}'
                         '</div></li>')
        hypotheses = '<ul class="compact">' + "".join(items) + "</ul>" if items else '<p>No hypotheses recorded.</p>'
        body += (questions or '<p class="muted">No question recorded.</p>') + '<h4>Hypotheses</h4>' + hypotheses
    for annotation in row.get("history", []):
        target = destination + "#history-" + annotation["object_id"]
        body += (f'<h4>{link(target, annotation["title"])}</h4>'
                 f'<div class="small muted">Retrospective · {text(annotation["created"][:10])} · '
                 f'Unverified {text(annotation["status"])}</div><p>{text(annotation["summary"])}</p>')
    if narrative := row.get("narrative"):
        summary = narrative["summary"]
        body += (f'<h4>{link(destination + "#narratives", "Latest narrative")}</h4>'
                 f'<div class="small muted">{text(narrative["origin"])} · Unverified draft</div>'
                 f'<p>{text(summary[:240] + ("…" if len(summary) > 240 else ""))}</p>')
    head = row.get("code_head")
    versions = _actions(link(destination + "#checkpoints", "Research " + ref[:10]) if ref else "",
                        link(with_ref(base + "graph", ref), "Graph") if ref else "",
                        link(code_path(key, head), "Code " + head[:10]) if head else "",
                        text(row.get("code_relation")))
    actions = _actions(link(destination + "#runs", "Runs and artifacts") if row.get("registered") else "",
                       external(row.get("tracking_url"), "MLflow"), external(row.get("gitlab_url"), "GitLab"))
    return f"""<article class="pane study" id="trajectory-{text(key)}">
<div class="small muted">Under {origin}</div><h3>{title}</h3>{body}
<div class="small versions">{versions}{actions}</div></article>"""


def overview_page(group: dict, query: str = "") -> bytes:
    children = {}
    for row in group["trajectories"]:
        children.setdefault(row["parent"], []).append(row)
    cards = []
    terms = query.casefold().split()

    def tree(parent=None):
        nodes = []
        for row in children.get(parent, []):
            fields = [row["id"], row["title"]]
            for obj in row.get("questions", []) + row.get("hypotheses", []):
                fields.extend((obj["statement"], obj["id"]))
            if narrative := row.get("narrative"):
                fields.extend((narrative["summary"], narrative["object_id"], *narrative["draft"].values()))
            for annotation in row.get("history", []):
                fields.extend([annotation["summary"], annotation["title"], annotation["object_id"],
                               annotation.get("next_steps", ""), *annotation["plan_ids"], *annotation["evidence_ids"],
                               *(str(v) for v in annotation.get("draft", {}).values())])
            matched = all(term in " ".join(fields).casefold() for term in terms)
            if matched:
                cards.append(_trajectory_card(row, group, bool(terms)))
            nested = tree(row["id"])
            if matched or nested:
                name = link("#trajectory-" + row["id"], row["title"]) if matched else text(row["title"])
                nodes.append(f'<li>{name}{nested}</li>')
        return '<ul>' + "".join(nodes) + '</ul>' if nodes else ""

    outline = tree()
    total = len(group["trajectories"])
    count = f"{len(cards)} of {total}" if query else str(total)
    base = project_path(group["id"])
    sources = [row for row in group["trajectories"] if row.get("gitlab_url")]
    publication = (external(sources[0]["gitlab_url"], "GitLab · " + sources[0]["title"]) if len(sources) == 1 else
                   "GitLab links appear on individual trajectories." if sources else
                   "No GitLab project linked. Promotion requires a separate authorized step.")
    return layout(group["title"], f"""
<div class="hero"><h1>{text(group["title"])}</h1><div class="small muted">{publication}</div></div>
{_goals(group)}
{_sequence(group) if not query else ""}
<div class="bar"><h2 id="trajectories">{count} {"trajectory" if total == 1 else "trajectories"}</h2>
<form class="search" action="{text(base)}#trajectories" method="get" role="search">
<input type="search" aria-label="Search trajectories, questions, hypotheses and latest narratives" name="q" maxlength="160"
value="{text(query)}" placeholder="Trajectory, hypothesis or narrative"><button>Search</button>
{link(base + "#trajectories", "Clear") if query else ""}</form></div>
<p class="small muted">The tree shows study relationships. Research and code links open each repository’s current commit.
Git confirms the code relationships shown below.</p>
<div class="explore"><nav class="pane tree" aria-label="Trajectory tree">{outline or "No matches"}</nav>
<section aria-label="Trajectory details">{"".join(cards) or '<p class="pane">No matching trajectories.</p>'}</section></div>""",
                  (("/", "Projects"),))


def _related(context: dict | None) -> str:
    if not context:
        return ""
    parent = context["parent"]
    items = ([link(project_path(parent), "Parent · " + context["members"][parent])] if parent else [])
    items += [link(project_path(key), "Follow-up · " + context["members"][key]) for key in context["children"]]
    return _goals(context, compact=True) + _actions(*items)


def projects_page(projects: list[dict], query: str, warnings=()) -> bytes:
    search = query.casefold().split()
    matches = [project for project in projects
               if all(word in " ".join(str(project.get(key) or "") for key in ("title", "id", "description", "goals", "members")).casefold()
                      for word in search)]
    cards = []
    for project in matches:
        identifier = project["id"]
        title = project.get("title") or identifier
        desc = project.get("description")
        description = f"<p>{text(desc)}</p>" if desc and desc not in {identifier, title} else ""
        sources = external(project.get("tracking_url"), "MLflow") + external(project.get("gitlab_url"), "GitLab")
        if count := len(project.get("members", {})):
            sources += link(project_path(identifier) + "#trajectories", f'{count} {"trajectory" if count == 1 else "trajectories"}')
        cards.append(f'<li><article class="project"><h2>{link(project_path(identifier), title)}</h2>'
                     f'<div class="small muted"><code>{text(identifier)}</code></div>{description}'
                     f'<div class="services">{sources}</div></article></li>')
    clear = link("/", "Clear search") if query else ""
    items = f'<ul class="grid">{"".join(cards)}</ul>' if cards else '<p class="pane">No projects match this search.</p>'
    count = f"{len(matches)} of {len(projects)} projects" if query else f'{len(matches)} {"project" if len(matches) == 1 else "projects"}'
    return layout("Projects", f"""
<div class="hero"><h1>Projects</h1><p class="sub">Browse project goals, experiment trajectories, research checkpoints and artifacts.</p></div>
{_warnings(warnings)}
<form class="search" action="/" method="get" role="search"><div><label for="project-search">Search projects</label>
<input type="search" id="project-search" name="q" maxlength="160" value="{text(query)}"
placeholder="Project name, ID, or topic"></div><button type="submit">Search</button>{clear}</form>
<div class="count">{text(count)}</div>{items}""")


def project_page(project_id: str, project: dict, context=None) -> bytes:
    title = _member(context, project_id, project.get("title") or project_id)
    base = project_path(project_id)
    current = project.get("ref")
    gitlab = project.get("gitlab_url")
    gitlab_shas = project.get("gitlab_code_shas")
    branches = [(link(with_ref(base, row["ref"]), row["name"]), _code(row["ref"]))
                for row in project.get("branches", [])]
    versions = [(link(with_ref(base, row["ref"]), row.get("subject") or row.get("checkpoint_id") or "Checkpoint"),
                 text(row.get("stage") or "—"), _code(row.get("checkpoint_id")), _code(row["ref"]),
                 link(with_ref(base + "graph", row["ref"]), "Open graph"))
                for row in project.get("checkpoints", [])]
    commits = [(code_link(row["sha"], gitlab, project_id, gitlab_shas), text(row.get("subject") or "—"))
               for row in project.get("code_commits", [])]
    missing = "Unavailable" if project.get("science_unavailable") or project.get("links_unavailable") else "Unlinked"
    labels = {h["id"]: f"H{index}" for index, h in enumerate(project["hypotheses"], 1)}
    runs = [(link(with_ref(run_path(project_id, row["id"]), current) if current else run_path(project_id, row["id"]),
                  row.get("name") or row["id"]), _flag(row.get("status")), _date(row.get("started_at")),
             ", ".join(link("#" + key, labels[key]) for key in row.get("hypothesis_ids", []) if key in labels) or missing,
             "Unavailable" if project.get("links_unavailable") else _evidence_count(row), code_link(row.get("code_sha"), gitlab, project_id, gitlab_shas),
             external(row.get("tracking_url"), "MLflow") or "—") for row in project.get("runs", [])]
    total = project.get("run_total")
    run_note = "The run list is live. Hypothesis and evidence links reflect the selected research checkpoint."
    if type(total) is int and total > len(runs):
        run_note += f" Showing {len(runs)} of {total} runs."
    run_table = (_table(("Run", "Status", "Started", "Hypothesis", "Research evidence", "MLflow code tag", "Source"), runs, "Experiment runs")
                 if runs else '<p class="muted">No runs available for this project.</p>')
    if project.get("next_run_page"):
        pagination = {"run_page": project["next_run_page"]}
        if current:
            pagination["ref"] = current
        run_table += _actions(link(f"{base}?{urlencode(pagination)}#runs", "More runs"))
    return layout(str(title), f"""
<div class="hero"><h1>{text(title)}</h1><p class="sub">{text(project.get("description"))}</p>
{_actions(external(project.get("tracking_url"), "Open MLflow"), external(gitlab, "Open GitLab") or '<span class="small muted">No GitLab project linked.</span>',
          link(with_ref(base + "graph", current), "Open selected graph") if current else "")}</div>
{_related(context)}
{_warnings(project.get("warnings", []))}
<nav class="actions jump" aria-label="On this page">{link("#science", "Questions and hypotheses")}
{link("#retrospective", "Retrospective annotations") if project.get("history") else ""}
{link("#narratives", "Experiment narratives") if project.get("narratives") else ""}{link("#checkpoints", "Research checkpoints")}
{link("#runs", "Runs and artifacts")}{link("#code", "Code history")}</nav>
{_science(project)}
{_retrospective(project_id, project)}
{_narratives(project_id, project)}
<div class="split">
{_section("checkpoints", "Research checkpoints",
          _table(("Checkpoint", "Stage", "ID", "Commit", "Graph"), versions, "Research checkpoints")
          if versions else '<p class="muted">No checkpoints available.</p>',
          f"Selected checkpoint commit {current}" if current else "")}
{_section("branches", "Research branches",
          _table(("Branch", "Head"), branches, "Research branches") if branches
          else '<p class="muted">No branches available.</p>')}
</div>
{_section("runs", "Runs and artifacts", run_table, run_note)}
{_section("code", "Code history", _table(("Commit", "Subject"), commits, "Code history")
          if commits else '<p class="muted">No code history is available for this project.</p>')}""", _trail(context))


def _values(values: dict, label: str) -> str:
    rows = [(text(key), text(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value))
            for key, value in sorted(values.items())]
    return _table(("Name", "Value"), rows, label) if rows else '<p class="muted">None recorded.</p>'


def _evidence_count(row: dict) -> str:
    evidence = len(row.get("evidence_ids", []))
    if evidence:
        return f'{evidence} {"record" if evidence == 1 else "records"}'
    return "Attempt recorded" if row.get("attempt_ids") else "No linked evidence"


def run_page(project_id: str, run_id: str, run: dict, context=None) -> bytes:
    title = run.get("name") or run_id
    project_title = _member(context, project_id, run.get("project_title") or project_id)
    ref = run.get("research_ref")
    parent = with_ref(project_path(project_id), ref) if ref else project_path(project_id)
    artifacts = [(link(artifact_path(project_id, run_id, row["path"]), row["path"])
                  if row.get("downloadable", True) else text(row["path"]), _size(row.get("size")),
                  "View or download" if row.get("downloadable", True) else "Open in MLflow")
                 for row in run.get("artifacts", [])]
    retained = [(link(with_ref(retained_path(project_id, run_id, row["snapshot_id"], row["path"]), ref), row["path"]),
                 _size(row.get("size")), _code(row.get("sha256")), _code(row["snapshot_id"]))
                for row in run.get("retained_artifacts", [])] if ref else []
    attempts = ", ".join(_code(item) for item in run.get("attempt_ids", []))
    evidence = ", ".join(_code(item) for item in run.get("evidence_ids", []))
    research = f'<div class="idrow">{link(parent, "Open research version")} {_code(ref)}</div>' if ref else ""
    if attempts:
        research += f'<p class="small">Attempts {attempts}</p>'
    if evidence:
        research += f'<p class="small">Evidence {evidence}</p>'
    if run.get("links_unavailable"):
        research += '<p class="muted">Evidence links unavailable at this checkpoint.</p>'
    elif not evidence:
        research += '<p class="muted">No evidence is linked at this checkpoint.</p>'

    def implementation_link(sha):
        return code_link(sha, run.get("gitlab_url"), project_id, run.get("gitlab_code_shas"))

    recorded = "".join(f'<p>{_code(attempt)}<br>{implementation_link(sha)}</p>'
                       for attempt, sha in run.get("attempt_codes", []))
    implementation = (f'<h3>Attempt code at this checkpoint</h3>{recorded or "<p>Unavailable</p>"}'
                      f'<h3>Current MLflow code tag</h3><p>{implementation_link(run.get("code_sha"))}</p>')
    linked = ("Unavailable for this checkpoint." if run.get("science_unavailable")
              else _hypotheses(run["hypotheses"], linked=True))
    return layout(str(title), f"""
<div class="hero"><h1>{text(title)}</h1><div class="idrow">{_flag(run.get("status"))}
<span class="small muted">{_date(run.get("started_at"))}</span> <span>{_code(run_id)}</span></div>
{_actions(external(run.get("tracking_url"), "Open run in MLflow"))}</div>
{_warnings(run.get("warnings", []))}
{_section("hypotheses", "Linked hypotheses", linked)}
<div class="split">{_section("research", "Research record", research)}
{_section("implementation", "Code versions", implementation)}</div>
{_section("retained", "Artifacts retained at this checkpoint", _table(("File", "Size", "SHA-256", "Snapshot"), retained, "Retained artifacts")
          if retained else '<p class="muted">No artifacts were retained at this checkpoint for this run.</p>')}
{_section("artifacts", "Current MLflow artifacts", _table(("File", "Size", "Availability"), artifacts, "Current MLflow artifacts")
          if artifacts else '<p class="muted">No live artifacts available for this run.</p>')}
<div class="split">{_section("metrics", "Latest metrics", _values(run.get("metrics", {}), "Latest metrics"))}
{_section("parameters", "Parameters", _values(run.get("parameters", {}), "Run parameters"))}</div>""",
        _trail(context) + ((parent, str(project_title)),))


def _file_page(path: str, location: str, content: bytes, sha256: str, trail: tuple[tuple[str, str], ...],
               *, code: bool = False) -> bytes:
    suffix = path.rsplit(".", 1)[-1].casefold()
    preview = ""
    if code or suffix in {"txt", "log", "md", "json", "csv", "tsv", "yaml", "yml", "lock", "toml"}:
        try:
            sample = content[:65_536].decode("utf-8")
            if "\0" not in sample:
                if suffix == "json" and len(content) <= 65_536:
                    try:
                        sample = json.dumps(json.loads(sample), ensure_ascii=False, indent=2)
                    except (ValueError, RecursionError):
                        pass
                note = "Preview shows the first 64 KiB." if len(content) > 65_536 else ""
                preview = _section("preview", "Text preview", f"<pre>{text(sample)}</pre>", note)
        except UnicodeDecodeError:
            pass
    return layout(path, f"""
<div class="hero"><h1>{text(path)}</h1><p class="muted">{_size(len(content))}</p>
<a class="button" href="{text(location + ('&' if '?' in location else '?') + 'download=1')}">Download file</a></div>
{_section("integrity", "SHA-256", f"<p>{_code(sha256)}</p>")}
{preview or '<p class="pane">Download the file to open it in a local application.</p>'}""", trail)


def artifact_page(project_id: str, run_id: str, path: str, content: bytes, sha256: str, context=None) -> bytes:
    return _file_page(path, artifact_path(project_id, run_id, path), content, sha256,
                      _trail(context) + ((project_path(project_id), _member(context, project_id, project_id)), (run_path(project_id, run_id), "Run")))


def retained_page(project_id: str, run_id: str, ref: str, snapshot: str, path: str, content: bytes, sha256: str, context=None) -> bytes:
    return _file_page(path, with_ref(retained_path(project_id, run_id, snapshot, path), ref), content, sha256,
                      _trail(context) + ((with_ref(project_path(project_id), ref), _member(context, project_id, project_id)),
                       (with_ref(run_path(project_id, run_id), ref), "Run")))


def code_page(project_id: str, commit: str, result: dict, context=None) -> bytes:
    base = code_path(project_id, commit)
    files = [(link(f"{base}files/{quote(row['path'], safe='/')}", row["path"])
              if row.get("downloadable", True) else text(row["path"]), _size(row.get("size")))
             for row in result.get("files", [])]
    contents = (_table(("File", "Size"), files, "Tracked files") if files
                else '<p class="muted">No supported tracked files available at this commit.</p>')
    return layout("Code commit", f"""
<div class="hero"><h1>Code commit</h1><p class="sub">{text(result.get("subject"))}</p><p>{_code(commit)}</p></div>
{_section("tracked", "Tracked files", contents, "File list reaches the local inventory limit." if result.get("truncated") else "")}""",
                  _trail(context) + ((project_path(project_id), _member(context, project_id, project_id)),))


def code_file_page(project_id: str, commit: str, path: str, content: bytes, sha256: str, context=None) -> bytes:
    base = code_path(project_id, commit)
    return _file_page(path, f"{base}files/{quote(path, safe='/')}", content, sha256,
                      _trail(context) + ((project_path(project_id), _member(context, project_id, project_id)), (base, "Code commit")), code=True)


def error_page(title: str, message: str) -> bytes:
    return layout(title, f'<h1>{text(title)}</h1><p class="sub">{text(message)}</p><p>{link("/", "All projects")}</p>')


def readable_graph(native: bytes, project_id: str, ref: str, title: str, labels: dict[str, str],
                   narratives: dict[str, str] | None = None, history=None) -> bytes:
    """Keep the original XScientist DAG, argument and proof data byte-for-byte intact."""
    before, ending, tail = native.rpartition(b"</body>")
    if not ending:
        return native
    base = project_path(project_id)
    data = {"title": title, "labels": labels, "history": history or [], "narratives": narratives or {}, "back": with_ref(base, ref),
            "audit": with_ref(base + "graph", ref) + "&view=audit"}
    # Never put HTML, including a closing script tag, into a script data block.
    payload = json.dumps(data, ensure_ascii=True).replace("<", r"\u003c").encode("ascii")
    reader = files("researchflow").joinpath("graph_reader.html").read_bytes()
    return (before + b'<script type="application/json" id="rf-labels">' + payload + b"</script>"
            + reader + ending + tail)


def _sequence(group):
    lines = []
    for row in group["trajectories"]:
        if row.get("history"):
            item = row["history"][0]
            url = with_ref(project_path(row["id"]), item["ref"]) + "#history-" + item["object_id"]
            lines.append(f'<li>{link(url, row["title"])} · {text(item["summary"])}</li>')
    if not lines:
        return ""
    return _section("sequence", "How the experiments relate", '<ol>' + "".join(lines) + '</ol>',
                    "Retrospective and unverified. Each link opens the source checkpoint and its citations.")


def _retrospective(project_id, project):
    if not project.get("history"):
        return ""
    base = project_path(project_id)
    ref = project["ref"]
    source = with_ref(base, ref)
    runs = {key: run["id"] for run in project.get("runs", []) for key in run.get("attempt_ids", [])}
    blocks = []
    for record in project["history"]:
        plan = record.get("plan", {})
        rows = [("Question", " ".join(plan.get("questions", []))), ("Recorded hypothesis", plan.get("hypothesis")),
                ("Falsifier", plan.get("falsifier")), ("Protocol", plan.get("summary")),
                ("Planned budget", plan.get("protocol", {}).get("budget"))]
        details = ""
        if draft := record.get("draft"):
            rows.append(("Retained observations", draft["observations"]))
            for key, claim in record["recorded_claims"].items():
                rows.append((f'Recorded claim · {claim["state"]} · {key}', claim["statement"]))
            rows.extend([("Possible explanation", draft["interpretation"]),
                         ("Assessment", draft["assessment"]), ("Limitations", draft["limitations"]),
                         ("Suggested next experiment", draft["next_steps"])])
            evidence = []
            for obs in record["measurements"]:
                alias = obs["evidence"] or obs["attempt"]
                attempt = record["references"][obs["attempt"]]
                run_id = runs.get(attempt)
                label = link(with_ref(run_path(project_id, run_id), ref), alias) if run_id else text(alias)
                values = ", ".join(f"{k} = {v}" for k, v in obs["metrics"].items())
                ids = [attempt] + ([record["references"][alias]] if obs["evidence"] else [])
                evidence.append((label, text(obs["condition"]), text(obs["status"]),
                                 text(values or obs.get("failure_reason") or "No value or reason recorded"),
                                 " ".join(_code(k) for k in ids)))
            table = _table(("Citation", "Condition", "Status", "Observation", "Attempt and evidence"), evidence,
                           "Retained measurements")
            details = f'<details><summary>Cited observations ({len(evidence)})</summary>{table}</details>'
        else:
            rows.extend([("Scope", record["reason"]), ("Suggested next experiment", record.get("next_steps"))])
        fields = "".join(f"<dt>{text(k)}</dt><dd>{text(v)}</dd>" for k, v in rows if v)
        verify = record["audit"]["verify"]
        codes = [f'{code.replace("_", " ")} ({count})' for field in ("blockers_by_code", "warnings_by_code")
                 for code, count in verify[field].items()]
        previous = record["previous_id"]
        ids = record["plan_ids"] + record.get("design_ids", [])
        if record["status"] == "blocked":
            ids.extend(record["attempt_ids"] + record["evidence_ids"])
        revision = link("#history-" + previous, "Earlier annotation") if previous else ""
        open_attr = " open" if record["current"] else ""
        blocks.append(f"""<details class="narrative" id="history-{text(record['object_id'])}"{open_attr}>
<summary>{text(record['title'])} · {text(record['status'])}</summary>
<div class="small muted">{text(record['created'])} · {"Current" if record["current"] else "Earlier"} annotation</div>
<p><strong>{text(record['summary'])}</strong></p><dl>{fields}</dl>{details}
<details><summary>Checkpoint audit · {verify["blocker_count"]} verification blockers · {verify["warning_count"]} warnings</summary>
<p>{text(", ".join(codes))}</p><p>Plan and design objects {" ".join(_code(k) for k in ids)}</p>
<p>Annotation {_code(record["object_id"])}</p></details>{revision}</details>""")
    links = _actions(link(source + "&view=recorded", "As recorded · " + ref),
                     link(with_ref(base + "graph", ref) + "&view=audit", "Original audit graph"))
    return _section("retrospective", "Retrospective annotations", links + "".join(blocks),
                    "Unverified. Measurements come from the checkpoint. Interpretations and next steps are later suggestions.")
