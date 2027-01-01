#!/bin/sh
# Follow remote :latest for the two CPA release-unit images, but never replace
# a running release with an image that cannot build the current config.
set -u

cd /deploy || exit 1
compose() {
  docker compose --profile official-cpa -f /deploy/docker-compose.yml "$@"
}
timed_compose() {
  timeout 12 docker compose --profile official-cpa -f /deploy/docker-compose.yml "$@"
}
SERVICES="official-cpa-runtime cpa2sub2api-config-sync"
INTERVAL="${UPDATE_INTERVAL:-3600}"
PREFLIGHT_TIMEOUT="${PREFLIGHT_TIMEOUT:-300}"
PROMOTE_TIMEOUT="${PROMOTE_TIMEOUT:-1800}"
BUSY_RETRY_INTERVAL="${BUSY_RETRY_INTERVAL:-120}"
CUTOVER_DRAIN_TIMEOUT="${CPA_CUTOVER_DRAIN_TIMEOUT:-300}"
CUTOVER_IDLE_WAIT="${CPA_CUTOVER_IDLE_WAIT:-}"
# Keep rollback's bounded drain independent from normal promotion's observation
# window. The observability period takes no lease and does not pause traffic;
# a longer default covers bursts of overlapping long-lived streams, while an
# explicit CPA_CUTOVER_IDLE_WAIT still overrides it for operator diagnostics.
CUTOVER_IDLE_DEFAULT=1800
ROLLBACK_TIMEOUT="${ROLLBACK_TIMEOUT:-180}"
FAILURE_GRACE="${FAILURE_GRACE:-300}"
AUTO_HEAL_SERVICES="${CPA_AUTO_HEAL_SERVICES:-1}"
PREFLIGHT_SYNC_TAG="cpa2sub2api-updater-preflight:sync"
UPDATER_STATE_DIR="${CPA_UPDATER_STATE_DIR:-/var/lib/cpa-updater}"
TXN_FILE="$UPDATER_STATE_DIR/pending-promotion"
ADMISSION_DIR="${CPA2SUB2API_CUTOVER_STATE_DIR:-}"
# Two Sub2API targets can each take several minutes for 193+ account updates.
# A 600s promotion window is too close to the real sync duration. Keep the
# operator-configurable value but never let it fall below this safety floor.
case "$PROMOTE_TIMEOUT" in
  ''|*[!0-9]*) PROMOTE_TIMEOUT=1800 ;;
  *) if [ "$PROMOTE_TIMEOUT" -lt 1800 ]; then PROMOTE_TIMEOUT=1800; fi ;;
esac
case "$BUSY_RETRY_INTERVAL" in ''|*[!0-9]*|0) BUSY_RETRY_INTERVAL=120 ;; esac
case "$CUTOVER_DRAIN_TIMEOUT" in ''|*[!0-9]*|0) CUTOVER_DRAIN_TIMEOUT=300 ;; esac
case "$CUTOVER_IDLE_WAIT" in
  '') CUTOVER_IDLE_WAIT="$CUTOVER_IDLE_DEFAULT" ;;
  *[!0-9]*) CUTOVER_IDLE_WAIT="$CUTOVER_IDLE_DEFAULT" ;;
esac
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
  timed_compose exec -T cpa2sub2api-config-sync \
    sh -c 'cat "${CPA2SUB2API_OFFICIAL_RUNTIME_STATE_DIR:-/app/state}/config-sync-status.json" 2>/dev/null' 2>/dev/null
}

container_id() {
  compose ps -q "$1" 2>/dev/null | head -n 1
}

container_any_id() {
  any_cid="$(compose ps -a -q "$1" 2>/dev/null)" || return 1
  case "$any_cid" in *[!0-9a-f]*) return 1 ;; esac
  printf '%s
' "$any_cid"
}

operator_stop_state() {
  # Docker retains a bounded event history. Fail closed on a query failure,
  # distinguish its empty result from a recorded stop, and keep crash recovery.
  case "$2" in
    exited:0:false:*) return 1 ;;
    exited:*:false:*)
      started_at="${2#*:*:*:}"
      [ -n "$started_at" ] || return 2
      stop_events="$(timeout 5 docker events --since "$started_at" --until 0s \
        --filter "container=$1" --filter event=stop --format '{{.Action}}' 2>/dev/null)" || return 2
      [ -z "$stop_events" ] || return 1
      ;;
    exited:*:true:*) ;;
    *) return 2 ;;
  esac
  return 0
}

ensure_services_running() {
  missing=""
  for service in $SERVICES; do
    cid="$(container_any_id "$service")" || return 1
    if [ -n "$cid" ]; then
      running="$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null)" || return 1
      [ "$running" != true ] || continue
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
    cid="$(container_any_id "$service")" || return 1
    if [ -z "$cid" ]; then
      log "$service container is absent; leaving creation to compose so no unverified image is started"
      continue
    fi
    # A normal operator stop and a process crash both leave an exited container.
    # Respect recorded stop events and clean exits; OOM and abnormal exits still heal.
    stopped_state="$(docker inspect -f '{{.State.Status}}:{{.State.ExitCode}}:{{.State.OOMKilled}}:{{.State.StartedAt}}' "$cid" 2>/dev/null)" || return 1
    case "$stopped_state" in
      exited:*)
        operator_stop_state "$cid" "$stopped_state" || {
          log "$service has a clean/operator stop or unknown stop state; leaving it stopped"
          continue
        } ;;
      *) log "$service is not available for automatic start"; continue ;;
    esac
    [ "$(container_any_id "$service")" = "$cid" ] || return 1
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
    [ -n "$runtime_cid" ] && [ "$(container_id official-cpa-runtime)" = "$runtime_cid" ] &&
    [ -n "$sync_cid" ] && [ "$(container_id cpa2sub2api-config-sync)" = "$sync_cid" ] &&
    [ -n "$preflight_sha" ] && [ "$preflight_sha" = "$config_sha" ] &&
    [ "$(read_config_sha)" = "$preflight_sha" ]
}

