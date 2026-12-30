"""Exercise the updater's recovery-only shell functions with local doubles."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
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


def _script():
    return (Path(__file__).resolve().parents[1] / 'scripts' / 'auto_update_official_cpa.sh').read_text('utf-8')


@unittest.skipUnless(_shell(), 'requires a POSIX shell')
class UpdaterRecovery(unittest.TestCase):
    def _run(self, program, **env):
        result = subprocess.run([_shell(), '-s'], input=program, capture_output=True, text=True, timeout=15,
                                env={**os.environ, **env})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def wait_ready(self, status, after=100, now=110, timeout='1000', grace='10'):
        script = _script()
        functions = script[script.index('wait_ready() {'):script.index('rollback_and_pause() {')]
        fake = r"""
set -u
NOW="$NOW_EPOCH"
date() { printf '%s\n' "$NOW"; }
sleep() { NOW=$((NOW + 10)); }
log() { printf '%s\n' "$*"; }
status_file() { printf '%s\n' "$STATUS"; }
PROMOTE_TIMEOUT="$PROMOTE_TIMEOUT"
FAILURE_GRACE="$FAILURE_GRACE"
"""
        program = fake + functions + '\nwait_ready "$AFTER" "cfg-sha"; echo "result=$?"\n'
        return self._run(program, STATUS=status, AFTER=str(after), NOW_EPOCH=str(now),
                         PROMOTE_TIMEOUT=timeout, FAILURE_GRACE=grace)

    def test_wait_ready_ignores_a_stale_ready_timestamp(self):
        old = '{"status": "ready", "sha": "cfg-sha", "updated": 99.5}'
        self.assertIn('result=1', self.wait_ready(old, timeout='20'))
        new = '{"status": "ready", "sha": "cfg-sha", "updated": 100.5}'
        self.assertIn('result=0', self.wait_ready(new))

    def test_wait_ready_fails_fast_after_repeated_terminal_error(self):
        failed = '{"status": "build_failed", "sha": "cfg-sha", "updated": 101.5, "last_error": "x"}'
        output = self.wait_ready(failed, grace='20')
        self.assertIn('result=2', output)
        self.assertIn('candidate config-sync status after promotion: build_failed', output)

    def test_wait_ready_keeps_waiting_through_a_retry_transition(self):
        syncing = '{"status": "syncing", "sha": "cfg-sha", "updated": 101.5}'
        self.assertIn('result=1', self.wait_ready(syncing, timeout='20'))

    def ensure(self, running_r, running_s, auto_heal='1', missing=''):
        script = _script()
        functions = script[script.index('ensure_services_running() {'):script.index('image_ref() {')]
        fake = r"""
set -u
SERVICES="official-cpa-runtime cpa2sub2api-config-sync"
AUTO_HEAL_SERVICES="$AUTO_HEAL"
RUNNING_R="$RUNNING_R"
RUNNING_S="$RUNNING_S"
MISSING="$MISSING"
log() { printf '%s\n' "$*"; }
sleep() { :; }
container_any_id() {
  case "$1" in
    official-cpa-runtime) [ "$MISSING" = runtime ] || echo cid-r ;;
    cpa2sub2api-config-sync) [ "$MISSING" = sync ] || echo cid-s ;;
  esac
}
container_id() {
  case "$1" in
    official-cpa-runtime) [ "$RUNNING_R" = true ] && echo cid-r ;;
    cpa2sub2api-config-sync) [ "$RUNNING_S" = true ] && echo cid-s ;;
  esac
}
docker() {
  case "$1 $2" in
    'inspect -f')
      case "$4" in
        cid-r) printf '%s\n' "$RUNNING_R" ;;
        cid-s) printf '%s\n' "$RUNNING_S" ;;
      esac
      ;;
    'start cid-r') RUNNING_R=true; printf 'cid-r\n' ;;
    'start cid-s') RUNNING_S=true; printf 'cid-s\n' ;;
    *) return 41 ;;
  esac
}
"""
        program = fake + functions + '\nensure_services_running; echo "result=$?"\n'
        return self._run(program, RUNNING_R=running_r, RUNNING_S=running_s,
                         AUTO_HEAL=auto_heal, MISSING=missing)

    def test_self_heal_starts_an_existing_stopped_container(self):
        output = self.ensure('false', 'true')
        self.assertIn('started official-cpa-runtime container cid-r', output)
        self.assertIn('result=0', output)
        self.assertNotIn('started cpa2sub2api-config-sync', output)

    def test_self_heal_does_not_start_a_missing_container(self):
        output = self.ensure('false', 'true', missing='runtime')
        self.assertIn('leaving creation to compose', output)
        self.assertIn('result=1', output)

    def test_self_heal_can_be_disabled_for_maintenance(self):
        output = self.ensure('false', 'true', auto_heal='0')
        self.assertIn('auto-heal is disabled', output)
        self.assertIn('result=1', output)
        self.assertNotIn('started ', output)

    def test_config_sync_busy_requires_recent_syncing_status(self):
        script = _script()
        functions = script[script.index('config_sync_busy() {'):script.index('config_sync_ready() {')]
        fake = r"""
