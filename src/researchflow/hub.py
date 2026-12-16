"""Serve a read-only ResearchFlow catalog on IPv4 loopback."""

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import hub_ui
from .hashing import DIGEST, read_file, safe_relative, sha
from .hub_catalog import Catalog
from .models import COMMIT_IDS, RUN_IDS, matches


LOOPBACK = "127.0.0.1"
PROJECT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
DEMO_FILES = {".html": "text/html; charset=utf-8", ".json": "application/json; charset=utf-8"}
DEMO_LEGACY = {"protocol", "baseline", "candidate", "exploration", "index.html", "demo.json", "comparison.json"}
MAX_EXPORT = 8 * 1024 * 1024


class InvalidRequest(ValueError):
    pass


class HubServer(ThreadingHTTPServer):
    def __init__(self, port: int, catalog: Catalog, demo_dir: Path):
        self.catalog = catalog
        self.demo_dir = demo_dir.resolve()
        super().__init__((LOOPBACK, port), HubHandler)


def _parameter(query: dict, name: str, size: int) -> str | None:
    values = query.get(name)
    if values is None:
        return None
    if len(values) != 1 or len(values[0]) > size or any(not char.isprintable() for char in values[0]):
        raise InvalidRequest
    return values[0]


def _ref(query: dict) -> str | None:
    ref = _parameter(query, "ref", 64)
    if ref is not None and not matches(COMMIT_IDS, ref):
        raise InvalidRequest
    return ref


def _route_parts(target: str) -> tuple[list[str], dict]:
    if len(target) > 4096 or not target.startswith("/") or target.startswith("//"):
        raise InvalidRequest
    try:
        parsed = urlsplit(target)
        path = unquote(parsed.path, errors="strict")
        if parsed.fragment or "\\" in path or any(not char.isprintable() for char in path):
            raise InvalidRequest
        parts = path[1:].removesuffix("/").split("/") if path != "/" else []
        if any(part in {"", ".", ".."} for part in parts):
            raise InvalidRequest
        return parts, parse_qs(parsed.query, keep_blank_values=True, max_num_fields=8, errors="strict")
    except (UnicodeError, ValueError):
        raise InvalidRequest from None


