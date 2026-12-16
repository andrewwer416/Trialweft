"""A local, reproducible research graph. Snapshots contain data, never executable queries."""

from collections import Counter, defaultdict, deque
from contextlib import closing
from itertools import combinations
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from researchflow.hashing import DIGEST, canonical, read_file, read_json, sha

from .project import Project

CATALOG = "trialweft.catalog.v1"
GRAPH = "trialweft.graph.v1"
MAX_BYTES = 64 * 1024 * 1024
MAX_NODES = 30_000
MAX_EDGES = 150_000
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
LABEL = re.compile(r"[a-z][a-z0-9_]{0,63}")
HEX = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
NODE_FIELDS = {"id", "kind", "project", "title", "source", "digest", "text", "status"}
STOP = frozenset("a an and are as at be by can did do does for from has have how i in is it of on or our that the "
                 "their this to was we were what when where which who why with would".split())


def _limit(nodes, edges):
    if len(nodes) > MAX_NODES or len(edges) > MAX_EDGES:
        raise ValueError("Graph exceeds 30,000 nodes or 150,000 edges. Select a smaller catalog.")


def _validate(node):
    if (not isinstance(node, dict) or node.keys() != NODE_FIELDS
            or not all(isinstance(v, str) and "\x00" not in v for v in node.values())
            or not ALIAS.fullmatch(node["project"]) or not LABEL.fullmatch(node["kind"])
            or not node["id"].startswith(f'{node["project"]}:{node["kind"]}:')
            or not node["id"].isprintable() or not node["id"].split(":", 2)[-1]
            or (node["digest"] and not DIGEST.fullmatch(node["digest"]))):
        raise ValueError("Invalid graph node")


def _edges(nodes, edges):
    unique = set()
    for edge in edges:
        if (not isinstance(edge, dict) or edge.keys() != {"source", "relation", "target"}
                or not all(isinstance(v, str) for v in edge.values()) or not LABEL.fullmatch(edge["relation"])
                or edge["source"] not in nodes or edge["target"] not in nodes):
            raise ValueError("Invalid graph relation or missing endpoint")
        unique.add((edge["source"], edge["relation"], edge["target"]))
    return [{"source": a, "relation": r, "target": b} for a, r, b in sorted(unique)]


def _identical(nodes):
    """A star keeps copies connected even after removing the original hub by scoping."""
    groups = defaultdict(list)
    for node in nodes:
        if node["digest"] and node["kind"] in {"artifact", "document", "legacy_source", "legacy_reference", "code_hypothesis"}:
            groups[node["digest"]].append(node["id"])
    for group in groups.values():
        first, *others = sorted(group)
        for other in others:
            yield {"source": first, "relation": "same_bytes", "target": other}


def _extend(nodes, edges, concepts):
    """Derive only reproducible links. Similar words never imply corroboration."""
    indexed = defaultdict(list)
    roots = {}
    for node in nodes:
        if node["kind"] == "project":
            roots[node["project"]] = node["id"]
        if node["digest"]:
            indexed[node["digest"]].append(node["id"])
    def link(a, rel, b):
        edges.append({"source": a, "relation": rel, "target": b})
        _limit(nodes, edges)

    edges.extend(_identical(nodes))
    _limit(nodes, edges)
    for node in nodes:
        if node["kind"] == "passage":
            for digest in sorted(set(HEX.findall(node["text"]))):
                for key in indexed.get(digest, ()):
                    if key != node["id"]:
                        link(node["id"], "mentions_digest", key)
    if not isinstance(concepts, dict) or len(concepts) > 64:
        raise ValueError("Use at most 64 named concepts")
    original = list(nodes)
    for label, terms in sorted(concepts.items()):
        if (not isinstance(label, str) or not label.strip() or not label.isprintable() or len(label) > 80
                or not isinstance(terms, list) or not 1 <= len(terms) <= 16
                or any(not isinstance(t, str) or not t.strip() or not t.isprintable() or len(t) > 80 for t in terms)):
            raise ValueError("Each concept requires a name and 1–16 nonempty search terms")
        pattern = re.compile(r"(?<![^\W_])(?:" + "|".join(map(re.escape, terms)) + r")(?![^\W_])", re.I)
        key = sha(canonical([label, sorted(terms)]))
        matched = {}
        for node in original:
            if not pattern.search(node["title"] + " " + node["text"]):
                continue
            alias = node["project"]
            if alias not in matched:
                identity = f"{alias}:concept:{key}"
                nodes.append({"id": identity, "kind": "concept", "project": alias, "title": label,
                              "text": ", ".join(terms), "source": "Catalog vocabulary", "digest": key,
                              "status": "lexical match"})
                matched[alias] = identity
                link(roots[alias], "contains", identity)
            link(node["id"], "mentions", matched[alias])
        for left, right in combinations(sorted(matched.values()), 2):
            link(left, "same_concept", right)


