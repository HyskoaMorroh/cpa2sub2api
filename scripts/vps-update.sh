#!/usr/bin/env bash
# One-command VPS update for the official-cpa profile.
# Run on the VPS from the compose directory:  bash scripts/vps-update.sh
set -euo pipefail

DEPLOY_DIR=${DEPLOY_DIR:-/opt/deploy}
MODE=update
RESTART_CPA=1
for arg in "$@"; do
  case "$arg" in
    --check) MODE=check ;;
    --no-cpa-restart) RESTART_CPA=0 ;;
    -h|--help)
      sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

cd "$DEPLOY_DIR"
if [ ! -f docker-compose.yml ] || [ ! -f config.yaml ]; then
  echo "ERROR: run from /opt/deploy (docker-compose.yml + config.yaml required)" >&2
  exit 2
fi

echo "==> deploy dir: $(pwd)"
docker compose config --quiet
echo "==> config.yaml sha256: $(sha256sum config.yaml | awk '{print $1}')"

if [ "$MODE" = check ]; then
  docker compose --profile official-cpa ps
  exit 0
fi

echo "==> pull latest images"
docker compose pull cli-proxy-api cpa2sub2api-config-sync official-cpa-runtime

if [ "$RESTART_CPA" = 1 ]; then
  echo "==> reload cli-proxy-api"
  docker compose restart cli-proxy-api
fi

echo "==> recreate official runtime + config-sync"
docker compose --profile official-cpa up -d --force-recreate \
  cpa2sub2api-config-sync official-cpa-runtime

echo "==> wait for config-sync status ready (max 300s)"
ready=0
for i in $(seq 1 60); do
  status=$(docker compose --profile official-cpa exec -T cpa2sub2api-config-sync \
    sh -c 'cat /app/state/config-sync-status.json 2>/dev/null' 2>/dev/null || true)
  echo "  [$i/60] $status"
  case "$status" in
    *'"status": "ready"'*) ready=1; break ;;
  esac
  sleep 5
done

if [ "$ready" != 1 ]; then
  echo "ERROR: config-sync did not become ready" >&2
  docker compose --profile official-cpa logs --tail=120 cpa2sub2api-config-sync >&2 || true
  docker compose --profile official-cpa logs --tail=120 official-cpa-runtime >&2 || true
  docker compose --profile official-cpa exec -T official-cpa-runtime \
    python - <<'PY' >&2 || true
import json, urllib.request, urllib.error
try:
    print(json.load(urllib.request.urlopen('http://127.0.0.1:8381/health', timeout=10)))
except urllib.error.HTTPError as e:
    print('HTTP', e.code, e.read().decode('utf-8', 'replace'))
PY
  exit 1
fi

echo "==> runtime health"
docker compose --profile official-cpa exec -T official-cpa-runtime \
  python -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8381/health', timeout=10)))"

echo "==> done"
docker compose --profile official-cpa ps
