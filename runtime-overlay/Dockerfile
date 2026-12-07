# Runtime overlay: keep the reviewed Go/CLIProxyAPI layer and replace only the
# Python release/runtime code that carries the current routing and sync fixes.
ARG BASE_IMAGE=swhesong/cpa2sub2api:latest
FROM ${BASE_IMAGE}

COPY build_sub2api_release.py /app/build_sub2api_release.py
COPY official_cpa_runtime.py /app/official_cpa_runtime.py

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["generate"]
