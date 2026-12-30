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
BUSY_RETRY_INTERVAL="${BUSY_RETRY_INTERVAL:-120}"
ROLLBACK_TIMEOUT="${ROLLBACK_TIMEOUT:-180}"
FAILURE_GRACE="${FAILURE_GRACE:-300}"
AUTO_HEAL_SERVICES="${CPA_AUTO_HEAL_SERVICES:-1}"
PREFLIGHT_SYNC_TAG="cpa2sub2api-updater-preflight:sync"
UPDATER_STATE_DIR="${CPA_UPDATER_STATE_DIR:-/var/lib/cpa-updater}"
TXN_FILE="$UPDATER_STATE_DIR/pending-promotion"
# Two Sub2API targets can each take several minutes for 193+ account updates.
# A 600s promotion window is too close to the real sync duration. Keep the
# operator-configurable value but never let it fall below this safety floor.
case "$PROMOTE_TIMEOUT" in
  ''|*[!0-9]*) PROMOTE_TIMEOUT=1800 ;;
  *) if [ "$PROMOTE_TIMEOUT" -lt 1800 ]; then PROMOTE_TIMEOUT=1800; fi ;;
esac
case "$BUSY_RETRY_INTERVAL" in ''|*[!0-9]*|0) BUSY_RETRY_INTERVAL=120 ;; esac
case "$ROLLBACK_TIMEOUT" in ''|*[!0-9]*) ROLLBACK_TIMEOUT=180 ;; esac
case "$FAILURE_GRACE" in ''|*[!0-9]*) FAILURE_GRACE=300 ;; esac