date() { printf '%s\n' "$NOW_EPOCH"; }
status_file() { printf '%s\n' "$STATUS"; }
"""
        program = fake + functions + '\nconfig_sync_busy; echo "busy=$?"\n'
        recent = '{"status": "syncing", "updated": 1000.5}'
        stale = '{"status": "syncing", "updated": 800.5}'
        ready = '{"status": "ready", "updated": 1000.5}'
        for status, expected in ((recent, 'busy=0'), (stale, 'busy=1'), (ready, 'busy=1'), ('', 'busy=1')):
            with self.subTest(status=status):
                self.assertIn(expected, self._run(program, STATUS=status, NOW_EPOCH='1000'))

    def test_candidate_tags_are_restored_before_preflight_and_only_moved_for_promotion(self):
        script = _script()
        pulled = script.index('  if ! compose pull --policy always official-cpa-runtime cpa2sub2api-config-sync; then')
        restored = script.index('  if ! restore_refs; then')
        preflight = script.index('CPA2SUB2API_CONFIG_SYNC_IMAGE="$PREFLIGHT_SYNC_TAG"')
        tags = script.index('  if ! activate_candidate_refs; then')
        promotion = script.index('  log "preflight passed; promoting candidate images"')
        self.assertLess(pulled, restored)
        self.assertLess(restored, preflight)
        self.assertLess(preflight, tags)
        self.assertLess(tags, promotion)
        self.assertIn('restore_refs || log "WARNING: could not restore the previous image tags after a partial pull"', script)
        self.assertIn('rollback_and_pause "$old_runtime_id" "$old_sync_id" "$runtime_ref" "$sync_ref"', script)
        self.assertIn('wait_ready "$promote_epoch" "$config_sha"', script)
        self.assertIn('discard_candidates', script)

    def test_runtime_idle_gate_accepts_http_503_starting_or_unavailable_body(self):
        import io
        import json
        import sys
        import urllib.error
        import urllib.request
        from unittest.mock import patch
        script = _script()
        check = script.split('compose exec -T official-cpa-runtime python -c ' + chr(39), 1)[1].split(chr(39) + ' "$1"', 1)[0]
        for status, active, expected in (('starting', 0, 0), ('unavailable', 0, 0), ('starting', 2, 1)):
            body = json.dumps(dict(status=status, official_cpa=True, active_requests=active)).encode()
            error = urllib.error.HTTPError('http://127.0.0.1:8381/health', 503, 'Service Unavailable', {}, io.BytesIO(body))
            with patch.object(urllib.request, 'build_opener') as opener, patch.object(sys, 'argv', ['-', 'idle']):
                opener.return_value.open.side_effect = error
                with self.assertRaises(SystemExit) as stop:
                    exec(check, {})
                self.assertEqual(stop.exception.code, expected)
            error.close()

    def recover(self, current_runtime, current_sync, current_sync_cid='cid-new-s',
                wait_result='0', runtime_result='0', rollback_result='0', timeout='20'):
        script = _script()
        functions = script[script.index('read_state_value() {'):script.index('while :; do')]
        with tempfile.TemporaryDirectory() as directory:
            txn = Path(directory) / 'pending-promotion'
            txn.write_text('\n'.join([
                'old_runtime_id=old-r',
                'old_sync_id=old-s',
                'old_runtime_cid=cid-old-r',
                'old_sync_cid=cid-old-s',
                'new_runtime_id=new-r',
                'new_sync_id=new-s',
                'runtime_ref=ref-r',
                'sync_ref=ref-s',
                'candidate_commit=' + 'c' * 40,
                'config_sha=cfg-sha',
                '',
            ]), encoding='utf-8')
            fake = r"""