def _collect(alias, entry, base):
    from .graph_documents import documents

    if (not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip()
            or not isinstance(entry.get("documents", []), list)
            or any(not isinstance(s, str) for s in entry.get("documents", []))):
        raise ValueError("Each project needs a path and an optional list of documents")
    mode = entry.get("type", "trialweft")
    required = {"type", "path", "documents"}
    root = base / entry["path"]
    if not root.is_dir() or root.is_symlink():
        raise ValueError("The configured project directory is unavailable or symlinked")
    if mode == "trialweft":
        from .graph_records import records
        if entry.keys() - (required | {"artifact_text"}) or type(entry.get("artifact_text", False)) is not bool:
            raise ValueError("Unexpected Trialweft catalog setting")
        nodes, edges = records(alias, Project(root), include_text=entry.get("artifact_text", False))
    elif mode == "documents":
        if entry.keys() - required or not entry.get("documents"):
            raise ValueError("A document project requires an explicit file or directory selection")
        nodes = [{"id": alias + ":project:root", "project": alias, "kind": "project", "title": alias,
                  "source": "Catalog", "text": "Selected documents", "digest": "", "status": "documents"}]
        edges = []
    elif mode == "review":
        if (entry.keys() != {"path", "type", "config", "manifest"}
                or not isinstance(entry["config"], str) or not entry["config"]
                or not isinstance(entry["manifest"], str) or not DIGEST.fullmatch(entry["manifest"])):
            raise ValueError("Review projects require a trusted config and exact manifest digest")
        try:
            from .graph_review import review_records
            nodes, edges = review_records(alias, root, base / entry["config"], entry["manifest"])
        except ModuleNotFoundError:
            raise ValueError("Review graphs require trialweft[integrations]") from None
    elif mode == "native":
        if (entry.keys() - (required | {"config", "profile", "project_id", "ref"})
                or any(not isinstance(entry.get(k), str) or not entry[k] for k in ("config", "profile", "project_id"))
                or ("ref" in entry and not isinstance(entry["ref"], str))):
            raise ValueError("Native projects require config, profile, project_id and an optional full ref")
        try:
            from .graph_native import native_records
            nodes, edges = native_records(alias, base / entry["config"], entry["profile"],
                                          entry["project_id"], entry.get("ref"))
        except ModuleNotFoundError:
            raise ValueError("Native graphs require trialweft[integrations]") from None
    else:
        raise ValueError("Use trialweft, native, review or documents as the project type")
    docs, references = documents(alias, root, entry.get("documents", []))
    return nodes + docs, edges + references


def _write_new(path: Path, data: bytes):
    """Publish a complete private snapshot and refuse to overwrite an existing file."""
    path = Path(path)
    with NamedTemporaryFile(dir=path.parent) as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
        os.link(output.name, path)


