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
    MIHOMO_PREVIOUS_UMASK=$(umask)
    umask 077
    MIHOMO_DIR=/tmp/mihomo
    mkdir -p "$MIHOMO_DIR/providers"
    chmod 0700 "$MIHOMO_DIR" "$MIHOMO_DIR/providers"
    python - "$MIHOMO_DIR/config.yaml" "$MIHOMO_DIR/priority.json" <<'PY'
import concurrent.futures, ipaddress, json, os, pathlib, re, socket, sys, urllib.parse, urllib.request, yaml
config_path, priority_path = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
raw_urls = os.environ.get("MIHOMO_SUBSCRIPTION_URLS") or os.environ.get("MIHOMO_SUBSCRIPTION_URL") or ""
subs = [u.strip() for u in raw_urls.replace("\n", ",").split(",") if u.strip()]
direct_urls = [u.strip() for u in (os.environ.get("MIHOMO_PROXY_URLS") or "").replace("\n", ",").split(",") if u.strip()]
health = os.environ.get("MIHOMO_HEALTH_CHECK_URL", "https://www.gstatic.com/generate_204").strip()

def read_subscription(url):
    request = urllib.request.Request(url, headers={"User-Agent": "clash.meta"})
    raw = urllib.request.urlopen(request, timeout=30).read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        import base64
        text = base64.b64decode(raw).decode("utf-8")
    parsed = yaml.safe_load(text)
    if not isinstance(parsed, dict):
        raise ValueError("subscription document is not a mapping")
    return parsed

