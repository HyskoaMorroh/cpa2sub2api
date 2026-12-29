#!/bin/sh
# Follow remote :latest for the two CPA release-unit images, but never replace
# a running release with an image that cannot build the current config.
set -u

cd /deploy || exit 1
compose() {
  docker compose --profile official-cpa -f /deploy/docker-compose.yml "$@"
}
SERVICES="official-cpa-runtime cpa2sub2api-config-sync"
INTERVAL="${UPDATE_INTERVAL:-3600}"
PREFLIGHT_TIMEOUT="${PREFLIGHT_TIMEOUT:-300}"
PROMOTE_TIMEOUT="${PROMOTE_TIMEOUT:-1800}"
# Two Sub2API targets can each take several minutes for 193+ account updates.
# A 600s promotion window is too close to the real sync duration. Keep the
# operator-configurable value but never let it fall below this safety floor.
case "$PROMOTE_TIMEOUT" in
  ''|*[!0-9]*) PROMOTE_TIMEOUT=1800 ;;
  *) if [ "$PROMOTE_TIMEOUT" -lt 1800 ]; then PROMOTE_TIMEOUT=1800; fi ;;
esac

log() { printf '%s [cpa-updater] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

check_foreign_stacks() {
  self_id="${HOSTNAME:-}"
  [ -n "$self_id" ] || return 0
  own_project="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$self_id" 2>/dev/null || true)"
  [ -n "$own_project" ] || return 0
  for cid in $(docker ps -q --filter label=com.docker.compose.service=cpa2sub2api-config-sync 2>/dev/null); do
    project="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$cid" 2>/dev/null || true)"
    if [ -n "$project" ] && [ "$project" != "$own_project" ]; then
      log "WARNING: another config-sync stack runs in project '$project' (this updater manages '$own_project'); stop the duplicate stack so two writers do not target the same Sub2API instances"
      return 0
    fi
  done
}

status_file() {
  compose exec -T cpa2sub2api-config-sync \
    sh -c 'cat /app/state/config-sync-status.json 2>/dev/null' 2>/dev/null || true
}

container_id() {
  compose ps -q "$1" 2>/dev/null | head -n 1
}

image_ref() {
  cid="$(container_id "$1")"
  [ -n "$cid" ] || return 1
  docker inspect -f '{{.Config.Image}}' "$cid"
}

image_id() {
  cid="$(container_id "$1")"
  [ -n "$cid" ] || return 1
  docker inspect -f '{{.Image}}' "$cid"
}

image_revision() {
  revision="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$1" 2>/dev/null || true)"
  # Docker renders an absent label as <no value>. It cannot prove identity.
  case "$revision" in ''|*[!0-9a-fA-F]*) return 0 ;; esac
  [ "${#revision}" -eq 40 ] || return 0
  printf '%s\n' "$revision"
}

