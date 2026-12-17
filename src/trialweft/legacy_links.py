"""Unverified roles and literal references in selected evidence. Never follow paths or execute code."""

import ast
from collections import defaultdict
import csv
import io
from pathlib import PurePosixPath
import re
import shlex
import tokenize
from xml.etree import ElementTree as ET
import zipfile
import zlib

from .graph_documents import _CREDENTIAL
from .legacy import _safe_path
from .legacy_extract import _PRIVATE

_KIB = 1024
_NOTES = {".md", ".markdown", ".txt", ".log", ".rst", ".docx", ".sh", ".bash"}
_TABLES = {".csv", ".tsv", ".yaml", ".yml"}
_SCRIPTS = {".py", ".sh", ".bash", ".r", ".jl", ".ps1", ".ipynb", ".m"}
_DATA = {".parquet", ".npy", ".npz", ".hdf5", ".h5", ".tif", ".tiff", ".pt", ".pth", ".ckpt"}
_FLAGS = {
    **dict.fromkeys(("--config", "--cfg", "--params", "--parameters", "--config-file", "--hyperparameters"), "parameters"),
    **dict.fromkeys(("--labels", "--label-map", "--classes", "--class-map", "--annotations"), "labels"),
    **dict.fromkeys(("--data", "--dataset", "--input", "--train", "--test", "--weights", "--checkpoint"), "data"),
    **dict.fromkeys(("--output", "--results", "--metrics"), "results"),
}
_PARAMS = {"lr", "learning_rate", "epochs", "batch_size", "dropout", "optimizer", "iterations",
           "hyperparameters", "parameters", "sweep", "threshold", "max_steps", "weight_decay"}
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PREFIX = re.compile(r"^(?:\[INFO\]\s*)?(?:(?:command|cmd|run(?: command)?)\s*[:=]\s*)?(?:\$\s+)?", re.I)
_LAUNCH = re.compile(r"(?:python(?:3(?:\.\d+)?)?|bash|sh|Rscript|julia|torchrun|sbatch)")
_USER_DIRECTORY = re.compile(r"/(?:home|Users|root)/", re.I)
_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def _docx(raw):
    # Read only ordinary Word paragraph text from the main part. No extraction or relationships.
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        parts = [p for p in archive.infolist() if p.filename == "word/document.xml"]
        if len(parts) != 1 or len(archive.infolist()) > 2048:
            raise ValueError
        item = parts[0]
        if (item.flag_bits & 1 or item.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                or item.file_size > 1024 * _KIB or item.file_size > 150 * item.compress_size):
            raise ValueError
        xml = archive.read(item).decode("utf-8-sig")
    # Require UTF-8 and reject any DTD before handing the Unicode text to the parser.
    encoding = re.match(r"""<\?xml[^>]*?\bencoding\s*=\s*["']([^"']+)""", xml, re.I)
    if ("\x00" in xml or "<!DOCTYPE" in xml or "<!ENTITY" in xml
            or encoding and encoding[1].lower() not in {"utf-8", "utf8"}):
        raise ValueError
    paragraphs, parts = [], None
    for event, node in ET.iterparse(io.StringIO(xml), events=("start", "end")):
        if event == "start":
            if node.tag == _WORD + "p":
                if parts is not None:
                    raise ValueError
                parts = []
            continue
        if parts is not None:
            if node.tag == _WORD + "t":
                parts.append(node.text or "")
            elif node.tag == _WORD + "tab":
                parts.append(" ")
            elif node.tag == _WORD + "br":
                parts.append("\n")
            elif node.tag == _WORD + "p":
                paragraphs.append("".join(parts))
                parts = None
        node.clear()
    return paragraphs


def _hint(path, keys=()):
    name = PurePosixPath(path).stem.lower().replace("-", "_")
    if (re.search(r"(?:^|_)(?:label(?:s|_?map)?|classes|class_?map|annotations)(?:_|$)", name)
            or {"label_map", "class_map", "classes"} & set(keys)
            or ({"id", "class_id", "label_id", "index", "value"} & set(keys)
                and {"class", "label", "class_name", "name", "category"} & set(keys))):
        return "labels"
    if re.search(r"(?:^|_)(?:config|params?|parameters|variables|hyperparams|sweep|settings|grid)(?:_|$)", name):
        return "parameters"
    if _PARAMS.intersection(keys):
        return "parameters"
    return "unknown"


