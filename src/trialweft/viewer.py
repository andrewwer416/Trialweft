"""Serve a workspace, a single project or selected read-only exports."""

from base64 import b64encode
from getpass import getpass
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from ipaddress import IPv4Address
from threading import BoundedSemaphore, Lock
from tempfile import TemporaryFile, TemporaryDirectory
import os
from pathlib import Path
import re
import socket
import ssl
import sys
from zipfile import BadZipFile, ZipFile

from researchflow.hashing import canonical, read_file, read_json, sha

POLICY = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
_LOCAL = {"127.0.0.1", "localhost"}
_PASSWORD = "TRIALWEFT_VIEWER_PASSWORD"
_PAGE_LIMIT = 128 * 1024 * 1024


def register(commands):
    cmd = commands.add_parser("serve", help="View a project, library or review in a browser",
                              description="Add --workspace DIR to manage projects. Use --host 0.0.0.0 for private LAN HTTP or add --cert and --key for HTTPS.")
    pages = cmd.add_mutually_exclusive_group()
    pages.add_argument("--html", type=Path, help="One trusted Trialweft HTML export, such as a legacy review")
    pages.add_argument("--library", type=Path, help="A generated graph refresh directory")
    pages.add_argument("--workspace", type=Path, help="Persistent directory for creating and importing projects in the browser")
    cmd.add_argument("--imports", type=Path, help="Directory of trusted project folders available to copy into --workspace")
    cmd.add_argument("--mlflow-profiles", type=Path, help="Trusted directory of MLflow servers for workspace projects")
    cmd.add_argument("--port", type=int, default=15002, help="Listening port (default 15002, 0 picks a free port)")
    cmd.add_argument("--local-port", type=int, help="Browser port if different from the remote SSH forwarding port")
    cmd.add_argument("--host", default="127.0.0.1",
                     help="Browser hostname or IPv4 address (default 127.0.0.1). HTTP is public to anyone who can connect")
    cmd.add_argument("--bind", type=IPv4Address,
                     help="Listen on this IPv4 address instead of resolving --host on the server")
    cmd.add_argument("--password-file", type=Path,
                     help="Read a viewer password from a private, single-line file for unattended hosting")
    cmd.add_argument("--cert", type=Path, help="TLS certificate chain in PEM format")
    cmd.add_argument("--key", type=Path, help="TLS private key in PEM format")
    cmd.add_argument("--require-password", action="store_true",
                     help="Require login on loopback too. Prompt or read TRIALWEFT_VIEWER_PASSWORD")


def _script_policy():
    # A page may only execute the same inline scripts as this installation's exporters.
    hashes = []
    for name in ("graph_view.js", "legacy_view.js", "model_picker.js"):
        script = files("trialweft").joinpath(name).read_text(encoding="utf-8")
        hashes.append("'sha256-" + b64encode(sha256(script.encode()).digest()).decode() + "'")
    return POLICY + "; script-src " + " ".join(hashes)


def _pages(html, library):
    from .legacy import _path

    if html is not None:
        path = _path(html)
        if path.suffix.lower() != ".html" or ".trialweft" in path.parts:
            raise ValueError("Choose a trusted Trialweft HTML export outside project metadata")
        return {"/": read_file(path, limit=_PAGE_LIMIT)}
    if library is None:
        return {}
    root = _path(library)
    raw = read_file(root / "receipt.json")
    receipt = read_json(raw)
    if (not isinstance(receipt, dict) or receipt.get("schema_version") != "trialweft.library.v1"
            or not isinstance(receipt.get("files"), dict) or ".trialweft" in root.parts):
        raise ValueError("Use a library created by trialweft graph refresh")
    # Never use request paths or arbitrary inventory entries to select files on disk.
    names = ["index.html", "knowledge.html", "review.html"]
    if "changes.json" in receipt["files"]:
        names.append("changes.json")
    pages = {"/receipt.json": raw}
    for name in names:
        data = read_file(root / name, limit=_PAGE_LIMIT)
        if sha(data) != receipt["files"].get(name):
            raise ValueError("Library changed since export. Rebuild with trialweft graph refresh")
        pages["/" + name] = data
    pages["/"] = pages["/index.html"]
    return pages


