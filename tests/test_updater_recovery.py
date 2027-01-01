"""Exercise the updater's recovery-only shell functions with local doubles."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import time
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

    def test_final_promotion_rechecks_actual_config_and_container_ownership(self):
        script = _script()
        functions = script[script.index('candidate_still_current() {'):script.index('current_pair_unchanged() {')]
        doubles = r"""
set -u
runtime_ref=ref-r; sync_ref=ref-s; new_runtime_id=new-r; new_sync_id=new-s
runtime_cid=cid-r; sync_cid=cid-s; preflight_sha="$EXPECTED_SHA"; config_sha="$EXPECTED_SHA"
docker() { case "$5" in ref-r) echo "$TAG_R" ;; ref-s) echo new-s ;; esac; }
container_id() { case "$1" in official-cpa-runtime) echo "$CID_R" ;; *) echo cid-s ;; esac; }
sha256sum() { [ "$LIVE_SHA" != unreadable ] || return 6; printf '%s  %s\n' "$LIVE_SHA" "$1"; }
"""
        for tag, cid, sha, expected in [('new-r', 'cid-r', 'same', 0),
                                        ('new-r', 'cid-r', 'changed', 1),
                                        ('new-r', 'cid-r', 'unreadable', 1),
                                        ('retagged', 'cid-r', 'same', 1),
                                        ('new-r', '', 'same', 1),
                                        ('new-r', 'other-r', 'same', 1)]:
            with self.subTest(tag=tag, cid=cid, sha=sha):
                result = self._run(doubles + functions + '\n(candidate_still_current); echo "result=$?"\n',
                                   TAG_R=tag, CID_R=cid, EXPECTED_SHA='a' * 64,
                                   LIVE_SHA={'same': 'a' * 64, 'changed': 'b' * 64}.get(sha, sha))
                self.assertIn(f'result={expected}', result)

    def test_sync_admission_requires_readable_fresh_idle_status(self):
        script = _script()
        functions = script[script.index('config_sync_busy() {'):script.index('config_sync_ready() {')]
        doubles = r"""
set -u
timed_compose() {
  [ "$STATUS" != unavailable ] || return 28
  [ "$1 $2 $3 $4 $5" = 'exec -T cpa2sub2api-config-sync python -c' ] || return 29
  "$PYTHON_EXE" -c "$6"
}
status_file() { [ "$STATUS" != unavailable ] || return 28; printf '%s\n' "$STATUS"; }
"""
        now = time.time()
        for status, busy in [('{"status": "ready", "updated": 499}', False),
                             ('{"status": "waiting", "updated": 499}', False),
                             ('{"status": "sync_failed", "updated": 499}', False),
                             ('{"status": "syncing", "updated": 499}', True),
                             ('{"status": "syncing", "updated": 300}', True),
                             ('{"status": "ready", "updated": 300}', True),
                             ('{"status": "ready", "updated": 540}', True),
                             ('{"status": "ready"}', True),
                             ('{"status": "ready", "updated": NaN}', True),
                             ('{"status": "ready", "updated": true}', True),
                             ('["ready", 499]', True),
                             ('{"state": "ready", "updated": 499}', True),
                             ('unavailable', True), ('missing', True), ('', True)]:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                if status != 'missing':
                    contents = status.replace('499', str(now)).replace('300', str(now - 200)).replace('540', str(now + 40))
                    (Path(folder) / 'config-sync-status.json').write_text(contents, encoding='utf-8')
                result = self._run(doubles + functions + '\n(config_sync_busy); echo "result=$?"\n',
                                   STATUS=status, PYTHON_EXE=Path(sys.executable).as_posix(),
                                   CPA2SUB2API_OFFICIAL_RUNTIME_STATE_DIR=folder)
                self.assertIn(f'result={0 if busy else 1}', result)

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

    def test_settings_failure_before_config_read_counts_and_grace_restarts(self):
        failed = '{"status": "settings_failed", "sha": "", "updated": 101.5}'
        self.assertIn('result=2', self.wait_ready(failed, timeout='35', grace='20'))
        self.assertIn('result=1', self.wait_ready(failed.replace('101.5', '99'), timeout='35'))
        script = _script()
        functions = script[script.index('wait_ready() {'):script.index('rollback_and_pause() {')]
        fake = r"""
