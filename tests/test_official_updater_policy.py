"""Run the updater decision with a shell-local Docker double. No daemon access."""
from pathlib import Path
import os
import shutil
import subprocess
import unittest


def _shell():
    if os.name != 'nt':
        return shutil.which('sh')
    git = shutil.which('git')
    if git:
        for root in Path(git).parents:
            bash = root / 'bin' / 'bash.exe'
            if bash.is_file():
                return str(bash)
    return None


@unittest.skipUnless(_shell(), 'requires a POSIX shell')
class OfficialUpdaterPolicy(unittest.TestCase):
    def decision(self, runtime, sync, allow='0'):
        script = (Path(__file__).resolve().parents[1] / 'scripts' / 'auto_update_official_cpa.sh').read_text('utf-8')
        # Use the actual functions and branch up to preflight. No deploy path,
        # external Docker executable, sleeps, pull or promotion can be reached.
        functions = script[script.index('image_revision() {'):script.index('wait_ready() {')]
        branch = script[script.index('  old_runtime_revision='):script.index('  log "candidate images pulled;')]
        fake = r"""
set -eu
INTERVAL=1
PREFLIGHT_SYNC_TAG=test-preflight
old_runtime_id=old-r
new_runtime_id=new-r
old_sync_id=old-s
new_sync_id=new-s
log() { printf '%s\n' "$*"; }
sleep() { :; }
docker() {
  case "$1 $2" in
    'image inspect') ;;
    'image rm'|'image tag') return 0 ;;
    *) exit 41 ;;
  esac
  case "$5" in
    old-r) printf '%s' "$OLD_RUNTIME" ;;
    new-r) printf '%s' "$NEW_RUNTIME" ;;
    old-s) printf '%s' "$OLD_SYNC" ;;
    new-s) printf '%s' "$NEW_SYNC" ;;
    *) exit 42 ;;
  esac
}
"""
        program = fake + functions + '\nfor cycle in once; do\n' + branch + '\n echo PREFLIGHT\ndone\n'
        run = subprocess.run([_shell(), '-s'], input=program, capture_output=True, text=True, timeout=12,
                             env={**os.environ, 'OLD_RUNTIME': runtime[0], 'NEW_RUNTIME': runtime[1],
                                  'OLD_SYNC': sync[0], 'NEW_SYNC': sync[1], 'ALLOW_SAME_REVISION_REBUILD': allow})
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout

    def run_gate(self, **overrides):
        script = (Path(__file__).resolve().parents[1] / 'scripts' / 'auto_update_official_cpa.sh').read_text('utf-8')
        functions = script[script.index('image_source() {'):script.index('wait_ready() {')]
        fake = r"""
set -eu
new_runtime_id=image-r
new_sync_id=image-s
runtime_ref=ref-r
sync_ref=ref-s
runtime_cid=container-r
sync_cid=container-s
new_runtime_revision="$REVISION"
new_sync_revision="$SYNC_REVISION"
preflight_sha="$EXPECTED_SHA"
config_sha="$CONFIG"
timeout() { shift; "$@"; }
sha256sum() { printf '%s  %s\n' "$CONFIG" "$1"; }
container_id() {
  if [ "$1" = official-cpa-runtime ]; then printf '%s' "$CURRENT"; else echo container-s; fi
}
docker() {
  if [ "$1" = run ]; then
    case "$*" in *'--network none --read-only'*'--entrypoint /CLIProxyAPI/CLIProxyAPI '*'-h') : ;; *) exit 42 ;; esac
    case "$*" in
      *'image-r -h') echo "CLIProxyAPI Version: v1.0, Commit: $BINARY, BuiltAt: unknown" ;;
      *'image-s -h') echo "CLIProxyAPI Version: v1.0, Commit: $SYNC_BINARY, BuiltAt: unknown" ;;
      *) exit 43 ;;
    esac
    return
  fi
  [ "$1 $2" = 'image inspect' ] || exit 44
  case "$5" in
    ref-r) printf '%s' "$IMAGE" ;;
    ref-s) echo image-s ;;
    image-r) printf '%s' "$SOURCE" ;;
    image-s) case "$4" in *source.cpamp*) printf '%s' "$CPAMP" ;; *) printf '%s' "$SYNC_SOURCE" ;; esac ;;
    *) exit 45 ;;
  esac
}
"""
        program = fake + functions + r"""
if ! candidate_pair; then echo incompatible; exit; fi
if ! candidate_still_current; then echo drift; exit; fi
echo "ready $candidate_commit"
"""
        env = dict(os.environ, REVISION='a' * 40, SYNC_REVISION='a' * 40, CONFIG='e' * 64,
                   EXPECTED_SHA='e' * 64, IMAGE='image-r',
                   CURRENT='container-r', BINARY='b' * 40, SYNC_BINARY='b' * 40, SOURCE='b' * 40,
                   SYNC_SOURCE='b' * 40, CPAMP='b' * 40)
        env.update(overrides)
        result = subprocess.run([_shell(), '-s'], input=program, capture_output=True, text=True, timeout=12, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_promote_requires_matching_sources_and_real_binary_commits(self):
        self.assertEqual(self.run_gate(), 'ready ' + 'b' * 40)
        for change in (dict(SYNC_REVISION='c' * 40), dict(CPAMP='d' * 40), dict(SYNC_SOURCE='bad'),
                       dict(SYNC_BINARY='c' * 40), dict(BINARY='abc'), dict(BINARY='a' * 40, SYNC_BINARY='a' * 40)):
            with self.subTest(change=change):
                self.assertEqual(self.run_gate(**change), 'incompatible')
        old = dict(SOURCE='', SYNC_SOURCE='', CPAMP='')
        self.assertEqual(self.run_gate(**old), 'ready ' + 'b' * 40)
        self.assertEqual(self.run_gate(**old, REVISION='', SYNC_REVISION=''), 'incompatible')

    def test_preflight_inputs_are_rechecked_before_promotion(self):
        for change in (dict(IMAGE='different'), dict(CONFIG='f' * 64), dict(CONFIG='changed'),
                       dict(CURRENT='other-container')):
            self.assertEqual(self.run_gate(**change), 'drift')
        script = (Path(__file__).resolve().parents[1] / 'scripts' / 'auto_update_official_cpa.sh').read_text('utf-8')
        before, after = script.split('  log "preflight passed; promoting candidate images"')
        self.assertIn('if ! current_pair_unchanged || ! runtime_check idle || config_sync_busy;', before)
        self.assertIn('if ! candidate_still_current; then', before)
        self.assertIn('-e CPA_SOURCE_REF="$candidate_commit" -e CPA2SUB2API_ALLOW_SOURCE_PIN=1', after)
        self.assertIn('if [ "$preflight_sha" != "$config_sha" ]; then', after)
        self.assertNotIn('if ! runtime_check idle || config_sync_busy; then', after)
        self.assertNotIn('if ! runtime_check idle || config_sync_busy || [ "$preflight_sha" != "$config_sha" ]; then', after)
        self.assertIn('! runtime_check "$candidate_commit"', after)
        preflight = script[script.index('log "candidate images pulled; running config-sync release preflight"'):script.index('preflight_sha=')]
        self.assertNotIn('runtime_check idle', preflight)
        self.assertNotIn('config_sync_busy', preflight)
        command_start = script.index('if ! CPA2SUB2API_CONFIG_SYNC_IMAGE=', script.index('preflight_sha='))
        command = script[command_start:script.index('; then', command_start)]
        self.assertIn('--keep-forced-alias-plain', command)
        self.assertNotIn('--sync', command)
        self.assertIn('--direct', command)
        self.assertIn('CPA2SUB2API_OFFICIAL_RUNTIME_STATE=/tmp/', command)

    def test_runtime_health_gate_requires_idle_then_matching_commits(self):
        import json
        import sys
        from unittest.mock import patch
        import urllib.request
        import io
        script = (Path(__file__).resolve().parents[1] / 'scripts' / 'auto_update_official_cpa.sh').read_text('utf-8')
        check = script.split('compose exec -T official-cpa-runtime python -c '+chr(39), 1)[1].split(chr(39)+' "$1"', 1)[0]
        good = dict(status='ready', official_cpa=True, active_requests=0, binary_commit='a' * 40,
                    expected_commit='a' * 40, consumer={'commit': 'a' * 40})
        for mode, changes, expected in [('idle', {}, 0), ('idle', {'active_requests': 1}, 1),
                                         ('idle', {'active_requests': False}, 1), ('idle', {'stale': True}, 0),
                                         ('idle', {'status': 'degraded', 'stale': True}, 0),
                                         ('idle', {'status': 'starting'}, 0),
                                         ('idle', {'status': 'unavailable'}, 0),
                                         ('idle', {'status': 'draining'}, 1),
                                         ('idle', {'official_cpa': False}, 1),
                                         ('a' * 40, {}, 0), ('b' * 40, {}, 1), ('a' * 40, {'consumer': {}}, 1),
                                         ('a' * 40, {'expected_commit': 'b' * 40}, 1),
                                         ('a' * 40, {'stale': True}, 1)]:
            result = io.BytesIO(json.dumps(dict(good, **changes)).encode())
            with patch.object(urllib.request, 'build_opener') as opener, patch.object(sys, 'argv', ['-', mode]):
                opener.return_value.open.return_value = result
                with self.assertRaises(SystemExit) as stop:
                    exec(check, {})
                self.assertEqual(stop.exception.code, expected)

    def test_skip_only_if_both_revisions_proven_equal(self):
        same = ('a' * 40, 'a' * 40)
        self.assertIn('skipping automatic promotion', self.decision(same, same))
        changed = ('a' * 40, 'b' * 40)
        for runtime, sync in [(same, changed), (changed, same), (changed, changed)]:
            self.assertIn('PREFLIGHT', self.decision(runtime, sync))
        self.assertIn('PREFLIGHT', self.decision(same, same, '1'))

    def test_blank_malformed_missing_or_short_labels_are_not_proof(self):
        same = ('a' * 40, 'a' * 40)
        for missing in ('', '<no value>', 'abc1234', 'a' * 39 + 'z'):
            with self.subTest(label=missing):
                self.assertIn('PREFLIGHT', self.decision((missing, missing), same))
                self.assertIn('PREFLIGHT', self.decision(same, (missing, missing)))

    def test_updater_pulls_explicitly_so_plain_up_cannot_bypass_preflight(self):
        script = (Path(__file__).resolve().parents[1] / 'scripts' / 'auto_update_official_cpa.sh').read_text('utf-8')
        self.assertIn('docker pull --platform "$pull_platform" "$pull_pin"', script)
        self.assertIn('new_runtime_id="$(pull_candidate "$runtime_ref" "$old_runtime_id")"', script)
        self.assertNotIn('compose pull --policy always', script)