def _authority(host, port, tls):
    return host if port == (443 if tls else 80) else f"{host}:{port}"


def _allowed_host(viewer, authority, local_ip):
    port = viewer.browser_port
    if viewer.host != "0.0.0.0" or viewer.tls:
        names = _LOCAL if viewer.host in _LOCAL else {viewer.host}
        if viewer.host == "0.0.0.0":
            names = {local_ip}
        return any(authority == _authority(name, port, viewer.tls) for name in names)

    # Docker forwards to a container IP. The browser names the host machine.
    # Accept short and .local LAN names or IPv4 literals. Other domains need --host.
    name = authority.partition(":")[0]
    if authority != _authority(name, port, False):
        return False
    if re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.local)?", name):
        return True
    try:
        IPv4Address(name)
    except ValueError:
        return False
    return True


class _Viewer(ThreadingHTTPServer):
    def __init__(self, *args):
        self.slots = BoundedSemaphore(16)
        super().__init__(*args)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def finish_request(self, request, address):
        request.settimeout(10)
        try:
            if self.tls:
                # Do the handshake on the request thread so a stalled client cannot block the listener.
                with self.tls.wrap_socket(request, server_side=True) as secure:
                    super().finish_request(secure, address)
            else:
                super().finish_request(request, address)
        except (ssl.SSLError, ConnectionError, TimeoutError):
            pass


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _authorize(self):
        viewer = self.server
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or not _allowed_host(viewer, hosts[0].lower(), self.connection.getsockname()[0]):
            return self.send_error(421, "Check the browser port and use --host for a full domain name")
        if viewer.authorization is not None:
            auth = self.headers.get_all("Authorization", [])
            if len(auth) != 1 or not compare_digest(auth[0].encode("latin-1"), viewer.authorization):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Trialweft"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        return True

    def _project_error(self, error):
        # Do not log raw exceptions, which can contain paths or private research data.
        print(f"Trialweft: project check failed ({type(error).__name__}). "
              "Check the selected project's records and read permissions.", file=sys.stderr, flush=True)
        self.send_error(503, "Project data could not be checked",
                        "Check project file permissions and record integrity. See the Trialweft container logs.")

    def do_GET(self):
        if not self._authorize():
            return
        viewer = self.server
        tools_page = re.fullmatch(r"/projects/([a-f0-9]{32})/(study|inputs|datasets/([a-f0-9]{64})/dvc[.]zip|studies/([a-f0-9]{64})/inputs[.]zip)", self.path)
        if viewer.web and tools_page:
            return self._study_page(tools_page)
        if viewer.web and self.path.startswith("/recovery"):
            return self._recovery_page()
        if viewer.web and self.path == "/publishing":
            return self._reply(200, viewer.web.publish_page, "text/html", policy=viewer.web.publish_policy)
        if viewer.web and self.path.startswith(("/publishing/", "/sites/")):
            return self._site_asset()
        if viewer.web:
            try:
                data = viewer.web.view(self.path)
            except KeyError:
                return self.send_error(404)
            except (ValueError, TypeError, OSError, AttributeError, RecursionError) as exc:
                return self._project_error(exc)
        elif viewer.pages:
            data = viewer.pages.get(self.path)
            if data is None:
                return self.send_error(404)
        elif self.path == "/":
            from .report import render
            try:
                data = render(viewer.project)
            except (KeyError, ValueError, TypeError, OSError) as exc:
                return self._project_error(exc)
        else:
            return self.send_error(404)
        kind = "application/json" if self.path.endswith(".json") else "text/html"
        self._reply(200, data, kind)

    def _study_page(self, match):
        from . import study_web, input_web
        web = self.server.web
        try:
            project = web.workspace.get(match[1])
            if match[3] or match[4]:
                return self._dvc_export(project, match[3] or match[4], study=bool(match[4]))
            if match[2] == "inputs":
                page, digest = input_web.page(project, match[1])
            else:
                page, digest = study_web.page(project, match[1])
        except KeyError:
            return self.send_error(404)
        except (ValueError, OSError, TypeError, AttributeError, RecursionError) as exc:
            return self._project_error(exc)
        return self._reply(200, page, "text/html", policy=POLICY + f"; script-src 'sha256-{digest}'; connect-src 'self'")

    def _dvc_export(self, project, version, *, study):
        from shutil import copyfileobj
        from . import dvc
        if not self.server.writer.acquire(blocking=False):
            return self.send_error(409, "Another workspace operation is in progress. Try again shortly.")
        try:
            with TemporaryDirectory(dir=self.server.web.root) as directory:
                folder = Path(directory) / "snapshot"
                if study:
                    from .study_web import export_inputs
                    export_inputs(project, version, folder)
                else:
                    dvc.export(project, version, folder)
                archive = Path(directory) / "inputs.zip"
                with ZipFile(archive, "x") as output:
                    for path in sorted(folder.rglob("*")):
                        if path.is_file():
                            output.write(path, path.relative_to(folder).as_posix())
                with archive.open("rb") as stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", f'attachment; filename="trialweft-{version[:12]}-dvc.zip"')
                    self.send_header("Content-Length", str(archive.stat().st_size))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    copyfileobj(stream, self.wfile, 1024 * 1024)
        finally:
            self.server.writer.release()

    def _recovery_page(self):
        service = self.server.web.recovery
        match = re.fullmatch(r"/recovery/([a-f0-9]{32})(/knowledge|/summary)?", self.path)
        try:
            if self.path == "/recovery":
                data, digest = service.page, service.digest
            elif match and match[2] == "/summary":
                return self._reply(200, service.summary(match[1]), "text/html", policy=POLICY)
            elif match and match[2]:
                root, _ = service._session(match[1])
                graph = _pages(None, root / "converted/library")["/knowledge.html"]
                return self._reply(200, graph, "text/html", policy=_script_policy())
            elif match:
                data, digest = service.review(match[1])
            else:
                return self.send_error(404)
        except (KeyError, OSError, ValueError, TypeError, RecursionError, AttributeError, IndexError):
            return self.send_error(404, "Review unavailable or changed")
        policy = POLICY + f"; script-src 'sha256-{digest}'; connect-src 'self'"
        return self._reply(200, data, "text/html", policy=policy)

    def _site_asset(self):
        try:
            data, kind, mode = self.server.web.publications.asset(self.path)
        except (KeyError, ValueError, OSError, TypeError, BadZipFile, RecursionError):
            return self.send_error(404)
        if mode == "download":
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Disposition", 'attachment; filename="trialweft-pages.zip"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            return self.wfile.write(data)
        policy = ("default-src 'none'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
                  "img-src 'self' data:; base-uri 'none'; form-action 'none'")
        if mode == "live":
            # Only the pinned MndSite layout initializer and four theme variants.
            policy += ("; connect-src 'self'; script-src 'self' "
                       "'sha256-WpxBerBkMDS5oNF7br9ERn7pL34sLdYnGJLlBJxtFnw=' "
                       "'sha256-iX9LRPdLBV4jlGfQ+1qGl2+8iQlVITwJKum0Gqg4bTQ=' "
                       "'sha256-gXeSPRjYmm95FNBn9vKBbVEXNe6Q4IXQwjICMFm/XcE=' "
                       "'sha256-BQwvogkyw8AGbNDQlXReId5Ql4MdhODCxVBiIkTkErA=' "
                       "'sha256-yGx0CEN4By6SqlPnYWv6ySOjwFTAugwKv2Y/1FOTrD0=' "
                       "'sha256-eHDavqdD1urj8VqeJT/gyFOipDaq90oTxrpVmiVWucU='")
        return self._reply(200, data, kind, policy=policy, framed=mode == "preview")

    def _reply(self, status, data, kind="application/json", *, policy=None, framed=False):
        self.send_response(status)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind.startswith(("text/", "application/json")) else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", (policy or self.server.policy)
                         + ("; frame-ancestors 'self'" if framed else "; frame-ancestors 'none'"))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if not self._authorize():
            return
        viewer = self.server
        if not viewer.web:
            return self.send_error(501)
        from .workspace import MAX_UPLOAD
        routes = {"/projects": "name", "/projects/copy": "source", "/projects/upload": "archive"}
        tracking = re.fullmatch(r"/projects/([a-f0-9]{32})/mlflow/(settings|experiments|save|remove|runs|import|sync)", self.path)
        publication = re.fullmatch(r"/publishing/(state|save|build|status|publish|check)", self.path)
        recovery = re.fullmatch(r"/recovery/(state|scan|prepare|save|finish)", self.path)
        study = re.fullmatch(r"/projects/([a-f0-9]{32})/(study|inputs)", self.path)
        field = "study" if study else "recovery" if recovery else "publication" if publication else "tracking" if tracking else routes.get(self.path)
        if not field:
            return self.send_error(404)
        if (not viewer.web.workspace.writable and not (tracking and tracking[2] == "settings")
                and not (publication and publication[1] in ("state", "status"))):
            return self._reply(403, canonical({"error": "Workspace is read-only. Check TRIALWEFT_WORKSPACE permissions."}))
        scheme = "https" if viewer.tls else "http"
        origin = f"{scheme}://{self.headers['Host'].lower()}"
        if (self.headers.get_all("Origin") != [origin]
                or self.headers.get_all("X-Trialweft") != ["workspace"]):
            return self._reply(403, canonical({"error": "Submit this form from the project viewer."}))
        kind = "application/zip" if field == "archive" else "application/json"
        sizes = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(self.headers.get_all("X-Handoff-SHA256", [])) > 1
                or len(sizes) != 1 or not re.fullmatch("[0-9]{1,10}", sizes[0])
                or self.headers.get_all("Content-Type") != [kind]):
            return self._reply(400, canonical({"error": "Invalid upload headers."}))
        size = int(sizes[0])
        limit = MAX_UPLOAD if field == "archive" else 384 * 1024 if publication else 32 * 1024 * 1024 if recovery else 4096
        if study:
            limit = 64 * 1024
        if size > limit:
            return self._reply(413, canonical({"error": "Upload exceeds the size limit."}))
        if publication:
            return self._publishing(publication[1], size)
        if tracking:
            return self._tracking(tracking[1], tracking[2], size)
        if not viewer.writer.acquire(blocking=False):
            return self._reply(409, canonical({"error": "Another project is being saved. Try again shortly."}))
        try:
            if study:
                return self._study_write(study, size)
            if recovery:
                return self._recover(recovery[1], size)
            key = self._write_project(field, size)
        except ValueError as exc:
            return self._reply(400, canonical({"error": str(exc)[:200]}))
        except (KeyError, OSError, TypeError, RecursionError, AttributeError, ArithmeticError, IndexError):
            return self._reply(400, canonical({"error": "Could not save the project. Check the source and workspace permissions."}))
        finally:
            viewer.writer.release()
        self._reply(201, canonical({"url": f"/projects/{key}"}))

    def _study_write(self, match, size):
        from . import study_web, input_web
        web = self.server.web
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            project = web.workspace.get(match[1])
            if match[2] == "inputs":
                result = input_web.dispatch(web.recovery, project, read_json(raw))
            else:
                result = study_web.create(project, read_json(raw))
        except (study_web.StudyError, input_web.InputError) as exc:
            return self._reply(400, canonical({"error": str(exc)[:240]}))
        except (KeyError, ValueError, TypeError, OSError, RecursionError, AttributeError, ArithmeticError, IndexError):
            return self._reply(400, canonical({"error": "Check the project, selected files and workspace permissions."}))
        return self._reply(200, canonical(result))

    def _recover(self, action, size):
        from .recovery import RecoveryError
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            data = canonical(self.server.web.recovery.dispatch(action, read_json(raw)))
        except RecoveryError as exc:
            return self._reply(400, canonical({"error": str(exc)[:240]}))
        except (KeyError, OSError, ValueError, TypeError, RecursionError, AttributeError, ArithmeticError, IndexError):
            return self._reply(400, canonical({"error": "Check source permissions, collection integrity and available workspace storage."}))
        return self._reply(200, data)

    def _publishing(self, action, size):
        from .publishing import PublicationError
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            result = self.server.web.publications.dispatch(action, read_json(raw))
            data = canonical(result)
        except PublicationError as error:
            return self._reply(400, canonical({"error": str(error)[:240]}))
        except (ValueError, OSError, KeyError, TypeError, RecursionError, AttributeError, ArithmeticError, IndexError):
            return self._reply(400, canonical({"error": "Check the publication settings, project data and server permissions."}))
        return self._reply(200, data)

    def _tracking(self, identity, action, size):
        # Use per-project locks in the tracking service. Other projects can keep
        # working while a slow tracker answers a request.
        web = self.server.web
        try:
            project = web.workspace.get(identity)
        except KeyError:
            return self._reply(404, canonical({"error": "Project not found."}))
        except (ValueError, OSError, AttributeError, TypeError):
            return self._reply(400, canonical({"error": "Project is unavailable."}))
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            doc = read_json(raw)
            if not isinstance(doc, dict):
                raise ValueError
        except (ValueError, RecursionError):
            return self._reply(400, canonical({"error": "Invalid MLflow request."}))
        try:
            result = web.tracking.dispatch(project, action, doc)
            data = canonical(result)
        except ValueError as exc:
            return self._reply(400, canonical({"error": str(exc)[:200]}))
        except (KeyError, OSError, TypeError, RecursionError, AttributeError, ArithmeticError, IndexError):
            return self._reply(400, canonical({"error": "Could not complete the MLflow request. Check the server profile and project."}))
        self._reply(200, data)

    def _write_project(self, field, size):
        web = self.server.web
        expected = self.headers.get("X-Handoff-SHA256")
        if field == "archive":
            with TemporaryFile(dir=web.root) as stream:
                while size:
                    chunk = self.rfile.read(min(size, 256 * 1024))
                    if not chunk:
                        raise ValueError("Incomplete upload")
                    stream.write(chunk)
                    size -= len(chunk)
                stream.seek(0)
                return web.workspace.import_zip(stream, expected=expected)
        data = self.rfile.read(size)
        doc = read_json(data)
        if len(data) != size or not isinstance(doc, dict) or set(doc) != {field} or not isinstance(doc[field], str):
            raise ValueError("Invalid project request")
        if field == "name":
            return web.workspace.create(doc[field])
        return web.copy(doc[field], expected)


