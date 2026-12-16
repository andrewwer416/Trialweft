"""Project a deliberate selection of public fields into editable MndSite sources."""

from collections import defaultdict
import json
import math
from pathlib import Path
import re
from statistics import mean

from researchflow.hashing import sha

_KINDS = {"study": "Studies", "decision": "Decisions", "dataset": "Dataset versions"}
_ACTIONS = {"retain": "Retain baseline", "advance": "Advance for review",
            "hold": "Hold", "reject": "Reject candidate"}
_PRIVATE = re.compile(
    r"\w+://[^\s/]*@|(?:password|secret|credential|authorization|token|api[_-]?key)\s*[:=]"
    r"|\bbearer\s+\S|-----BEGIN .*PRIVATE KEY-----|\b(?:glpat-|ghp_|github_pat_|sk-)[\w-]{12,}", re.I)


def _text(value, field, limit, *, optional=False):
    if (not isinstance(value, str) or len(value) > limit or (not optional and not value.strip())
            or any(not c.isprintable() and not (optional and c in "\r\n") for c in value)):
        raise ValueError(f"Use {0 if optional else 1}–{limit} printable characters for {field}")
    if _PRIVATE.search(value):
        raise ValueError(f"Remove possible credentials from {field}")


def validate(config):
    """Validate a draft without requiring the selected projects to be online."""
    if not isinstance(config, dict) or set(config) != {"title", "description", "theme", "projects"}:
        raise ValueError("Invalid publication settings")
    _text(config["title"], "title", 100)
    _text(config["description"], "description", 500, optional=True)
    if config["theme"] not in ("light", "dark", "modern", "neo"):
        raise ValueError("Choose light, dark, modern or neo")
    if not isinstance(config["projects"], list) or len(config["projects"]) > 50:
        raise ValueError("Select up to 50 projects")
    seen = set()
    count = 0
    for item in config["projects"]:
        if not isinstance(item, dict) or set(item) != {"id", "program", "summary", "records"}:
            raise ValueError("Invalid publication project")
        key = item["id"]
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key) or key in seen:
            raise ValueError("Select each workspace project once")
        seen.add(key)
        _text(item["program"], "program", 80)
        _text(item["summary"], "summary", 1200, optional=True)
        ids = item["records"]
        if (not isinstance(ids, list) or len(ids) + count > 300
                or not all(isinstance(i, str) and re.fullmatch("(study|decision|dataset):[a-f0-9]{64}", i)
                           for i in ids) or len(set(ids)) != len(ids)):
            raise ValueError("Select distinct record IDs, up to 300 records total")
        count += len(ids)
    return config


def _label(value, fallback):
    """Compact label suitable for the picker, frontmatter and navigation."""
    if not isinstance(value, str) or _PRIVATE.search(value):
        return fallback
    clean = " ".join(re.sub(r"[^\w .,:+!?&'()/%@–—·-]", " ", value).split())
    return (clean[:116] + "…" if len(clean) > 117 else clean) or fallback


def _records(project):
    for plan in project.experiments.plans():
        yield "study", _label(plan["question"], "Study"), plan
    for row in project.decisions.list():
        action = _ACTIONS[row["disposition"]]
        yield "decision", action + " · " + _label(row["comparison"]["question"], "Decision"), row
    for row in project.datasets.list():
        yield "dataset", _label(row["name"], "Dataset") + " · " + row["id"][:12], row


def inventory(workspace):
    """Return selectable labels only. Keep a damaged project out of the picker."""
    projects = []
    for key, name in workspace.list():
        try:
            records = [{"id": kind + ":" + row["id"], "kind": kind, "title": title}
                       for kind, title, row in _records(workspace.get(key))]
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        projects.append({"id": key, "name": _label(name, "Project"), "records": records})
    return projects


def _json(value):
    # JSON is a strict subset of YAML here. Also safe as a JS literal in Programs.jsx.
    return json.dumps(value, ensure_ascii=False, indent=2).translate({
        ord(c): f"\\u{ord(c):04x}" for c in "<>&$`"
    })


def _literal(value):
    """Keep user prose inert through the Markdown, GFM and MDX passes."""
    text = " ".join(value.split())
    # Line-leading import/export may introduce JavaScript even without punctuation.
    if text.startswith(("import", "export")):
        return f"&#{ord(text[0])};" + _literal(text[1:])
    return "".join(c if c.isalnum() or c in " ,?·–—'!" or
                   (c in "_-" and i and text[i-1].isalpha() and text[i+1:i+2].isalnum())
                   else f"&#{ord(c)};" for i, c in enumerate(text))


def _page(path, title, body, *, program=None, topic=None, folder=None, component=False):
    fields = {"title": _label(title, "Overview")}
    if folder:
        fields["folder_title"] = _label(folder, "Overview")
    if program:
        fields["categories"] = [_label(program, "Program")]
    if topic:
        fields["tags"] = [topic]
    front = "\n".join(f"{key}: {_json(value)}" for key, value in fields.items())
    intro = "import Programs from '@site/Programs'\n\n" if component else ""
    article = "\n\n".join(part for part in body if part)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(f"---\n{front}\n---\n\n{intro}# {_literal(title)}\n\n{article}\n")


