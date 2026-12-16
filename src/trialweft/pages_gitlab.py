"""Publish a built static site to one operator-selected file in an existing branch."""

from base64 import b64encode
from dataclasses import dataclass, field
from http.client import HTTPSConnection, HTTPException
from io import BytesIO
from pathlib import Path
import re
import ssl
import stat
from urllib.parse import quote, urlsplit
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from researchflow.hashing import DIGEST, SEGMENT, canonical, read_file, read_json, sha
from researchflow.models import COMMIT_IDS, RUN_IDS, matches


_FILE = "trialweft-pages.zip"
_PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_PATH = re.compile(r"(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*")
_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*")
_OWNER = re.compile(r"Trialweft Pages [a-f0-9]{32}\n\nArchive-SHA256: ([a-f0-9]{64})\n?")
_LIMIT = 1024 * 1024


def validate_archive(archive: bytes) -> None:
    """Validate the static output before preview or delivery without extracting it."""
    try:
        if not isinstance(archive, bytes) or len(archive) > 16 * _LIMIT:
            raise ValueError
        with ZipFile(BytesIO(archive)) as bundle:
            entries = bundle.infolist()
            files = {item.filename for item in entries}
            if (len(entries) > 4096 or len(files) != len(entries) or "index.html" not in files
                    or not bundle.getinfo("index.html").file_size
                    or sum(item.file_size for item in entries) > 48 * _LIMIT):
                raise ValueError
            for item in entries:
                name = item.filename
                if (name != item.orig_filename or len(name) > 512
                        or not re.fullmatch(r"[A-Za-z0-9_./\[\]-]+", name)
                        or any(part in ("", ".", "..") for part in name.split("/"))
                        or any(str(parent) in files for parent in Path(name).parents)
                        or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                        or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or item.flag_bits & 1):
                    raise ValueError
                with bundle.open(item) as stream:
                    while stream.read(65536):
                        pass  # Verify the CRC and member headers, including overlap checks.
    except (BadZipFile, EOFError, OSError, ValueError, RuntimeError, zlib.error):
        raise ValueError("Invalid or oversized static site archive") from None


def _https(value):
    if (not isinstance(value, str) or not value.isascii() or not value.isprintable()
            or len(value) > 2048 or any(c in value for c in " ?#@\\%")):
        raise ValueError
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.port == 0
            or not re.fullmatch(r"(?:[A-Za-z0-9_.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]+)?", parts.netloc)
            or not _PATH.fullmatch(parts.path.removesuffix("/"))):
        raise ValueError
    return value.removesuffix("/")


def _target(path):
    data = read_json(read_file(path, limit=32768))
    if not isinstance(data, dict) or set(data) - {
            "uri", "project_id", "branch", "pages_url", "token_file", "ca_file"}:
        raise ValueError
    uri, pages_url = _https(data["uri"]), _https(data["pages_url"])
    branch, project = data["branch"], data["project_id"]
    if type(project) is int:
        project = str(project)
    if (not matches(_BRANCH, branch) or len(branch) > 255 or branch == "HEAD" or ".." in branch
            or any(part.endswith((".", ".lock")) for part in branch.split("/"))
            or not isinstance(project, str) or not re.fullmatch("[1-9][0-9]{0,18}", project)
            or len(urlsplit(pages_url).path) > 256):
        raise ValueError

    def sibling(key, size):
        name = data[key]
        if not matches(SEGMENT, name) or name.lower().endswith(".json"):
            raise ValueError
        return read_file(path.parent / name, limit=size).decode("ascii")

    ca = sibling("ca_file", _LIMIT) if "ca_file" in data else None
    token = sibling("token_file", 4096).rstrip("\r\n")
    if not token or not token.isprintable() or " " in token or token in uri or token in pages_url:
        raise ValueError
    return Target(path.stem, uri, project, branch, pages_url, token, ssl.create_default_context(cadata=ca))


def targets(directory: Path | None) -> dict[str, "Target"]:
    """Refresh the server-side allowlist, including rotated credentials and trust roots."""
    if directory is None:
        return {}
    root = Path(directory).absolute()
    result = {}
    try:
        if any(p.is_symlink() for p in (root, *root.parents)):
            return {}
        for path in sorted(root.iterdir()):
            if path.suffix == ".json" and matches(_PROFILE, path.stem):
                try:
                    result[path.stem] = _target(path)
                except (KeyError, ValueError, OSError, RecursionError):
                    continue
    except OSError:
        return {}
    return result


