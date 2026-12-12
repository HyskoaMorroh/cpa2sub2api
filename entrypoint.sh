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
    [ -n "${MIHOMO_SUBSCRIPTION_URLS:-${MIHOMO_SUBSCRIPTION_URL:-}}" ] || [ -n "${MIHOMO_PROXY_URLS:-}" ] || return 0
    MIHOMO_DIR=/tmp/mihomo
    mkdir -p "$MIHOMO_DIR/providers"
    python - "$MIHOMO_DIR/config.yaml" <<'PY'
import os, pathlib, sys, urllib.parse, urllib.request, yaml
out = pathlib.Path(sys.argv[1])
raw_urls = os.environ.get("MIHOMO_SUBSCRIPTION_URLS") or os.environ.get("MIHOMO_SUBSCRIPTION_URL") or ""
subs = [u.strip() for u in raw_urls.replace("\n", ",").split(",") if u.strip()]
direct = [u.strip() for u in (os.environ.get("MIHOMO_PROXY_URLS") or "").replace("\n", ",").split(",") if u.strip()]
health = os.environ.get("MIHOMO_HEALTH_CHECK_URL", "https://www.gstatic.com/generate_204").strip()
for url in subs + direct:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https", "socks5", "socks5h"} or not parsed.hostname:
        raise SystemExit("invalid MIHOMO_SUBSCRIPTION_URLS/MIHOMO_PROXY_URLS entry: " + url)
if len(subs) == 1 and not direct:
    # Preserve a single complete Clash/Mihomo subscription, including its rules.
    raw = urllib.request.urlopen(subs[0], timeout=30).read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        import base64
        text = base64.b64decode(raw).decode("utf-8")
    parsed = yaml.safe_load(text)
    if not isinstance(parsed, dict) or not any(k in parsed for k in ("proxies", "proxy-providers", "proxy-groups")):
        raise SystemExit("single MIHOMO_SUBSCRIPTION_URL is not a Clash/Mihomo YAML subscription")
    out.write_text(text, encoding="utf-8")
    raise SystemExit(0)
providers, proxies, names = {}, [], []
for index, url in enumerate(subs, 1):
    name = "subscription-%d" % index
    names.append(name)
    providers[name] = {
        "type": "http", "url": url, "interval": 3600,
        "path": "./providers/%s.yaml" % name,
        "health-check": {"enable": True, "url": health, "interval": 300},
    }
for index, url in enumerate(direct, 1):
    parsed = urllib.parse.urlsplit(url)
    name = "endpoint-%d" % index
    names.append(name)
    entry = {"name": name, "type": "socks5" if parsed.scheme.startswith("socks5") else "http",
             "server": parsed.hostname, "port": parsed.port or (443 if parsed.scheme == "https" else 80)}
    if parsed.username:
        entry["username"] = urllib.parse.unquote(parsed.username)
    if parsed.password:
        entry["password"] = urllib.parse.unquote(parsed.password)
    proxies.append(entry)
config = {
    "mixed-port": 7890, "allow-lan": True, "bind-address": "*", "mode": "rule", "log-level": "info",
    "proxy-providers": providers,
    "proxy-groups": [{
        "name": "AUTO", "type": "url-test", "use": list(providers), "proxies": [p["name"] for p in proxies],
        "url": health, "interval": 300, "tolerance": 50,
    }],
    "proxies": proxies,
    "rules": ["MATCH,AUTO"],
}
out.write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8")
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
