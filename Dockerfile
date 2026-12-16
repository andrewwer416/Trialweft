FROM python:3.11-slim AS build
WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
RUN python -m pip install --no-cache-dir --no-deps --prefix=/install .

FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /install/ /usr/local/
# Only the built-in synthetic study is included in the image.
RUN trialweft demo /project > /dev/null && chmod -R a+rX /project
USER 1000:1000
EXPOSE 15002
STOPSIGNAL SIGINT
ENTRYPOINT ["trialweft"]
CMD ["--project", "/project", "serve", "--host", "0.0.0.0", "--port", "15002"]
