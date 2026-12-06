# Optional container wrapper for the local one-shot converter.
# Use the reviewed Python base digest already selected for this project.
# Base images are supplied by the build environment; never hardcode registry,
# tag, or architecture-specific digest in the Dockerfile.
ARG PYTHON_IMAGE
ARG OFFICIAL_CPA_IMAGE

FROM ${OFFICIAL_CPA_IMAGE} AS official-cpa

FROM ${PYTHON_IMAGE} AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN apt-get update && \
    apt-get install -y --no-install-recommends git ca-certificates && \
    rm -rf /var/lib/apt/lists/* && \
    python -m pip install --no-cache-dir -r requirements.txt && \
    useradd --create-home --uid 1000 --shell /bin/sh app && \
    mkdir -p /app/out /app/state /app/.upstream_cache /CLIProxyAPI/plugins /CLIProxyAPI/static /CLIProxyAPI/logs && \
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
COPY --chown=app:app official_cpa_runtime.py ./
COPY --from=official-cpa --chown=app:app /CLIProxyAPI/CLIProxyAPI /CLIProxyAPI/CLIProxyAPI
COPY --chown=app:app third_party/CLIProxyAPI.LICENSE third_party/CLIProxyAPI.NOTICE.txt ./third_party/
COPY --chown=app:app docs/dynamic-source-contracts.md ./docs/
COPY --chown=app:app relay/__init__.py relay/config.py ./relay/
COPY --chown=app:app README.md DOCKER_DEPLOY.md tutorial.html LICENSE ./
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
