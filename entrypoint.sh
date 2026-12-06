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

# No arguments: the earlier default entry `generate`, kept for compatibility.
# The current entry is `release` and has to be named explicitly.
if [ "$#" -eq 0 ]; then
    set -- generate
fi

case "$1" in
    official-runtime)    shift; exec python "$APP_DIR/official_cpa_runtime.py" "$@" ;;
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
