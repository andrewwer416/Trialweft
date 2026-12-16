ARG TRIALWEFT_PYTHON_IMAGE=python:3.11-slim
FROM ${TRIALWEFT_PYTHON_IMAGE} AS build
WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
COPY docker/install.py /build/install.py
# Non-secret flags ensure the private build cannot reuse a public pip layer.
ARG TRIALWEFT_OFFLINE=0
ARG REQUIRE_PIP_CONFIG
ARG REQUIRE_PIP_CA
RUN --mount=type=secret,id=pip_config --mount=type=secret,id=pip_ca \
    python /build/install.py

FROM ${TRIALWEFT_PYTHON_IMAGE}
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
