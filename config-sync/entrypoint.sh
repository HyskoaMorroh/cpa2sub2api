#!/bin/sh
# Robust config watcher for the official cpa2sub2api image.
#
# It waits for a stable config.yaml, validates YAML, then rebuilds the release,
# syncs Sub2API model_mapping, and activates the staged runtime batch.
# It never replaces the one-shot release service and never rebuilds an image.
set -u

if [ "${1:-}" = --cutover-lock-protocol ]; then
  command -v flock >/dev/null || exit 1
  printf '%s\n' 2
  exit 0
fi

# Canonical upstream aliases.  CPA-Manager-Plus source releases are consumed
# from cpamp-hq/cpamp; the ref is resolved dynamically as "latest".
export SUB2API_REPO="${SUB2API_REPO:-Wei-Shaw/sub2api}"
export CPA_REPO="${CPA_REPO:-router-for-me/CLIProxyAPI}"
export CPAMP_REPO="${CPAMP_REPO:-cpamp-hq/cpamp}"

CONFIG=${CONFIG_PATH:-/app/config.yaml}
STATE_DIR=${CPA2SUB2API_OFFICIAL_RUNTIME_STATE_DIR:-/app/state}
STATUS=${STATE_DIR}/config-sync-status.json
ADMISSION_DIR=${CPA2SUB2API_CUTOVER_STATE_DIR:-}
AUDIT=${STATE_DIR}/config-audit.json
RECEIPT=${CPA2SUB2API_RELEASE_RECEIPT:-/app/out/generated-release.receipt.json}
INTERVAL=${CONFIG_SYNC_INTERVAL:-10}
MAX_BACKOFF=${CONFIG_SYNC_MAX_BACKOFF:-300}
REGISTRY_STATUS=waiting
STABLE_SHA=""
LAST_SYNCED_SHA=""
BACKOFF=10
AUTO_SYNC=${CPA2SUB2API_AUTO_SYNC:-0}
EXPECTED_TARGETS=${CPA2SUB2API_EXPECTED_TARGETS:-}
export CPA2SUB2API_AUTO_SYNC="$AUTO_SYNC" CPA2SUB2API_EXPECTED_TARGETS="$EXPECTED_TARGETS"

mkdir -p "$STATE_DIR" /app/out 2>/dev/null || true

