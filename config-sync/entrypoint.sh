#!/bin/sh
# Robust config watcher for the official cpa2sub2api image.
#
# It waits for a stable config.yaml, validates YAML, then rebuilds the release,
# syncs Sub2API model_mapping, and activates the staged runtime batch.
# It never replaces the one-shot release service and never rebuilds an image.
set -u

# Canonical upstream aliases.  Redirects from the old cpamp-hq/cpamp name
# hide repository moves and make builds non-deterministic.
export SUB2API_REPO="${SUB2API_REPO:-Wei-Shaw/sub2api}"
export CPA_REPO="${CPA_REPO:-router-for-me/CLIProxyAPI}"
export CPAMP_REPO="seakee/CPA-Manager-Plus"

CONFIG=${CONFIG_PATH:-/app/config.yaml}
STATE_DIR=${CPA2SUB2API_OFFICIAL_RUNTIME_STATE_DIR:-/app/state}
STATUS=${STATE_DIR}/config-sync-status.json
INTERVAL=${CONFIG_SYNC_INTERVAL:-10}
MAX_BACKOFF=${CONFIG_SYNC_MAX_BACKOFF:-300}
REGISTRY_STATUS=waiting
STABLE_SHA=""
LAST_SYNCED_SHA=""
BACKOFF=10

mkdir -p "$STATE_DIR" /app/out 2>/dev/null || true

log() { printf '%s [config-sync] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }

write_status() {
  status=$1
  sha=${2:-}
  error=${3:-}
  python - "$STATUS" "$status" "$sha" "$error" <<'PY' 2>/dev/null || true
import json, os, sys, time
path, status, sha, error = sys.argv[1:5]
data = {"status": status, "sha": sha, "updated": time.time()}
if error:
    data["last_error"] = error
try:
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(path + ".tmp", path)
except OSError:
    pass
PY
}

config_sha() {
  python - "$CONFIG" <<'PY' 2>/dev/null
import hashlib, pathlib, sys
try:
    print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())
except OSError:
    pass
PY
}

yaml_ok() {
  python - "$CONFIG" <<'PY' >/dev/null 2>&1
import pathlib, sys, yaml
yaml.safe_load(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
PY
}

write_status waiting "" ""
log "started; config=$CONFIG interval=${INTERVAL}s"

# Build a per-run settings file for multi-target Sub2API sync.  Both targets
# use environment variables so no secret is written into the image.
SETTINGS_FILE=${CPA2SUB2API_SETTINGS_PATH:-/app/state/settings.json}
python - "$SETTINGS_FILE" <<'PY' || true
import json, os, sys
path = sys.argv[1]
targets = []
if os.environ.get("SUB2API_ADMIN_KEY", "").strip():
    targets.append({"name": "TARGET-A", "base_url_env": "SUB2API_BASE_URL",
                    "admin_key_env": "SUB2API_ADMIN_KEY"})
if os.environ.get("SUB2API_SIFFCITY_ADMIN_KEY", "").strip():
    targets.append({"name": "TARGET-B",
                    "base_url_env": "SUB2API_SIFFCITY_BASE_URL",
                    "admin_key_env": "SUB2API_SIFFCITY_ADMIN_KEY"})
if targets:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {"sub2api_targets": targets}
    # Pin the release contract to the image's reviewed upstream commits.
    # Without this, a new upstream HEAD silently turns every request into
    # official_cpa_binary_commit_mismatch until the image is rebuilt.
    # Sub2API follows its own auto-updated version.  Do not pin its source
    # ref here: preflight_target_versions() resolves the deployed version and
    # verify_contract() fetches that exact source on every sync cycle.
    for key, env in (
        ("cpa_source_ref", "CPA_SOURCE_REF"),
        ("cpamp_source_ref", "CPAMP_SOURCE_REF"),
    ):
        value = os.environ.get(env, "").strip()
        if value:
            data[key] = value
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(path + ".tmp", path)
PY
export SETTINGS_PATH="$SETTINGS_FILE"

while :; do
  current=$(config_sha || true)
  sleep_for=$INTERVAL
  if [ -n "$current" ] && [ "$current" = "$STABLE_SHA" ] && [ "$current" != "$LAST_SYNCED_SHA" ]; then
    if ! yaml_ok; then
      write_status invalid "$current" "config YAML is not parseable"
      log "config is not valid YAML yet; retry"
      REGISTRY_STATUS=failed
      sleep_for=$BACKOFF
      BACKOFF=$((BACKOFF * 2)); [ "$BACKOFF" -gt "$MAX_BACKOFF" ] && BACKOFF=$MAX_BACKOFF
    else
      write_status syncing "$current" ""
      log "stable config detected $current"
      sync_ok=0
      if python /app/build_sub2api_release.py --direct \
        --keep-forced-alias-plain \
        --config "$CONFIG" \
        --output /app/out/generated-release.json; then
        sync_ok=1
        sync_error="Sub2API sync failed"
        # Activate the staged runtime BEFORE syncing Sub2API.  The old order
        # called require_ready() while the runtime had no CURRENT generation,
        # which returns 503 forever on a fresh state volume.
        if ! python /app/official_cpa_runtime.py --activate-staged; then
          sync_ok=0
          sync_error="staged runtime activation failed"
        fi
        if [ "$sync_ok" = 1 ] && { [ -n "${SUB2API_ADMIN_KEY:-}" ] || [ -n "${SUB2API_SIFFCITY_ADMIN_KEY:-}" ]; }; then
          # Wait for the activated generation to become ready.  Syncing while
          # the runtime is still rebuilding makes require_ready() abort.
          python - <<'PY' || sync_ok=0
import json, os, time, urllib.request
origin = os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN", "http://official-cpa-runtime:8381").rstrip("/")
deadline = time.time() + 90
while time.time() < deadline:
    try:
        with urllib.request.urlopen(origin + "/health", timeout=5) as response:
            health = json.loads(response.read(65536))
        if health.get("status") == "ready" and (health.get("consumer") or {}).get("pin_protocol") == 1:
            raise SystemExit(0)
    except Exception:
        pass
    time.sleep(2)
raise SystemExit(1)
PY
          if [ "$sync_ok" = 1 ]; then
            python /app/build_sub2api_release.py --direct --sync --yes \
              --all-targets --mirror-upstreams \
              --keep-forced-alias-plain \
              --config "$CONFIG" \
              --output /app/out/generated-release.json || sync_ok=0
          fi
        fi
        if [ "$sync_ok" = 1 ]; then
          LAST_SYNCED_SHA="$current"
          REGISTRY_STATUS=ready
          BACKOFF=10
          write_status ready "$current" ""
          log "release ready $current"
        else
          REGISTRY_STATUS=failed
          write_status sync_failed "$current" "$sync_error"
          log "$sync_error; will retry"
        fi
      else
        REGISTRY_STATUS=failed
        write_status build_failed "$current" "release build failed"
        log "release build failed; keep old release and retry"
      fi
      if [ "$sync_ok" != 1 ]; then
        sleep_for=$BACKOFF
        BACKOFF=$((BACKOFF * 2)); [ "$BACKOFF" -gt "$MAX_BACKOFF" ] && BACKOFF=$MAX_BACKOFF
      fi
    fi
  else
    # Heartbeat only successful/waiting states; never hide a failure.
    if [ "$REGISTRY_STATUS" = "ready" ]; then
      write_status ready "$LAST_SYNCED_SHA" ""
    elif [ "$REGISTRY_STATUS" = "waiting" ]; then
      write_status waiting "$current" ""
    fi
  fi
  STABLE_SHA="$current"
  sleep "$sleep_for"
done