def _keys(text, ext):
    if ext in {".csv", ".tsv"}:
        header = text.partition("\n")[0][:4096]
        return {key.strip().lower() for key in next(csv.reader([header], delimiter="," if ext == ".csv" else "\t"))}
    # A small lexical hint only. No YAML tags, aliases or object construction.
    return {m.lower() for m in re.findall(r"(?m)^[ \t]*([a-zA-Z_]\w{0,48})[ \t]*:", text[:8192])}


def _literal(value):
    if (not value or len(value) > 384 or _PRIVATE.search(value) or _CREDENTIAL.search(value)
            or any(x in value for x in "$*?{}[]~|;<>\x60")):
        return None
    path = value.removeprefix("./")
    return path if _safe_path(path) else None


def _command(line):
    if not isinstance(line, str) or len(line) > 560:
        return None
    text = _PREFIX.sub("", line.strip())
    if text.startswith("`") and text.endswith("`"):
        text = text[1:-1]
    if (len(text) > 512 or not text.isprintable() or _PRIVATE.search(text) or _CREDENTIAL.search(text)
            or any(c in text for c in "$;&|<>()\x60{}#*?!~\\") or _USER_DIRECTORY.search(text)):
        return None
    try:
        words = shlex.split(text)
    except ValueError:
        return None
    decoded = " ".join(words)
    if (len(words) < 2 or not _LAUNCH.fullmatch(words[0]) or _PRIVATE.search(decoded)
            or _CREDENTIAL.search(decoded) or _USER_DIRECTORY.search(decoded)):
        return None
    args = words[1:]
    if args[0] == "-u":
        args = args[1:]
    if len(args) >= 2 and args[0] == "-m" and _MODULE.fullmatch(args[1]):
        script, args = args[1].replace(".", "/") + ".py", args[2:]
    elif args and PurePosixPath(args[0]).suffix.lower() in _SCRIPTS:
        script, args = args[0], args[1:]
    else:
        return None
    if not _literal(script):
        return None
    links = [(script, "code")]
    for i, word in enumerate(args):
        flag, _, value = word.partition("=")
        role = _FLAGS.get(flag.replace("_", "-").removesuffix("-file"))
        if role and not value and i + 1 < len(args):
            value = args[i+1]
        if role and value and not value.startswith("-"):
            links.append((value, role))
        elif not word.startswith("-") and (not i or not args[i-1].startswith("-")):
            suffix = PurePosixPath(word).suffix.lower()
            if suffix in _TABLES:
                hint = _hint(word)
                links.append((word, hint if hint != "unknown" else
                              "parameters" if suffix in {".yaml", ".yml"} else "data"))
    return text, links


def _python(text, basenames):
    # Bound tokens before parsing to avoid deeply recursive trees or generated sources.
    for i, _ in enumerate(tokenize.generate_tokens(io.StringIO(text).readline)):
        if i > 12000:
            raise ValueError
    tree = ast.parse(text)
    targets = {node.value: node.targets[0].id for node in ast.walk(tree) if isinstance(node, ast.Assign)
               and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.ImportFrom, ast.Import)):
            names = [node.module] if isinstance(node, ast.ImportFrom) else [n.name for n in node.names]
            for name in names:
                if name and name.rsplit(".", 1)[-1] + ".py" in basenames:
                    yield name.replace(".", "/") + ".py", "code"
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if name not in {"open", "read_csv", "read_table", "read_parquet", "read_json", "load", "loadtxt",
                        "genfromtxt", "imread", "read_excel", "read_yaml", "load_dataset"}:
            continue
        arg = node.args[0] if node.args else next((key.value for key in node.keywords
            if key.arg in {"file", "path", "filepath_or_buffer", "filename", "fname"}), None)
        if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
            continue
        mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
        if name == "open" and mode and (not isinstance(mode, ast.Constant) or mode.value not in {"r", "rb", "rt"}):
            continue
        role = _hint(arg.value)
        if role == "unknown" and node in targets:
            role = _hint(targets[node])
        if role == "unknown":
            role = "parameters" if PurePosixPath(arg.value).suffix.lower() in {".yaml", ".yml", ".toml"} else "data"
        yield arg.value, role