set -u
NOW=110
PROMOTE_TIMEOUT=35
FAILURE_GRACE=20
date() { echo "$NOW"; }
sleep() { NOW=$((NOW + 10)); }
log() { :; }
status_file() {
    case "$NOW" in
      120) printf '%s\n' "$GAP" ;;
      *) echo '{"status": "build_failed", "sha": "cfg-sha", "updated": 101.5}' ;;
    esac
}
"""
        for gap in ('syncing', 'waiting', 'ready', 'invalid', 'unknown', ''):
            with self.subTest(gap=gap):
                status = '{"status": "%s", "sha": "other", "updated": 102}' % gap if gap else ''
                out = self._run(fake + functions + '\nwait_ready 100 cfg-sha; echo "result=$?"\n', GAP=status)
                self.assertIn('result=1', out)

    def test_pending_promotion_never_overwrites_a_different_release(self):
        for runtime, sync in [('other-r', 'new-s'), ('old-r', 'other-s'), ('other-r', 'other-s')]:
            output, txn, _, actions = self.recover(runtime, sync)
            self.assertTrue(txn)
            self.assertNotIn('ROLLBACK', output)
            self.assertNotIn('DOCKER tag', actions)

    def test_transaction_covers_the_whole_promotion_window(self):
        script = _script()
        main = script[script.index('while :; do'):]
        promote = script[script.index('promote_candidate() ('):script.index('while :; do')]
        self.assertLess(main.index('if [ -f "$TXN_FILE" ]'), main.index('if ! ensure_services_running;'))
        self.assertLess(promote.index('wait_for_idle_admission'), promote.index('if ! write_transaction;'))
        self.assertLess(promote.index('if ! write_transaction;'), promote.index('if ! activate_candidate_refs;'))
        self.assertLess(promote.index('if ! activate_candidate_refs;'), promote.index('compose up -d'))
        self.assertIn('return 1', promote.split('if ! write_transaction;', 1)[1].split('fi\n', 1)[0])
        self.assertLess(main.index('promote_candidate ||'), main.index('wait_ready "$promote_epoch"'))

    def test_readiness_epochs_begin_after_promotion_and_recreation(self):
        script = _script()
        helper = script[script.index('readiness_epoch() {'):script.index('transaction_owner() {')]
        output = self._run('date() { printf "%s\n" 100; }\n' + helper +
                           '\nprintf "epoch=%s\n" "$(readiness_epoch)"\n')
        self.assertIn('epoch=101', output)

        main = script[script.index('while :; do'):]
        promotion = main.index('promote_candidate ||')
        promote_epoch = main.index('promote_epoch="$(readiness_epoch)"')
        wait_ready = main.index('wait_ready "$promote_epoch"')
        self.assertLess(promotion, promote_epoch)
        self.assertLess(promote_epoch, wait_ready)

        rollback = script[script.index('rollback() {'):script.index('recreate_previous() (')]
        recreate = rollback.index('recreate_previous "$@" || return 1')
        rollback_epoch = rollback.index('rollback_epoch="$(readiness_epoch)"')
        verify = rollback.index('config_sync_ready "$rollback_epoch"')
        self.assertLess(recreate, rollback_epoch)
        self.assertLess(rollback_epoch, verify)

    def test_transaction_recovery_uses_a_fresh_epoch_for_each_release_pair(self):
        script = _script()
        recover = script[script.index('recover_pending_transaction() {'):script.index('promote_candidate() (')]
        new_pair = recover[recover.index('if [ "$current_runtime_id" = "$t_new_runtime_id"'):]
        new_pair = new_pair[:new_pair.index('if [ "$current_runtime_id" = "$t_old_runtime_id"')]
        changed_sync = new_pair.index('[ "$current_sync_cid" != "$t_old_sync_cid" ]')
        new_epoch = new_pair.index('recovery_epoch="$(readiness_epoch)"')
        new_wait = new_pair.index('wait_ready "$recovery_epoch"')
        self.assertLess(changed_sync, new_epoch)
        self.assertLess(new_epoch, new_wait)

        old_pair = recover[recover.index('if [ "$current_runtime_id" = "$t_old_runtime_id"'):]
        restored_refs = old_pair.index('restore_previous_running_refs')
        previous_proof = old_pair.index('previous_proof')
        old_epoch = old_pair.index('recovery_epoch="$(readiness_epoch)"')
        ready_check = old_pair.index('config_sync_ready "$recovery_epoch"')
        self.assertLess(restored_refs, previous_proof)
        self.assertLess(previous_proof, old_epoch)
        self.assertLess(old_epoch, ready_check)

    def test_wait_ready_skips_a_status_written_while_cutover_was_draining(self):
        script = _script()
        functions = script[script.index('wait_ready() {'):script.index('transaction_owner() {')]
        fake = r"""
set -u
NOW=110
COUNT=0
PROMOTE_TIMEOUT=30
FAILURE_GRACE=10
date() { printf '%s\n' "$NOW"; }
sleep() { NOW=$((NOW + 10)); }
log() { :; }
status_file() {
  count=0
  [ ! -f "$COUNT_PATH" ] || read -r count < "$COUNT_PATH"
  count=$((count + 1))
  printf '%s\n' "$count" > "$COUNT_PATH"
  if [ "$NOW" -eq 110 ]; then
    echo '{"status": "ready", "sha": "cfg-sha", "updated": 110.5}'
  else
    echo '{"status": "ready", "sha": "cfg-sha", "updated": 120.5}'
  fi
}
"""
        with tempfile.TemporaryDirectory() as folder:
            count_path = Path(folder) / 'status-reads'
            output = self._run(fake + functions + '\nwait_ready 111 cfg-sha; echo "result=$?"\n',
                               COUNT_PATH=str(count_path))
            self.assertIn('result=0', output)
            self.assertEqual(count_path.read_text(encoding='utf-8').strip(), '2')

    def test_pending_runtime_only_update_keeps_unchanged_sync(self):
        output, txn, lkg, _ = self.recover('new-r', 'old-s', current_sync_cid='cid-old-s',
                                           new_sync='old-s', sync_tag='old-s')
        self.assertNotIn('ROLLBACK', output)
        self.assertFalse(txn)
        self.assertIn('runtime_id=new-r', lkg)
        self.assertIn('sync_id=old-s', lkg)

    def test_pending_candidate_defers_on_missing_or_replaced_sync(self):
        for changes in ({'current_sync_cid': ''}, {'owner_sync_cid': 'other'},
                        {'current_sync_cid': 'cid-old-s'}):
            with self.subTest(changes=changes):
                output, txn, lkg, commands = self.recover('new-r', 'new-s', **changes)
                self.assertIn('result=1', output)
                self.assertTrue(txn)
                self.assertFalse(lkg or commands)
                self.assertNotIn('ROLLBACK', output)

    def test_release_rejects_status_from_before_sync_container_started(self):
        import hashlib
        import json
        import re
        script = _script()
        release = script[script.index('release_matches() {'):script.index('previous_proof() {')]
        match = re.search(r"python -c '([\s\S]*?)' \"\$1\" \"\$3\" \"\$ready_started_at\"", release)
        self.assertIsNotNone(match)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / 'state'
            state.mkdir()
            config = root / 'config.yaml'
            config.write_bytes(b'config')
            (root / 'build_sub2api_release.py').write_text(
                'def _read_direct_cpa_document(path): return "doc"\n', encoding='utf-8')
            (root / 'official_cpa_runtime.py').write_text(
                'def digest(value): return "a" * 64\n', encoding='utf-8')
            started = time.time() - 30
            status = {'status': 'ready', 'sha': hashlib.sha256(b'config').hexdigest(),
                      'updated': started - 1, 'auto_sync': False, 'targets_synced': False,
                      'source_sha256': 'a' * 64}
            status_path = state / 'config-sync-status.json'
            status_path.write_text(json.dumps(status), encoding='utf-8')
            env = {**os.environ, 'PYTHONPATH': folder,
                   'CPA2SUB2API_OFFICIAL_RUNTIME_STATE_DIR': str(state),
                   'CONFIG_PATH': str(config)}
            args = [sys.executable, '-c', match.group(1), str(started - 10),
                    status['sha'], time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(started)) + 'Z']
            old = subprocess.run(args, cwd=root, env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(old.returncode, 0)
            status['updated'] = started + 1
            status_path.write_text(json.dumps(status), encoding='utf-8')
            fresh = subprocess.run(args, cwd=root, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(fresh.returncode, 0, fresh.stderr)
            self.assertEqual(fresh.stdout.strip(), 'a' * 64)

    def test_restart_with_reused_container_id_changes_sync_instance(self):
        script = _script()
        helper = script[script.index('sync_instance() {'):script.index('readiness_epoch() {')]
        fake = r"""
