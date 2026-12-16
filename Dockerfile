FROM python:3.11-slim AS build
WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
# Never copy index credentials or internal certificates into the build context.
# Suppress pip output on private builds, including error text containing URLs.
RUN --mount=type=secret,id=pip_config --mount=type=secret,id=pip_ca \
    set -eu; \
    if [ -f /run/secrets/pip_config ]; then export PIP_CONFIG_FILE=/run/secrets/pip_config; fi; \
    if [ -f /run/secrets/pip_ca ]; then export PIP_CERT=/run/secrets/pip_ca; fi; \
    set -- python -m pip install --disable-pip-version-check --no-cache-dir --no-input --no-deps --prefix=/install .; \
    if [ -f /run/secrets/pip_config ] || [ -f /run/secrets/pip_ca ]; then \
        "$@" >/dev/null 2>&1 || { echo "Private pip build failed. Check index access, CA trust and the pinned build dependencies." >&2; exit 1; }; \
    else "$@"; fi

FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /install/ /usr/local/
# A fresh Docker volume inherits the mount point mode. Projects have private subdirectories.
RUN trialweft demo /project > /dev/null && chmod -R a+rX /project \
    && mkdir -m 1777 /workspace && mkdir /imports
USER 1000:1000
EXPOSE 15002
STOPSIGNAL SIGINT
ENTRYPOINT ["trialweft"]
CMD ["--project", "/project", "serve", "--workspace", "/workspace", "--imports", "/imports", "--host", "0.0.0.0", "--port", "15002"]