log() { printf '%s [cpa-updater] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
mkdir -p "$UPDATER_STATE_DIR" 2>/dev/null || true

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

container_any_id() {
  compose ps -a -q "$1" 2>/dev/null | head -n 1
}

ensure_services_running() {
  missing=""
  for service in $SERVICES; do
    cid="$(container_any_id "$service")"
    if [ -n "$cid" ] && [ "$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null || true)" = "true" ]; then
      continue
    fi
    missing="$missing $service"
  done
  [ -n "$missing" ] || return 0
  if [ "$AUTO_HEAL_SERVICES" != "1" ]; then
    log "services not running:$missing; auto-heal is disabled (CPA_AUTO_HEAL_SERVICES=$AUTO_HEAL_SERVICES)"
    return 1
  fi
  log "services not running:$missing; attempting recovery with existing containers"
  for service in $missing; do
    cid="$(container_any_id "$service")"
    if [ -z "$cid" ]; then
      log "$service container is absent; leaving creation to compose so no unverified image is started"
      continue
    fi
    if docker start "$cid" >/dev/null 2>&1; then
      log "started $service container $cid"
    else
      log "could not start $service container $cid"
    fi
  done
  sleep 5
  for service in $SERVICES; do
    [ -n "$(container_id "$service")" ] || return 1
  done
  return 0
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

image_source() {
  source_label="$(docker image inspect -f "{{index .Config.Labels \"io.cpa2sub2api.source.$2\"}}" "$1" 2>/dev/null)" || return 1
  case "$source_label" in
    ''|'<no value>') return 0 ;;
    *[!0-9a-f]*) return 1 ;;
  esac
  [ "${#source_label}" -eq 40 ] || return 1
  printf '%s\n' "$source_label"
}

candidate_binary_commit() {
  # Only execute the bundled version probe, isolated from the live state and network.
  version_output="$(timeout 30 docker run --rm --pull never --network none --read-only \
    --cap-drop ALL --security-opt no-new-privileges --entrypoint /CLIProxyAPI/CLIProxyAPI "$1" -h 2>&1)" || return 1
  binary_ref="$(printf '%s\n' "$version_output" | sed -n 's/^CLIProxyAPI Version:.*Commit: \([0-9a-f]*\).*/\1/p')"
  [ "${#binary_ref}" -eq 40 ] || return 1
  printf '%s\n' "$binary_ref"
}

candidate_pair() {
  [ -n "$new_runtime_id" ] && [ -n "$new_sync_id" ] || return 1
  [ "$new_runtime_revision" = "$new_sync_revision" ] || return 1
  for component in cpa cpamp sub2api; do
    runtime_source="$(image_source "$new_runtime_id" "$component")" || return 1
    sync_source="$(image_source "$new_sync_id" "$component")" || return 1
    [ "$runtime_source" = "$sync_source" ] || return 1
    if [ "$component" = cpa ]; then candidate_cpa_source="$runtime_source"; fi
  done
  # Older images lack source labels. Require a common revision plus binary evidence then.
  [ -n "$new_runtime_revision" ] || [ -n "$candidate_cpa_source" ] || return 1
  candidate_commit="$(candidate_binary_commit "$new_runtime_id")" || return 1
  sync_commit="$(candidate_binary_commit "$new_sync_id")" || return 1
  [ "$candidate_commit" = "$sync_commit" ] || return 1
  [ -z "$candidate_cpa_source" ] || [ "$candidate_commit" = "$candidate_cpa_source" ]
}

candidate_still_current() {
  [ "$(docker image inspect -f '{{.Id}}' "$runtime_ref" 2>/dev/null)" = "$new_runtime_id" ] &&
    [ "$(docker image inspect -f '{{.Id}}' "$sync_ref" 2>/dev/null)" = "$new_sync_id" ] &&
    [ "$(container_id official-cpa-runtime)" = "$runtime_cid" ] &&
    [ "$(container_id cpa2sub2api-config-sync)" = "$sync_cid" ] &&
    [ -n "$preflight_sha" ] && [ "$preflight_sha" = "$config_sha" ]
}

restore_refs() {
  [ -n "${old_runtime_id:-}" ] && [ -n "${runtime_ref:-}" ] || return 1
  [ -n "${old_sync_id:-}" ] && [ -n "${sync_ref:-}" ] || return 1
  docker tag "$old_runtime_id" "$runtime_ref" >/dev/null 2>&1 || return 1
  docker tag "$old_sync_id" "$sync_ref" >/dev/null 2>&1 || return 1
}

activate_candidate_refs() {
  docker tag "$new_runtime_id" "$runtime_ref" >/dev/null 2>&1 || return 1
  docker tag "$new_sync_id" "$sync_ref" >/dev/null 2>&1 || return 1
}

prepare_preflight_tag() {
  docker tag "$new_sync_id" "$PREFLIGHT_SYNC_TAG" >/dev/null 2>&1
}

cleanup_preflight_tag() {
  [ -n "${PREFLIGHT_SYNC_TAG:-}" ] || return 0
  docker image rm "$PREFLIGHT_SYNC_TAG" >/dev/null 2>&1 || true
}

discard_candidates() {
  cleanup_preflight_tag
  if [ -n "${new_runtime_id:-}" ] && [ "$new_runtime_id" != "${old_runtime_id:-}" ]; then
    docker image rm "$new_runtime_id" >/dev/null 2>&1 || true
  fi
  if [ -n "${new_sync_id:-}" ] && [ "$new_sync_id" != "${old_sync_id:-}" ]; then
    docker image rm "$new_sync_id" >/dev/null 2>&1 || true
  fi
}

runtime_check() {
  # Validate the local health response inside the runtime, never print it or follow a proxy.
  compose exec -T official-cpa-runtime python -c '
import json, sys, urllib.error, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open("http://127.0.0.1:8381/health", timeout=8) as response:
        h = json.load(response)
except urllib.error.HTTPError as exc:
    try:
        h = json.loads(exc.read(65536))
    except Exception:
        h = {}
except Exception:
    h = {}
status = h.get("status")
mode = sys.argv[1]
if mode == "idle":
    active = h.get("active_requests")
    ok = (h.get("official_cpa") is True and type(active) is int and active == 0
          and status in ("ready", "degraded", "starting", "unavailable"))
elif mode == "ready":
    ok = status == "ready" and h.get("official_cpa") is True and not h.get("stale")
else:
    ready = status == "ready" and h.get("official_cpa") is True and not h.get("stale")
    ok = ready and mode == h.get("binary_commit") == h.get("expected_commit") == (h.get("consumer") or {}).get("commit")
raise SystemExit(0 if ok else 1)
' "$1" >/dev/null 2>&1
}

config_sync_busy() {
  raw="$(status_file)"
  printf '%s' "$raw" | grep -q '"status": "syncing"' || return 1
  updated="$(printf '%s' "$raw" | sed -n 's/.*"updated": \([0-9][0-9.]*\).*/\1/p')"
  [ -n "$updated" ] || return 1
  awk "BEGIN{exit !($(date +%s) - $updated < 120)}"
}

config_sync_ready() {
  raw="$(status_file)"
  printf '%s' "$raw" | grep -q '"status": "ready"' || return 1
  [ -n "${1:-}" ] || return 0
  updated="$(printf '%s' "$raw" | sed -n 's/.*"updated": \([0-9][0-9.]*\).*/\1/p')"
  [ -n "$updated" ] && awk "BEGIN{exit !($updated > $1)}"
}

wait_ready() {
  # A ready file written by the *old* config-sync can survive on the shared
  # volume until the new process rewrites it.  Only accept an update strictly
  # after the new containers started, never the pre-promotion timestamp.
  after_epoch="$1"
  config_sha="$2"
  deadline=$(( $(date +%s) + PROMOTE_TIMEOUT ))
  failed_since=""
  last_status=""
  while [ "$(date +%s)" -lt "$deadline" ]; do
    raw="$(status_file)"
    updated="$(printf '%s' "$raw" | sed -n 's/.*"updated": \([0-9][0-9.]*\).*/\1/p')"
    if [ -n "$updated" ] && awk "BEGIN{exit !($updated > $after_epoch)}"; then
      if printf '%s' "$raw" | grep -q '"status": "ready"' \
         && printf '%s' "$raw" | grep -q "\"sha\": \"$config_sha\""; then
        return 0
      fi
      current_status=""
      for known in ready waiting syncing build_failed sync_failed invalid settings_failed; do
        if printf '%s' "$raw" | grep -q "\"status\": \"$known\""; then
          current_status="$known"
          break
        fi
      done
      if [ -n "$current_status" ] && [ "$current_status" != "$last_status" ]; then
        log "candidate config-sync status after promotion: $current_status"
        last_status="$current_status"
      fi
      case "$current_status" in
        build_failed|sync_failed|invalid|settings_failed)
          if printf '%s' "$raw" | grep -q "\"sha\": \"$config_sha\""; then
            [ -n "$failed_since" ] || failed_since="$(date +%s)"
            if [ $(( $(date +%s) - failed_since )) -ge "$FAILURE_GRACE" ]; then
              return 2
            fi
          fi
          ;;
      esac
    fi
    sleep 5
  done
  return 1
}