container_id() { echo reused-cid; }
docker() { printf 'true|%s' "$STARTED_AT"; }
"""
        out = self._run(fake + helper + r"""
STARTED_AT=2026-12-31T01:00:00Z
first="$(sync_instance)"
STARTED_AT=2026-12-31T01:01:00Z
second="$(sync_instance)"
[ "$first" != "$second" ] || exit 1
echo verified
""")
        self.assertIn('verified', out)

    def test_release_admission_requests_drain_and_waits_for_shared_work(self):
        script = _script()
        functions = script[script.index('take_release_admission() {'):script.index('config_sync_ready() {')]
        doubles = r"""
set -u
SERVICES='official-cpa-runtime cpa2sub2api-config-sync'
CUTOVER_DRAIN_TIMEOUT=30
log() { printf 'LOG %s\n' "$*"; }
container_any_id() { printf 'cid-%s\n' "$1"; }
docker() { printf 'true\n'; }
admission_identity() {
  printf '%s:%s:%s\n' "$PROTOCOL" \
    "$(stat -c '%d:%i' "$ADMISSION_DIR/release-admission.lock")" \
    "$(stat -c '%d:%i' "$ADMISSION_DIR/release-drain.lock")"
}
flock() {
  printf 'FLOCK %s\n' "$*" >> "$FLOCK_LOG"
  case "$1 $2" in
    '-xn 8') return "$ADMISSION_FIRST" ;;
    '-xn 7') return 0 ;;
    '-xw 30') [ "$3" = 8 ] && return "$WAIT_RESULT" ;;
  esac
  return 9
}
"""
        cases = [
            ('free', dict(ADMISSION_FIRST='0', WAIT_RESULT='0', PROTOCOL='2'), 0, ['FLOCK -xn 8']),
            ('drain', dict(ADMISSION_FIRST='1', WAIT_RESULT='0', PROTOCOL='2'), 0,
             ['FLOCK -xn 8', 'FLOCK -xn 7', 'FLOCK -xw 30 8']),
            ('old-peer', dict(ADMISSION_FIRST='1', WAIT_RESULT='0', PROTOCOL='1'), 1, ['FLOCK -xn 8']),
            ('timeout', dict(ADMISSION_FIRST='1', WAIT_RESULT='1', PROTOCOL='2'), 1,
             ['FLOCK -xn 8', 'FLOCK -xn 7', 'FLOCK -xw 30 8']),
        ]
        for name, settings, expected, calls in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / 'release-admission.lock').write_text('', encoding='utf-8')
                (Path(folder) / 'release-drain.lock').write_text('', encoding='utf-8')
                log_path = Path(folder) / 'flock.log'
                output = self._run(doubles + functions +
                    '\ntake_release_admission; echo "result=$?"\n',
                    ADMISSION_DIR=folder, FLOCK_LOG=str(log_path), **settings)
                self.assertIn(f'result={expected}', output)
                recorded = log_path.read_text(encoding='utf-8').splitlines()
                self.assertEqual(recorded, calls)
                if name == 'drain':
                    self.assertIn('draining active work', output)
                if name == 'old-peer':
                    self.assertIn('lacks protocol-2 drain support', output)
                if name == 'timeout':
                    self.assertIn('releasing drain intent', output)

    def test_release_admission_nowait_defers_before_announcing_drain(self):
        script = _script()
        functions = script[script.index('take_release_admission() {'):script.index('config_sync_ready() {')]
        doubles = r"""
set -u
SERVICES='official-cpa-runtime cpa2sub2api-config-sync'
CUTOVER_DRAIN_TIMEOUT=30
log() { printf 'LOG %s\n' "$*"; }
container_any_id() { printf 'cid-%s\n' "$1"; }
docker() { printf 'true\n'; }
admission_identity() {
  printf '%s:%s:%s\n' "$PROTOCOL" \
    "$(stat -c '%d:%i' "$ADMISSION_DIR/release-admission.lock")" \
    "$(stat -c '%d:%i' "$ADMISSION_DIR/release-drain.lock")"
}
flock() {
  printf 'FLOCK %s\n' "$*" >> "$FLOCK_LOG"
  case "$1 $2" in '-xn 8') return 1 ;; esac
  return 9
}
"""
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'release-admission.lock').write_text('', encoding='utf-8')
            (Path(folder) / 'release-drain.lock').write_text('', encoding='utf-8')
            log_path = Path(folder) / 'flock.log'
            output = self._run(doubles + functions +
                '\ntake_release_admission nowait; echo "result=$?"\n',
                ADMISSION_DIR=folder, FLOCK_LOG=str(log_path), PROTOCOL='2')
            self.assertIn('result=1', output)
            self.assertIn('deferring promotion without announcing drain', output)
            self.assertEqual(log_path.read_text(encoding='utf-8').splitlines(), ['FLOCK -xn 8'])

    def test_release_admission_probe_is_silent_and_does_not_announce_drain(self):
        script = _script()
        functions = script[script.index('take_release_admission() {'):script.index('config_sync_ready() {')]
        doubles = r"""
