# Optional sidecar: same official image plus a robust config watcher.
# Build:
#   docker build -f config-sync/Dockerfile \
#     --build-arg BASE_IMAGE=swhesong/cpa2sub2api:latest \
#     -t swhesong/cpa2sub2api-config-sync:latest .
ARG BASE_IMAGE=swhesong/cpa2sub2api:latest
FROM ${BASE_IMAGE}
ARG CPA_SOURCE_REF
ARG CPAMP_SOURCE_REF

ENV CPA_SOURCE_REF=${CPA_SOURCE_REF} \
    CPAMP_SOURCE_REF=${CPAMP_SOURCE_REF}

COPY --chmod=0755 config-sync/entrypoint.sh /app/config-sync.sh
RUN grep -q -- '--all-targets' /app/config-sync.sh \
    && grep -q -- '--keep-forced-alias-plain' /app/config-sync.sh
# Overlay the current sync/runtime code without rebuilding the Go layer.
COPY tool.py /app/tool.py
COPY dynamic_source_contract.py /app/dynamic_source_contract.py
COPY build_sub2api_release.py /app/build_sub2api_release.py
COPY official_cpa_runtime.py /app/official_cpa_runtime.py
COPY image_normalize.py /app/image_normalize.py
COPY config_audit.py /app/config_audit.py
RUN grep -q 'seakee/CPA-Manager-Plus' /app/build_sub2api_release.py \
    && grep -q 'user-agent.*originator' /app/official_cpa_runtime.py \
    && test -f /app/config_audit.py
USER root
RUN python -m pip install --no-cache-dir "Pillow>=10,<13"
USER app

ENTRYPOINT ["/app/config-sync.sh"]
