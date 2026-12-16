"""Resolve an existing GitLab instance without discovery or network access."""

import re
from urllib.parse import urlsplit


def gitlab_base(url: str) -> str:
    """Return an HTTPS instance URL with its optional relative root intact."""
    if not isinstance(url, str) or not re.fullmatch(r"[A-Za-z0-9:/._\[\]-]+", url):
        raise ValueError("Use a GitLab HTTPS instance URL without credentials, query or fragment")
    try:
        endpoint = urlsplit(url)
        port = endpoint.port
    except ValueError:
        raise ValueError("Invalid GitLab host or port") from None
    path = endpoint.path.removesuffix("/")
    if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.netloc.endswith(":") or port == 0
            or not re.fullmatch(r"(?:[a-zA-Z0-9_.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]+)?", endpoint.netloc)
            or "//" in endpoint.path or any(piece in {".", ".."} for piece in path.split("/"))
            or path.endswith("/api/v4") or path.endswith(".git")):
        raise ValueError("Use the GitLab HTTPS instance root, including any deployment prefix")
    return url.removesuffix("/")