set -u
SERVICES='official-cpa-runtime cpa2sub2api-config-sync'
CUTOVER_DRAIN_TIMEOUT=30
log() { printf 'LOG %s\n' "$*"; }
container_any_id() { printf 'cid-%s\n' "$1"; }
docker() { printf 'DOCKER\n' >> "$DOCKER_LOG"; printf 'true\n'; }
flock() {
  printf 'FLOCK %s\n' "$*" >> "$FLOCK_LOG"
  return 1
}
"""
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'release-admission.lock').write_text('', encoding='utf-8')
            (Path(folder) / 'release-drain.lock').write_text('', encoding='utf-8')
            flock_log = Path(folder) / 'flock.log'
            docker_log = Path(folder) / 'docker.log'
            output = self._run(doubles + functions +
                '\ntake_release_admission probe; echo "result=$?"\n',
                ADMISSION_DIR=folder, FLOCK_LOG=str(flock_log), DOCKER_LOG=str(docker_log))
            self.assertIn('result=3', output)
            self.assertNotIn('LOG ', output)
            self.assertEqual(flock_log.read_text(encoding='utf-8').splitlines(), ['FLOCK -xn 8'])
            self.assertFalse(docker_log.exists())

    def test_wait_for_runtime_idle_observes_without_admission_lock(self):
        script = _script()
        functions = script[script.index('wait_for_runtime_idle() {'):
                           script.index('config_sync_ready() {')]
        doubles = r"""
set -u
CUTOVER_IDLE_WAIT="${IDLE_WAIT:-5}"
log() { printf 'LOG %s\n' "$*"; }
runtime_check() {
  n=$(( $(cat "$COUNT_FILE" 2>/dev/null || echo 0) + 1 ))
  printf '%s\n' "$n" > "$COUNT_FILE"
  [ "$n" -ge "${IDLE_AFTER:-2}" ]
}
sleep() { :; }
date() { printf '%s\n' 100; }
"""
        cases = [
            ('immediate', dict(IDLE_AFTER='1', IDLE_WAIT='5'), 0, 1),
            ('after-poll', dict(IDLE_AFTER='2', IDLE_WAIT='5'), 0, 2),
            ('timeout', dict(IDLE_AFTER='99', IDLE_WAIT='0'), 1, 1),
        ]
        for name, settings, expected, calls in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                count_file = Path(folder) / 'calls'
                output = self._run(doubles + functions +
                    '\nwait_for_runtime_idle; echo "result=$?"\n',
                    COUNT_FILE=str(count_file), **settings)
                self.assertIn(f'result={expected}', output)
                self.assertEqual(int(count_file.read_text(encoding='utf-8')), calls)
                if name == 'immediate':
                    self.assertNotIn('LOG ', output)
                else:
                    self.assertIn('without announcing drain', output)

    def test_wait_for_idle_admission_retries_probe_until_lock_and_idle(self):
        script = _script()
        functions = script[script.index('wait_for_idle_admission() {'):
                           script.index('config_sync_ready() {')]
        doubles = r"""
set -u
CUTOVER_IDLE_WAIT="${IDLE_WAIT:-5}"
log() { printf 'LOG %s\n' "$*"; }
bump() {
  bump_file="$1"
  bump_n=$(cat "$bump_file" 2>/dev/null || echo 0)
  bump_n=$((bump_n + 1))
  printf '%s\n' "$bump_n" > "$bump_file"
  printf '%s\n' "$bump_n"
}
take_release_admission() {
  echo "TAKE:$*" >> "$EVENTS"
  take_n=$(bump "$TAKE_COUNT")
  if [ "${FATAL:-0}" = 1 ]; then return 1; fi
  if [ "$take_n" -lt "${TAKE_OK_AT:-99}" ]; then return 3; fi
  if [ "${BUSY_IF_HELD:-0}" = 1 ] && [ "$ADMISSION_HELD" = 1 ]; then return 3; fi
  ADMISSION_HELD=1
  return 0
}
runtime_check() {
  echo "CHECK:$*" >> "$EVENTS"
  check_n=$(bump "$CHECK_COUNT")
  [ "$check_n" -ge "${IDLE_AT:-1}" ]
}
sleep() { :; }
date() { printf '%s\n' 100; }
ADMISSION_HELD=0
"""
        cases = [
            ('busy-then-win', dict(TAKE_OK_AT='3', IDLE_AT='1'), 0, 1, 3, 1),
            ('timeout', dict(TAKE_OK_AT='99', IDLE_AT='1', IDLE_WAIT='0'), 1, 0, 1, 0),
            ('fatal', dict(FATAL='1'), 2, 0, 1, 0),
            ('acquired-but-active', dict(TAKE_OK_AT='1', IDLE_AT='2', BUSY_IF_HELD='1'),
             0, 1, 2, 2),
        ]
        for name, settings, expected, held, takes, checks in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                events = Path(folder) / 'events.log'
                take_count = Path(folder) / 'takes'
                check_count = Path(folder) / 'checks'
                output = self._run(
                    doubles + functions +
                    '\nexec 8</dev/null\nwait_for_idle_admission; rc=$?; echo "result=$rc held=$ADMISSION_HELD"\n',
                    EVENTS=str(events), TAKE_COUNT=str(take_count), CHECK_COUNT=str(check_count),
                    **settings)
                self.assertIn(f'result={expected} held={held}', output)
                self.assertIn('without announcing drain', output)
                recorded = events.read_text(encoding='utf-8').splitlines() \
                    if events.exists() else []
                self.assertEqual(recorded.count('TAKE:probe'), takes)
                self.assertEqual(recorded.count('CHECK:idle'), checks)

    def test_idle_admission_defaults_and_diagnostics(self):
        script = _script()
        self.assertIn('CUTOVER_IDLE_DEFAULT=1800', script)
        self.assertIn('CUTOVER_IDLE_WAIT="$CUTOVER_IDLE_DEFAULT"', script)
        wait = script[script.index('wait_for_idle_admission() {'):
                       script.index('config_sync_ready() {')]
        self.assertIn('sleep 0.01', wait)
        for marker in ('admission_probe_attempts', 'admission_probe_busy',
                       'admission_probe_released', 'idle release admission acquired after',
                       'idle admission observation ended after'):
            self.assertIn(marker, wait)
        # The diagnostic counters must not be confused with the rollback's
        # bounded drain timeout or turn observation into a blocking wait.
        self.assertNotIn('sleep 1', wait)
        self.assertNotIn('draining active work', wait)

    def test_promotion_uses_atomic_idle_admission_without_blocking_drain(self):
        script = _script()
        promote = script[script.index('promote_candidate() ('):script.index('while :; do')]
        wait = promote.index('wait_for_idle_admission')
        repaired = promote.index('restore_running_tag_drift')
        self.assertLess(wait, repaired)
        self.assertLess(repaired, promote.index('current_pair_unchanged'))
        self.assertLess(wait, promote.index('runtime_check idle'))
        self.assertLess(wait, promote.index('config_sync_busy'))
        self.assertNotIn('wait_for_runtime_idle', promote)
        self.assertNotIn('take_release_admission nowait', promote)
        doubles = r"""