def _slug(kind, label, key):
    stem = re.sub("[^a-z0-9]+", "-", label.lower()).strip("-")[:36].rstrip("-")
    return "-".join(filter(None, [kind, stem, sha(key.encode())[:10]]))


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Invalid comparison result")
    return f"{value:.6g}"


def _comparison(row):
    metric = _literal(_label(row["metric"], "Primary metric"))
    direction = {"maximize": "increase", "minimize": "decrease"}[row["direction"]]
    yield f"**{metric}** · Required {direction} of more than {_number(row['margin'])}."
    if row["blockers"] or not row["pairs"]:
        yield "Comparison blocked. The evidence is incomplete or failed a consistency check."
        return
    baseline, candidate = (_number(mean(pair[arm] for pair in row["pairs"])) for arm in ("baseline", "candidate"))
    yield (f"| Paired trials | Baseline mean | Candidate mean | Mean change |\n"
           f"| ---: | ---: | ---: | ---: |\n"
           f"| {len(row['pairs'])} | {baseline} | {candidate} | {_number(row['mean_delta'])} |")
    yield "**Comparison rule met.**" if row["met"] else "**Comparison rule missed.**"
    if row.get("candidate_limits"):
        yield f"Candidate limit violations across all pairs · {len(row['violations'])}"


def _record(project, kind, row, selected):
    related = []
    if kind == "dataset":
        yield f"**Version** · `{row['id']}`"
        yield f"{row['file_count']:,} {'file' if row['file_count'] == 1 else 'files'} · {row['size']:,} bytes"
        if row["name"] in ("mlflow-history", "mlflow-evidence"):
            yield "**MLflow evidence · unverified.** This snapshot preserves a historical observation."
        related.extend("dataset:" + key for key in row["parents"])
    else:
        if kind == "decision":
            yield f"**Exploratory decision** · {_ACTIONS[row['disposition']]}. This snapshot carries no formal approval."
            comparison = row["comparison"]
            related.append("study:" + row["plan_id"])
            if row["supersedes"]:
                related.append("decision:" + row["supersedes"])
            yield "## Comparison at the time of the decision"
        else:
            comparison = project.decisions.compare(row["id"])
            if row.get("previous_plan"):
                related.append("study:" + row["previous_plan"])
            yield "## Exploratory comparison"
        yield from _comparison(comparison)
        related.extend("dataset:" + key for key in comparison["inputs"].values())
    links = [f"- [{_literal(selected[key][0])}]({selected[key][1]})" for key in dict.fromkeys(related)
             if key in selected]
    if links:
        yield "## Related records"
        yield "\n".join(links)


def _project(directory, pages, project, entry, name, nav, decisions):
    rows = {kind + ":" + row["id"]: (title, row) for kind, title, row in _records(project)}
    keys = entry["records"]
    if any(key not in rows for key in keys):
        raise ValueError("A selected record is unavailable in its project. Review the selection.")
    route = directory.relative_to(pages).as_posix()
    selected = {key: (rows[key][0], f"/{route}/{key.split(':')[0]}-{key.split(':')[1][:16]}/")
                for key in keys}
    nav[route] = []
    body = [_literal(entry["summary"])]
    for kind, heading in _KINDS.items():
        links = []
        for key, (title, url) in selected.items():
            if not key.startswith(kind + ":"):
                continue
            slug = url.split("/")[-2]
            nav[route].append(slug)
            link = f"[{_literal(title)}]({url})"
            links.append("- " + link)
            if kind == "decision":
                decisions.append(f"- **{_literal(name)}** · {link}")
            _page(directory / (slug + ".md"), title, _record(project, kind, rows[key][1], selected),
                  program=entry["program"], topic=kind.capitalize())
        if links:
            body.extend(["## " + heading, "\n".join(links)])
    if not any(body):
        body.append("No individual records have been published for this project.")
    _page(directory / "index.md", name, body, program=entry["program"], topic="Project", folder=name)