def server(project, port, *, host="127.0.0.1", local_port=None, cert=None, key=None,
           password=None, html=None, library=None, bind=None, workspace=None, imports=None, mlflow_profiles=None):
    if not 0 <= port <= 65535 or local_port is not None and not 1 <= local_port <= 65535:
        raise ValueError("Choose port 0–65535 and a local port of 1–65535")
    if mlflow_profiles is not None and workspace is None:
        raise ValueError("--mlflow-profiles needs --workspace")
    if imports is not None and workspace is None:
        raise ValueError("--imports needs --workspace")
    if sum((project is not None or workspace is not None, html is not None, library is not None)) != 1:
        raise ValueError("Choose one project, HTML export or library")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host):
        raise ValueError("Use an IPv4 address or DNS hostname without a scheme or port")
    host = host.lower()
    if (cert is None) != (key is None):
        raise ValueError("HTTPS requires both --cert and --key")
    if local_port is not None and host not in _LOCAL:
        raise ValueError("--local-port is for loopback SSH forwarding only")
    if bind is not None and host in _LOCAL:
        raise ValueError("With --bind, specify the server name or address used by your browser in --host")
    tls = None
    if cert is not None:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
    if host not in _LOCAL and tls is not None and password is None:
        raise ValueError("Direct HTTPS requires a viewer password")
    if host not in _LOCAL and tls is None and password is not None:
        raise ValueError("Use HTTPS for password login over the network")
    authorization = None
    if password is not None:
        if not re.fullmatch(r"[!-~]{16,256}", password):
            raise ValueError("Use a viewer password of 16–256 printable ASCII characters without spaces")
        authorization = b"Basic " + b64encode(("trialweft:" + password).encode())
    pages = _pages(html, library)
    web = None
    policy = _script_policy() if pages else POLICY
    if workspace is not None:
        from .project_web import ProjectWeb
        web = ProjectWeb(workspace, project, imports, mlflow_profiles, authenticated=authorization is not None)
        policy = web.policy
    if bind is not None:
        address = str(IPv4Address(bind))
    elif host in _LOCAL:
        address = "127.0.0.1"
    else:
        try:
            address = socket.gethostbyname(host)
        except socket.gaierror as exc:
            raise ValueError("Cannot resolve --host here. Specify the server IPv4 address with --bind") from exc
    http = _Viewer((address, port), _Handler)
    http.web, http.writer = web, Lock()
    http.host, http.tls, http.authorization = host, tls, authorization
    http.browser_port = local_port or http.server_port
    http.project, http.pages, http.policy = project, pages, policy
    return http