def analyze(files, read_bytes):
    """Inspect only verified copies via read_bytes(file). References are leads, never proven inputs."""
    output = {f["id"]: {"role": "unknown", "reasons": [], "commands": [], "links": []} for f in files}
    by_name, incoming = defaultdict(list), defaultdict(set)
    for f in files:
        if f["digest"]:
            by_name[PurePosixPath(f["path"]).name].append(f)
    ambiguous = set()
    remaining, links_left, commands_left = 32 * 1024 * _KIB, 4096, 1024
    for f in files:
        if not f["digest"]:
            continue
        result = output[f["id"]]
        reasons, links, commands = result["reasons"], result["links"], result["commands"]
        ext = PurePosixPath(f["path"]).suffix.lower()
        seen = set()

        def link(path, role):
            nonlocal links_left
            path = _literal(path)
            if not path or (path, role) in seen:
                return
            if len(links) >= 32 or not links_left:
                if "Reference limit reached" not in reasons:
                    reasons.append("Reference limit reached")
                return
            seen.add((path, role))
            matches = [m for m in by_name.get(PurePosixPath(path).name, ()) if m["id"] != f["id"]]
            matches.sort(key=lambda m: (m["path"] != path, m["source"] != f["source"], m["source"], m["path"]))
            if len(matches) == 1:
                incoming[matches[0]["id"]].add(role)
            if len(matches) > 8 and "Showing up to eight candidates per path" not in reasons:
                reasons.append("Showing up to eight candidates per path")
            links.append({"path": path, "role": role, "candidates": [m["id"] for m in matches[:8]]})
            links_left -= 1

        def command(line, locator):
            nonlocal commands_left
            if len(commands) >= 16 or not commands_left:
                if "Command scan limit reached" not in reasons:
                    reasons.append("Command scan limit reached")
                return
            parsed = _command(line)
            if parsed:
                text, refs = parsed
                if any(c["text"] == text for c in commands):
                    return
                commands.append({"text": text, "locator": locator})
                commands_left -= 1
                for path, role in refs:
                    link(path, role)

        for row in f["observations"]:
            if row.get("command"):
                command(row["command"], row["locator"])
        hint = _hint(f["path"]) if ext in _TABLES else "unknown"
        if ext in _NOTES | _TABLES | {".py"}:
            limit = (2048 if ext == ".docx" else 128 if ext == ".py" else 512) * _KIB
            if f["size"] > min(limit, remaining):
                reasons.append("Content inspection limit reached")
            else:
                raw = read_bytes(f)
                remaining -= len(raw)
                try:
                    text = raw.decode("utf-8-sig") if ext != ".docx" else ""
                    if ext == ".py":
                        for path, role in _python(text, by_name):
                            link(path, role)
                    elif ext in _TABLES:
                        hint = _hint(f["path"], _keys(text, ext))
                    else:
                        lines = _docx(raw) if ext == ".docx" else text.splitlines()
                        unit = "paragraph" if ext == ".docx" else "line"
                        for n, line in enumerate(lines, 1):
                            if n > 20000 or len(commands) >= 16 or not commands_left:
                                reasons.append("Command scan limit reached")
                                break
                            if line.strip():
                                command(line, f"{unit} {n}")
                except (SyntaxError, ValueError, RecursionError, OverflowError, tokenize.TokenError,
                        zipfile.BadZipFile, ET.ParseError, RuntimeError, EOFError, zlib.error, csv.Error):
                    reasons.append("Could not safely inspect this format")
        if hint != "unknown":
            result["role"] = hint
            reasons.append("Table name or field names suggest " + hint)
        if f["observations"]:
            if hint != "unknown":
                result["role"] = "unknown"
                ambiguous.add(f["id"])
                reasons.append("Measurement fields also present. Check the file's purpose.")
            else:
                result["role"] = "results"
                reasons.append("Recognized measurements")
        elif ext in _SCRIPTS:
            result["role"] = "code"
            reasons.append("Script extension")
        elif commands:
            result["role"] = "commands"
            reasons.append("Possible launch instructions")
        elif ext in _DATA:
            result["role"] = "data"
            reasons.append("Data or model file extension")
        elif ext in _NOTES:
            result["role"] = "reference"
            reasons.append("Text or document extension")
    for fid, roles in incoming.items():
        result = output[fid]
        if result["role"] not in {"unknown", "reference"}:
            roles.add(result["role"])
        if fid in ambiguous:
            roles.add("unknown")
        result["reasons"].append("Possible use by a command or script")
        result["role"] = next(iter(roles)) if len(roles) == 1 else "unknown"
        if len(roles) > 1:
            result["reasons"].append("Conflicting role clues")
    return output