log() { printf '%s [config-sync] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }

write_status() {
  status=$1
  sha=${2:-}
  error=${3:-}
  python - "$STATUS" "$status" "$sha" "$error" "$AUDIT" "$RECEIPT" <<'PY' 2>/dev/null || true
import json, os, sys, time
path, status, sha, error, audit_path = sys.argv[1:6]
receipt_path = sys.argv[6] if len(sys.argv) > 6 else ""
tmp_path = path + ".tmp." + str(os.getpid())
data = {"status": status, "sha": sha, "updated": time.time(),
        "auto_sync": os.environ.get("CPA2SUB2API_AUTO_SYNC") == "1",
        "targets_synced": status == "ready" and os.environ.get("CPA2SUB2API_AUTO_SYNC") == "1"}
if error:
    data["last_error"] = error
# ready 只说明本轮构建/同步返回成功；附上该轮生成的 canonical source_sha256，
# 便于把状态与账号上的 extra.cpa2sub2api_official_runtime.source_sha256 对照。
# 仅当回执的 source_file_sha256 与当前原始配置 sha 相同才写入，避免沿用上一轮旧回执。
if status == "ready" and receipt_path and sha:
    try:
        with open(receipt_path, encoding="utf-8") as handle:
            receipt = json.load(handle)
        source_sha = receipt.get("source_sha256")
        if (isinstance(source_sha, str) and len(source_sha) == 64
                and all(ch in "0123456789abcdef" for ch in source_sha)
                and receipt.get("source_file_sha256") == sha):
            data["source_sha256"] = source_sha
    except (OSError, ValueError, AttributeError):
        pass
try:
    with open(audit_path, encoding="utf-8") as handle:
        data["audit"] = json.load(handle).get("summary")
except (OSError, ValueError, AttributeError):
    pass
try:
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(tmp_path, path)
except OSError:
    try:
        os.unlink(tmp_path)
    except OSError:
        pass
PY
}

HEARTBEAT_PID=""
start_heartbeat() {
  # Long target syncs used to leave status.updated at the initial value,
  # making the Docker healthcheck report unhealthy after 120s even though the
  # sync was still progressing. Refresh status while the blocking command runs.
  ( while :; do sleep 30; write_status syncing "$current" ""; done ) &
  HEARTBEAT_PID=$!
}
stop_heartbeat() {
  if [ -n "$HEARTBEAT_PID" ]; then
    kill "$HEARTBEAT_PID" 2>/dev/null || true
    wait "$HEARTBEAT_PID" 2>/dev/null || true
    HEARTBEAT_PID=""
  fi
}
trap stop_heartbeat EXIT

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

audit_config() {
  python /app/config_audit.py \
    --config "$CONFIG" \
    --output "$AUDIT" 2>&1 || {
      log "config audit failed; continuing without inactive-upstream report"
    }
}

if [ -z "$ADMISSION_DIR" ]; then
  write_status waiting "" ""
fi
log "started; config=$CONFIG interval=${INTERVAL}s"
if [ -d "$CONFIG" ]; then
  log "config path $CONFIG is a directory, not a file; if this is /app/config.yaml, the host ./config.yaml bind source is probably missing and Docker created a directory. Remove that host directory and upload the real config.yaml."
elif [ ! -f "$CONFIG" ]; then
  log "config file $CONFIG is missing; upload the host ./config.yaml and wait for the next poll."
fi

# Build a per-run settings file for multi-target Sub2API sync.  Both targets
# use environment variables so no secret is written into the image.
SETTINGS_FILE=${CPA2SUB2API_SETTINGS_PATH:-/app/state/settings.json}

write_settings() {
  python - "$SETTINGS_FILE" <<'PY'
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
enabled = os.environ["CPA2SUB2API_AUTO_SYNC"]
expected = os.environ["CPA2SUB2API_EXPECTED_TARGETS"]
if enabled not in ("0", "1"):
    raise SystemExit("invalid auto-sync setting")
if enabled == "1":
    if not targets or (expected and expected != str(len(targets))):
        raise SystemExit("incomplete active sync targets")
    origins = [os.environ.get(t["base_url_env"], "").strip().rstrip("/") for t in targets]
    if not all(origins) or len(set(origins)) != len(origins):
        raise SystemExit("missing or repeated sync destination")
if targets:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    data = {"sub2api_targets": targets}
    for key, env in (("cpa_source_ref", "CPA_SOURCE_REF"),
                     ("cpamp_source_ref", "CPAMP_SOURCE_REF")):
        value = os.environ.get(env, "").strip()
        if value:
            data[key] = value
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(path + ".tmp", path)
PY
}

# The runtime binary is immutable inside the image. Pin the release contract to
# the binary's actual commit on every iteration, not only after a mismatch: a
# config-only change must never regenerate against HEAD first. A newer runtime
# image updates the pin automatically; a transient health outage keeps the
# previous pin instead of falling back to HEAD.
probe_runtime_pin() {
  pin=$(python - <<'PY' 2>/dev/null || true
import json, os, urllib.error, urllib.request
origin = os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN", "http://official-cpa-runtime:8381").rstrip("/")
try:
    with urllib.request.urlopen(origin + "/health", timeout=8) as response:
        body = json.loads(response.read(65536))
except urllib.error.HTTPError as exc:
    try:
        body = json.loads(exc.read(65536))
    except Exception:
        body = {}
except Exception:
    body = {}
# Always describe generation against the runtime binary that is actually
# present. Waiting for a mismatch is too late: a config-only change would
# otherwise generate against HEAD first and expose a mismatch window.
commit = str(body.get("binary_commit")
             or (body.get("consumer") or {}).get("commit") or "").strip()
if len(commit) == 40 and all(ch in "0123456789abcdef" for ch in commit):
    print(commit)
PY
)
  if [ -n "$pin" ]; then
    export CPA_SOURCE_REF="$pin"
    export CPA2SUB2API_ALLOW_SOURCE_PIN=1
    if [ "$pin" != "${LAST_RUNTIME_PIN:-}" ]; then
      LAST_RUNTIME_PIN="$pin"
      LAST_SYNCED_SHA=""
      log "runtime binary commit $pin; pin release contract to this commit"
    fi
  else
    # Keep the previous pin during a transient health outage. Clearing it
    # would fall back to resolving HEAD precisely when the runtime is least
    # observable, which can create a binary/contract mismatch later.
    if [ -z "${LAST_RUNTIME_PIN:-}" ]; then
      # A fresh config-sync process must not build a contract from HEAD until
      # the runtime exposes the commit embedded in its immutable binary.
      return 2
    fi
  fi
  write_settings
}

export SETTINGS_PATH="$SETTINGS_FILE"

release_admission() {
  if [ -n "$ADMISSION_DIR" ]; then
    exec 9>&-
  fi
}

while :; do
  # Keep the lock through settings writes, build, activation and upstream sync.
  if [ -n "$ADMISSION_DIR" ]; then
    # The updater holds release-drain.lock exclusively while it waits for
    # in-flight requests and this writer to release their shared admission
    # leases. New sync cycles pause as soon as drain intent is visible.
    drain_file="$ADMISSION_DIR/release-drain.lock"
    if [ -L "$drain_file" ] || [ ! -f "$drain_file" ] || [ ! -r "$drain_file" ]; then
      log "cannot open release drain file; retry without syncing"
      sleep "$INTERVAL"
      continue
    fi
    exec 8<"$drain_file"
    if ! flock -sn 8; then
      exec 8>&-
      sleep "$INTERVAL"
      continue
    fi
    # Check redirection before exec: POSIX shells can exit when redirection
    # of a special builtin fails. Never rotate the file on this volume.
    admission_file="$ADMISSION_DIR/release-admission.lock"
    if [ -L "$admission_file" ] || [ ! -f "$admission_file" ] || [ ! -r "$admission_file" ]; then
      exec 8>&-
      log "cannot open release admission file; retry without syncing"
      sleep "$INTERVAL"
      continue
    fi
    exec 9<"$admission_file"
    if ! flock -sn 9; then
      exec 8>&-
      release_admission
      sleep "$INTERVAL"
      continue
    fi
    exec 8>&-
  fi
  if probe_runtime_pin; then
    :
  else
    pin_result=$?
    if [ "$pin_result" -eq 2 ]; then
      REGISTRY_STATUS=waiting
      write_status waiting "" "waiting for a verifiable runtime binary commit"
      log "runtime binary commit unavailable; skip source resolution, build and sync"
    else
      REGISTRY_STATUS=failed
      write_status settings_failed "" "cannot prepare sync targets"
      log "target settings failed; skip build, activation and sync"
    fi
    release_admission
    sleep "$INTERVAL"
    continue
  fi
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
      audit_config
      write_status syncing "$current" ""
      log "stable config detected $current"
      start_heartbeat
      sync_ok=0
      sync_error=""
      if [ "$AUTO_SYNC" = 1 ]; then
        # Build once.  The sync command activates this exact batch before it
        # touches either Sub2API target; no second build or post-sync activation
        # is allowed to race the runtime/config-sync generation files.
        if python /app/build_sub2api_release.py --direct --sync --yes \
          --all-targets --mirror-upstreams \
          --keep-forced-alias-plain \
          --config "$CONFIG" \
          --output /app/out/generated-release.json; then
          sync_ok=1
        else
          sync_error="Sub2API target sync failed"
        fi
      else
        if python /app/build_sub2api_release.py --direct \
          --keep-forced-alias-plain \
          --config "$CONFIG" \
          --output /app/out/generated-release.json; then
          # AUTO_SYNC=0 only prepares/activates the local runtime batch.  It
          # must not touch a Sub2API target.
          if ! python /app/official_cpa_runtime.py --activate-staged; then
            sync_error="staged runtime activation failed"
          else
            sync_ok=1
          fi
        else
          sync_error="release build failed"
        fi
      fi
      stop_heartbeat
      if [ "$sync_ok" = 1 ]; then
          LAST_SYNCED_SHA="$current"
          REGISTRY_STATUS=ready
          BACKOFF=10
          write_status ready "$current" ""
          log "release ready $current"
      else
        REGISTRY_STATUS=failed
        if [ "$sync_error" = "release build failed" ]; then
          write_status build_failed "$current" "$sync_error"
        else
          write_status sync_failed "$current" "$sync_error"
        fi
        log "$sync_error; will retry"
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
  release_admission
  sleep "$sleep_for"
done
