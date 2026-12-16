"""Catalog compilation and local graph exploration."""

from pathlib import Path

from .knowledge import KnowledgeGraph


def register(commands):
    top = commands.add_parser("graph", help="Build and query a private cross-project knowledge graph")
    actions = top.add_subparsers(dest="action", required=True)
    from . import graph_assistant
    graph_assistant.register(actions)
    build = actions.add_parser("build", help="Index a trusted catalog as an immutable JSON snapshot")
    build.add_argument("catalog", type=Path)
    build.add_argument("output", type=Path)
    build.add_argument("--only", action="append", metavar="ALIAS")
    refresh = actions.add_parser("refresh", help="Write a complete graph and review library to a new folder")
    refresh.add_argument("catalog", type=Path)
    refresh.add_argument("output", type=Path)
    refresh.add_argument("--only", action="append", metavar="ALIAS")
    refresh.add_argument("--previous", type=Path, help="Previous JSON snapshot with the same aliases")
    refresh.add_argument("--previous-expected", metavar="SHA256")
    for cmd, description in (
        ("stats", "Inspect coverage and digest"),
        ("check", "Check whether the current sources still match"),
        ("review", "Review decisions and open questions across projects"),
        ("changes", "Compare this snapshot with a newer snapshot"),
        ("impact", "Find recorded downstream uses of a dataset or result"),
        ("search", "Find cited results by text, ID or digest"),
        ("show", "Get one node by ID"),
        ("neighbors", "Follow typed relationships around a record"),
        ("path", "Find a shortest connection between two records"),
        ("view", "Export an interactive, standalone HTML explorer"),
        ("mcp", "Expose a pinned selection over read-only stdio MCP"),
    ):
        sub = actions.add_parser(cmd, help=description)
        sub.add_argument("snapshot", type=Path)
        sub.add_argument("--expected", metavar="SHA256", required=cmd == "mcp")
        if cmd != "check":
            sub.add_argument("--only", action="append", metavar="ALIAS", required=cmd == "mcp")
        if cmd == "impact":
            sub.add_argument("node")
            sub.add_argument("--copies", action="store_true", help="Also follow byte-identical file copies")
        if cmd == "review":
            sub.add_argument("--output", type=Path, help="Also export a standalone HTML review")
        if cmd == "changes":
            sub.add_argument("newer", type=Path)
            sub.add_argument("--new-expected", metavar="SHA256")
        if cmd == "search":
            sub.add_argument("query")
            sub.add_argument("--kind")
            sub.add_argument("--limit", type=int, default=10)
            sub.add_argument("--offset", type=int, default=0)
        if cmd in {"show", "neighbors", "path"}:
            sub.add_argument("node")
        if cmd in {"neighbors", "path"}:
            sub.add_argument("--depth", type=int, default=8 if cmd == "path" else 1)
            sub.add_argument("--membership", action="store_true", help="Allow project membership as a link")
        if cmd == "neighbors":
            sub.add_argument("--limit", type=int, default=50)
        if cmd == "path":
            sub.add_argument("target")
        if cmd == "check":
            sub.add_argument("catalog", type=Path)
        if cmd == "view":
            sub.add_argument("output", type=Path)


def execute(args):
    if args.action == "ask":
        from .graph_assistant import execute as ask
        return ask(args)
    if args.action == "refresh":
        from .library import refresh
        return refresh(args.catalog, args.output, projects=args.only,
                       previous=args.previous, expected=args.previous_expected)
    if args.action == "build":
        return KnowledgeGraph.build(args.catalog, projects=args.only).save(args.output)
    if args.action == "mcp":
        try:
            from .graph_mcp import serve
        except ModuleNotFoundError:
            raise ValueError("Graph MCP requires trialweft[mcp]") from None
        return serve(args.snapshot, expected=args.expected, projects=args.only)
    graph = KnowledgeGraph.load(args.snapshot, expected=args.expected)
    if args.action == "check":
        current = KnowledgeGraph.build(args.catalog, projects=graph.aliases)
        if current.digest != graph.digest:
            raise ValueError("Graph sources changed. Build a fresh snapshot to a new path.")
        return {"current": True, "sha256": graph.digest, "projects": graph.aliases}
    graph = graph.scope(args.only)
    match args.action:
        case "review":
            from .portfolio import portfolio
            return portfolio(graph, args.output)
        case "changes":
            return graph.changes(KnowledgeGraph.load(args.newer, expected=args.new_expected).scope(args.only))
        case "impact":
            return graph.impact(args.node, copies=args.copies)
        case "stats":
            return graph.stats()
        case "search":
            return graph.search(args.query, limit=args.limit, offset=args.offset, kind=args.kind)
        case "show":
            if args.node not in graph.nodes:
                raise ValueError("Unknown node in this selection")
            return graph.nodes[args.node]
        case "neighbors":
            return graph.neighbors(args.node, depth=args.depth, limit=args.limit, membership=args.membership)
        case "path":
            return graph.path(args.node, args.target, depth=args.depth, membership=args.membership)
        case "view":
            from .graph_view import export
            return export(graph, args.output)