class KnowledgeGraph:
    """An immutable snapshot for one local trust boundary. Search filters are for relevance."""

    def __init__(self, nodes, edges):
        if not isinstance(nodes, list) or not isinstance(edges, list):
            raise ValueError("Invalid graph inventory")
        _limit(nodes, edges)
        for node in nodes:
            _validate(node)
        self.nodes = {row["id"]: row.copy() for row in sorted(nodes, key=lambda n: n["id"])}
        if len(self.nodes) != len(nodes):
            raise ValueError("Duplicate graph node")
        self.aliases = sorted({node["project"] for node in nodes})
        if not self.aliases or any(f"{a}:project:root" not in self.nodes for a in self.aliases):
            raise ValueError("Missing project node")
        self.edges = _edges(self.nodes, edges)
        self._adj = defaultdict(list)
        for edge in self.edges:
            a, b = edge["source"], edge["target"]
            self._adj[a].append((b, edge))
            self._adj[b].append((a, edge))
        if len(canonical(self.payload())) > MAX_BYTES - 128:
            raise ValueError("Graph exceeds the 64 MiB snapshot limit")

    @classmethod
    def build(cls, catalog: str | Path, *, projects=None):
        path = Path(catalog)
        doc = read_json(read_file(path))
        if (not isinstance(doc, dict) or doc.get("schema_version") != CATALOG
                or doc.keys() - {"schema_version", "projects", "concepts", "links"}
                or not isinstance(doc.get("projects"), dict) or not 1 <= len(doc["projects"]) <= 64
                or any(not ALIAS.fullmatch(k) for k in doc["projects"])):
            raise ValueError("Expected a trialweft.catalog.v1 file with 1–64 project aliases")
        aliases = _selection(projects, doc["projects"])
        nodes, edges = [], []
        size = 0
        for alias in aliases:
            try:
                items, links = _collect(alias, doc["projects"][alias], path.resolve().parent)
            except (ValueError, OSError, KeyError, TypeError) as error:
                msg = str(error)[:300] if isinstance(error, ValueError) else "Cannot read source records"
                raise ValueError(f"Project {alias}: {msg}") from None
            nodes.extend(items)
            edges.extend(links)
            _limit(nodes, edges)
            size += len(canonical([items, links]))
            if size > MAX_BYTES:
                raise ValueError("Select a smaller catalog for a graph under 64 MiB")
        _extend(nodes, edges, doc.get("concepts", {}))
        # A catalog may curate connections, but cannot manufacture evidence or provenance.
        links = doc.get("links", [])
        if not isinstance(links, list) or len(links) > 1000:
            raise ValueError("Supply up to 1,000 explicit catalog links")
        available = {n["id"] for n in nodes}
        for link in links:
            if (not isinstance(link, dict) or link.keys() != {"source", "relation", "target"}
                    or not all(isinstance(v, str) for v in link.values())
                    or link["relation"] not in {"motivated_by", "compares_with", "discusses"}
                    or link["source"] == link["target"]):
                raise ValueError("Expected a catalog link with source, relation and target")
            endpoints = {link["source"], link["target"]}
            owners = {item.partition(":")[0] for item in endpoints}
            if owners - doc["projects"].keys():
                raise ValueError("Unknown project in catalog link")
            if owners.issubset(aliases):
                if not endpoints.issubset(available):
                    raise ValueError("Catalog link refers to a missing or revised node")
                edges.append({**link, "relation": "catalog_" + link["relation"]})
        return cls(nodes, edges)

    def payload(self):
        return {"schema_version": GRAPH, "nodes": list(self.nodes.values()), "edges": self.edges}

    @property
    def digest(self):
        return sha(canonical(self.payload()))

    def save(self, path: str | Path):
        _write_new(Path(path), canonical({**self.payload(), "sha256": self.digest}))
        return self.stats()

    @classmethod
    def load(cls, path: str | Path, *, expected=None):
        doc = read_json(read_file(Path(path), limit=MAX_BYTES))
        if not isinstance(doc, dict) or doc.get("schema_version") != GRAPH:
            raise ValueError("Expected a trialweft.graph.v1 snapshot")
        digest = doc.pop("sha256", None)
        if digest != sha(canonical(doc)) or (expected is not None and digest != expected):
            raise ValueError("Graph snapshot digest mismatch")
        graph = cls(doc.get("nodes"), doc.get("edges"))
        if digest != graph.digest:
            raise ValueError("Noncanonical graph inventory")
        return graph

    def stats(self):
        return {"sha256": self.digest, "projects": self.aliases, "nodes": len(self.nodes), "edges": len(self.edges),
                "kinds": dict(Counter(n["kind"] for n in self.nodes.values())),
                "relations": dict(Counter(e["relation"] for e in self.edges))}

    def scope(self, projects):
        if projects is None:
            return self
        selected = _selection(projects, self.aliases)
        nodes = {k: n for k, n in self.nodes.items() if n["project"] in selected}
        edges = [e for e in self.edges if e["source"] in nodes and e["target"] in nodes
                 and e["relation"] != "same_bytes"]
        edges.extend(_identical(nodes.values()))
        return KnowledgeGraph(list(nodes.values()), edges)

    def search(self, query: str, *, limit=10, kind=None, projects=None, offset=0):
        graph = self.scope(projects)
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 400 or not query.strip().isprintable():
            raise ValueError("Use a 1–400 character single-line query")
        if not 1 <= limit <= 100 or not 0 <= offset <= MAX_NODES:
            raise ValueError("Use limit 1–100 and offset 0–30,000")
        term = query.strip().lower()
        words = list(dict.fromkeys(re.findall(r"[^\W_]+", term)))
        if not 1 <= len(words) <= 40:
            raise ValueError("Search requires 1–40 distinct words or an exact node ID")
        tokens = [w for w in words if w not in STOP] or words
        match = " OR ".join(f'"{word}"' for word in tokens)
        if kind and not LABEL.fullmatch(kind):
            raise ValueError("Use a graph node kind")
        wanted = set(tokens)
        def coverage(key):
            row = graph.nodes[key]
            return len(wanted.intersection(re.findall(r"[^\W_]+", (row["title"]+" "+row["text"]).lower())))

        try:
            with closing(sqlite3.connect(":memory:")) as db:
                db.create_function("coverage", 1, coverage)
                db.execute("CREATE VIRTUAL TABLE idx USING fts5(key UNINDEXED, title, body, source, tags, identifiers, kind UNINDEXED, digest UNINDEXED)")
                db.executemany("INSERT INTO idx VALUES (?,?,?,?,?,?,?,?)",
                               ((n["id"], n["title"], n["text"], n["source"],
                                 " ".join((n["kind"], n["status"], n["project"])), n["id"] + " " + n["digest"], n["kind"], n["digest"])
                                for n in graph.nodes.values() if kind is None or kind == n["kind"]))
                ranked = db.execute("""SELECT key, snippet(idx, 2, '', '', ' … ', 38) FROM idx
                    WHERE idx MATCH ? ORDER BY
                    (lower(key)=?) DESC, (digest=?) DESC,
                    (kind='concept' AND lower(title)<>?) ASC, coverage(key) DESC,
                    instr(lower(title),?)>0 DESC, bm25(idx,0,5,1,0.55,0.5,0.1),key LIMIT ? OFFSET ?""",
                                    (match, term, term, term, term, limit + 1, offset)).fetchall()
        except sqlite3.OperationalError as exc:
            raise ValueError("Graph search needs a Python SQLite build with FTS5") from exc
        hits = []
        for key, snippet in ranked[:limit]:
            row = graph.nodes[key]
            adjacent = sorted(graph._adj[key], key=lambda pair: (pair[1]["relation"] == "contains", pair[0]))
            hits.append({**{k: v for k, v in row.items() if k != "text"}, "excerpt": snippet[:1200],
                         "links": [e for _, e in adjacent[:6]], "link_count": len(adjacent)})
        return {"query": query, "projects": graph.aliases, "hits": hits,
                "next_offset": offset + limit if len(ranked) > limit else None}

    def changes(self, newer):
        """Compare two snapshots by identifier and relationship. No inference about causes."""
        if not isinstance(newer, KnowledgeGraph):
            raise ValueError("Expected another KnowledgeGraph")
        def compact(keys, graph):
            return [{f: graph.nodes[key][f] for f in ("id", "title", "status", "digest")} for key in sorted(keys)]
        def edge_diff(first, second):
            other = {(e["source"], e["relation"], e["target"]) for e in second.edges}
            return [e for e in first.edges if (e["source"], e["relation"], e["target"]) not in other]
        before, after = self.nodes.keys(), newer.nodes.keys()
        return {"before": self.digest, "after": newer.digest,
                "added": compact(after - before, newer), "removed": compact(before - after, self),
                "modified": [{"id": k, "fields": sorted(f for f in self.nodes[k]
                                                       if newer.nodes[k][f] != self.nodes[k][f])}
                             for k in sorted(before & after) if newer.nodes[k] != self.nodes[k]],
                "new_edges": edge_diff(newer, self), "lost_edges": edge_diff(self, newer)}

    def impact(self, start, *, copies=False):
        """Find recorded descendants. Topic matches and provenance guesses never count."""
        if start not in self.nodes:
            raise ValueError("Unknown graph node ID")
        reverse = {"uses", "derived_from", "contains_file", "attempts", "evaluates", "cites",
                   "cites_start", "recorded_from", "depends_on", "supersedes", "annotates"}
        queue = deque([start])
        parents = {start: None}
        links = []
        while queue:
            key = queue.popleft()
            for other, edge in self._adj[key]:
                if other in parents:
                    continue
                rel = edge["relation"]
                if (rel in reverse and edge["target"] == key or
                        rel == "reports" and edge["source"] == key or
                        copies and rel == "same_bytes"):
                    parents[other] = key
                    links.append(edge)
                    queue.append(other)
        hits = [{**{f: self.nodes[key][f] for f in ("id", "project", "kind", "title", "status")},
                 "via": parent} for key, parent in parents.items() if parent is not None]
        return {"start": start, "sha256": self.digest, "include_identical_files": copies,
                "dependents": hits, "edges": links, "counts": dict(Counter(h["kind"] for h in hits))}

    def _walk(self, start, depth, *, membership):
        if start not in self.nodes or not 0 <= depth <= 12:
            raise ValueError("Use a known graph node ID and depth 0–12")
        queue = deque([(start, 0)])
        found = {start}
        yield start, 0, None, None
        while queue:
            key, dist = queue.popleft()
            if dist >= depth:
                continue
            for other, edge in self._adj[key]:
                if other in found or (not membership and edge["relation"] == "contains"
                                      and "project" in (self.nodes[key]["kind"], self.nodes[other]["kind"])):
                    continue
                found.add(other)
                yield other, dist + 1, key, edge
                queue.append((other, dist + 1))

    def neighbors(self, start, *, depth=1, limit=50, membership=False):
        if not 1 <= limit <= 500:
            raise ValueError("Select 1–500 nodes")
        nodes = {}
        for key, _, _, _ in self._walk(start, depth, membership=membership or self.nodes.get(start, {}).get("kind") == "project"):
            if len(nodes) >= limit:
                break
            nodes[key] = self.nodes[key]
        return {"nodes": list(nodes.values()), "truncated": key not in nodes,
                "edges": [e for e in self.edges if e["source"] in nodes and e["target"] in nodes]}

    def path(self, start, end, *, depth=8, membership=False):
        if end not in self.nodes:
            raise ValueError("Unknown destination node")
        previous = {}
        for key, _, parent, edge in self._walk(start, depth, membership=membership):
            previous[key] = (parent, edge)
            if key == end:
                route, edges = [key], []
                while key != start:
                    key, link = previous[key]
                    route.append(key)
                    edges.append(link)
                return {"found": True, "nodes": [self.nodes[k] for k in reversed(route)], "edges": edges[::-1]}
        return {"found": False, "nodes": [], "edges": []}


def _selection(projects, allowed):
    if projects is None:
        return sorted(allowed)
    if (not isinstance(projects, (tuple, list)) or not projects
            or any(not isinstance(p, str) or p not in allowed for p in projects)):
        raise ValueError("Select one or more known project aliases")
    return sorted(set(projects))