set -u
CUTOVER_IDLE_WAIT=5
log() { printf '%s\n' "$*"; }
wait_for_idle_admission() { echo WAIT; return "$WAIT_RESULT"; }
restore_running_tag_drift() { echo REPAIR; return 0; }
current_pair_unchanged() { echo PAIR; return 0; }
runtime_check() { echo "RUNTIME:$*"; return 0; }
config_sync_busy() { echo SYNC; return "$SYNC_RESULT"; }
take_release_admission() { echo "TAKE:$*"; return "$TAKE_RESULT"; }
"""
        cases = [
            ('active-timeout', dict(WAIT_RESULT='1'), 1,
             ['WAIT', 'runtime remained active'], ['SYNC', 'RUNTIME:', 'TAKE:']),
            ('fatal-wait', dict(WAIT_RESULT='2'), 1,
             ['WAIT'], ['runtime remained active', 'SYNC', 'RUNTIME:', 'TAKE:']),
            ('admitted-checks-still-gate', dict(WAIT_RESULT='0', SYNC_RESULT='0'), 1,
             ['WAIT', 'REPAIR', 'PAIR', 'RUNTIME:idle', 'SYNC', 'current release'], ['TAKE:']),
        ]
        for name, settings, expected, expected_output, forbidden in cases:
            with self.subTest(name=name):
                output = self._run(doubles + promote + '\n(promote_candidate); echo "result=$?"\n', **settings)
                self.assertIn(f'result={expected}', output)
                for text in expected_output:
                    self.assertIn(text, output)
                for text in forbidden:
                    self.assertNotIn(text, output)

    def test_running_tag_drift_is_repaired_only_for_known_candidate_images(self):
        script = _script()
        functions = script[script.index('restore_running_tag_drift() {'):
                           script.index('pull_candidate() {')]
        doubles = r"""
set -u
runtime_cid=cid-r; sync_cid=cid-s
old_runtime_id=old-r; old_sync_id=old-s
new_runtime_id=new-r; new_sync_id=new-s
runtime_ref=ref-r; sync_ref=ref-s
config_sha=sha
log() { printf 'LOG %s\n' "$*"; }
container_id() {
  case "$1" in official-cpa-runtime) printf '%s\n' "${CID_R:-cid-r}" ;; *) printf '%s\n' "${CID_S:-cid-s}" ;; esac
}
image_id() {
  case "$1" in official-cpa-runtime) printf '%s\n' "${RUN_R:-old-r}" ;; *) printf '%s\n' "${RUN_S:-old-s}" ;; esac
}
read_config_sha() { printf '%s\n' "${LIVE_SHA:-sha}"; }
tag_r="${TAG_R_INIT:-old-r}"; tag_s="${TAG_S_INIT:-old-s}"
docker() {
  if [ "$1" = image ] && [ "$2" = inspect ]; then
    case "$5" in ref-r) printf '%s\n' "$tag_r" ;; ref-s) printf '%s\n' "$tag_s" ;; *) return 1 ;; esac
    return 0
  fi
  printf 'DOCKER %s\n' "$*" >> "$EVENTS"
  return 0
}
restore_refs() {
  printf 'RESTORE\n' >> "$EVENTS"
  [ "${RESTORE_OK:-1}" = 1 ] || return 1
  tag_r=old-r; tag_s=old-s
  return 0
}
"""
        cases = [
            ('already-old', {}, 0, False, False),
            ('candidate-runtime', dict(TAG_R_INIT='new-r'), 0, True, True),
            ('candidate-both', dict(TAG_R_INIT='new-r', TAG_S_INIT='new-s'), 0, True, True),
            ('foreign-tag', dict(TAG_R_INIT='foreign', RESTORE_OK='0'), 1, True, False),
            ('restore-failed', dict(TAG_R_INIT='new-r', RESTORE_OK='0'), 1, True, False),
            ('running-runtime-changed', dict(RUN_R='changed'), 1, False, False),
            ('running-sync-changed', dict(RUN_S='changed'), 1, False, False),
            ('container-changed', dict(CID_R='other'), 1, False, False),
            ('config-changed', dict(LIVE_SHA='other'), 1, False, False),
        ]
        for name, settings, expected, restore_called, expect_log in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                events = Path(folder) / 'events'
                output = self._run(
                    doubles + functions +
                    '\nrestore_running_tag_drift; echo "result=$? tag_r=$tag_r tag_s=$tag_s"\n',
                    EVENTS=str(events), **settings)
                self.assertIn(f'result={expected}', output)
                recorded = events.read_text(encoding='utf-8').splitlines() if events.exists() else []
                self.assertEqual('RESTORE' in recorded, restore_called)
                self.assertNotIn('compose', ' '.join(recorded))
                if expect_log:
                    self.assertIn('restored running IDs before promotion gate', output)
                else:
                    self.assertNotIn('restored running IDs before promotion gate', output)
                if name == 'candidate-runtime':
                    self.assertIn('tag_r=old-r tag_s=old-s', output)
                if name == 'candidate-both':
                    self.assertIn('tag_r=old-r tag_s=old-s', output)

    def test_protocol_two_markers_in_runtime_and_sync_entrypoint(self):
        root = Path(__file__).resolve().parents[1]
        runtime = (root / 'official_cpa_runtime.py').read_text(encoding='utf-8')
        sync = (root / 'config-sync' / 'entrypoint.sh').read_text(encoding='utf-8')
        script = _script()
        self.assertIn('CUTOVER_LOCK_PROTOCOL = 2', runtime)
        self.assertIn('release-drain.lock', runtime)
        self.assertIn("printf '%s\\n' 2", sync)
        self.assertIn('flock -sn 8', sync)
        self.assertIn('flock -xw "$CUTOVER_DRAIN_TIMEOUT" 8', script)
        self.assertIn('CPA2SUB2API_CUTOVER_STATE_DIR', script)

    def test_admission_identity_uses_verified_container_ids(self):
        script = _script()
        identity = script[script.index('admission_identity() {'):script.index('take_release_admission() {')]
        self.assertIn('timeout 12 docker exec "$2" python -c', identity)
        self.assertIn('timeout 12 docker exec "$2" sh -c', identity)
        self.assertNotIn('timed_compose exec', identity)
        admission = script[script.index('take_release_admission() {'):script.index('config_sync_ready() {')]
        self.assertIn('admission_identity "$admission_service" "$admission_cid"', admission)

    def test_config_sync_identity_script_keeps_outer_quoting_intact(self):
        script = _script()
        identity = script[script.index('admission_identity() {'):script.index('take_release_admission() {')]
        doubles = r"""
