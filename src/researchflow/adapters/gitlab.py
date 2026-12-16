"""Bounded GitLab v4 operations used by the promotion coordinator."""

import base64
from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
import time
from urllib.parse import quote, urlsplit

import requests

from ..gitlab_url import gitlab_base
from ..hashing import MAX_BLOB, canonical, read_file, read_json, sha
from ..review_bundle import MAX_ZIP

PROJECT_SCHEMA = "researchflow.gitlab-project.v1"
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
NAMESPACE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
HEX = re.compile(r"[0-9a-f]{64}")
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


@dataclass(frozen=True)
class Project:
    mode: str
    project_id: str
    gitlab_url: str
    code_project_id: int
    code_path: str
    review_project_id: int
    review_path: str
    review_branch: str
    target_branch: str
    ci_config_path: str
    ci_project_id: int
    ci_branch: str
    ci_revision: str
    ci_file_sha256: str
    publisher_user_id: int
    reviewer_user_id: int
    authorization_public_key: str
    tracking_config_sha256: str
    reproduction_modes: tuple[str, ...]
    ca_path: str | None = None
    fixture_git_remote: str | None = None
    transfer_git: str | None = None

    @classmethod
    def from_file(cls, path: Path) -> "Project":
        data = read_json(read_file(path))
        if not isinstance(data, dict) or data.pop("schema_version", None) != PROJECT_SCHEMA:
            raise ValueError("Unsupported trusted GitLab project configuration")
        if data.get("mode") == "existing":
            data["gitlab_url"] = gitlab_base(data.get("gitlab_url"))
        modes = data.get("reproduction_modes")
        if not isinstance(modes, list) or not modes or any(not isinstance(mode, str) for mode in modes):
            raise ValueError("Trusted project requires reproducibility modes")
        try:
            project = cls(**{**data, "reproduction_modes": tuple(modes)})
        except TypeError:
            raise ValueError("Invalid trusted GitLab project fields") from None
        project.validate()
        return project

    def validate(self) -> None:
        if not isinstance(self.gitlab_url, str) or not re.fullmatch(r"[A-Za-z0-9:/._\[\]-]+", self.gitlab_url):
            raise ValueError("Invalid trusted GitLab URL")
        endpoint = urlsplit(self.gitlab_url)
        if (not endpoint.hostname or endpoint.username is not None or self.gitlab_url.endswith("/")
                or any(piece in {".", ".."} for piece in endpoint.path.split("/"))):
            raise ValueError("Invalid trusted GitLab URL")
        if self.mode == "fixture":
            if endpoint.hostname not in LOOPBACK or endpoint.scheme != "http" or endpoint.path:
                raise ValueError("Fixture GitLab API must use loopback HTTP")
            if (not isinstance(self.fixture_git_remote, str) or not Path(self.fixture_git_remote).is_absolute()
                    or not Path(self.fixture_git_remote).is_dir()):
                raise ValueError("Fixture Git transport requires a local bare repository")
        elif (self.mode not in ("sandbox", "existing") or gitlab_base(self.gitlab_url) != self.gitlab_url
              or self.fixture_git_remote is not None):
            raise ValueError("Use existing mode and the organization’s GitLab HTTPS URL")
        for value, pattern in ((self.project_id, REF), (self.target_branch, REF), (self.review_branch, REF),
                               (self.code_path, NAMESPACE), (self.review_path, NAMESPACE),
                               (self.authorization_public_key, HEX), (self.tracking_config_sha256, HEX),
                               (self.ci_branch, REF), (self.ci_revision, re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")),
                               (self.ci_file_sha256, HEX)):
            if not isinstance(value, str) or not pattern.fullmatch(value) or ".." in value:
                raise ValueError("Invalid trusted project, branch, path, or authorization key")
        if (any(type(value) is not int or value <= 0 for value in (self.code_project_id, self.review_project_id,
                self.ci_project_id, self.publisher_user_id, self.reviewer_user_id))
                or len({self.code_project_id, self.review_project_id, self.ci_project_id}) != 3
                or self.code_path == self.review_path or self.publisher_user_id == self.reviewer_user_id):
            raise ValueError("Code, review and actor identities must be exact and separate")
        if (not isinstance(self.ci_config_path, str)
                or not re.fullmatch(r"[A-Za-z0-9_./-]+@[A-Za-z0-9_./-]+", self.ci_config_path)
                or not NAMESPACE.fullmatch(self.ci_path) or self.ci_path in {self.code_path, self.review_path}
                or any(piece in {".", "..", ""} for piece in self.ci_filename.split("/"))):
            raise ValueError("A protected external CI configuration is required")
        if self.ca_path is not None and (not isinstance(self.ca_path, str) or not Path(self.ca_path).is_absolute()):
            raise ValueError("GitLab CA requires an absolute certificate path")
        if (self.transfer_git is not None and (not isinstance(self.transfer_git, str)
                or not Path(self.transfer_git).is_absolute() or not Path(self.transfer_git).is_file())):
            raise ValueError("Git transfer executable must be a trusted absolute file")
        if (not self.reproduction_modes or any(mode not in {"exact input recovery", "deterministic execution",
                "statistical replication", "observational repeatability"} for mode in self.reproduction_modes)):
            raise ValueError("Unsupported reproducibility mode in trusted policy")

    @property
    def digest(self) -> str:
        return sha(canonical({"schema_version": PROJECT_SCHEMA, **asdict(self)}))

    @property
    def git_remote(self) -> str:
        return (Path(self.fixture_git_remote).resolve().as_uri() if self.mode == "fixture"
                else f"{self.gitlab_url}/{self.code_path}.git")

    @property
    def ci_filename(self) -> str:
        return self.ci_config_path.partition("@")[0]

    @property
    def ci_path(self) -> str:
        return self.ci_config_path.partition("@")[2]


class GitLab:
    def __init__(self, project: Project, role: str):
        project.validate()
        if role not in {"read", "publish", "review"}:
            raise ValueError("Invalid GitLab credential role")
        self.project = project
        self.role = role
        token = os.environ.get(f"RESEARCHFLOW_GITLAB_{role.upper()}_TOKEN")
        if not token or any(char.isspace() for char in token):
            raise ValueError(f"GitLab {role} credentials are required")
        self._headers = {"PRIVATE-TOKEN": token, "Accept-Encoding": "identity"}

    def _request(self, route: str, *, payload: dict | None = None, params: dict | None = None,
                 limit: int = MAX_BLOB, missing: bool = False) -> tuple[bytes | None, str | None]:
        if payload is not None and self.role != "publish":
            raise ValueError("This GitLab credential role is read-only")
        method = "GET" if payload is None else "POST"
        try:
            with requests.request(method, f"{self.project.gitlab_url}/api/v4/{route}",
                                  headers=self._headers, params=params, json=payload, verify=self.project.ca_path or True,
                                  allow_redirects=False, stream=True, timeout=(4, 12)) as response:
                if missing and response.status_code == 404:
                    return None, None
                if response.status_code != (200 if method == "GET" else 201):
                    raise ValueError(f"GitLab {method} returned HTTP {response.status_code}")
                data = bytearray()
                deadline = time.monotonic() + 30
                for block in response.iter_content(16_384):
                    data.extend(block)
                    if len(data) > limit or time.monotonic() > deadline:
                        raise ValueError("GitLab response exceeds the configured byte or time bound")
                return bytes(data), response.headers.get("X-Next-Page")
        except requests.RequestException:
            raise ValueError(f"GitLab {method} failed; retry with the same authorized operation") from None

    def _json(self, route: str, **kwargs):
        data, _ = self._request(route, **kwargs)
        if data is None:
            return None
        document = read_json(data)
        if not isinstance(document, dict):
            raise ValueError("Invalid GitLab object response")
        return document

    def user(self) -> int:
        return self._json("user")["id"]

    def project_info(self, project_id: int) -> dict:
        if project_id not in (self.project.code_project_id, self.project.review_project_id, self.project.ci_project_id):
            raise ValueError("GitLab project is outside the approved destinations")
        return self._json(f"projects/{project_id}")

    def branch(self, project_id: int, name: str, *, optional: bool = False) -> dict | None:
        if project_id not in (self.project.code_project_id, self.project.review_project_id, self.project.ci_project_id):
            raise ValueError("GitLab project is outside the approved destinations")
        return self._json(f"projects/{project_id}/repository/branches/{quote(name, safe='')}", missing=optional)

    def review_file(self, path: str, ref: str) -> dict | None:
        base = f"projects/{self.project.review_project_id}/repository/files"
        return self._json(f"{base}/{quote(path, safe='')}", params={"ref": ref}, missing=True)

    def review_bytes(self, path: str, ref: str) -> bytes | None:
        base = f"projects/{self.project.review_project_id}/repository/files"
        data, _ = self._request(f"{base}/{quote(path, safe='')}/raw", params={"ref": ref}, limit=MAX_ZIP, missing=True)
        return data

    def protected_ci_bytes(self) -> bytes | None:
        base = f"projects/{self.project.ci_project_id}/repository/files"
        data, _ = self._request(f"{base}/{quote(self.project.ci_filename, safe='')}/raw",
                                params={"ref": self.project.ci_revision}, missing=True)
        return data

    def publish_review(self, files: dict[str, bytes], digest: str) -> str:
        actions = [{"action": "create", "file_path": name, "encoding": "base64",
                    "content": base64.b64encode(content).decode("ascii")} for name, content in sorted(files.items())]
        payload = {"branch": self.project.review_branch, "commit_message": f"ResearchFlow review {digest}",
                   "actions": actions}
        return self._json(f"projects/{self.project.review_project_id}/repository/commits", payload=payload)["id"]

    def matching_merge_requests(self, source: str) -> list[dict]:
        base = f"projects/{self.project.code_project_id}/merge_requests"
        data, next_page = self._request(base, params={"scope": "all", "state": "all", "source_branch": source,
                                                      "per_page": 50})
        candidates = read_json(data)
        if next_page or not isinstance(candidates, list) or len(candidates) >= 50:
            raise ValueError("GitLab matching merge request list is ambiguous or exceeds bounds")
        return candidates

    def create_draft(self, source: str, title: str, description: str) -> dict:
        payload = {"source_branch": source, "target_branch": self.project.target_branch,
                   "title": f"Draft: {title}", "description": description, "remove_source_branch": False}
        return self._json(f"projects/{self.project.code_project_id}/merge_requests", payload=payload)

    def merge_request(self, iid: int) -> dict:
        return self._json(f"projects/{self.project.code_project_id}/merge_requests/{iid}")

    def approvals(self, iid: int) -> dict | None:
        return self._json(f"projects/{self.project.code_project_id}/merge_requests/{iid}/approvals", missing=True)