rollback_and_pause() {
  if rollback "$@"; then
    clear_transaction
    write_last_known_good "$1" "$2" "$3" "$4" "" "" || true
    discard_candidates
    sleep "$INTERVAL"
  else
    discard_candidates
    log "rollback could not be verified; retrying after ${BUSY_RETRY_INTERVAL}s"
    sleep "$BUSY_RETRY_INTERVAL"
  fi
}

rollback() {
  old_runtime_id="$1"
  old_sync_id="$2"
  runtime_ref="$3"
  sync_ref="$4"
  log "rolling back to the previously running image IDs"
  docker tag "$old_runtime_id" "$runtime_ref" || return 1
  docker tag "$old_sync_id" "$sync_ref" || return 1
  compose up -d --no-deps --pull never official-cpa-runtime cpa2sub2api-config-sync || return 1
  rollback_epoch="$(date +%s)"
  deadline=$(( $(date +%s) + ROLLBACK_TIMEOUT ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if [ "$(image_id official-cpa-runtime)" = "$old_runtime_id" ] \
       && [ "$(image_id cpa2sub2api-config-sync)" = "$old_sync_id" ] \
       && runtime_check ready && config_sync_ready "$rollback_epoch"; then
      log "rollback verified: previous runtime and config-sync are ready"
      return 0
    fi
    sleep 5
  done
  log "rollback did not reach ready within ${ROLLBACK_TIMEOUT}s; keeping the previous image IDs tagged"
  return 1
}

read_state_value() {
  sed -n "s/^${2}=//p" "$1" 2>/dev/null | head -n 1
}

write_transaction() {
  tmp="$TXN_FILE.tmp.$$"
  {
    printf 'old_runtime_id=%s\n' "$old_runtime_id"
    printf 'old_sync_id=%s\n' "$old_sync_id"
    printf 'old_runtime_cid=%s\n' "$runtime_cid"
    printf 'old_sync_cid=%s\n' "$sync_cid"
    printf 'new_runtime_id=%s\n' "$new_runtime_id"
    printf 'new_sync_id=%s\n' "$new_sync_id"
    printf 'runtime_ref=%s\n' "$runtime_ref"
    printf 'sync_ref=%s\n' "$sync_ref"
    printf 'candidate_commit=%s\n' "$candidate_commit"
    printf 'config_sha=%s\n' "$config_sha"
  } > "$tmp" 2>/dev/null || return 1
  mv "$tmp" "$TXN_FILE" 2>/dev/null || { rm -f "$tmp"; return 1; }
}

clear_transaction() {
  rm -f "$TXN_FILE" 2>/dev/null || true
}

write_last_known_good() {
  tmp="$UPDATER_STATE_DIR/last-known-good.tmp.$$"
  {
    printf 'runtime_id=%s\n' "$1"
    printf 'sync_id=%s\n' "$2"
    printf 'runtime_ref=%s\n' "$3"
    printf 'sync_ref=%s\n' "$4"
    printf 'candidate_commit=%s\n' "${5:-}"
    printf 'config_sha=%s\n' "${6:-}"
  } > "$tmp" 2>/dev/null && mv "$tmp" "$UPDATER_STATE_DIR/last-known-good" 2>/dev/null || {
    rm -f "$tmp" 2>/dev/null || true
    return 1
  }
}

recover_pending_transaction() {
  [ -f "$TXN_FILE" ] || return 0
  t_old_runtime_id="$(read_state_value "$TXN_FILE" old_runtime_id)"
  t_old_sync_id="$(read_state_value "$TXN_FILE" old_sync_id)"
  t_old_sync_cid="$(read_state_value "$TXN_FILE" old_sync_cid)"
  t_new_runtime_id="$(read_state_value "$TXN_FILE" new_runtime_id)"
  t_new_sync_id="$(read_state_value "$TXN_FILE" new_sync_id)"
  t_runtime_ref="$(read_state_value "$TXN_FILE" runtime_ref)"
  t_sync_ref="$(read_state_value "$TXN_FILE" sync_ref)"
  t_candidate_commit="$(read_state_value "$TXN_FILE" candidate_commit)"
  t_config_sha="$(read_state_value "$TXN_FILE" config_sha)"
  if [ -z "$t_old_runtime_id" ] || [ -z "$t_old_sync_id" ] || [ -z "$t_new_runtime_id" ] \
     || [ -z "$t_new_sync_id" ] || [ -z "$t_runtime_ref" ] || [ -z "$t_sync_ref" ] \
     || [ -z "$t_candidate_commit" ] || [ -z "$t_config_sha" ]; then
    log "pending transaction record is incomplete; moving it aside"
    mv "$TXN_FILE" "$TXN_FILE.incomplete" 2>/dev/null || rm -f "$TXN_FILE" 2>/dev/null || true
    return 0
  fi
  current_runtime_id="$(image_id official-cpa-runtime || true)"
  current_sync_id="$(image_id cpa2sub2api-config-sync || true)"
  current_sync_cid="$(container_id cpa2sub2api-config-sync || true)"
  recovery_epoch="$(date +%s)"
  log "pending promotion found: old=$(printf '%s' "$t_old_runtime_id" | cut -c1-12)/$(printf '%s' "$t_old_sync_id" | cut -c1-12) new=$(printf '%s' "$t_new_runtime_id" | cut -c1-12)/$(printf '%s' "$t_new_sync_id" | cut -c1-12)"
  if [ "$current_runtime_id" = "$t_new_runtime_id" ] && [ "$current_sync_id" = "$t_new_sync_id" ]; then
    if [ -n "$t_old_sync_cid" ] && [ "$current_sync_cid" != "$t_old_sync_cid" ]; then
      wait_result=0
      wait_ready "$recovery_epoch" "$t_config_sha" || wait_result=$?
      if [ "$wait_result" -eq 0 ] && runtime_check "$t_candidate_commit"; then
        log "pending promotion verified healthy; keeping the new release"
        clear_transaction
        write_last_known_good "$t_new_runtime_id" "$t_new_sync_id" "$t_runtime_ref" "$t_sync_ref" "$t_candidate_commit" "$t_config_sha" || true
        return 0
      fi
    fi
    log "pending promotion did not verify; rolling back to the recorded previous images"
    if rollback "$t_old_runtime_id" "$t_old_sync_id" "$t_runtime_ref" "$t_sync_ref"; then
      clear_transaction
      write_last_known_good "$t_old_runtime_id" "$t_old_sync_id" "$t_runtime_ref" "$t_sync_ref" "" "" || true
      log "pending promotion rolled back and verified"
      return 0
    fi
    log "pending promotion rollback could not be verified; keeping the record for the next cycle"
    return 1
  fi
  if [ "$current_runtime_id" = "$t_old_runtime_id" ] && [ "$current_sync_id" = "$t_old_sync_id" ]; then
    # If the updater died between moving the official tags and `compose up`,
    # the containers are still old but the tags may point at the unverified
    # candidate.  Restore the old refs before clearing the transaction.
    docker tag "$t_old_runtime_id" "$t_runtime_ref" >/dev/null 2>&1 || true
    docker tag "$t_old_sync_id" "$t_sync_ref" >/dev/null 2>&1 || true
    deadline=$(( $(date +%s) + ROLLBACK_TIMEOUT ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
      if runtime_check ready && config_sync_ready; then
        log "pending promotion was already rolled back; previous release is ready"
        clear_transaction
        write_last_known_good "$t_old_runtime_id" "$t_old_sync_id" "$t_runtime_ref" "$t_sync_ref" "" "" || true
        return 0
      fi
      sleep 5
    done
    log "previous release is not ready after the pending transaction; refreshing it"
    if rollback "$t_old_runtime_id" "$t_old_sync_id" "$t_runtime_ref" "$t_sync_ref"; then
      clear_transaction
      write_last_known_good "$t_old_runtime_id" "$t_old_sync_id" "$t_runtime_ref" "$t_sync_ref" "" "" || true
      log "previous release recovered"
      return 0
    fi
    return 1
  fi
  log "pending transaction state is neither old nor new; rolling back to the recorded previous images"
  if rollback "$t_old_runtime_id" "$t_old_sync_id" "$t_runtime_ref" "$t_sync_ref"; then
    clear_transaction
    write_last_known_good "$t_old_runtime_id" "$t_old_sync_id" "$t_runtime_ref" "$t_sync_ref" "" "" || true
    log "pending transaction rolled back and verified"
    return 0
  fi
  return 1
}

while :; do
  log "checking remote latest for: $SERVICES"
  check_foreign_stacks

  if ! ensure_services_running; then
    if [ "$AUTO_HEAL_SERVICES" = "1" ]; then
      sleep "$BUSY_RETRY_INTERVAL"
    else
      sleep "$INTERVAL"
    fi
    continue
  fi

  if [ -f "$TXN_FILE" ]; then
    if recover_pending_transaction; then
      sleep "$INTERVAL"
    else
      log "pending transaction could not be resolved; retrying after ${BUSY_RETRY_INTERVAL}s"
      sleep "$BUSY_RETRY_INTERVAL"
    fi
    continue
  fi

  runtime_cid="$(container_id official-cpa-runtime)"
  sync_cid="$(container_id cpa2sub2api-config-sync)"
  if [ -z "$runtime_cid" ] || [ -z "$sync_cid" ]; then
    log "runtime/config-sync are not running; skipping this cycle"
    sleep "$BUSY_RETRY_INTERVAL"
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

  # Pull explicitly even when the host compose uses pull_policy: missing so a
  # normal `docker compose up -d` cannot bypass candidate preflight/rollback.
  if ! compose pull --policy always official-cpa-runtime cpa2sub2api-config-sync; then
    log "pull failed; keeping the current containers"
    restore_refs || log "WARNING: could not restore the previous image tags after a partial pull"
    sleep "$INTERVAL"
    continue
  fi

  new_runtime_id="$(docker image inspect -f '{{.Id}}' "$runtime_ref" 2>/dev/null || true)"
  new_sync_id="$(docker image inspect -f '{{.Id}}' "$sync_ref" 2>/dev/null || true)"
  # Put the running image IDs back on the official tags immediately.  The
  # candidates stay addressable by image ID; an operator's plain
  # `docker compose up -d` must never recreate the live pair from a candidate
  # that has not passed preflight.  Only the short window before promotion
  # moves the official tags, and rollback restores them on every failure.
  if ! restore_refs; then
    log "WARNING: could not restore previous image tags after pull; skipping this cycle"
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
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
    discard_candidates
    sleep "$INTERVAL"
    continue
  fi
  log "candidate revisions: runtime=${old_runtime_revision:-?}->${new_runtime_revision:-?}, config-sync=${old_sync_revision:-?}->${new_sync_revision:-?}"

  log "candidate images pulled; running config-sync release preflight"
  if ! candidate_pair; then
    log "candidate revisions, source labels or binary commits do not agree; keeping the current containers"
    discard_candidates
    sleep "$INTERVAL"
    continue
  fi
  if ! runtime_check idle || config_sync_busy; then
    log "runtime busy or config-sync syncing; keeping the current containers and retrying shortly"
    discard_candidates
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
  if ! prepare_preflight_tag; then
    log "could not prepare the isolated candidate config-sync image; keeping the current containers"
    discard_candidates
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
  preflight_sha="$(sha256sum /deploy/config.yaml | awk '{print $1}')"
  # The preflight is read-only with respect to the live release.  This service
  # shares the production state volume, so without an isolated state directory
  # a candidate image's build would overwrite STAGED/CURRENT while config-sync
  # is activating the live generation.
  if ! CPA2SUB2API_CONFIG_SYNC_IMAGE="$PREFLIGHT_SYNC_TAG" timeout "$PREFLIGHT_TIMEOUT" docker compose --profile official-cpa \
      -f /deploy/docker-compose.yml run --rm --no-deps --pull never \
      -e CPA_SOURCE_REF="$candidate_commit" -e CPA2SUB2API_ALLOW_SOURCE_PIN=1 \
      -e CPA2SUB2API_OFFICIAL_RUNTIME_STATE=/tmp/cpa2sub2api-preflight-official-state \
      --entrypoint python cpa2sub2api-config-sync \
      /app/build_sub2api_release.py --direct \
      --config /app/config.yaml --output /tmp/preflight-release.json; then
    log "preflight failed; current containers remain untouched"
    discard_candidates
    sleep "$INTERVAL"
    continue
  fi

  config_sha="$(sha256sum /deploy/config.yaml | awk '{print $1}')"
  if ! runtime_check idle || config_sync_busy || [ "$preflight_sha" != "$config_sha" ]; then
    log "runtime busy, config-sync syncing or config changed during preflight; retrying shortly"
    discard_candidates
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
  # From here the candidate pair owns the official tags.  Every failure path
  # either restores the old IDs or enters rollback.
  if ! activate_candidate_refs; then
    log "could not tag candidate images for promotion; restoring the previous tags"
    restore_refs || true
    discard_candidates
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
  if ! candidate_still_current; then
    log "preflight inputs changed before promotion; restoring the previous tags"
    restore_refs || true
    discard_candidates
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
  if ! write_transaction; then
    log "WARNING: could not persist the promotion transaction; crash recovery is unavailable for this attempt"
  fi
  log "preflight passed; promoting candidate images"
  if ! compose up -d --no-deps --pull never official-cpa-runtime cpa2sub2api-config-sync; then
    log "compose up failed; rolling back"
    rollback_and_pause "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref"
    continue
  fi
  promote_epoch="$(date +%s)"

  wait_result=0
  wait_ready "$promote_epoch" "$config_sha" || wait_result=$?
  if [ "$wait_result" -ne 0 ]; then
    if [ "$wait_result" -eq 2 ]; then
      log "candidate config-sync reported a failed status; rolling back"
    else
      log "new release did not become ready in ${PROMOTE_TIMEOUT}s; rolling back"
    fi
    rollback_and_pause "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref"
    continue
  fi

  runtime_health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$(container_id official-cpa-runtime)" 2>/dev/null || true)"
  if [ "$runtime_health" != "healthy" ] && [ "$runtime_health" != "running" ]; then
    log "runtime Docker health is '$runtime_health' while internal /health is ready; continuing to the authoritative commit check"
  fi

  if [ "$(image_id official-cpa-runtime)" != "$new_runtime_id" ] ||
     [ "$(image_id cpa2sub2api-config-sync)" != "$new_sync_id" ] || ! runtime_check "$candidate_commit"; then
    log "running images or runtime commit do not match the preflight; rolling back"
    rollback_and_pause "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref"
    continue
  fi
  log "promoted latest successfully; release ready for $config_sha"
  clear_transaction
  write_last_known_good "$new_runtime_id" "$new_sync_id" "$runtime_ref" "$sync_ref" "$candidate_commit" "$config_sha" || true
  cleanup_preflight_tag
  sleep "$INTERVAL"
done