wait_ready() {
  # Wait for a *new* status update, not the old ready file left on the volume.
  old_updated="$1"
  config_sha="$2"
  deadline=$(( $(date +%s) + PROMOTE_TIMEOUT ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    raw="$(status_file)"
    if printf '%s' "$raw" | grep -q '"status": "ready"' \
       && printf '%s' "$raw" | grep -q "\"sha\": \"$config_sha\""; then
      updated="$(printf '%s' "$raw" | sed -n 's/.*"updated": \([0-9][0-9.]*\).*/\1/p')"
      if [ -n "$updated" ] && awk "BEGIN{exit !($updated > $old_updated)}"; then
        return 0
      fi
    fi
    sleep 5
  done
  return 1
}

rollback() {
  old_runtime_id="$1"
  old_sync_id="$2"
  runtime_ref="$3"
  sync_ref="$4"
  log "rolling back to the previously running image IDs"
  docker tag "$old_runtime_id" "$runtime_ref" || return 1
  docker tag "$old_sync_id" "$sync_ref" || return 1
  compose up -d --no-deps --pull never official-cpa-runtime cpa2sub2api-config-sync
}

while :; do
  log "checking remote latest for: $SERVICES"
  check_foreign_stacks

  runtime_cid="$(container_id official-cpa-runtime)"
  sync_cid="$(container_id cpa2sub2api-config-sync)"
  if [ -z "$runtime_cid" ] || [ -z "$sync_cid" ]; then
    log "runtime/config-sync are not running; skipping this cycle"
    sleep "$INTERVAL"
    continue
  fi

  if [ ! -f /deploy/config.yaml ]; then
    if [ -d /deploy/config.yaml ]; then
      log "cannot preflight: /deploy/config.yaml is a directory, not a file; the host bind source is missing or wrong (Docker creates a directory when ./config.yaml is absent). Remove that directory and upload the real config.yaml; keeping the current containers"
    else
      log "cannot preflight: /deploy/config.yaml is missing; keeping the current containers"
    fi
    sleep "$INTERVAL"
    continue
  fi

  runtime_ref="$(image_ref official-cpa-runtime)" || runtime_ref=""
  sync_ref="$(image_ref cpa2sub2api-config-sync)" || sync_ref=""
  old_runtime_id="$(image_id official-cpa-runtime)" || old_runtime_id=""
  old_sync_id="$(image_id cpa2sub2api-config-sync)" || old_sync_id=""
  if [ -z "$runtime_ref" ] || [ -z "$sync_ref" ] || [ -z "$old_runtime_id" ] || [ -z "$old_sync_id" ]; then
    log "cannot identify current runtime/config-sync images; skipping"
    sleep "$INTERVAL"
    continue
  fi

  old_status="$(status_file)"
  old_updated="$(printf '%s' "$old_status" | sed -n 's/.*"updated": \([0-9][0-9.]*\).*/\1/p')"
  [ -n "$old_updated" ] || old_updated=0

  if ! compose pull official-cpa-runtime cpa2sub2api-config-sync; then
    log "pull failed; keeping the current containers"
    sleep "$INTERVAL"
    continue
  fi

  new_runtime_id="$(docker image inspect -f '{{.Id}}' "$runtime_ref" 2>/dev/null || true)"
  new_sync_id="$(docker image inspect -f '{{.Id}}' "$sync_ref" 2>/dev/null || true)"
  if [ "$new_runtime_id" = "$old_runtime_id" ] && [ "$new_sync_id" = "$old_sync_id" ]; then
    log "no newer image; nothing to promote"
    sleep "$INTERVAL"
    continue
  fi

  # A scheduled rebuild may push a *new digest for the same git revision*
  # (updated base image, CLIProxyAPI/Mihomo dependencies, etc.).  Treating
  # that as an ordinary release caused a live runtime replacement whose pin
  # could not be established before the 30-minute promotion timeout.  Keep
  # the known-good release by default; an operator who has validated the
  # rebuild can opt in explicitly.
  old_runtime_revision="$(image_revision "$old_runtime_id")"
  new_runtime_revision="$(image_revision "$new_runtime_id")"
  old_sync_revision="$(image_revision "$old_sync_id")"
  new_sync_revision="$(image_revision "$new_sync_id")"
  if [ "${ALLOW_SAME_REVISION_REBUILD:-0}" != "1" ] \
     && [ -n "$old_runtime_revision" ] && [ "$old_runtime_revision" = "$new_runtime_revision" ] \
     && [ -n "$old_sync_revision" ] && [ "$old_sync_revision" = "$new_sync_revision" ]; then
    log "candidate images are same-revision rebuilds (${new_runtime_revision}); skipping automatic promotion (set ALLOW_SAME_REVISION_REBUILD=1 to opt in)"
    sleep "$INTERVAL"
    continue
  fi
  log "candidate revisions: runtime=${old_runtime_revision:-?}->${new_runtime_revision:-?}, config-sync=${old_sync_revision:-?}->${new_sync_revision:-?}"

  log "candidate images pulled; running config-sync release preflight"
  # The preflight is read-only with respect to the live release.  This service
  # shares the production state volume, so without an isolated state directory
  # a candidate image's build would overwrite STAGED/CURRENT while config-sync
  # is activating the live generation.
  if ! timeout "$PREFLIGHT_TIMEOUT" docker compose --profile official-cpa \
      -f /deploy/docker-compose.yml run --rm --no-deps --pull never \
      -e CPA2SUB2API_OFFICIAL_RUNTIME_STATE=/tmp/cpa2sub2api-preflight-official-state \
      --entrypoint python cpa2sub2api-config-sync \
      /app/build_sub2api_release.py --direct \
      --config /app/config.yaml --output /tmp/preflight-release.json; then
    log "preflight failed; current containers remain untouched"
    sleep "$INTERVAL"
    continue
  fi

  config_sha="$(sha256sum /deploy/config.yaml | awk '{print $1}')"
  log "preflight passed; promoting candidate images"
  if ! compose up -d --no-deps --pull never official-cpa-runtime cpa2sub2api-config-sync; then
    log "compose up failed; rolling back"
    rollback "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref" || true
    sleep "$INTERVAL"
    continue
  fi

  if ! wait_ready "$old_updated" "$config_sha"; then
    log "new release did not become ready in ${PROMOTE_TIMEOUT}s; rolling back"
    rollback "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref" || true
    sleep "$INTERVAL"
    continue
  fi

  runtime_health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$(container_id official-cpa-runtime)" 2>/dev/null || true)"
  if [ "$runtime_health" != "healthy" ] && [ "$runtime_health" != "running" ]; then
    log "runtime health is '$runtime_health'; rolling back"
    rollback "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref" || true
    sleep "$INTERVAL"
    continue
  fi

  log "promoted latest successfully; release ready for $config_sha"
  sleep "$INTERVAL"
done
