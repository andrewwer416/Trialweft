FROM node:22-bookworm AS build
WORKDIR /engine
RUN git init /source \
    && git -C /source fetch --depth=1 https://github.com/kotulc/mndsite.git 73e9bc3a7afcf1d9bf3487dc27b79a161e772398 \
    && git -C /source archive FETCH_HEAD | tar -x
RUN npm ci --omit=dev --no-audit --no-fund

FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -m 1777 /render
COPY --from=build /engine /engine
COPY mndsite_worker.py /worker.py
USER 1000:1000
ENTRYPOINT ["python3", "-I", "-B", "/worker.py"]
