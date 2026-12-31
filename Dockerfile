# Optional container wrapper for the local one-shot converter.
# Use the reviewed Python base digest already selected for this project.
# Base images are supplied by the build environment; never hardcode registry,
# tag, or architecture-specific digest in the Dockerfile.
ARG PYTHON_IMAGE
ARG OFFICIAL_CPA_IMAGE
ARG OFFICIAL_CPA_GO_IMAGE
ARG MIHOMO_IMAGE=metacubex/mihomo:latest
# Resolved by CI from the latest upstream release; never hardcode a stale tag.
ARG CPA_SOURCE_COMMIT
ARG CPA_SOURCE_VERSION

FROM ${OFFICIAL_CPA_IMAGE} AS official-cpa

FROM ${MIHOMO_IMAGE} AS mihomo

FROM ${PYTHON_IMAGE} AS cpa-pin-source
ARG CPA_REPO
ARG CPA_SOURCE_COMMIT
ARG CPA_SOURCE_VERSION
WORKDIR /src
ADD https://codeload.github.com/${CPA_REPO}/tar.gz/${CPA_SOURCE_COMMIT} /tmp/cpa.tar.gz
RUN python -c 'import tarfile; archive = tarfile.open("/tmp/cpa.tar.gz"); archive.extractall("/tmp/cpa-source", filter="data")' \
    && mv /tmp/cpa-source/*/* /src/
COPY third_party/cpa_pin/ /cpa-pin/
RUN python /cpa-pin/apply.py /src

FROM --platform=$BUILDPLATFORM ${OFFICIAL_CPA_GO_IMAGE} AS cpa-pinned
ARG TARGETOS
ARG TARGETARCH
ARG CPA_SOURCE_COMMIT
ARG CPA_SOURCE_VERSION
WORKDIR /src
COPY --from=cpa-pin-source /src/ ./
COPY --from=official-cpa /CLIProxyAPI/CLIProxyAPI /tmp/official-cpa-reference
# Reuse verified Go modules across architectures and interrupted downloads.
# Retry only transport errors during dependency resolution, never a bad checksum or a failed compilation.
RUN --mount=type=cache,target=/go/pkg/mod \
    set -eu; export CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH"; \
    for attempt in 1 2 3; do \
        if go list -mod=readonly -deps ./cmd/server >/dev/null 2>/tmp/go-deps.log; then break; fi; \
        cat /tmp/go-deps.log >&2; \
        if [ "$attempt" -eq 3 ] || grep -Eiq 'checksum mismatch|security error|unknown revision|invalid version' /tmp/go-deps.log || \
           ! grep -Eiq 'unexpected EOF|connection reset|i/o timeout|TLS handshake timeout|502 Bad Gateway|503 Service Unavailable|504 Gateway Timeout' /tmp/go-deps.log; then exit 1; fi; \
        sleep "$attempt"; \
    done; \
    test -s /tmp/official-cpa-reference \
    && CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -trimpath \
       -ldflags "-s -w -X main.Version=${CPA_SOURCE_VERSION} -X main.Commit=${CPA_SOURCE_COMMIT}" \
       -o /CLIProxyAPI/CLIProxyAPI ./cmd/server

FROM ${PYTHON_IMAGE} AS runtime

ARG CPA_REPO
ARG CPAMP_REPO
ARG SUB2API_REPO
ARG CPA_SOURCE_COMMIT
ARG CPAMP_SOURCE_COMMIT
ARG SUB2API_SOURCE_COMMIT
ENV CPA_REPO=${CPA_REPO} CPAMP_REPO=${CPAMP_REPO} SUB2API_REPO=${SUB2API_REPO}
LABEL io.cpa2sub2api.source.cpa=${CPA_SOURCE_COMMIT} \
      io.cpa2sub2api.source.cpamp=${CPAMP_SOURCE_COMMIT} \
      io.cpa2sub2api.source.sub2api=${SUB2API_SOURCE_COMMIT}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN apt-get update && \
    apt-get install -y --no-install-recommends git ca-certificates util-linux && \
    rm -rf /var/lib/apt/lists/* && \
    python -m pip install --no-cache-dir -r requirements.txt && \
    useradd --create-home --uid 1000 --shell /bin/sh app && \
    mkdir -p /app/out /app/state /app/.upstream_cache /CLIProxyAPI/plugins /CLIProxyAPI/static /CLIProxyAPI/logs && \
    install -d -m 0755 /var/lib/cpa-cutover && \
    install -m 0444 /dev/null /var/lib/cpa-cutover/release-admission.lock && \
    install -m 0444 /dev/null /var/lib/cpa-cutover/release-drain.lock && \
    chown app:app /app/out /app/state /app/.upstream_cache /CLIProxyAPI /CLIProxyAPI/plugins /CLIProxyAPI/static /CLIProxyAPI/logs

# Copy only the local CLI and its import dependencies. The relay config module
# supplies file/metadata utilities; no relay server or provider probe service runs.
COPY --chown=app:app tool.py admin_io.py model_selection.py model_probe.py pricing.py extract.py \
     probe_policy.py new_remap_priority.py upstream_contract.py \
     automatic_probe_budget.py tls_diagnostic_transaction.py converter.py model_fidelity.py \
     provider_policy.py dynamic_source_contract.py source_compatibility.py cpamp_contract.py runtime_fidelity.py \
     native_option_roles.py runtime_config.py http_context.py proxy_contract.py response_policy.py \
     native_enum_roles.py admin_route_contract.py \
     native_export.py native_runtime.py native_prepare.py native_calibration.py native_cli.py smart_sync.py \
     native_supported_export.py native_supported_calibration.py \
     native_supported_sync.py supported_apply.py scheduled_plans.py build_sub2api_release.py compare_native_exports.py priority_policy.py \
     reviewed_dynamic_contracts.json entrypoint.sh ./
COPY --chown=app:app official_cpa_runtime.py image_normalize.py mihomo_health.py ./
COPY --chown=app:app config_audit.py ./
RUN python -c "import image_normalize"
COPY --from=cpa-pinned --chown=app:app /CLIProxyAPI/CLIProxyAPI /CLIProxyAPI/CLIProxyAPI
COPY --from=mihomo /mihomo /usr/local/bin/mihomo
COPY --chown=app:app third_party/CLIProxyAPI.LICENSE third_party/CLIProxyAPI.NOTICE.txt ./third_party/
COPY --chown=app:app docs/dynamic-source-contracts.md docs/official-cpa.compose.example.yml ./docs/
COPY --chown=app:app .env.example ./
COPY --chown=app:app relay/__init__.py relay/config.py ./relay/
COPY --chown=app:app README.md DOCKER_DEPLOY.md LICENSE ./
RUN chmod 0755 /app/entrypoint.sh

ENV SETTINGS_PATH=/app/state/settings.json \
    MODEL_PROBE_ENABLED=false \
    MODEL_PROBE_HARD_DISABLED=true \
    AUTO_RECOVER_ENABLED=false \
    FETCH_UPSTREAM_SRC=false \
    REQUEST_RELAY_ENABLED=false \
    DISABLE_PROXY_FALLBACK=true

USER app
HEALTHCHECK NONE

# Mount a source config at /app/config.yaml, or pass generate --config explicitly.
# sync is a separate explicit administrative command; there is no daemon loop.
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["generate"]