set -u
timeout() { shift; "$@"; }
docker() {
  printf 'ARGV'
  for arg in "$@"; do printf ' [%s]' "$arg"; done
  printf '\n'
}
"""
        output = self._run(doubles + identity + '\nadmission_identity cpa2sub2api-config-sync cid\n')
        self.assertIn('printf "2:%s:%s\\n" "$astat" "$dstat"', output)
        self.assertIn('stat -c "%d:%i"', output)

    def test_held_admission_ignores_a_status_aged_during_drain(self):
        script = _script()
        functions = script[script.index('config_sync_busy() {'):script.index('config_sync_ready() {')]
        doubles = r"""
set -u
ADMISSION_HELD=1
timed_compose() { return 99; }
"""
        output = self._run(doubles + functions + '\nconfig_sync_busy; echo "result=$?"\n')
        self.assertIn('result=1', output)

    def test_owner_distinguishes_missing_stopped_and_unavailable_containers(self):
        script = _script()
        prefix = script[script.index('container_any_id() {'):script.index('ensure_services_running() {')]
        owner = script[script.index('transaction_owner() {'):script.index('rollback_window() {')]
        doubles = r"""
set -u
AUTO_HEAL_SERVICES="$HEAL"
compose() { [ "$QUERY" = ok ] || return 12; printf '%s' "$CID"; }
timeout() { shift; "$@"; }
docker() {
  case "$1 $2" in
    'inspect -f')
      case "$3" in
        '{{.Image}}') printf '%s' "$CONTAINER_IMAGE" ;;
        '{{.Config.Image}}') printf '%s' "$CONTAINER_REF" ;;
        *) printf '%s' "$STATE" ;;
      esac ;;
    'image inspect') printf '%s' "$TAG" ;;
    'events --since') [ "$EVENT_QUERY" = ok ] || return 13; printf '%s' "$EVENT" ;;
    *) return 14 ;;
  esac
}
"""
        normal = dict(HEAL='1', QUERY='ok', CID='abcd', CONTAINER_IMAGE='new', CONTAINER_REF='ref',
                      STATE='running:0:false:time', TAG='new', EVENT_QUERY='ok', EVENT='')
        for changes, expected in [({}, 0), ({'CID': ''}, 0), ({'CID': '', 'HEAL': '0'}, 1),
                                  ({'CID': '', 'QUERY': 'failed'}, 1), ({'CID': 'not-a-single-id'}, 1),
                                  ({'STATE': 'exited:0:false:time'}, 1),
                                  ({'STATE': 'exited:143:false:time', 'EVENT': 'stop'}, 1),
                                  ({'STATE': 'exited:137:false:time', 'EVENT_QUERY': 'failed'}, 1),
                                  ({'STATE': 'exited:1:false:time'}, 0),
                                  ({'STATE': 'exited:137:true:time'}, 0),
                                  ({'STATE': 'exited:1:false:time', 'HEAL': '0'}, 1),
                                  ({'STATE': 'paused:0:false:time'}, 1),
                                  ({'TAG': 'other'}, 1), ({'CONTAINER_IMAGE': 'other'}, 1),
                                  ({'CONTAINER_REF': 'other'}, 1)]:
            with self.subTest(changes=changes):
                self.assertIn(f'result={expected}', self._run(
                    doubles + prefix + owner + '\ntransaction_owner service old new ref; echo "result=$?"\n',
                    **(normal | changes)))

    def test_rollback_refuses_failed_second_container_query_even_when_empty(self):
        script = _script()
        window = script[script.index('rollback_window() {'):script.index('# The updater image has no Python.')]
        doubles = r"""
set -u
new_runtime_id=new-r
new_sync_id=new-s
transaction_owner() { owner_cid=; owner_state=absent; }
container_any_id() {
  [ "$1" = official-cpa-runtime ] || [ "$QUERY" = success ] || return 1
}
"""
        for query, expected in [('success', 0), ('failed', 1)]:
            self.assertIn(f'result={expected}', self._run(doubles + window +
                '\nrollback_window old-r old-s ref-r ref-s; echo "result=$?"\n', QUERY=query))

    def test_candidate_pull_pins_manifest_and_matches_running_platform(self):
        script = _script()
        pull = script[script.index('pull_candidate() {'):script.index('restore_refs() {')]
        doubles = r"""
