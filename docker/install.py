"""Build the core package. Private pip output may include credentials or URLs."""

import os
from pathlib import Path
import subprocess
import sys
import tomllib


def failure(output):
    # Only return fixed messages. Even a single line of pip output can include a token.
    text = " ".join(output.lower().split()) + " "
    for patterns, message in [
        (("configuration file could not be loaded", "configuration file could not be parsed",
          "file contains no section headers", "invalid configuration file"),
         "Invalid pip.conf. Check its INI syntax and [global] section."),
        (("invalid path:", "could not find a suitable tls ca certificate bundle",
          "no certificate or crl found", "pem lib"),
         "Invalid certificate file. Use compose.ca.yaml with a readable PEM bundle on the build host."),
        (("certificate_verify_failed", "certificate verify failed", "sslcertverificationerror", "sslerror"),
         "TLS verification failed. Check the index hostname, certificate chain and TRIALWEFT_PIP_CA."),
        (("proxyerror", "proxy authentication required", "tunnel connection failed"),
         "Proxy error. Check the Docker builder's proxy access to the package index."),
        (("name or service not known", "name resolution", "failed to resolve", "getaddrinfo failed"),
         "DNS lookup failed inside the builder. Check its access to internal DNS."),
        (("401 client error", "401 unauthorized", "401 error", '" 401 '),
         "HTTP 401. Check the credentials in the mounted pip.conf and whether the token expired."),
        (("403 client error", "403 forbidden", '" 403 '),
         "HTTP 403. Check read access to the index and its package downloads."),
        (("404 client error", "404 not found", '" 404 '),
         "HTTP 404. Check the Artifactory PyPI simple index path and available packages."),
        (("timeout", "timed out", "connection refused", "network is unreachable", "no route to host"),
         "Connection failed. Check routing, VPN, proxy and firewall access from the Docker builder."),
        (("no matching distribution", "could not find a version that satisfies"),
         "No compatible distribution found. Check that the index offers the listed build requirements for Python 3.11."),
        (("failed building wheel for trialweft", "failed to build trialweft"),
         "Trialweft wheel build failed. Check the build context and package sources."),
    ]:
        if any(pattern in text for pattern in patterns):
            return message
    return "Package installation failed. Check the build requirements, pip configuration and builder network."


def main():
    command = [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--no-input",
               "--no-deps", "--prefix=/install", "."]
    os.environ["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    offline = os.environ.get("TRIALWEFT_OFFLINE", "0")
    if offline not in {"0", "1"}:
        sys.exit("Trialweft: TRIALWEFT_OFFLINE must be 0 or 1.")
    if offline == "1":
        # The core has no runtime dependencies. Use the image's existing build tools.
        print("Trialweft: offline build using the base image. No package index or pip secrets used.", flush=True)
        os.environ["PIP_CONFIG_FILE"] = os.devnull
        if subprocess.call(command + ["--no-index", "--no-build-isolation"]):
            sys.exit("Trialweft: offline build failed. Use a Python 3.11 image with compatible setuptools and wheel.")
        return
    private = False
    for key, variable, label in (("pip_config", "PIP_CONFIG_FILE", "pip.conf"),
                                 ("pip_ca", "PIP_CERT", "CA bundle")):
        source = Path("/run/secrets") / key
        if not source.exists() and not os.environ.get("REQUIRE_" + key.upper()):
            continue
        if not source.is_file() or not source.stat().st_size or not os.access(source, os.R_OK):
            sys.exit(f"Trialweft: missing, empty or unreadable {label} build secret.")
        os.environ[variable] = str(source)
        private = True
        print(f"Trialweft: mounted {label} for pip.", flush=True)

    with open("pyproject.toml", "rb") as metadata:
        requirements = tomllib.load(metadata)["build-system"]["requires"]
    print("Trialweft: build requirements " + ", ".join(requirements), flush=True)
    if not private:
        print("Trialweft: no pip build secrets. Use compose.pip.yaml for a private index.", flush=True)
        sys.exit(subprocess.call(command))
    # Verbose pip output distinguishes HTTP errors from an empty package index.
    os.environ["PIP_VERBOSE"] = "2"  # Include the nested build-dependency install.
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        sys.exit("Trialweft: " + failure(result.stdout.decode(errors="replace")))
    print("Trialweft: private pip installation succeeded.")


if __name__ == "__main__":
    main()
