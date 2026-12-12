#!/bin/sh
# Optional one-shot local CLI. Old interval/cron settings never start a loop.
#
# Current usage (see the recommended-flow section of README.md, and DOCKER_DEPLOY.md):
#   release --direct --config /data/config.yaml --output /work/generated-release.json
#   release ... --mirror-upstreams --sync-preview        read-only preview against the target Sub2API
#   release ... --mirror-upstreams --sync --yes          apply the sync
# Earlier entries, kept unchanged: supported-export / supported-calibrate / supported-sync,
# generate / sync / restore / import / prune / probes / upstream / native-*.
set -eu

APP_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

start_mihomo() {
    [ -n "${MIHOMO_SUBSCRIPTION_URL:-}" ] || return 0
    MIHOMO_DIR=/tmp/mihomo
    mkdir -p "$MIHOMO_DIR/providers"
    python - "$MIHOMO_SUBSCRIPTION_URL" "$MIHOMO_DIR/config.yaml" <<'PY'
import base64, pathlib, sys, urllib.request, yaml
url, out = sys.argv[1], pathlib.Path(sys.argv[2])
raw = urllib.request.urlopen(url, timeout=30).read()
try:
    text = raw.decode("utf-8")
except UnicodeDecodeError:
    text = ""
try:
    parsed = yaml.safe_load(text)
except Exception:
    parsed = None
if not isinstance(parsed, dict):
    try:
        text = base64.b64decode(raw).decode("utf-8")
        parsed = yaml.safe_load(text)
    except Exception:
        parsed = None
if not isinstance(parsed, dict) or not any(k in parsed for k in ("proxies", "proxy-providers", "proxy-groups")):
    raise SystemExit("MIHOMO_SUBSCRIPTION_URL did not return a Clash/Mihomo YAML subscription")
out.write_text(text, encoding="utf-8")
PY
    mihomo -d "$MIHOMO_DIR" -f "$MIHOMO_DIR/config.yaml" >/tmp/mihomo.log 2>&1 &
    python - <<'PY'
import socket, time
deadline = time.time() + 25
while time.time() < deadline:
    try:
        with socket.create_connection(("127.0.0.1", 7890), timeout=1):
            raise SystemExit(0)
    except OSError:
        time.sleep(0.3)
raise SystemExit("mihomo did not listen on 127.0.0.1:7890")
PY
    export CPA2SUB2API_OFFICIAL_PROXY_URL="${CPA2SUB2API_OFFICIAL_PROXY_URL:-http://127.0.0.1:7890}"
}


# No arguments: the earlier default entry `generate`, kept for compatibility.
# The current entry is `release` and has to be named explicitly.
if [ "$#" -eq 0 ]; then
    set -- generate
fi

case "$1" in
    official-runtime)
        shift
        start_mihomo
        exec python "$APP_DIR/official_cpa_runtime.py" "$@" ;;
    # Recommended flow: generate the Sub2API import file from config.yaml and,
    # when asked, preview or run the sync. Field names are checked against the
    # CPA and Sub2API official repositories (a file checked within the last five
    # minutes is reused; with --offline only the cache is used); no upstream site is contacted.
    release)             shift; exec python "$APP_DIR/build_sub2api_release.py" "$@" ;;
    compare-exports)     shift; exec python "$APP_DIR/compare_native_exports.py" "$@" ;;
    # Earlier supported-scope flow: verifies the complete official sources item by
    # item and stops when upstream has unreviewed changes. Use `release` when it stops.
    supported-export)    shift; exec python "$APP_DIR/native_supported_export.py" "$@" ;;
    supported-calibrate) shift; exec python "$APP_DIR/native_supported_calibration.py" "$@" ;;
    supported-sync)      shift; exec python "$APP_DIR/native_supported_sync.py" "$@" ;;
    # Lists, disables or deletes leftover scheduled test plans on the target; it
    # does not depend on the source verification above.
    plans)               shift; exec python "$APP_DIR/scheduled_plans.py" "$@" ;;
esac

case "$1" in
    # Earlier entries (tool.py). `generate` and `sync` verify the complete official
    # sources and stop when upstream has unreviewed changes; use `release` when they stop.
    generate|sync|restore|import|prune|probes|upstream|native-export|native-check|native-prepare|native-calibrate)
        exec python "$APP_DIR/tool.py" "$@"
        ;;
    --*)
        exec python "$APP_DIR/tool.py" generate "$@"
        ;;
    *)
        # Explicit Python/test/ordinary commands retain their original argv.
        exec "$@"
        ;;
esac
