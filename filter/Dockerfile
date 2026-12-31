# Independent cpa2sub2api-filter image.
#
# The build context is the cpa2sub2api repository root. CI checks out the
# latest cpa-injector main branch, copies tools/agentrouter-codex-filter (with
# its freshly generated .runtime) to third_party/cpa-injector inside the build
# context, and verifies that artifact before this Dockerfile runs. No local
# cpa-injector checkout, accounts, .env or live state is ever part of the image.
#
# Build args:
#   NODE_IMAGE            Node 24 base image (default node:24-bookworm-slim)
#   INJECTOR_REPO         owner/repo that supplied the core (provenance only)
#   INJECTOR_SOURCE_COMMIT resolved cpa-injector main commit
#   CPA/CPAMP/SUB2API_SOURCE_COMMIT resolved cpa2sub2api upstream commits
ARG NODE_IMAGE=node:24-bookworm-slim

# Production dependencies only, installed from the reviewed lockfile of the
# artifact. Dev dependencies are not needed to run remote-filter.cjs.
FROM ${NODE_IMAGE} AS deps
WORKDIR /deps
COPY third_party/cpa-injector/package.json third_party/cpa-injector/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund

# Validate the staged artifact and run remote-filter's non-listening
# --self-check before any runtime layer exists. This catches a missing policy,
# an incomplete .runtime, an unsafe policy or a provenance mismatch at build
# time instead of publishing a broken image.
FROM ${NODE_IMAGE} AS verify
ARG INJECTOR_SOURCE_COMMIT
ARG INJECTOR_REPO
WORKDIR /app/injector
COPY --from=deps /deps/node_modules ./node_modules
COPY third_party/cpa-injector/ ./
RUN set -eu; \
    test -n "$INJECTOR_SOURCE_COMMIT"; \
    test -n "$INJECTOR_REPO"; \
    test -f remote-filter.cjs; \
    test -f remote-context-guard.json; \
    test -f .runtime/upstream-sync.json; \
    test -d .runtime/upstream-modules; \
    test -f injector-build.json; \
    test -f image-recovery.py; \
    test -f image-recovery.cjs; \
    test -f turn-window/README.md; \
    test -f turn-window/integration-manifest.json; \
    test -f turn-window/source.json; \
    test -f turn-window/package.json; \
    node -e 'const fs=require("node:fs");const p=JSON.parse(fs.readFileSync("remote-context-guard.json","utf8"));if(p.enabled!==true||p.compression?.enabled!==true||p.compression.strategies?.ccr?.enabled!==false)throw new Error("unsafe remote-context-guard.json");const i=JSON.parse(fs.readFileSync("injector-build.json","utf8"));const s=JSON.parse(fs.readFileSync(".runtime/upstream-sync.json","utf8"));const [commit,repo]=process.argv.slice(1);if(i.commit!==commit||i.repository!==repo||s.injectorCommit!==commit||s.injectorRepository!==repo)throw new Error("injector provenance mismatch")' "$INJECTOR_SOURCE_COMMIT" "$INJECTOR_REPO"; \
    node --check remote-filter.cjs; \
    node --check proxy.cjs; \
    node --check context-guard.cjs; \
    node --check compression.cjs; \
    node --check image-recovery.cjs; \
    node --check turn-window.cjs; \
    selfcheck="$(mktemp -d)"; \
    trap 'rm -rf "$selfcheck"' EXIT; \
    REMOTE_FILTER_UPSTREAM=http://sub2api:8080 \
    REMOTE_FILTER_STATE_DIR="$selfcheck" \
    REMOTE_FILTER_POLICY_PATH=/app/injector/remote-context-guard.json \
    node remote-filter.cjs --self-check; \
    rm -rf "$selfcheck"

FROM ${NODE_IMAGE} AS runtime
ARG INJECTOR_REPO
ARG INJECTOR_SOURCE_COMMIT
ARG CPA_SOURCE_COMMIT
ARG CPAMP_SOURCE_COMMIT
ARG SUB2API_SOURCE_COMMIT

LABEL io.cpa2sub2api.source.injector=${INJECTOR_SOURCE_COMMIT} \
      io.cpa2sub2api.source.injector.repo=${INJECTOR_REPO} \
      io.cpa2sub2api.source.cpa=${CPA_SOURCE_COMMIT} \
      io.cpa2sub2api.source.cpamp=${CPAMP_SOURCE_COMMIT} \
      io.cpa2sub2api.source.sub2api=${SUB2API_SOURCE_COMMIT}

# REMOTE_FILTER_UPSTREAM is intentionally unset: the deployment must provide
# it explicitly (for example http://sub2api:8080). State lives only in /data;
# the rest of the filesystem can be mounted read-only by the caller.
ENV NODE_ENV=production \
    REMOTE_FILTER_PORT=8080 \
    REMOTE_FILTER_STATE_DIR=/data \
    REMOTE_FILTER_POLICY_PATH=/app/injector/remote-context-guard.json \
    REMOTE_FILTER_BUILD_COMMIT=${INJECTOR_SOURCE_COMMIT} \
    CPA_IMAGE_PYTHON=python3

WORKDIR /app/injector
# The remote filter reuses cpa-injector's image-recovery worker for on-demand
# image handling; its Pillow dependency is a runtime requirement, not only a
# test dependency. Verify the interpreter can import Pillow during the build.
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pil ca-certificates \
    && python3 -c 'from PIL import Image' \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /data \
    && chown node:node /data
COPY --from=verify --chown=node:node /app/injector/ /app/injector/

USER node
EXPOSE 8080
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["node", "/app/injector/remote-filter.cjs", "--healthcheck"]

ENTRYPOINT ["node", "/app/injector/remote-filter.cjs"]
