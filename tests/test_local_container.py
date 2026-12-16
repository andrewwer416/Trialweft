"""Build diagnostics use fixed text, even for errors containing private URLs."""

from pathlib import Path
import runpy

import pytest


@pytest.mark.parametrize(("detail", "hint"), [
    ("SSLError CERTIFICATE_VERIFY_FAILED", "TLS"),
    ("401 Client Error", "HTTP 401"),
    ('"GET /simple/setuptools/ HTTP/1.1" 403', "HTTP 403"),
    ("404 Not Found", "HTTP 404"),
    ("ProxyError", "Proxy"),
    ("Temporary failure in name resolution", "DNS"),
    ("Connection refused", "Connection failed"),
    ("Configuration file could not be loaded", "Invalid pip.conf"),
    ("No matching distribution", "No compatible distribution"),
    ("Unknown error", "Package installation failed"),
])
def test_container_diagnostics(detail, hint):
    failure = runpy.run_path(str(Path(__file__).parents[1] / "docker/install.py"))["failure"]
    output = f"https://tester:secret@example.invalid/simple/ {detail}"
    if "Unknown" not in detail:
        output += "\nNo matching distribution found for setuptools"
    message = failure(output)
    assert hint in message
    assert "secret" not in message and "example.invalid" not in message
