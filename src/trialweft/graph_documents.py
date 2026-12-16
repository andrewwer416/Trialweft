"""Opt-in local document inventory. Text and Markdown links are untrusted data."""

import io
import os
from pathlib import Path
import posixpath
import re
import stat
from urllib.parse import unquote

from researchflow.datasets import _open, _stamp, _transfer
from researchflow.hashing import canonical, sha


_TEXT = set(".md .markdown .txt .rst .py .json .jsonl .csv .tsv .toml .yaml .yml .tex .bib .sql .jl .r".split())
_MAX_FILE = 1024 * 1024
_MAX_TEXT = 16 * _MAX_FILE
_MAX_FILES = 512
_MAX_PASSAGES = 10_000
_MAX_ENTRIES = 20_000
_ALIAS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
_SENSITIVE_NAME = re.compile(
    r"(?:^|[._-])(?:secrets?|credentials?|passwords?|passwd|api[_-]?keys?|private[_-]?keys?|tokens?|"
    r"auth|env|netrc|id_rsa|id_ed25519|id_dsa|id_ecdsa|keystore|keyring|cookies?|ssh|gnupg|"
    r"pem|key|p12|pfx|jks|kdbx)(?:$|[._-])", re.I,
)
_CREDENTIAL = re.compile(
    r"-----BEGIN [^\n]{0,50}PRIVATE KEY-----|\bbearer[ \t]+[a-z0-9+/._=-]{4,}"
    r"|\bbasic[ \t]+[a-z0-9+/]{12,}={0,2}\b|\beyJ[\w-]{6,}\.[\w-]+\.[\w-]+"
    r"|\b(?:sk-|gh[pousr]_|github_pat_|glpat-|hf_|AKIA)[a-z0-9_-]{12,}"
    r"|(?:api[ _-]?key|password|passwd|secret|token|authorization|credential|private[ _-]?key)"
    r"""["']?\s*[:=]\s*\S"""
    r"|\b[a-z]{1,24}://[^/\s]{1,512}@|https?://[^\s<>\)\]]{1,2048}\?"
    r"|[?&](?:sig|signature|x-amz-signature)=",
    re.I,
)
_LINK = re.compile(r"\]\(\s*(?:<([^>\n]{1,1024})>|([^\s)<>]{1,1024}))(?:[ \t]+\"[^\"\n]*\")?\)")
_HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.+)")
_CODE = re.compile(r"^(?:async )?(?:def|class) [\w]+")
_HEX = re.compile(r"(?<![a-f0-9])[a-f0-9]{64}(?![a-f0-9])", re.I)


def _safe(part):
    return (part and not part.startswith(".") and part.isprintable() and "\\" not in part
            and ":" not in part and not _SENSITIVE_NAME.search(part) and not _CREDENTIAL.search(part)
            and part.lower() not in {"__pycache__", "node_modules", "venv"})


def _select(root, paths):
    """Inspect only selected directories. Never follow links in any path component."""
    entries = 0
    selected = {}
    visited = set()

    def visit(rel, explicit):
        nonlocal entries
        if len(rel.parts) > 32 or len(str(rel)) > 1024:
            raise ValueError("Document path exceeds depth or length limit")
        path = root / rel
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            selected[rel] = (_stamp(info), explicit or selected.get(rel, (None, False))[1])
            if len(selected) > _MAX_FILES:
                raise ValueError("Select at most 512 files per project")
        elif stat.S_ISDIR(info.st_mode):
            if rel in visited:
                return
            visited.add(rel)
            with _open(path) as fd, os.scandir(fd) as listing:
                for item in listing:
                    entries += 1
                    if entries > _MAX_ENTRIES:
                        raise ValueError("Document directory scan exceeds 20,000 entries")
                    if _safe(item.name):
                        visit(rel / item.name, False)
        elif explicit:
            raise ValueError("Choose a regular file or directory without links")

    for value in paths:
        if isinstance(value, str):
            value = value.removesuffix("/")
        if not isinstance(value, str) or not all(_safe(part) for part in value.split("/")):
            raise ValueError("Choose a safe relative file or directory without hidden or sensitive names")
        relative = Path(value)
        if any((root / parent).is_symlink() for parent in reversed(relative.parents)):
            raise ValueError("Document paths cannot contain symlinks")
        visit(relative, True)
    return selected