set -u
NOW=1000
ROLLBACK_TIMEOUT="$RECOVERY_TIMEOUT"
TXN_FILE="$TXN_PATH"
UPDATER_STATE_DIR="$TXN_DIR"
RUNTIME_RESULT="$RUNTIME_RESULT"
WAIT_RESULT="$WAIT_RESULT"
ROLLBACK_RESULT="$ROLLBACK_RESULT"
CURRENT_RUNTIME="$CURRENT_RUNTIME"
CURRENT_SYNC="$CURRENT_SYNC"
CURRENT_SYNC_CID="$CURRENT_SYNC_CID"
log() { printf '%s\n' "$*"; }
date() { printf '%s\n' "$NOW"; }
sleep() { NOW=$((NOW + 10)); }
image_id() {
  case "$1" in
    official-cpa-runtime) printf '%s' "$CURRENT_RUNTIME" ;;
    cpa2sub2api-config-sync) printf '%s' "$CURRENT_SYNC" ;;
  esac
}
container_id() { printf '%s' "$CURRENT_SYNC_CID"; }
docker() { printf 'DOCKER %s\n' "$*" >> "$DOCKER_LOG"; }
runtime_check() {
  case "$1" in
    ready) return "$RUNTIME_RESULT" ;;
    *) return "$RUNTIME_RESULT" ;;
  esac
}
config_sync_ready() { return "$RUNTIME_RESULT"; }
wait_ready() { return "$WAIT_RESULT"; }
rollback() { printf 'ROLLBACK %s %s\n' "$1" "$2"; return "$ROLLBACK_RESULT"; }
write_last_known_good() { printf 'LKG %s %s\n' "$1" "$2"; }
"""
            program = fake + functions + '\nrecover_pending_transaction; echo "result=$?"\n'
            output = self._run(program, TXN_PATH=str(txn), TXN_DIR=directory, RECOVERY_TIMEOUT=timeout,
                               CURRENT_RUNTIME=current_runtime, CURRENT_SYNC=current_sync,
                               CURRENT_SYNC_CID=current_sync_cid, WAIT_RESULT=wait_result,
                               RUNTIME_RESULT=runtime_result, ROLLBACK_RESULT=rollback_result,
                               DOCKER_LOG=str(Path(directory) / 'docker.log'))
            lkg = Path(directory) / 'last-known-good'
            docker_log = Path(directory) / 'docker.log'
            return (output, txn.exists(), lkg.read_text(encoding='utf-8') if lkg.exists() else '',
                    docker_log.read_text(encoding='utf-8') if docker_log.exists() else '')

    def test_pending_promotion_keeps_verified_new_release(self):
        output, txn, lkg, _docker = self.recover('new-r', 'new-s')
        self.assertIn('pending promotion verified healthy', output)
        self.assertIn('result=0', output)
        self.assertIn('runtime_id=new-r', lkg)
        self.assertIn('sync_id=new-s', lkg)
        self.assertFalse(txn)

    def test_pending_promotion_rolls_back_when_new_release_is_unhealthy(self):
        output, txn, lkg, _docker = self.recover('new-r', 'new-s', wait_result='2')
        self.assertIn('ROLLBACK old-r old-s', output)
        self.assertIn('pending promotion rolled back and verified', output)
        self.assertIn('result=0', output)
        self.assertIn('runtime_id=old-r', lkg)
        self.assertFalse(txn)

    def test_pending_promotion_keeps_record_when_rollback_cannot_be_verified(self):
        output, txn, _lkg, _docker = self.recover('new-r', 'new-s', wait_result='1', rollback_result='1')
        self.assertIn('ROLLBACK old-r old-s', output)
        self.assertIn('result=1', output)
        self.assertTrue(txn)

    def test_pending_promotion_recognizes_old_release_already_restored(self):
        output, txn, lkg, docker_log = self.recover('old-r', 'old-s', current_sync_cid='cid-old-s')
        self.assertIn('already rolled back; previous release is ready', output)
        self.assertIn('DOCKER tag old-r ref-r', docker_log)
        self.assertIn('DOCKER tag old-s ref-s', docker_log)
        self.assertIn('result=0', output)
        self.assertIn('runtime_id=old-r', lkg)
        self.assertFalse(txn)

    def test_transaction_state_round_trips(self):
        script = _script()
        functions = script[script.index('read_state_value() {'):script.index('recover_pending_transaction() {')]
        with tempfile.TemporaryDirectory() as directory:
            txn = Path(directory) / 'pending-promotion'
            fake = r"""
set -u
TXN_FILE="$TXN_PATH"
UPDATER_STATE_DIR="$TXN_DIR"
old_runtime_id=old-r
old_sync_id=old-s
runtime_cid=cid-r
sync_cid=cid-s
new_runtime_id=new-r
new_sync_id=new-s
runtime_ref=ref-r
sync_ref=ref-s
candidate_commit=cccc
config_sha=cfg
"""
            program = (fake + functions + '''
write_transaction || exit 2
printf 'runtime=%s\\n' "$(read_state_value "$TXN_FILE" new_runtime_id)"
clear_transaction
[ ! -f "$TXN_FILE" ] || exit 3
printf 'after-clear-exists=%s\\n' "$([ -f "$TXN_FILE" ] && echo yes || echo no)"
''')
            output = self._run(program, TXN_PATH=str(txn), TXN_DIR=directory)
            self.assertIn('runtime=new-r', output)
            self.assertIn('after-clear-exists=no', output)

    def test_transaction_file_is_read_without_shell_evaluation(self):
        script = _script()
        functions = script[script.index('read_state_value() {'):script.index('write_transaction() {')]
        with tempfile.TemporaryDirectory() as directory:
            txn = Path(directory) / 'pending-promotion'
            txn.write_text('old_runtime_id=$(touch /tmp/should-not-exist)\n', encoding='utf-8')
            fake = r"""
set -u
"""
            program = fake + functions + '\nread_state_value "$TXN_PATH" old_runtime_id; echo\n'
            output = self._run(program, TXN_PATH=str(txn))
            self.assertIn('$(touch /tmp/should-not-exist)', output)


if __name__ == '__main__':
    unittest.main()
