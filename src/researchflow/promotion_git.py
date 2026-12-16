"""Exact, non-forcing code publishing from a temporary bare Git repository."""

import base64
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .adapters.gitlab import Project


def _controlled_git(repo: Path, project: Project, *args: str, transport: str) -> str:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    options = {"protocol.allow": "never", f"protocol.{transport}.allow": "always",
               "core.hooksPath": "/dev/null", "http.sslVerify": "true", "http.followRedirects": "false"}
    if transport == "https":
        token = os.environ.get("RESEARCHFLOW_GITLAB_PUSH_TOKEN")
        if not token or any(char.isspace() for char in token):
            raise ValueError("GitLab Git transport credentials are required")
        encoded = base64.b64encode(f"oauth2:{token}".encode()).decode("ascii")
        options["http.extraHeader"] = f"Authorization: Basic {encoded}"
        if project.ca_path is not None:
            options["http.sslCAInfo"] = project.ca_path
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0",
                       GIT_CONFIG_COUNT=str(len(options)))
    for index, (key, value) in enumerate(options.items()):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    try:
        result = subprocess.run([project.transfer_git or "git", "-C", str(repo), *args], env=environment,
                                capture_output=True, text=True, timeout=75, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError("Git transfer timed out; reconcile the authorized candidate branch before retrying") from None
    if result.returncode:
        raise ValueError(f"Controlled Git {args[0]} failed ({result.returncode})")
    return result.stdout


def push_candidate(project: Project, code_repo: Path, candidate: str, tree: str, branch: str) -> None:
    transport = "file" if project.mode == "fixture" else "https"
    with TemporaryDirectory(prefix="researchflow-push-") as directory:
        scratch = Path(directory)
        _controlled_git(scratch, project, "init", "--bare", "--template=", transport="file")
        _controlled_git(scratch, project, "fetch", "--no-tags", "--no-recurse-submodules",
                        code_repo.resolve().as_uri(), candidate, transport="file")
        found = _controlled_git(scratch, project, "rev-parse", "--verify", f"{candidate}^{{tree}}",
                                transport="file").strip()
        if found != tree:
            raise ValueError("Candidate tree changed before Git transfer")
        ref = f"refs/heads/{branch}"
        lines = _controlled_git(scratch, project, "ls-remote", "--refs", project.git_remote, ref,
                                transport=transport).splitlines()
        expected = [f"{candidate}\t{ref}"]
        if lines and lines != expected:
            raise ValueError("Existing candidate ref differs from the authorized commit")
        if not lines:
            try:
                # An empty expected ref permits creation and rejects any overwrite.
                _controlled_git(scratch, project, "push", "--porcelain", "--no-follow-tags",
                                f"--force-with-lease={ref}:", project.git_remote, f"{candidate}:{ref}",
                                transport=transport)
            except ValueError:
                winner = _controlled_git(scratch, project, "ls-remote", "--refs", project.git_remote, ref,
                                         transport=transport).splitlines()
                if winner == expected:
                    return
                if winner:
                    raise ValueError("Candidate ref was created at a different commit during publication") from None
                raise
        found_refs = _controlled_git(scratch, project, "ls-remote", "--refs", project.git_remote, ref,
                                     transport=transport).splitlines()
        if found_refs != expected:
            raise ValueError("Git transport did not confirm the authorized candidate ref")