def generate(workspace, config, root: Path, base_path: str):
    """Write only the curated sources. The caller passes BASE_PATH to Next.js."""
    validate(config)
    if not config["projects"]:
        raise ValueError("Select at least one project to publish")
    if (not isinstance(base_path, str) or len(base_path) > 256
            or not re.fullmatch(r"(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*", base_path)):
        raise ValueError("Invalid publication base path")
    groups = defaultdict(list)
    for item in config["projects"]:
        groups[item["program"].strip()].append(item)
    pages = root / "pages"
    pages.mkdir(parents=True)
    components = root / "components"
    components.mkdir()
    cards, decisions, nav = [], [], {"": []}
    for program, entries in groups.items():
        section = _slug("program", _label(program, ""), program)
        nav[""].append(section)
        nav[section] = []
        area = pages / section
        area.mkdir()
        names, body = [], []
        for entry in entries:
            try:
                project = workspace.get(entry["id"])
                name = _label(project.name, "Project")
                slug = _slug("project", name, entry["id"])
                directory = area / slug
                directory.mkdir()
                _project(directory, pages, project, entry, name, nav, decisions)
            except (KeyError, TypeError, AttributeError, ArithmeticError, RecursionError) as exc:
                raise ValueError("A project or record could not be read. Review the selection.") from exc
            names.append(name)
            nav[section].append(slug)
            body.extend([f"## [{_literal(name)}](/{section}/{slug}/)", _literal(entry["summary"])])
        _page(area / "index.md", program, body, folder=program, topic="Program")
        caption = " · ".join(names[:2]) + (f" and {len(names)-2} more" if len(names) > 2 else "")
        cards.append([section, program, caption])
    count = sum(len(entry["records"]) for entry in config["projects"])
    totals = " · ".join(f"**{n} {label}{'' if n == 1 else 's'}**"
                        for n, label in ((len(groups), "program"), (len(config["projects"]), "project"),
                                         (count, "record")))
    home = [_literal(config["description"]), totals, "<Programs />"]
    if decisions:
        nav[""].append("decisions")
        _page(pages / "decisions.md", "Decision register",
              ["These exploratory snapshots reflect the evidence available when each decision was recorded.",
               "\n".join(decisions)])
        home.append("[Explore the decision register →](/decisions/)")
    _page(pages / "index.mdx", config["title"], home, component=True)
    (components / "Programs.jsx").write_text(_PROGRAMS.replace("PROGRAM_DATA", _json(cards)), encoding="utf-8")
    settings = {
        "title": config["title"], "description": " ".join(config["description"].split()),
        "content": "./pages", "components": "./components", "output": "./dist",
        "search": False, "credit": False, "reading_cards": False, "footer": "Trialweft · Research portfolio",
        "theme": {"default": config["theme"], "color": "indigo", "typeset": "humanist", "navbar": "background"},
        "nav_order": nav, "display": {"navbar": ["browse", "theme"], "crumbs": True,
                                      "toc": ["sections", "related"], "header": ["facets"]},
        "frontmatter": {"facets": {"categories": {"key": "categories", "label": "Program", "color": "teal"},
                                   "tags": {"key": "tags", "label": "Record", "color": "blue"}}},
    }
    with (root / "mndsite.yaml").open("x", encoding="utf-8") as stream:
        stream.write(_json(settings) + "\n")
    return {"programs": len(groups), "projects": len(config["projects"]), "records": count, "base_path": base_path}


_PROGRAMS = """import React from 'react'
import Link from 'next/link'

const programs = PROGRAM_DATA
const palette = [['#a8e7d4','#153f42'],['#b7d5ff','#233957'],['#ffce99','#5a3426'],['#dcd4ff','#322856']]

function Mark({n}) {
  return <svg width="88" height="74" viewBox="0 0 88 74" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
    {n === 0 && <g transform="rotate(-30 44 37)">
      <circle cx="44" cy="37" r="21"/><ellipse cx="44" cy="37" rx="38" ry="12"/>
      <ellipse cx="44" cy="37" rx="38" ry="6" opacity=".42"/><circle cx="70" cy="28" r="4" fill="currentColor"/>
    </g>}
    {n === 1 && <g>{[0,1,2].map(i=><path key={i} d={'M13 '+(24+i*13)+' l31 -16 31 16 -31 16 Z'}
      fill={i === 0 ? 'currentColor' : 'none'} fillOpacity=".22"/>)}<circle cx="44" cy="24" r="4" fill="currentColor"/></g>}
    {n === 2 && <g>{[0,1,2,3].map(i=><path key={i} transform={'translate(0 '+(i*6)+')'}
      d="M7 43 C22 40 21 11 30 11 S40 50 48 37 S60 1 66 19 L81 43" opacity={1-i*.18}/>)}</g>}
  </svg>
}

export default function Programs() {
  return <div style={{display:'grid',gap:12,marginTop:24}}>
    {programs.map(([slug,title,text],i)=>{
      const [background,color] = palette[i % palette.length]
      return <Link key={slug} href={'/'+slug+'/'} className="tw-program"
        style={{borderRadius:16,display:'flex',alignItems:'center',padding:17,gap:18,background,color,textDecoration:'none'}}>
        <div className="tw-emblem"><Mark n={i % 3}/></div>
        <div style={{flex:1,overflowWrap:'anywhere'}}>
          <div style={{fontSize:11,letterSpacing:2,fontWeight:700}}>PROGRAM {String(i+1).padStart(2,'0')}</div>
          <div style={{fontSize:22,fontWeight:650,letterSpacing:'-.5px',lineHeight:1.3,margin:'4px 0'}}>{title}</div>
          <div style={{fontSize:15,lineHeight:1.45}}>{text}</div>
        </div>
        <span style={{fontSize:24}} aria-hidden="true">↗</span>
      </Link>
    })}
    <style>{'.tw-program:hover{box-shadow:inset 0 0 0 2px currentColor}@media(max-width:580px){.tw-emblem{display:none}}'}</style>
  </div>
}
"""