read_config_sha() {
  config_digest="$(sha256sum /deploy/config.yaml 2>/dev/null)" || return 1
  config_digest="${config_digest%% *}"
  case "$config_digest" in ''|*[!0-9a-f]*) return 1 ;; esac
  [ "${#config_digest}" -eq 64 ] || return 1
  printf '%s\n' "$config_digest"
}

current_pair_unchanged() {
  [ -n "$runtime_cid" ] && [ "$(container_id official-cpa-runtime)" = "$runtime_cid" ] &&
    [ -n "$sync_cid" ] && [ "$(container_id cpa2sub2api-config-sync)" = "$sync_cid" ] &&
    [ "$(image_id official-cpa-runtime)" = "$old_runtime_id" ] &&
    [ "$(image_id cpa2sub2api-config-sync)" = "$old_sync_id" ] &&
    [ "$(docker image inspect -f '{{.Id}}' "$runtime_ref" 2>/dev/null)" = "$old_runtime_id" ] &&
    [ "$(docker image inspect -f '{{.Id}}' "$sync_ref" 2>/dev/null)" = "$old_sync_id" ] &&
    [ -n "$config_sha" ] && [ "$(read_config_sha)" = "$config_sha" ]
}

# Operators, registry tooling or a prior pull can move the official tags to
# some other image (including an older or already-resolved candidate) without
# recreating the running containers. The tag is not authority to replace a live
# pair; prove the containers, running image IDs and config are still the exact
# preflight inputs, then put the running image IDs back on the two official
# tags. This is tag repair only, never a recreate, and overwrites only the
# service references the updater already owns.
restore_running_tag_drift() {
  [ -n "$runtime_cid" ] && [ "$(container_id official-cpa-runtime)" = "$runtime_cid" ] || return 1
  [ -n "$sync_cid" ] && [ "$(container_id cpa2sub2api-config-sync)" = "$sync_cid" ] || return 1
  [ "$(image_id official-cpa-runtime)" = "$old_runtime_id" ] || return 1
  [ "$(image_id cpa2sub2api-config-sync)" = "$old_sync_id" ] || return 1
  [ -n "$config_sha" ] && [ "$(read_config_sha)" = "$config_sha" ] || return 1
  tag_repair_runtime="$(docker image inspect -f '{{.Id}}' "$runtime_ref" 2>/dev/null)" || return 1
  tag_repair_sync="$(docker image inspect -f '{{.Id}}' "$sync_ref" 2>/dev/null)" || return 1
  if [ "$tag_repair_runtime" = "$old_runtime_id" ] && [ "$tag_repair_sync" = "$old_sync_id" ]; then
    return 0
  fi
  docker tag "$old_runtime_id" "$runtime_ref" >/dev/null 2>&1 || return 1
  docker tag "$old_sync_id" "$sync_ref" >/dev/null 2>&1 || return 1
  tag_repair_runtime="$(docker image inspect -f '{{.Id}}' "$runtime_ref" 2>/dev/null)" || return 1
  tag_repair_sync="$(docker image inspect -f '{{.Id}}' "$sync_ref" 2>/dev/null)" || return 1
  [ "$tag_repair_runtime" = "$old_runtime_id" ] &&
    [ "$tag_repair_sync" = "$old_sync_id" ] || return 1
  log "official tags pointed away from the running images while the container pair stayed current; restored running IDs before promotion gate"
}