class HubHandler(BaseHTTPRequestHandler):
    server: HubServer

    def log_message(self, *_args):
        # Raw URLs may carry operator-controlled identifiers or search text.
        return

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        hosts = self.headers.get_all("Host", [])
        allowed = {f"{host}:{self.server.server_port}" for host in (LOOPBACK, "localhost")}
        if len(hosts) != 1 or hosts[0].lower() not in allowed:
            self._error(HTTPStatus.MISDIRECTED_REQUEST, "Open the hub using its loopback URL.")
            return
        try:
            parts, query = _route_parts(self.path)
            self._dispatch(parts, query)
        except InvalidRequest:
            self._error(HTTPStatus.BAD_REQUEST, "Check the URL and try again.")
        except (KeyError, FileNotFoundError):
            self._error(HTTPStatus.NOT_FOUND, "This item is unavailable in the local catalog.")
        except BrokenPipeError:
            return
        except (OSError, ValueError):
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, "The requested source is unavailable or outside the supported read limits.")

    def _send(self, data: bytes, media: str = "text/html; charset=utf-8", *,
              status: HTTPStatus = HTTPStatus.OK, download: str | None = None, inline_widgets: bool = False):
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                         "img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
                         + ("; script-src 'unsafe-inline'; sandbox allow-scripts" if inline_widgets else ""))
        if download:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(download, safe='')}")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _error(self, status: HTTPStatus, message: str):
        self._send(hub_ui.error_page(status.phrase, message), status=status)

    def _redirect(self, location: str):
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _demo(self, parts: list[str]):
        name = "/".join(parts) if parts else "index.html"
        try:
            path = self.server.demo_dir / safe_relative(name)
            media = DEMO_FILES.get(path.suffix)
            if media is None or path.resolve() != path or not path.is_file():
                raise FileNotFoundError
            data = read_file(path, MAX_EXPORT)
        except (ValueError, OSError):
            raise FileNotFoundError from None
        self._send(data, media, inline_widgets=path.name == "research-dag.html")

    def _dispatch(self, parts: list[str], query: dict):
        catalog = self.server.catalog
        if not parts:
            projects, warnings = catalog.index()
            self._send(hub_ui.projects_page(projects, (_parameter(query, "q", 160) or "").strip(), warnings))
        elif parts == ["health"]:
            self._send(b"ok\n", "text/plain; charset=utf-8")
        elif parts[0] == "demo":
            if len(parts) == 1 and not self.path.split("?", 1)[0].endswith("/"):
                self._redirect("/demo/")
            else:
                self._demo(parts[1:])
        elif parts[0] in DEMO_LEGACY:
            location = f"/demo/{quote('/'.join(parts), safe='/')}"
            self._redirect(location)
        elif parts[0] == "projects" and len(parts) >= 2 and PROJECT_ID.fullmatch(parts[1]):
            self._project(parts[1], parts[2:], query)
        else:
            raise KeyError

    def _project(self, project_id: str, parts: list[str], query: dict):
        catalog = self.server.catalog
        if not parts:
            ref = _ref(query)
            run_page = _parameter(query, "run_page", 2048)
            context = catalog.context(project_id)
            if "trajectories" in context:
                if ref is not None or run_page is not None:
                    raise InvalidRequest
                self._send(hub_ui.overview_page(context, (_parameter(query, "q", 160) or "").strip()))
                return
            project = catalog.project(project_id, ref=ref, run_page=run_page)
            if _parameter(query, "view", 12) == "recorded":
                project.pop("history", None)
            self._send(hub_ui.project_page(project_id, project, context))
        elif parts == ["graph"]:
            ref = _ref(query)
            if not ref:
                raise InvalidRequest
            view = _parameter(query, "view", 12)
            if view not in (None, "audit"):
                raise InvalidRequest
            data = catalog.graph(project_id, ref, audit=view == "audit")
            if len(data) > MAX_EXPORT:
                raise ValueError
            self._send(data, inline_widgets=True)
        elif len(parts) >= 2 and parts[0] == "runs" and matches(RUN_IDS, parts[1]):
            self._run(project_id, parts[1], parts[2:], query)
        elif len(parts) >= 2 and parts[0] == "code" and matches(COMMIT_IDS, parts[1]):
            self._code(project_id, parts[1], parts[2:], query)
        else:
            raise KeyError

    def _run(self, project_id: str, run_id: str, parts: list[str], query: dict):
        catalog = self.server.catalog
        if not parts:
            ref = _ref(query)
            self._send(hub_ui.run_page(project_id, run_id, catalog.run(project_id, run_id, ref=ref),
                                      catalog.context(project_id)))
        elif len(parts) >= 2 and parts[0] == "artifacts":
            path = self._asset_path(parts[1:])
            data, _ = catalog.artifact(project_id, run_id, path)
            if _parameter(query, "download", 1) == "1":
                self._send(data, "application/octet-stream", download=parts[-1])
            else:
                self._send(hub_ui.artifact_page(project_id, run_id, path, data, sha(data),
                                                catalog.context(project_id)))
        elif len(parts) >= 3 and parts[0] == "retained" and matches(DIGEST, parts[1]):
            path = self._asset_path(parts[2:])
            ref = _ref(query)
            if not ref:
                raise InvalidRequest
            data, _ = catalog.retained_artifact(project_id, run_id, ref, parts[1], path)
            if _parameter(query, "download", 1) == "1":
                self._send(data, "application/octet-stream", download=parts[-1])
            else:
                self._send(hub_ui.retained_page(project_id, run_id, ref, parts[1], path, data, sha(data),
                                                catalog.context(project_id)))
        else:
            raise KeyError

    def _code(self, project_id: str, commit: str, parts: list[str], query: dict):
        catalog = self.server.catalog
        if not parts:
            self._send(hub_ui.code_page(project_id, commit, catalog.code(project_id, commit),
                                       catalog.context(project_id)))
        elif len(parts) >= 2 and parts[0] == "files":
            path = "/".join(parts[1:])
            if len(path) > 400 or any(part.casefold() == ".git" for part in parts[1:]):
                raise InvalidRequest
            data, _ = catalog.code_file(project_id, commit, path)
            if _parameter(query, "download", 1) == "1":
                self._send(data, "application/octet-stream", download=parts[-1])
            else:
                self._send(hub_ui.code_file_page(project_id, commit, path, data, sha(data),
                                                catalog.context(project_id)))
        else:
            raise KeyError

    @staticmethod
    def _asset_path(parts: list[str]) -> str:
        try:
            return safe_relative("/".join(parts))
        except ValueError:
            raise InvalidRequest from None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--demo-dir", required=True, type=Path)
    parser.add_argument("--port", type=int, default=15001)
    args = parser.parse_args()
    workspace = args.workspace.resolve(strict=True)
    demo = args.demo_dir.resolve(strict=True)
    if not workspace.is_dir() or not demo.is_dir() or not demo.is_relative_to(workspace):
        parser.error("Use an existing workspace and a contained demo export directory.")
    os.environ.update({"GIT_OPTIONAL_LOCKS": "0", "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "0",
                       "MLFLOW_HTTP_REQUEST_TIMEOUT": "5"})
    with HubServer(args.port, Catalog(workspace, demo), demo) as server:
        print(f"ResearchFlow hub at http://{LOOPBACK}:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