set -u
PREFLIGHT_TIMEOUT=30
timeout() { shift; "$@"; }
docker() {
  case "$1 $2" in
    'buildx imagetools')
      [ "$3" = inspect ] && [ "$4" = "$SOURCE" ] || return 2
      printf 'Name: %s\nDigest: %s\n' "$SOURCE" "$REMOTE" ;;
    'image inspect')
      case "$4:$5" in
        *Architecture*:old) echo linux/arm64/v8 ;;
        *Id*:"$PIN") echo new ;;
        *) return 3 ;;
      esac ;;
    'pull --platform')
      [ "$3" = linux/arm64/v8 ] && [ "$4" = "$PIN" ] || return 4 ;;
    *) return 5 ;;
  esac
}
"""
        digest = 'sha256:' + 'a' * 64
        for source, remote, pin, result in [
            ('registry:5000/group/image:latest', digest, 'registry:5000/group/image@' + digest, 'new'),
            ('registry:5000/group/image', digest, 'registry:5000/group/image@' + digest, 'new'),
            ('image:latest', 'not-a-digest', '', 'error'), ('image@' + digest, '', '', 'old')]:
            with self.subTest(source=source, remote=remote):
                output = self._run(doubles + pull + '\nif id="$(pull_candidate "$SOURCE" old)"; then echo "$id"; else echo error; fi\n',
                                   SOURCE=source, REMOTE=remote, PIN=pin)
                self.assertEqual(output.strip(), result)

    def test_rollback_fails_closed_when_a_new_request_or_sync_is_active(self):
        script = _script()
        functions = script[script.index('transaction_owner() {'):script.index('read_state_value() {')]
        doubles = r"""
set -u
ROLLBACK_TIMEOUT=0
new_runtime_id=new-r
new_sync_id=new-s
log() { echo "$*"; }
container_id() { echo "$1-cid"; }
container_any_id() { container_id "$1"; }
image_id() { case "$1" in official*) echo new-r ;; *) echo new-s ;; esac; }
image_ref() { case "$1" in official*) echo ref-r ;; *) echo ref-s ;; esac; }
runtime_check() { [ "$IDLE" = 1 ]; }
take_release_admission() { [ "$IDLE" = 1 ] && [ "$SYNC" = 0 ] || return 1; ADMISSION_HELD=1; }
status_file() { echo '{"status": "ready"}'; }
transaction_owner() { owner_cid="$1-cid"; owner_state=running; }
previous_proof() { previous_commit=old; previous_sha=cfg; }
config_sync_busy() { [ "$SYNC" = 1 ]; }
docker() { echo "DOCKER $*"; }
compose() { case "$1" in ps) echo "$4-cid" ;; *) echo "COMPOSE $*" ;; esac; }
"""
        for idle, busy in [('0', '0'), ('1', '1')]:
            out = self._run(functions + doubles + '\nrollback old-r old-s ref-r ref-s; echo "result=$?"\n',
                            IDLE=idle, SYNC=busy)
            self.assertNotIn('DOCKER tag', out)
            self.assertNotIn('COMPOSE up', out)
            self.assertIn('result=1', out)

    def test_rollback_checks_idle_only_after_acquiring_drain_admission(self):
        script = _script()
        first = script[script.index('rollback() {'):script.index('recreate_previous() (')]
        second = script[script.index('recreate_previous() ('):script.index('promote_candidate() (')]
        helper = script[script.index('sync_instance() {'):script.index('readiness_epoch() {')]
        fake = r"""
set -u
ROLLBACK_TIMEOUT=0
new_runtime_id=new-r
new_sync_id=new-s
ADMISSION_HELD=0
log() { echo "$*"; }
previous_proof() { previous_commit=old; previous_sha=cfg; }
take_release_admission() { echo drain-requested; ADMISSION_HELD=1; echo drain-acquired; }
rollback_window() { [ "$ADMISSION_HELD" = 1 ] || { echo checked-before-drain; return 1; }; echo checked-under-lock; }
read_config_sha() { echo cfg; }
container_id() { echo sync-cid; }
sync_instance() { echo 'sync-cid|2026-12-31T01:00:00Z'; }
readiness_epoch() { echo 200; }
image_id() { case "$1" in official*) echo old-r ;; *) echo old-s ;; esac; }
container_any_id() { container_id "$1"; }
transaction_owner() { owner_cid="$1-cid"; owner_state=running; }
runtime_check() { return 1; }
config_sync_ready() { return 1; }
release_matches() { return 1; }
docker() { if [ "$1" = image ]; then case "$5" in ref-r) echo old-r ;; *) echo old-s ;; esac; else echo "tagged $*"; fi; }
compose() { echo compose-up; }
"""
        out = self._run(fake + helper + first + second + '\nrollback old-r old-s ref-r ref-s; echo "result=$?"\n')
        self.assertNotIn('checked-before-drain', out)
        self.assertLess(out.index('drain-requested'), out.index('drain-acquired'))
        self.assertLess(out.index('drain-acquired'), out.index('checked-under-lock'))
        self.assertLess(out.index('checked-under-lock'), out.index('compose-up'))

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

    def ensure(self, running_r, running_s, auto_heal='1', missing='', state='exited:1:false:time', events=''):
        script = _script()
        functions = script[script.index('operator_stop_state() {'):script.index('image_ref() {')]
        fake = r"""