pull_candidate() {
  # Pull by digest so an interrupted pull or an operator's compose up during
  # preflight cannot use a candidate through the live service tag.
  case "$1" in *@*) printf '%s\n' "$2"; return 0 ;; esac
  pull_ref="$1"
  case "${pull_ref##*/}" in *:*) pull_repo="${pull_ref%:*}" ;; *) pull_repo="$pull_ref" ;; esac
  # Parse the default listing's Digest line. The buildx bundled in the updater
  # image ignores .Manifest.Digest on imagetools inspect, while newer host
  # clients accept it; default output works in both environments.
  pull_digest="$(timeout "$PREFLIGHT_TIMEOUT" docker buildx imagetools inspect "$pull_ref" 2>/dev/null | sed -n 's/^Digest:[[:space:]]*//p' | head -n 1)" || return 1
  case "$pull_digest" in sha256:*) pull_hash="${pull_digest#sha256:}" ;; *) return 1 ;; esac
  case "$pull_hash" in *[!0-9a-f]*) return 1 ;; esac
  [ "${#pull_hash}" -eq 64 ] || return 1
  pull_platform="$(docker image inspect --format '{{.Os}}/{{.Architecture}}{{if .Variant}}/{{.Variant}}{{end}}' "$2" 2>/dev/null)" || return 1
  case "$pull_platform" in linux/*) ;; *) return 1 ;; esac
  pull_pin="$pull_repo@$pull_digest"
  timeout "$PREFLIGHT_TIMEOUT" docker pull --platform "$pull_platform" "$pull_pin" >&2 || return 1
  docker image inspect -f '{{.Id}}' "$pull_pin" 2>/dev/null
}

restore_refs() {
  # Put the running image IDs back on the official tags immediately.  The
  # candidates stay addressable by image ID; an operator's plain
  # `docker compose up -d` must never recreate the live pair from a candidate
  # that has not passed preflight.  Only the short window before promotion
  # moves the official tags, and rollback restores them on every failure.
  [ -n "${old_runtime_id:-}" ] && [ -n "${runtime_ref:-}" ] || return 1
  [ -n "${old_sync_id:-}" ] && [ -n "${sync_ref:-}" ] || return 1
  for pair in runtime sync; do
    case "$pair" in
      runtime) restore_ref="$runtime_ref"; restore_old="$old_runtime_id"; restore_new="$new_runtime_id" ;;
      sync) restore_ref="$sync_ref"; restore_old="$old_sync_id"; restore_new="$new_sync_id" ;;
    esac
    restore_live="$(docker image inspect -f '{{.Id}}' "$restore_ref" 2>/dev/null)" || return 1
    case "$restore_live" in
      "$restore_old") ;;
      "$restore_new") docker tag "$restore_old" "$restore_ref" >/dev/null 2>&1 || return 1 ;;
      *) return 1 ;;
    esac
  done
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
    if ok and len(sys.argv) > 2 and sys.argv[2]:
        expected_source = sys.argv[2]
        ok = (h.get("source_sha256") == expected_source and
              (h.get("consumer") or {}).get("source_sha256", expected_source) == expected_source)
raise SystemExit(0 if ok else 1)
' "$1" "${2:-}" >/dev/null 2>&1
}

config_sync_busy() {
  # Once we hold exclusive release admission, config-sync cannot enter a new
  # build/activation window (and any in-flight one already released its shared
  # lease). A status file that aged during drain must not look like live work.
  if [ "${ADMISSION_HELD:-0}" = "1" ]; then
    return 1
  fi
  # Confirm idle with the writer's JSON, without exposing its diagnostics.
  if timed_compose exec -T cpa2sub2api-config-sync python -c '
import json, math, os, pathlib, time
try:
    base = pathlib.Path(os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_STATE_DIR", "/app/state"))
    raw = json.loads((base / "config-sync-status.json").read_bytes())
    updated = raw.get("updated")
    idle = (raw.get("status") in ("ready", "waiting", "settings_failed", "invalid", "build_failed", "sync_failed")
            and type(updated) in (int, float)
            and math.isfinite(updated) and -2 <= time.time() - updated < 120)
except (OSError, ValueError, AttributeError, OverflowError):
    idle = False
raise SystemExit(0 if idle else 1)
' >/dev/null 2>&1; then
    return 1
  fi
  return 0
}

admission_identity() {
  case "$1" in
    official-cpa-runtime)
      timeout 12 docker exec "$2" python -c '
import os, pathlib
from official_cpa_runtime import CUTOVER_LOCK_PROTOCOL
base = pathlib.Path(os.environ["CPA2SUB2API_CUTOVER_STATE_DIR"])
admission = base / "release-admission.lock"
drain = base / "release-drain.lock"
for path in (admission, drain):
    if path.is_symlink() or not path.is_file():
        raise SystemExit(1)
a = admission.stat()
d = drain.stat()
print(f"{CUTOVER_LOCK_PROTOCOL}:{a.st_dev}:{a.st_ino}:{d.st_dev}:{d.st_ino}")
' 2>/dev/null ;;
    cpa2sub2api-config-sync)
      timeout 12 docker exec "$2" sh -c '
set -eu
command -v flock >/dev/null
a="$CPA2SUB2API_CUTOVER_STATE_DIR/release-admission.lock"
d="$CPA2SUB2API_CUTOVER_STATE_DIR/release-drain.lock"
[ -f "$a" ] && [ ! -L "$a" ] && [ -f "$d" ] && [ ! -L "$d" ]
[ "$(/app/config-sync.sh --cutover-lock-protocol)" = 2 ]
astat="$(stat -c "%d:%i" "$a")"
dstat="$(stat -c "%d:%i" "$d")"
printf "2:%s:%s\n" "$astat" "$dstat"
' 2>/dev/null ;;
    *) return 1 ;;
  esac
}

take_release_admission() {
  admission_mode="${1:-drain}"
  if [ -z "$ADMISSION_DIR" ] || [ ! -d "$ADMISSION_DIR" ] || ! command -v flock >/dev/null; then
    log "release admission is not mounted; keeping the service pair until a drained migration"
    return 1
  fi
  admission_file="$ADMISSION_DIR/release-admission.lock"
  if [ -L "$admission_file" ] || [ ! -f "$admission_file" ] || [ ! -r "$admission_file" ]; then
    log "cannot open release admission file; keeping the service pair"
    return 1
  fi
  drain_file="$ADMISSION_DIR/release-drain.lock"
  if [ -L "$drain_file" ] || [ ! -f "$drain_file" ] || [ ! -r "$drain_file" ]; then
    log "cannot open release drain file; keeping the service pair"
    return 1
  fi
  admission_stamp="$(stat -c '2:%d:%i' "$admission_file")" || return 1
  drain_stamp="$(stat -c '%d:%i' "$drain_file")" || return 1
  admission_identity_expected="$admission_stamp:$drain_stamp"
  exec 8<"$admission_file"
  if ! flock -xn 8; then
    # A failed normal-promotion probe has taken no lock and announces no
    # drain. Return before the protocol identity checks, which only guard an
    # actual drain announcement, so the caller can retry at a useful rate.
    if [ "$admission_mode" = "probe" ]; then
      return 3
    fi
    # Only announce drain when every running participant can observe the
    # intent; protocol-1 peers would ignore it and could starve this wait.
    for admission_service in $SERVICES; do
      admission_cid="$(container_any_id "$admission_service")" || return 1
      [ -n "$admission_cid" ] || continue
      admission_running="$(docker inspect -f '{{.State.Running}}' "$admission_cid" 2>/dev/null)" || return 1
      case "$admission_running" in
        true)
          if [ "$(admission_identity "$admission_service" "$admission_cid")" != "$admission_identity_expected" ]; then
            log "$admission_service lacks protocol-2 drain support or shared mount; keeping the service pair"
            return 1
          fi ;;
        false) ;;
        *) return 1 ;;
      esac
    done
    # Normal promotion waits for an idle runtime before asking for admission.
    # If a new request wins the race, give the service back immediately instead
    # of announcing a drain and holding new work behind this lock.
    if [ "$admission_mode" = "nowait" ]; then
      log "release admission is busy; deferring promotion without announcing drain"
      return 1
    fi
    exec 7<"$drain_file"
    if ! flock -xn 7; then
      log "another release operation holds drain intent; retrying after it drains"
      return 1
    fi
    log "draining active work for up to ${CUTOVER_DRAIN_TIMEOUT}s before release admission"
    if ! flock -xw "$CUTOVER_DRAIN_TIMEOUT" 8; then
      log "active requests or config-sync did not drain within ${CUTOVER_DRAIN_TIMEOUT}s; releasing drain intent"
      return 1
    fi
  fi
  # Rollback may recover a stopped or partially recreated pair. Only a
  # running participant can enter the critical section while we hold it.
  for admission_service in $SERVICES; do
    admission_cid="$(container_any_id "$admission_service")" || return 1
    [ -n "$admission_cid" ] || continue
    admission_running="$(docker inspect -f '{{.State.Running}}' "$admission_cid" 2>/dev/null)" || return 1
    case "$admission_running" in
      true)
        if [ "$(admission_identity "$admission_service" "$admission_cid")" != "$admission_identity_expected" ]; then
          log "$admission_service lacks protocol-2 release admission support or mount; keeping the service pair"
          return 1
        fi ;;
      false) ;;
      *) return 1 ;;
    esac
  done
  ADMISSION_HELD=1
}

# Kept as the read-only observer used by earlier revisions and tests. Normal
# promotion now uses wait_for_idle_admission: the kernel's non-blocking
# exclusive grant is the atomic idle witness, so a separate health probe does
# not have to race a new request for the shared lease.
# Observe a natural idle window without taking the admission lock. The runtime
# keeps admitting normal traffic while this waits. Only the final nowait lock
# attempt can make new requests retryable for the short image-switch window.
wait_for_runtime_idle() {
  if runtime_check idle; then
    return 0
  fi
  log "runtime has active requests; waiting up to ${CUTOVER_IDLE_WAIT}s for an idle window without announcing drain"
  idle_deadline=$(( $(date +%s) + CUTOVER_IDLE_WAIT ))
  while [ "$(date +%s)" -lt "$idle_deadline" ]; do
    sleep 1
    if runtime_check idle; then
      return 0
    fi
  done
  return 1
}

# Repeatedly ask for non-blocking admission until the lock itself confirms that
# no request or config-sync writer is active. Failed probes take no lease and
# announce no drain, so ordinary traffic continues. Once the exclusive lease is
# held, keep a final health readback under that same lease; if it is not idle,
# release immediately and keep trying. On success fd 8 remains the held lease
# and ADMISSION_HELD=1, matching take_release_admission's contract.
wait_for_idle_admission() {
  idle_deadline=$(( $(date +%s) + CUTOVER_IDLE_WAIT ))
  idle_attempted=0
  admission_probe_attempts=0
  admission_probe_busy=0
  admission_probe_released=0
  log "waiting up to ${CUTOVER_IDLE_WAIT}s for an idle release admission window without announcing drain"
  while [ "$idle_attempted" -eq 0 ] || [ "$(date +%s)" -le "$idle_deadline" ]; do
    idle_attempted=1
    admission_probe_attempts=$((admission_probe_attempts + 1))
    if take_release_admission probe; then
      if runtime_check idle; then
        log "idle release admission acquired after ${admission_probe_attempts} non-blocking probe(s)"
        return 0
      fi
      # The kernel admitted us while no shared lease existed, but the health
      # count disagreed. Give the lease straight back and keep looking; an
      # active runtime must never be replaced under this lease.
      admission_probe_released=$((admission_probe_released + 1))
      exec 8<&- || true
      ADMISSION_HELD=0
    else
      probe_status=$?
      if [ "$probe_status" -ne 3 ]; then
        return 2
      fi
      admission_probe_busy=$((admission_probe_busy + 1))
    fi
    if [ "$(date +%s)" -ge "$idle_deadline" ]; then
      log "idle admission observation ended after ${admission_probe_attempts} non-blocking probe(s): ${admission_probe_busy} busy, ${admission_probe_released} released after non-idle readback"
      return 1
    fi
    sleep 0.01
  done
  return 1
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
          if printf '%s' "$raw" | grep -Fq "\"sha\": \"$config_sha\"" \
             || { [ "$current_status" = settings_failed ] && printf '%s' "$raw" | grep -Fq '"sha": ""'; }; then
            [ -n "$failed_since" ] || failed_since="$(date +%s)"
            if [ $(( $(date +%s) - failed_since )) -ge "$FAILURE_GRACE" ]; then
              return 2
            fi
          else
            failed_since=""
          fi
          ;;
        *) failed_since="" ;;
      esac
    else
      failed_since=""
    fi
    sleep 5
  done
  return 1
}

# A restart can reuse the container ID and image. Recheck StartedAt at commit.
sync_instance() {
  proof_cid="$(container_id cpa2sub2api-config-sync)" || return 1
  [ -n "$proof_cid" ] || return 1
  proof_start="$(docker inspect -f '{{.State.Running}}|{{.State.StartedAt}}' "$proof_cid" 2>/dev/null)" || return 1
  case "$proof_start" in true\|?*) printf '%s|%s\n' "$proof_cid" "${proof_start#true|}" ;; *) return 1 ;; esac
}

readiness_epoch() {
  now="$(date +%s)" || return 1
  case "$now" in ''|*[!0-9]*) return 1 ;; esac
  printf '%s\n' "$((now + 1))"
}

# Only touch a recorded image (including a partially recreated service). An
# empty successful ps is distinct from a Docker error or a stopped container.
transaction_owner() {
  owner_state=absent
  owner_cid="$(container_any_id "$1")" || return 1
  if [ -n "$owner_cid" ]; then
    owner_image="$(docker inspect -f '{{.Image}}' "$owner_cid" 2>/dev/null)" || return 1
    [ "$owner_image" = "$2" ] || [ "$owner_image" = "$3" ] || return 1
    [ "$(docker inspect -f '{{.Config.Image}}' "$owner_cid" 2>/dev/null)" = "$4" ] || return 1
    owner_state="$(docker inspect -f '{{.State.Status}}:{{.State.ExitCode}}:{{.State.OOMKilled}}:{{.State.StartedAt}}' "$owner_cid" 2>/dev/null)" || return 1
    case "$owner_state" in
      running:*) ;;
      exited:*)
        [ "${AUTO_HEAL_SERVICES:-1}" = 1 ] && operator_stop_state "$owner_cid" "$owner_state" || return 1 ;;
      created:*) [ "${AUTO_HEAL_SERVICES:-1}" = 1 ] || return 1 ;;
      *) return 1 ;;
    esac
  else
    [ "${AUTO_HEAL_SERVICES:-1}" = 1 ] || return 1
  fi
  owner_tag="$(docker image inspect -f '{{.Id}}' "$4" 2>/dev/null)" || return 1
  [ "$owner_tag" = "$2" ] || [ "$owner_tag" = "$3" ]
}

rollback_window() {
  transaction_owner official-cpa-runtime "$1" "$new_runtime_id" "$3" || return 1
  runtime_owner="$owner_cid"
  runtime_state="${owner_state%%:*}"
  transaction_owner cpa2sub2api-config-sync "$2" "$new_sync_id" "$4" || return 1
  sync_owner="$owner_cid"
  sync_state="${owner_state%%:*}"
  if [ -n "$sync_owner" ] && [ "$sync_state" = running ]; then
    [ "$(container_id cpa2sub2api-config-sync)" = "$sync_owner" ] || return 1
    [ -n "$(status_file)" ] || return 1
    config_sync_busy && return 1
  fi
  if [ -n "$runtime_owner" ] && [ "$runtime_state" = running ]; then
    [ "$(container_id official-cpa-runtime)" = "$runtime_owner" ] && runtime_check idle || return 1
  fi
  checked_runtime="$(container_any_id official-cpa-runtime)" || return 1
  checked_sync="$(container_any_id cpa2sub2api-config-sync)" || return 1
  [ "$checked_runtime" = "$runtime_owner" ] && [ "$checked_sync" = "$sync_owner" ]
}

# The updater image has no Python. Read only the mounted files inside config-sync
# and use the same parser and canonical digest as the running release.
release_matches() {
  [ -n "$2" ] && [ -n "$3" ] && [ "$(read_config_sha)" = "$3" ] || return 1
  [ -n "$ready_instance" ] || return 1
  case "$ready_instance" in *'|'?*) ready_started_at="${ready_instance#*|}" ;; *) return 1 ;; esac
  release_source="$(compose exec -T cpa2sub2api-config-sync python -c '
import hashlib, json, math, os, pathlib, sys, time
from datetime import datetime
import build_sub2api_release as release
import official_cpa_runtime as runtime
state = pathlib.Path(os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_STATE_DIR", "/app/state"))
config = pathlib.Path(os.environ.get("CONFIG_PATH", "/app/config.yaml"))
status = json.loads((state / "config-sync-status.json").read_bytes())
updated = status.get("updated")
raw = config.read_bytes()
if (status.get("status") != "ready" or status.get("sha") != sys.argv[2]
        or hashlib.sha256(raw).hexdigest() != sys.argv[2]
        or type(updated) not in (float, int) or not math.isfinite(updated)
        or not float(sys.argv[1]) < updated <= time.time() + 1):
    raise SystemExit(1)
try:
    started_at = datetime.fromisoformat(sys.argv[3].replace("Z", "+00:00")).timestamp()
except (ValueError, OverflowError):
    raise SystemExit(1)
if updated + 0.001 < started_at:
    raise SystemExit(1)
auto = os.environ.get("CPA2SUB2API_AUTO_SYNC") == "1"
if status.get("auto_sync", auto) is not auto or status.get("targets_synced", auto) is not auto:
    raise SystemExit(1)
canonical = runtime.digest(release._read_direct_cpa_document(str(config)))
# Old status files have no canonical field. Derive it from the mounted bytes
# and always require the runtime to prove the same digest and binary commit.
if status.get("source_sha256", canonical) != canonical or config.read_bytes() != raw:
    raise SystemExit(1)
print(canonical)
' "$1" "$3" "$ready_started_at" 2>/dev/null)" || return 1
  case "$release_source" in *[!0-9a-f]*) return 1 ;; esac
  [ "${#release_source}" -eq 64 ] && runtime_check "$2" "$release_source" &&
    [ "$(read_config_sha)" = "$3" ] &&
    [ -n "$ready_instance" ] && [ "$(sync_instance)" = "$ready_instance" ]
}

previous_proof() {
  previous_commit="$(candidate_binary_commit "$1")" || return 1
  [ -n "$previous_commit" ] && [ "$(candidate_binary_commit "$2")" = "$previous_commit" ] || return 1
  previous_sha="$(read_config_sha)" || previous_sha=""
  [ -n "$previous_sha" ]
}

rollback_and_pause() {
  if rollback "$@"; then
    clear_transaction
    write_last_known_good "$1" "$2" "$3" "$4" "" "" || true
    discard_candidates
    sleep "$INTERVAL"
  else
    log "rollback could not be verified; retrying after ${BUSY_RETRY_INTERVAL}s"
    sleep "$BUSY_RETRY_INTERVAL"
  fi
}

rollback() {
  old_runtime_id="$1"
  old_sync_id="$2"
  runtime_ref="$3"
  sync_ref="$4"
  # Image/config evidence is read-only. Service ownership and idleness are
  # rechecked only after recreate_previous acquires the shared drain protocol.
  if ! previous_proof "$1" "$2"; then
    log "rollback deferred: unavailable previous image proof"
    return 1
  fi
  recreate_previous "$@" || return 1
  # The previous config-sync can refresh the shared status while admission drains.
  # Take the readiness cutoff only after the previous containers are recreated.
  ready_instance="$(sync_instance)" || return 1
  rollback_epoch="$(readiness_epoch)" || return 1
  deadline=$(( $(date +%s) + ROLLBACK_TIMEOUT ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if [ "$(image_id official-cpa-runtime)" = "$old_runtime_id" ] \
       && [ "$(image_id cpa2sub2api-config-sync)" = "$old_sync_id" ] \
       && runtime_check ready && config_sync_ready "$rollback_epoch" \
       && release_matches "$rollback_epoch" "$previous_commit" "$previous_sha"; then
      log "rollback verified: previous runtime and config-sync are ready"
      return 0
    fi
    sleep 5
  done
  log "rollback did not reach ready within ${ROLLBACK_TIMEOUT}s; keeping the previous image IDs tagged"
  return 1
}

recreate_previous() (
  take_release_admission || return 1
  rollback_window "$@" || return 1
  [ "$(read_config_sha)" = "$previous_sha" ] || return 1
  log "rolling back to the previously running image IDs"
  docker tag "$old_runtime_id" "$runtime_ref" || return 1
  docker tag "$old_sync_id" "$sync_ref" || return 1
  rollback_window "$@" || return 1
  [ "$(docker image inspect -f '{{.Id}}' "$runtime_ref" 2>/dev/null)" = "$old_runtime_id" ] &&
    [ "$(docker image inspect -f '{{.Id}}' "$sync_ref" 2>/dev/null)" = "$old_sync_id" ] || return 1
  [ "$(read_config_sha)" = "$previous_sha" ] || return 1
  compose up -d --no-deps --pull never official-cpa-runtime cpa2sub2api-config-sync
)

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
  [ "$(read_state_value "$tmp" config_sha)" = "$config_sha" ] && [ -n "$config_sha" ] || return 1
  mv "$tmp" "$TXN_FILE" 2>/dev/null || { rm -f "$tmp"; return 1; }
  [ -f "$TXN_FILE" ] && [ "$(read_state_value "$TXN_FILE" candidate_commit)" = "$candidate_commit" ]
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

restore_previous_running_refs() (
  [ "$(image_id official-cpa-runtime)" = "$1" ] &&
    [ "$(image_id cpa2sub2api-config-sync)" = "$2" ] || return 1
  transaction_owner official-cpa-runtime "$1" "$new_runtime_id" "$3" || return 1
  runtime_owner="$owner_cid"
  transaction_owner cpa2sub2api-config-sync "$2" "$new_sync_id" "$4" || return 1
  sync_owner="$owner_cid"
  [ -n "$runtime_owner" ] && [ "$(container_id official-cpa-runtime)" = "$runtime_owner" ] &&
    [ -n "$sync_owner" ] && [ "$(container_id cpa2sub2api-config-sync)" = "$sync_owner" ] || return 1
  # A tag repair does not recreate either container. Use the atomic admission
  # window for actual starts or replacements, never to gate this repair on SSE.
  old_runtime_id="$1" old_sync_id="$2" runtime_ref="$3" sync_ref="$4" restore_refs
)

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
    log "pending transaction record is incomplete; keeping it for inspection"
    return 1
  fi
  current_runtime_id="$(image_id official-cpa-runtime || true)"
  current_sync_id="$(image_id cpa2sub2api-config-sync || true)"
  current_sync_cid="$(container_id cpa2sub2api-config-sync || true)"
  if { [ -n "$current_runtime_id" ] && [ "$current_runtime_id" != "$t_old_runtime_id" ] && [ "$current_runtime_id" != "$t_new_runtime_id" ]; } ||
     { [ -n "$current_sync_id" ] && [ "$current_sync_id" != "$t_old_sync_id" ] && [ "$current_sync_id" != "$t_new_sync_id" ]; }; then
    log "pending transaction does not own the running images; keeping the record without changing the release"
    return 1
  fi
  new_runtime_id="$t_new_runtime_id"
  new_sync_id="$t_new_sync_id"
  transaction_owner official-cpa-runtime "$t_old_runtime_id" "$t_new_runtime_id" "$t_runtime_ref" &&
    transaction_owner cpa2sub2api-config-sync "$t_old_sync_id" "$t_new_sync_id" "$t_sync_ref" || return 1
  log "pending promotion found: old=$(printf '%s' "$t_old_runtime_id" | cut -c1-12)/$(printf '%s' "$t_old_sync_id" | cut -c1-12) new=$(printf '%s' "$t_new_runtime_id" | cut -c1-12)/$(printf '%s' "$t_new_sync_id" | cut -c1-12)"
  if [ "$current_runtime_id" = "$t_new_runtime_id" ] && [ "$current_sync_id" = "$t_new_sync_id" ]; then
    # A runtime-only update can legitimately leave config-sync untouched.
    # Missing or conflicting identity is not evidence of a failed release.
    [ -n "$current_sync_cid" ] && [ "$current_sync_cid" = "$owner_cid" ] || return 1
    if [ "$t_old_sync_id" = "$t_new_sync_id" ] ||
       { [ -n "$t_old_sync_cid" ] && [ "$current_sync_cid" != "$t_old_sync_cid" ]; }; then
      ready_instance="$(sync_instance)" || return 1
      recovery_epoch="$(readiness_epoch)" || return 1
      wait_result=0
      wait_ready "$recovery_epoch" "$t_config_sha" || wait_result=$?
      if [ "$wait_result" -eq 0 ] && runtime_check "$t_candidate_commit" \
         && [ "$(image_id official-cpa-runtime)" = "$t_new_runtime_id" ] \
         && [ "$(image_id cpa2sub2api-config-sync)" = "$t_new_sync_id" ] \
         && [ "$(container_id cpa2sub2api-config-sync)" = "$current_sync_cid" ] \
         && release_matches "$recovery_epoch" "$t_candidate_commit" "$t_config_sha"; then
        log "pending promotion verified healthy; keeping the new release"
        clear_transaction
        write_last_known_good "$t_new_runtime_id" "$t_new_sync_id" "$t_runtime_ref" "$t_sync_ref" "$t_candidate_commit" "$t_config_sha" || true
        return 0
      fi
      [ "$(sync_instance)" = "$ready_instance" ] || return 1
    else
      log "pending promotion has inconsistent sync identity; keeping the transaction"
      return 1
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
    restore_previous_running_refs "$t_old_runtime_id" "$t_old_sync_id" "$t_runtime_ref" "$t_sync_ref" || return 1
    previous_proof "$t_old_runtime_id" "$t_old_sync_id" || return 1
    ready_instance="$(sync_instance)" || return 1
    recovery_epoch="$(readiness_epoch)" || return 1
    deadline=$(( $(date +%s) + ROLLBACK_TIMEOUT ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
      if runtime_check ready && config_sync_ready "$recovery_epoch" \
         && [ "$(image_id official-cpa-runtime)" = "$t_old_runtime_id" ] \
         && [ "$(image_id cpa2sub2api-config-sync)" = "$t_old_sync_id" ] \
         && release_matches "$recovery_epoch" "$previous_commit" "$previous_sha"; then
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

promote_candidate() (
  wait_for_idle_admission
  admission_wait_status=$?
  if [ "$admission_wait_status" -ne 0 ]; then
    if [ "$admission_wait_status" -eq 1 ]; then
      log "runtime remained active for ${CUTOVER_IDLE_WAIT}s; deferring promotion without interrupting new requests"
    fi
    return 1
  fi
  # Admission is already held here: the exclusive lock was granted only when
  # no shared request/config-sync lease existed, then checked against runtime
  # health. The existing post-lock activity and configuration checks below
  # still gate every promotion.
  if ! restore_running_tag_drift; then
    log "current release, activity or official tag ownership changed before promotion"
    return 1
  fi
  # Release the exclusive lease before wait_ready so the new sync service
  # can do its work. Subshell exit closes the descriptor on every path.
  if ! current_pair_unchanged || ! runtime_check idle || config_sync_busy; then
    log "current release, activity or configuration changed before promotion"
    return 1
  fi
  if ! write_transaction; then
    log "previous images changed or promotion transaction could not be verified; skipping promotion"
    return 1
  fi
  if ! activate_candidate_refs; then
    log "could not tag candidate images for promotion; restoring the previous tags"
    restore_refs || log "could not restore owned tags; keeping the promotion record"
    return 1
  fi
  if ! candidate_still_current; then
    log "preflight inputs changed before promotion; restoring the previous tags"
    restore_refs || log "could not restore owned tags; keeping the promotion record"
    return 1
  fi
  if config_sync_busy || ! runtime_check idle || ! candidate_still_current; then
    log "activity or ownership changed at promotion; preserving transaction for recheck"
    restore_previous_running_refs "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref" || true
    return 1
  fi
  log "preflight passed; promoting candidate images"
  compose up -d --no-deps --pull never official-cpa-runtime cpa2sub2api-config-sync || return 2
)

while :; do
  log "checking remote latest for: $SERVICES (release admission protocol 2)"
  check_foreign_stacks

  if [ -f "$TXN_FILE" ]; then
    if recover_pending_transaction; then
      sleep "$INTERVAL"
    else
      log "pending transaction could not be resolved; retrying after ${BUSY_RETRY_INTERVAL}s"
      sleep "$BUSY_RETRY_INTERVAL"
    fi
    continue
  fi

  if ! ensure_services_running; then
    if [ "$AUTO_HEAL_SERVICES" = "1" ]; then
      sleep "$BUSY_RETRY_INTERVAL"
    else
      sleep "$INTERVAL"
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
  # Candidates stay addressable by image ID without moving the official tags.
  if ! new_runtime_id="$(pull_candidate "$runtime_ref" "$old_runtime_id")" ||
     ! new_sync_id="$(pull_candidate "$sync_ref" "$old_sync_id")"; then
    log "digest pull failed; keeping the current containers and service tags"
    sleep "$INTERVAL"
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
  if ! prepare_preflight_tag; then
    log "could not prepare the isolated candidate config-sync image; keeping the current containers"
    discard_candidates
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
  preflight_sha="$(read_config_sha)" || preflight_sha=""
  # The preflight is read-only with respect to the live release.  This service
  # shares the production state volume, so without an isolated state directory
  # a candidate image's build would overwrite STAGED/CURRENT while config-sync
  # is activating the live generation. It may therefore run while requests are
  # in flight; only promotion announces drain intent and waits for shared leases.
  if ! CPA2SUB2API_CONFIG_SYNC_IMAGE="$PREFLIGHT_SYNC_TAG" timeout "$PREFLIGHT_TIMEOUT" docker compose --profile official-cpa \
      -f /deploy/docker-compose.yml run --rm --no-deps --pull never \
      -e CPA_SOURCE_REF="$candidate_commit" -e CPA2SUB2API_ALLOW_SOURCE_PIN=1 \
      -e CPA2SUB2API_OFFICIAL_RUNTIME_STATE=/tmp/cpa2sub2api-preflight-official-state \
      --entrypoint python cpa2sub2api-config-sync \
      /app/build_sub2api_release.py --direct --keep-forced-alias-plain \
      --config /app/config.yaml --output /tmp/preflight-release.json; then
    log "preflight failed; current containers remain untouched"
    discard_candidates
    sleep "$INTERVAL"
    continue
  fi

  config_sha="$(read_config_sha)" || config_sha=""
  if [ "$preflight_sha" != "$config_sha" ]; then
    log "config changed during preflight; retrying shortly"
    discard_candidates
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
  # From here the candidate pair owns the official tags.  Every failure path
  # either restores the old IDs or enters rollback.
  promotion_result=0
  promote_candidate || promotion_result=$?
  if [ "$promotion_result" -eq 2 ]; then
    log "compose up failed; rolling back"
    rollback_and_pause "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref"
    continue
  fi
  if [ "$promotion_result" -ne 0 ]; then
    [ -f "$TXN_FILE" ] || discard_candidates
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
  # The old config-sync can refresh the shared status while promotion drains.
  # Start the readiness window after the new containers have been created.
  ready_instance="$(sync_instance)" || {
    log "cannot verify running config-sync; preserving the transaction for recovery"
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  }
  promote_epoch="$(readiness_epoch)" || {
    log "could not establish a readiness cutoff after promotion; rolling back"
    rollback_and_pause "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref"
    continue
  }
  wait_result=0
  wait_ready "$promote_epoch" "$config_sha" || wait_result=$?
  if [ "$(sync_instance)" != "$ready_instance" ]; then
    log "config-sync changed during verification; preserving the transaction for recovery"
    sleep "$BUSY_RETRY_INTERVAL"
    continue
  fi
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
     [ "$(image_id cpa2sub2api-config-sync)" != "$new_sync_id" ] || ! runtime_check "$candidate_commit" ||
     ! release_matches "$promote_epoch" "$candidate_commit" "$config_sha"; then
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