@dataclass(frozen=True)
class Target:
    id: str
    uri: str
    project_id: str
    branch: str
    pages_url: str
    _token: str = field(repr=False)
    _context: ssl.SSLContext = field(repr=False)

    def public(self):
        data = {"id": self.id, "uri": self.uri, "project_id": self.project_id, "branch": self.branch,
                "pages_url": self.pages_url, "base_path": urlsplit(self.pages_url).path}
        return {**data, "fingerprint": sha(canonical(data))}

    def _request(self, method, route, body=None):
        # Direct TLS only. Never forward the private token to redirects or ambient proxies.
        parts = urlsplit(self.uri)
        path = f"{parts.path}/api/v4/projects/{self.project_id}"
        if route:
            path += "/repository/" + route
        headers = {"PRIVATE-TOKEN": self._token, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            conn = HTTPSConnection(parts.hostname, parts.port, timeout=20, context=self._context)
            try:
                conn.request(method, path, None if body is None else canonical(body), headers)
                response = conn.getresponse()
                status = response.status
                if method == "HEAD" and status in (200, 404):
                    return response.headers if status == 200 else None
                if status == (201 if method == "POST" else 200):
                    raw = response.read(_LIMIT + 1)
                    if len(raw) <= _LIMIT:
                        data = read_json(raw)
                        if isinstance(data, dict):
                            return data
                    raise ValueError
            finally:
                conn.close()
        except (OSError, HTTPException, ValueError, OverflowError, RecursionError):
            raise ValueError("GitLab connection or response failed. Check TLS and branch history before retrying.") from None
        raise ValueError(f"GitLab returned HTTP {status}. Check permissions and branch changes before retrying.")

    def _branch(self):
        branch = quote(self.branch, safe="")
        if self._request("GET", "branches/" + branch).get("name") != self.branch:
            raise ValueError("GitLab did not confirm the configured branch")
        return branch

    def check(self) -> dict:
        """Verify read access and bind the browser link to the configured HTTPS origin and prefix."""
        self._branch()
        project = self._request("GET", "")
        path = project.get("path_with_namespace")
        url = project.get("web_url")
        if (project.get("id") != int(self.project_id) or not isinstance(path, str) or "/" not in path
                or len(path) > 1024 or not _PATH.fullmatch("/" + path) or self._token in path
                or not isinstance(url, str) or url.removesuffix("/") != self.uri + "/" + path):
            raise ValueError("GitLab project identity or web address did not match the configured server")
        return {"branch": self.branch, "url": self.uri + "/" + path}

    def publish(self, archive: bytes, revision: str) -> dict:
        if not matches(RUN_IDS, revision):
            raise ValueError("Invalid Pages revision")
        validate_archive(archive)
        digest = sha(archive)
        branch = self._branch()
        metadata = self._request("HEAD", f"files/{_FILE}?ref={branch}")
        action = {"action": "create", "file_path": _FILE, "encoding": "base64"}
        if metadata is not None:
            # A matching filename alone is never authorization to replace a repository file.
            last = metadata.get("X-Gitlab-Last-Commit-Id")
            current = metadata.get("X-Gitlab-Content-Sha256")
            if (metadata.get("X-Gitlab-File-Path") != _FILE or not matches(COMMIT_IDS, last)
                    or not matches(DIGEST, current)):
                raise ValueError("Cannot verify the existing GitLab Pages archive")
            previous = self._request("GET", "commits/" + last)
            message = previous.get("message")
            owner = _OWNER.fullmatch(message) if isinstance(message, str) else None
            if previous.get("id") != last or not owner or owner[1] != current:
                raise ValueError("The existing GitLab file is not a verified Trialweft Pages archive")
            if current == digest:
                return {"commit": last, "url": self.pages_url}
            action.update(action="update", last_commit_id=last)
        action["content"] = b64encode(archive).decode("ascii")
        result = self._request("POST", "commits", {
            "branch": self.branch, "actions": [action],
            "commit_message": f"Trialweft Pages {revision}\n\nArchive-SHA256: {digest}"})
        commit = result.get("id")
        if not matches(COMMIT_IDS, commit):
            raise ValueError("GitLab did not confirm the commit. Check branch history before retrying.")
        return {"commit": commit, "url": self.pages_url}