set -u
SERVICES="official-cpa-runtime cpa2sub2api-config-sync"
AUTO_HEAL_SERVICES="$AUTO_HEAL"
RUNNING_R="$RUNNING_R"
RUNNING_S="$RUNNING_S"
MISSING="$MISSING"
log() { printf '%s\n' "$*"; }
sleep() { :; }
timeout() { shift; "$@"; }
container_any_id() {
  case "$1" in
    official-cpa-runtime) [ "$MISSING" = runtime ] || echo cid-r; return 0 ;;
    cpa2sub2api-config-sync) [ "$MISSING" = sync ] || echo cid-s; return 0 ;;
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
    'events --since') printf '%s' "$EVENTS" ;;
    'inspect -f')
      case "$3" in *StartedAt*) printf '%s' "$STOPPED_STATE"; return ;; esac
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
                         AUTO_HEAL=auto_heal, MISSING=missing, STOPPED_STATE=state, EVENTS=events)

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
timed_compose() { "$PYTHON_EXE" -c "$6"; }
"""
        program = fake + functions + '\nconfig_sync_busy; echo "busy=$?"\n'
        now = time.time()
        recent = f'{{"status":"syncing","updated":{now}}}'
        stale = f'{{"status":"syncing","updated":{now - 200}}}'
        ready = f'{{"status":"ready","updated":{now}}}'
        with tempfile.TemporaryDirectory() as folder:
            status_path = Path(folder) / 'config-sync-status.json'
            for status, expected in ((recent, 'busy=0'), (stale, 'busy=0'), (ready, 'busy=1'), ('', 'busy=0')):
                with self.subTest(status=status):
                    status_path.write_text(status, encoding='utf-8')
                    self.assertIn(expected, self._run(program, PYTHON_EXE=Path(sys.executable).as_posix(),
                                                     CPA2SUB2API_OFFICIAL_RUNTIME_STATE_DIR=folder))

    def test_candidate_tags_are_restored_before_preflight_and_only_moved_for_promotion(self):
        script = _script()
        main = script[script.index('while :; do'):]
        promote = script[script.index('promote_candidate() ('):script.index('while :; do')]
        pulled = main.index('  if ! new_runtime_id="$(pull_candidate')
        preflight = main.index('CPA2SUB2API_CONFIG_SYNC_IMAGE="$PREFLIGHT_SYNC_TAG"')
        tags = promote.index('  if ! activate_candidate_refs; then')
        restored = promote.index('restore_refs || log "could not restore owned tags;')
        promotion = promote.index('  log "preflight passed; promoting candidate images"')
        self.assertLess(pulled, preflight)
        self.assertLess(preflight, main.index('promote_candidate ||'))
        self.assertLess(tags, promotion)
        self.assertLess(tags, restored)
        self.assertLess(restored, promotion)
        self.assertIn('restore_refs || log "could not restore owned tags;', script)
        self.assertNotIn('compose pull --policy always', script)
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
                wait_result='0', runtime_result='0', rollback_result='0', timeout='20',
                runtime_tag='new-r', sync_tag='new-s', owner_sync_cid=None, new_sync='new-s'):
        script = _script()
        helper = script[script.index('sync_instance() {'):script.index('transaction_owner() {')]
        functions = (helper + script[script.index('restore_refs() {'):script.index('activate_candidate_refs() {')]
                     + script[script.index('read_state_value() {'):script.index('while :; do')])
        with tempfile.TemporaryDirectory() as directory:
            txn = Path(directory) / 'pending-promotion'
            txn.write_text('\n'.join([
                'old_runtime_id=old-r',
                'old_sync_id=old-s',
                'old_runtime_cid=cid-old-r',
                'old_sync_cid=cid-old-s',
                'new_runtime_id=new-r',
                'new_sync_id=' + new_sync,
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
container_id() {
  case "$1" in
    official-cpa-runtime) printf '%s' cid-current-r ;;
    cpa2sub2api-config-sync) printf '%s' "$CURRENT_SYNC_CID" ;;
  esac
}
docker() {
  if [ "$1" = inspect ]; then printf 'true|2026-12-31T01:00:00Z\n'; return 0; fi
  if [ "$1" = image ] && [ "$2" = inspect ]; then
    case "$5" in ref-r) printf '%s' "$RUNTIME_TAG" ;; ref-s) printf '%s' "$SYNC_TAG" ;; *) return 1 ;; esac
  else
    printf 'DOCKER %s\n' "$*" >> "$DOCKER_LOG"
  fi
}
runtime_check() {
  case "$1" in
    ready) return "$RUNTIME_RESULT" ;;
    *) return "$RUNTIME_RESULT" ;;
  esac
}
config_sync_ready() { return "$RUNTIME_RESULT"; }
transaction_owner() {
  case "$1" in
    official-cpa-runtime) owner_cid=cid-current-r; live_tag="$RUNTIME_TAG" ;;
    cpa2sub2api-config-sync) owner_cid="$OWNER_SYNC_CID"; live_tag="$SYNC_TAG" ;;
  esac
  [ "$live_tag" = "$2" ] || [ "$live_tag" = "$3" ]
}
rollback_window() { return 0; }
previous_proof() { previous_commit=old; previous_sha=cfg; }
release_matches() { return "$RUNTIME_RESULT"; }
wait_ready() { return "$WAIT_RESULT"; }
rollback() { printf 'ROLLBACK %s %s\n' "$1" "$2"; return "$ROLLBACK_RESULT"; }
write_last_known_good() { printf 'LKG %s %s\n' "$1" "$2"; }
"""
            program = fake + functions + '\nrecover_pending_transaction; echo "result=$?"\n'
            output = self._run(program, TXN_PATH=str(txn), TXN_DIR=directory, RECOVERY_TIMEOUT=timeout,
                               CURRENT_RUNTIME=current_runtime, CURRENT_SYNC=current_sync,
                               CURRENT_SYNC_CID=current_sync_cid, WAIT_RESULT=wait_result,
                               RUNTIME_RESULT=runtime_result, ROLLBACK_RESULT=rollback_result,
                               RUNTIME_TAG=runtime_tag, SYNC_TAG=sync_tag,
                               OWNER_SYNC_CID=current_sync_cid if owner_sync_cid is None else owner_sync_cid,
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

    def test_pending_promotion_restores_owned_refs_without_recreating_busy_old_pair(self):
        output, txn, _lkg, docker_log = self.recover('old-r', 'old-s', runtime_result='1', rollback_result='1')
        self.assertIn('DOCKER tag old-r ref-r', docker_log)
        self.assertIn('DOCKER tag old-s ref-s', docker_log)
        self.assertNotIn('DOCKER up', docker_log)
        self.assertIn('result=1', output)
        self.assertTrue(txn)

    def test_pending_promotion_does_not_repair_tags_after_losing_ownership(self):
        for changes in ({'sync_tag': 'third-party'}, {'owner_sync_cid': 'cid-replaced'}):
            with self.subTest(changes=changes):
                output, txn, _lkg, docker_log = self.recover('old-r', 'old-s', **changes)
                self.assertNotIn('DOCKER tag', docker_log)
                self.assertNotIn('ROLLBACK', output)
                self.assertTrue(txn)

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