for index, url in enumerate(subs + direct_urls, 1):
    try:
        parsed = urllib.parse.urlsplit(url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        raise SystemExit("invalid proxy endpoint %d" % index) from None
    if parsed.scheme not in {"http", "https", "socks5", "socks5h"} or not hostname:
        raise SystemExit("invalid proxy endpoint %d" % index)

proxies, names = [], []
for index, url in enumerate(subs, 1):
    try:
        parsed = read_subscription(url)
    except Exception as exc:
        print("skip unreadable subscription %d (error_type=%s)" %
              (index, type(exc).__name__), file=sys.stderr)
        continue
    for item in parsed.get("proxies") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"])
        if re.search(r"(剩余流量|距離下次|距离下次|套餐到期|到期时间|重置时间|官网|建议.*订阅)", name):
            continue
        if name in names:
            continue
        names.append(name)
        proxies.append(item)
for index, url in enumerate(direct_urls, 1):
    parsed = urllib.parse.urlsplit(url)
    name = "endpoint-%d" % index
    if name in names:
        continue
    entry = {"name": name, "type": "socks5" if parsed.scheme.startswith("socks5") else "http",
             "server": parsed.hostname, "port": parsed.port or (443 if parsed.scheme == "https" else 80)}
    if parsed.username:
        entry["username"] = urllib.parse.unquote(parsed.username)
    if parsed.password:
        entry["password"] = urllib.parse.unquote(parsed.password)
    names.append(name)
    proxies.append(entry)
if not names:
    raise SystemExit("no usable proxies found in subscriptions")

def select(pattern):
    return [name for name in names if re.search(pattern, name, re.I)]

us = select(r"(美国|美國|united\s*states|america|\bus\b|\busa\b|(?:^|[-_])us(?:[-_]|$))")
tw = select(r"(台湾|台灣|taiwan|\btw\b|(?:^|[-_])tw(?:[-_]|$))")
sg = select(r"(新加坡|singapore|\bsg\b|(?:^|[-_])sg(?:[-_]|$))")
uk = select(r"(英国|英國|united\s*kingdom|britain|england|\buk\b|(?:^|[-_])uk(?:[-_]|$))")
hk = select(r"(香港|hong\s*kong|\bhk\b|(?:^|[-_])hk(?:[-_]|$))")
cn = set(select(r"(中国|中國|china|mainland|回国|回國|\bcn\b|(?:^|[-_])cn(?:[-_]|$))"))
priority_names = set(us + tw + sg + uk + hk + list(cn))
overseas = [name for name in names if name not in priority_names]
configured_domains = os.environ.get("MIHOMO_NON_US_DOMAINS")
if configured_domains is None:
    configured_domains = "sub.omniai.cc"
non_us_domains = [item.strip().lower() for item in configured_domains.split(",")
                  if re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", item.strip().lower() or "")]
non_us_proxy_urls = {
    os.environ.get("MIHOMO_NON_US_PROXY_URL", "http://official-cpa-runtime:7891").strip(),
    "http://127.0.0.1:7891",
}


def config_non_us_domains():
    """Derive rules for hosts whose credentials use the non-US listener."""
    source = os.environ.get("CPA2SUB2API_CONFIG_PATH", "/app/config.yaml")
    try:
        with open(source, "r", encoding="utf-8") as handle:
            document = yaml.safe_load(handle.read())
    except (OSError, ValueError, yaml.YAMLError):
        return set()
    if not isinstance(document, dict):
        return set()
    sections = ("codex-api-key", "claude-api-key", "gemini-api-key",
                "interactions-api-key", "xai-api-key", "openai-compatibility")
    found = set()
    for section in sections:
        entries = document.get(section)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            host = urllib.parse.urlsplit(str(entry.get("base-url") or "")).hostname
            if not host:
                continue
            proxied = str(entry.get("proxy-url") or "").strip() in non_us_proxy_urls
            for key in entry.get("api-key-entries") or []:
                if (isinstance(key, dict)
                        and str(key.get("proxy-url") or "").strip() in non_us_proxy_urls):
                    proxied = True
            if proxied:
                found.add(host.lower())
    providers = document.get("api-keys")
    if isinstance(providers, dict):
        for group in providers.values():
            if not isinstance(group, dict):
                continue
            host = urllib.parse.urlsplit(str(group.get("base-url") or "")).hostname
            if not host:
                continue
            proxied = str(group.get("proxy-url") or "").strip() in non_us_proxy_urls
            for key in group.get("keys") or []:
                if (isinstance(key, dict)
                        and str(key.get("proxy-url") or "").strip() in non_us_proxy_urls):
                    proxied = True
            if proxied:
                found.add(host.lower())
    return found


for domain in sorted(config_non_us_domains()):
    if re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", domain) and domain not in non_us_domains:
        non_us_domains.append(domain)
restricted = set(us) | set(cn) | set(hk)
non_us = [name for name in names if name not in restricted]


def _resolve_node_ip(server):
    if not server:
        return None
    try:
        infos = socket.getaddrinfo(str(server), None)
    except OSError:
        return None
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip.is_global:
            return str(ip)
    return None


def _node_country_codes(servers):
    """Resolve node servers and look up their country; empty on failure."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
        resolved = list(executor.map(_resolve_node_ip, servers))
    ips = list(dict.fromkeys(ip for ip in resolved if ip))
    if not ips:
        return {}, resolved
    countries = {}
    for start in range(0, len(ips), 100):
        payload = json.dumps([{"query": ip} for ip in ips[start:start + 100]]).encode()
        request = urllib.request.Request(
            "http://ip-api.com/batch?fields=status,countryCode,query",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        try:
            rows = json.loads(urllib.request.urlopen(request, timeout=20).read())
        except (OSError, ValueError):
            return {}, resolved
        for row in rows:
            if isinstance(row, dict) and row.get("status") == "success":
                countries[str(row.get("query"))] = str(row.get("countryCode") or "").upper()
    return countries, resolved


if str(os.environ.get("MIHOMO_NON_US_GEOIP_FILTER", "1")).strip().lower() not in {"0", "false", "no"}:
    server_by_name = {str(p.get("name")): str(p.get("server") or "")
                      for p in proxies if isinstance(p, dict) and p.get("name")}
    countries, resolved = _node_country_codes([server_by_name.get(name, "") for name in non_us])
    if countries:
        kept = []
        dropped = 0
        for name, ip in zip(non_us, resolved):
            country = countries.get(ip or "", "")
            if country in {"US", "CN", "HK"}:
                dropped += 1
                continue
            kept.append(name)
        if kept:
            non_us = kept
            if dropped:
                print("Mihomo excluded %d non-US-labelled nodes hosted in US/CN/HK" % dropped,
                      file=sys.stderr)
        else:
            print("Mihomo geo filter found no safe non-US nodes; keeping label-based selection",
                  file=sys.stderr)
    else:
        print("Mihomo geo lookup unavailable; using label-based non-US selection", file=sys.stderr)
# Required order: US -> Taiwan -> Singapore -> UK -> other overseas -> Hong Kong.
groups = [
    {"name": "UNITED_STATES", "nodes": us},
    {"name": "TAIWAN", "nodes": tw},
    {"name": "SINGAPORE", "nodes": sg},
    {"name": "UNITED_KINGDOM", "nodes": uk},
    {"name": "OVERSEAS", "nodes": overseas},
    {"name": "HONGKONG", "nodes": hk},
]
groups = [g for g in groups if g["nodes"]]
if not groups:
    groups = [{"name": "AUTO", "nodes": names}]
proxy_groups = [{"name": "PRIORITY", "type": "select", "proxies": names}]
rules = []
listeners = []
non_us_region_order = []
safe_non_us = set(non_us)
# Keep the established region order after removing US/HK, but use latency
# only inside each region; never let a fast overseas node jump ahead of TW.
for region_name, region_nodes in (
        ("TAIWAN", tw),
        ("SINGAPORE", sg),
        ("UNITED_KINGDOM", uk),
        ("OVERSEAS", overseas)):
    selected = [name for name in region_nodes if name in safe_non_us]
    if not selected:
        continue
    group_name = "NON_US_" + region_name
    proxy_groups.append({
        "name": group_name,
        "type": "url-test",
        "proxies": selected,
        "url": health,
        "interval": 300,
        "tolerance": 50,
    })
    non_us_region_order.append(group_name)
if non_us_domains and non_us_region_order:
    proxy_groups.append({
        "name": "NON_US",
        "type": "fallback",
        "proxies": non_us_region_order,
        "url": health,
        "interval": 300,
    })
    listeners.append({
        "name": "non-us-http",
        "type": "http",
        "port": 7891,
        "listen": "0.0.0.0",
        "proxy": "NON_US",
    })
    rules = ["DOMAIN-SUFFIX,%s,NON_US" % domain for domain in non_us_domains]
else:
    print("Mihomo non-US region group unavailable; regional domains keep the default proxy",
          file=sys.stderr)
rules.append("MATCH,PRIORITY")
config = {
    "mixed-port": 7890, "allow-lan": True, "bind-address": "*", "mode": "rule", "log-level": "info",
    "external-controller": "127.0.0.1:9090", "proxies": proxies,
    "listeners": listeners,
    "profile": {"store-selected": True}, "unified-delay": True, "tcp-concurrent": True,
    "proxy-groups": proxy_groups,
    "rules": rules,
}
def write_private(path, text):
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(str(path), flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = -1
            handle.write(text)
    finally:
        if descriptor >= 0:
            os.close(descriptor)

write_private(config_path, yaml.safe_dump(config, sort_keys=False, allow_unicode=True))
write_private(priority_path, json.dumps({"groups": groups, "all": names}, ensure_ascii=False))
PY
    mihomo -d "$MIHOMO_DIR" -f "$MIHOMO_DIR/config.yaml" >/tmp/mihomo.log 2>&1 &
    if grep -q 'non-us-http' "$MIHOMO_DIR/config.yaml"; then
        MIHOMO_PORTS="7890 7891"
    else
        MIHOMO_PORTS="7890"
    fi
    python - "$MIHOMO_PORTS" <<'PY'
import socket, sys, time
deadline = time.time() + 25
ports = [int(item) for item in sys.argv[1].split()]
while time.time() < deadline:
    for port in ports:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                continue
        except OSError:
            break
    else:
        raise SystemExit(0)
    time.sleep(0.3)
raise SystemExit("mihomo did not listen on: " + " ".join(str(port) for port in ports))
PY
    python -u /app/mihomo_health.py --controller http://127.0.0.1:9090 \
        --priority-file "$MIHOMO_DIR/priority.json" \
        --test-url "$MIHOMO_HEALTH_CHECK_URL" \
        --threshold "${MIHOMO_LATENCY_THRESHOLD:-800}" \
        --target "${MIHOMO_LATENCY_TARGET:-400}" \
        --min-hold "${MIHOMO_MIN_HOLD_SECONDS:-600}" \
        --improvement "${MIHOMO_SWITCH_IMPROVEMENT:-0.30}" \
        --confirm "${MIHOMO_SWITCH_CONFIRM:-2}" \
        --fail-confirm "${MIHOMO_FAIL_CONFIRM:-2}" \
        --max-switches "${MIHOMO_MAX_SWITCHES_PER_HOUR:-6}" \
        --workers "${MIHOMO_PROBE_WORKERS:-12}" \
        --history "${MIHOMO_SCORE_SAMPLES:-3}" \
        --interval "${MIHOMO_SWITCH_INTERVAL:-60}" >>/tmp/mihomo-health.log 2>&1 &
    export CPA2SUB2API_OFFICIAL_PROXY_URL="${CPA2SUB2API_OFFICIAL_PROXY_URL:-http://127.0.0.1:7890}"
    umask "$MIHOMO_PREVIOUS_UMASK"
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
