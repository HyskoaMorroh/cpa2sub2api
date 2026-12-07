# Optional sidecar: same official image plus a robust config watcher.
# Build:
#   docker build -f config-sync/Dockerfile \
#     --build-arg BASE_IMAGE=swhesong/cpa2sub2api:latest \
#     -t swhesong/cpa2sub2api-config-sync:20261208 .
ARG BASE_IMAGE=swhesong/cpa2sub2api:latest
FROM ${BASE_IMAGE}

COPY --chmod=0755 config-sync/entrypoint.sh /app/config-sync.sh
# Overlay the current sync/runtime code without rebuilding the Go layer.
COPY build_sub2api_release.py /app/build_sub2api_release.py
COPY official_cpa_runtime.py /app/official_cpa_runtime.py

ENTRYPOINT ["/app/config-sync.sh"]