def serve(project, port, *, require_password=False, password_file=None, **options):
    host = options.get("host", "127.0.0.1").lower()
    password = os.environ.get(_PASSWORD)
    if password_file is not None:
        if password_file.stat().st_mode & 0o077:
            raise ValueError("Keep the viewer password file private (chmod 600)")
        password = read_file(password_file, limit=258).decode("ascii").removesuffix("\n").removesuffix("\r")
    if require_password and host not in _LOCAL and not options.get("cert"):
        raise ValueError("Use HTTPS for password login over the network")
    direct = host not in _LOCAL and options.get("cert") and options.get("key")
    if (require_password or direct) and password is None:
        if not sys.stdin.isatty():
            raise ValueError(f"Use --password-file or set {_PASSWORD} for non-interactive login")
        password = getpass("Set a temporary viewer password (16+ characters): ")
    with server(project, port, password=password, **options) as http:
        scheme = "https" if http.tls else "http"
        name = "<server-ip>" if host == "0.0.0.0" else host
        if host in _LOCAL:
            print("On your computer, forward this port if using SSH:", flush=True)
            print(f"ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:{http.browser_port}:127.0.0.1:{http.server_port} user@host", flush=True)
        elif IPv4Address(http.server_address[0]).is_loopback:
            print("Warning: listening on loopback only. Set --bind to a reachable server IPv4 address.", flush=True)
        if host not in _LOCAL and not http.tls:
            access = "read, create and import projects" if http.web else "read this report"
            print(f"Warning: HTTP has no encryption or login. Anyone who can connect can {access}.", flush=True)
            if host == "0.0.0.0":
                name = "<server-name-or-ip>"
        if http.authorization:
            print("Sign in as trialweft with your viewer password.", flush=True)
        print(f"Open {scheme}://{_authority(name, http.browser_port, http.tls)}/ in your browser. Ctrl+C stops the viewer.", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
