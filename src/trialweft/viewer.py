"""Serve a live project or an explicit, in-memory selection of generated pages."""

from base64 import b64encode
from getpass import getpass
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from ipaddress import IPv4Address
from threading import BoundedSemaphore
import os
from pathlib import Path
import re
import socket
import ssl
import sys

from researchflow.hashing import read_file, read_json, sha

POLICY = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
_LOCAL = {"127.0.0.1", "localhost"}
_PASSWORD = "TRIALWEFT_VIEWER_PASSWORD"
_PAGE_LIMIT = 128 * 1024 * 1024


def register(commands):
    cmd = commands.add_parser("serve", help="View a project, library or review in a browser",
                              description="Read-only viewer. Use --host 0.0.0.0 for private LAN HTTP or add --cert and --key for HTTPS.")
    pages = cmd.add_mutually_exclusive_group()
    pages.add_argument("--html", type=Path, help="One trusted Trialweft HTML export, such as a legacy review")
    pages.add_argument("--library", type=Path, help="A generated graph refresh directory")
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

    def do_GET(self):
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
        if viewer.pages:
            data = viewer.pages.get(self.path)
            if data is None:
                return self.send_error(404)
        elif self.path == "/":
            from .report import render
            try:
                data = render(viewer.project)
            except (KeyError, ValueError, TypeError, OSError):
                return self.send_error(503, "Project data could not be checked")
        else:
            return self.send_error(404)
        self.send_response(200)
        kind = "application/json" if self.path.endswith(".json") else "text/html"
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", viewer.policy + "; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)


def server(project, port, *, host="127.0.0.1", local_port=None, cert=None, key=None,
           password=None, html=None, library=None, bind=None):
    if not 0 <= port <= 65535 or local_port is not None and not 1 <= local_port <= 65535:
        raise ValueError("Choose port 0–65535 and a local port of 1–65535")
    if sum(item is not None for item in (project, html, library)) != 1:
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
    policy = _script_policy() if pages else POLICY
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
            print("Warning: HTTP has no encryption or login. Anyone who can connect can read this report.", flush=True)
            if host == "0.0.0.0":
                name = "<server-name-or-ip>"
        if http.authorization:
            print("Sign in as trialweft with your viewer password.", flush=True)
        print(f"Open {scheme}://{_authority(name, http.browser_port, http.tls)}/ in your browser. Ctrl+C stops the viewer.", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