def _chunks(text, suffix):
    """Split at headings and line boundaries. Preserve bytes and long hash citations."""
    lines = text.splitlines(keepends=True)
    title, start, body = "", 1, ""
    for index, line in enumerate(lines, 1):
        heading = None
        if suffix in (".md", ".markdown"):
            heading = _HEADING.match(line)
        elif suffix == ".py":
            heading = _CODE.match(line)
        elif suffix == ".rst" and index < len(lines) and re.fullmatch(r"[=~-]{3,}", lines[index].strip()):
            heading = re.match(r".+", line)
        if body and (heading or index - start >= 40 or len(body) + len(line) > 4096):
            yield start, index - 1, title, body
            start, body = index, ""
        if heading:
            title = heading.group().strip("# \t\r\n")[:110]
        offset = 0
        while len(line) - offset > 4096:
            boundary = offset + 4096
            # Avoid cutting a literal SHA-256 citation in a long line of JSON or CSV.
            for match in _HEX.finditer(line, boundary - 64, boundary + 65):
                if match.start() < boundary < match.end():
                    boundary = match.start()
                    break
            yield index, index, title, line[offset:boundary]
            offset = boundary
        body += line[offset:]
    if body:
        yield start, len(lines), title, body


def _references(relative, text):
    for match in _LINK.finditer(text):
        target = unquote((match[1] or match[2]).split("#")[0].split("?")[0])
        if not target or target.startswith("/") or ":" in target or "\\" in target:
            continue
        # Compare names in the inventory only. No link is opened.
        yield posixpath.normpath(posixpath.join(str(relative.parent), target))


def _node(alias, kind, key, title, text, source, digest, status=""):
    return {"id": f"{alias}:{kind}:{sha(canonical(key))}", "project": alias, "kind": kind,
            "title": title[:159], "text": text, "source": source, "digest": digest, "status": status}


def documents(alias: str, root: Path, paths: list[str]) -> tuple[list[dict], list[dict]]:
    """Return deterministic nodes and edges for explicitly selected project paths.

    Hidden entries, links and likely credentials are omitted during directory
    scans and rejected when explicitly named. Inspect the selection before sharing.
    """
    if not isinstance(alias, str) or not _ALIAS.fullmatch(alias):
        raise ValueError("Use a valid project alias")
    if not isinstance(paths, list) or len(paths) > _MAX_FILES:
        raise ValueError("Supply up to 512 relative paths")
    if not paths:
        return [], []
    root = Path(root).absolute()
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected a project directory")
    nodes, edges, by_path, links = [], [], {}, set()
    total = passages = 0
    try:
        selected = _select(root, paths)
        names = {str(path) for path in selected}
        for relative, (stamp, explicit) in sorted(selected.items()):
            path = str(relative)
            suffix = relative.suffix.lower()
            buffer = io.BytesIO() if suffix in _TEXT and stamp[2] <= _MAX_FILE else None
            result = _transfer(root / relative, buffer, stamp)
            digest = result["sha256"]
            text = None
            if buffer is not None:
                try:
                    text = buffer.getvalue().decode("utf-8-sig")
                except UnicodeDecodeError:
                    pass
                if text is not None and any(not c.isprintable() and c not in "\r\n\t\u00a0" for c in text):
                    text = None
            if text is None:
                node = _node(alias, "artifact", [path, digest], relative.name,
                             f"{path} ({result['size']} bytes)", path, digest, "metadata_only")
            else:
                if _CREDENTIAL.search(text):
                    if explicit:
                        raise ValueError("Possible credentials in selected document")
                    continue
                total += result["size"]
                if total > _MAX_TEXT:
                    raise ValueError("Select at most 16 MiB of document text per project")
                node = _node(alias, "document", [path, digest], relative.name, path, path, digest)
                if suffix in (".md", ".markdown"):
                    links.update((path, target) for target in _references(relative, text) if target in names)
            by_path[path] = node["id"]
            nodes.append(node)
            edges.append({"source": f"{alias}:project:root", "relation": "contains", "target": node["id"]})
            if text is None:
                continue
            for number, (start, end, heading, body) in enumerate(_chunks(text, suffix)):
                if not body.strip():
                    continue
                passages += 1
                if passages > _MAX_PASSAGES:
                    raise ValueError("Select at most 10,000 searchable passages per project")
                citation = f"{path}:{start}-{end}"
                title = heading or relative.name
                passage = _node(alias, "passage", [node["id"], number], f"{title} ({start}–{end})",
                                body, citation, sha(body.encode("utf-8")))
                nodes.append(passage)
                edges.append({"source": node["id"], "relation": "contains", "target": passage["id"]})
        if selected != _select(root, paths):
            raise ValueError("Document inventory changed during extraction")
    except OSError as exc:
        raise ValueError("Cannot read selected project documents") from exc

    for source, target in sorted(links):
        if target in by_path and target != source:
            edges.append({"source": by_path[source], "relation": "references", "target": by_path[target]})
    return nodes, edges
