# Configure a Trialweft container

For a normal checkout run `docker compose up -d`. See the [server guide](server.md) for project storage, HTTP access and optional HTTPS. Use [Docker Compose with BuildKit](https://docs.docker.com/reference/compose-file/build/) for builds.

| File | Purpose |
| --- | --- |
| `Dockerfile` | Build and install Trialweft in an image. |
| `compose.runtime.yaml` | Run a prebuilt image with the configured ports, storage and user. |
| `compose.yaml` | Reuse the runtime settings and build from a checkout. |
| `compose.pip.yaml` and `compose.ca.yaml` | Optionally pass a pip configuration and a package server CA bundle to the builder. Each can be used independently. |
| `compose.https.yaml` | Optionally enable HTTPS and login for the running application. |

## Change the port or build context

Set only the values you need in `.env` beside your Compose file. Defaults are port 15002, the current checkout, its Dockerfile and the local image tag `trialweft:local`.

```dotenv
TRIALWEFT_PORT=18002
TRIALWEFT_CONTEXT=/srv/src/Trialweft
TRIALWEFT_DOCKERFILE=Dockerfile
TRIALWEFT_IMAGE=trialweft:lab
```

After a port change run `docker compose up -d` and open `http://myserver:18002/`. After changing source, build context or Dockerfile run `docker compose up -d --build`. Keep any HTTPS override selected when you start the service. To inspect the merged configuration use `docker compose config`.

The context must contain the Trialweft source tree and its restrictive `.dockerignore`. The Dockerfile path is [relative to the build context](https://docs.docker.com/reference/compose-file/build/#dockerfile). Keep secrets out of that directory.

## Build with Artifactory or a private CA

Use an approved, private [pip configuration](https://pip.pypa.io/en/stable/topics/configuration/#pip-config-file) on the build machine. For example, an Artifactory virtual repository might use the following `pip.conf` setting.

```ini
[global]
index-url = https://packages.example.org/artifactory/api/pypi/python-virtual/simple
```

Use your organization's authenticated pip configuration when required. Restrict access to the file and supply only its path to Compose. The index must provide the build requirements pinned in `pyproject.toml`. If needed, supply a [PEM CA bundle](https://pip.pypa.io/en/stable/topics/https-certificates/) for the package server. This is distinct from the certificate used by the Trialweft web server.

```bash
export TRIALWEFT_PIP_CONFIG=/srv/private/pip.conf
export TRIALWEFT_PIP_CA=/srv/private/package-ca.pem
docker compose -f compose.yaml -f compose.pip.yaml -f compose.ca.yaml build --no-cache
docker compose up -d --no-build
```

For a public CA, omit the CA export and `-f compose.ca.yaml`. For a custom CA alone, omit the pip configuration export and `-f compose.pip.yaml`. Use the same build command when you change these files. Docker [does not automatically invalidate cached layers when secret contents change](https://docs.docker.com/build/cache/invalidation/#build-secrets).

The Dockerfile mounts [BuildKit secrets](https://docs.docker.com/build/building/secrets/) only during the pip installation step. It sets `PIP_CONFIG_FILE` and `PIP_CERT` for that step and suppresses pip output when secrets are present. Keep credentials out of command arguments, build arguments, Compose files, `.env` and image tags. Only build trusted source with these secrets. If pulling the Python base image requires a private registry CA, configure that trust on the Docker builder separately.

## Diagnose a failed build

If you normally use `.env`, put **both** lines below in it and run the commands from the checkout directory. Supply the path on the build machine. If you already have `COMPOSE_FILE`, append `:compose.pip.yaml` to its existing value so you keep any HTTPS settings.

```dotenv
COMPOSE_FILE=compose.yaml:compose.pip.yaml
TRIALWEFT_PIP_CONFIG=/srv/private/pip.conf
```

For a private CA, also append `:compose.ca.yaml` and set `TRIALWEFT_PIP_CA` to the absolute path of the PEM bundle. Avoid passing `-f` when relying on `COMPOSE_FILE` in [your Compose environment](https://docs.docker.com/compose/how-tos/environment-variables/envvars/#compose_file).

```bash
docker compose --progress=plain build --no-cache
docker compose up -d --no-build
```

Docker's final “failed to solve” line is a summary. Check the first failed step and the lines beginning with `Trialweft:` above it. Private pip output is summarized with fixed messages to keep URLs and credentials out of the build log. Do not post your pip.conf, tokens or private URLs.

| Message or step | What to check |
| --- | --- |
| No pip build secrets | Confirm the Compose file selection and check for shell variables overriding `.env`. |
| Mounted pip.conf | The builder received the file. A successful mount alone does not establish that pip used the intended index. Check the `[global]` section, `index-url` and any pip environment overrides in a custom base image. |
| TLS verification failed | Check the hostname and CA chain for the package server. A host path inside pip.conf is unavailable in the build container. Supply the CA through Compose. |
| HTTP 401 or 403 | Check the configured credentials and read access to the index and package files. |
| No compatible distribution | Confirm that the approved index provides the build requirements printed above the error. Some indexes obscure access failures. |
| Loading metadata for the Python image | This happens before pip. Check Docker registry access or set `TRIALWEFT_PYTHON_IMAGE` to a trusted, compatible Python 3.11 mirror. |

## Build without a package index

For the core workspace you can use the build tools already in the Python base image. This explicitly skips the pinned isolated build environment and ignores pip configuration for this build. The image must include compatible setuptools and wheel. Docker still needs access to the base image. If a configured secret file is unavailable, remove that build override first, retaining any HTTPS override.

```bash
TRIALWEFT_OFFLINE=1 docker compose --progress=plain build --no-cache
docker compose up -d --no-build
```

Set `TRIALWEFT_OFFLINE=1` in `.env` to keep this mode for subsequent builds. Remove it and rebuild to return to the isolated pip install. Failed private builds never fall back to another index automatically.

## Deploy an existing image

Compose uses a local image and will not pull a missing tag. With the image already built, pulled or loaded on the server, copy just `compose.runtime.yaml` to your deployment directory. Set `TRIALWEFT_IMAGE` to your local image tag there, then run

```bash
docker compose -f compose.runtime.yaml up -d
```

The runtime configuration needs no checkout, Dockerfile, package index or pip credentials. For HTTPS also copy `compose.https.yaml` and append `-f compose.https.yaml` before `up`. If moving an existing deployment to a different directory, preserve its Compose project name with `-p` so Docker reuses its named volumes.
