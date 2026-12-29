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
old_runtime_id=old-r
new_runtime_id=new-r
old_sync_id=old-s
new_sync_id=new-s
log() { printf '%s\n' "$*"; }
sleep() { :; }
docker() {
  [ "$1 $2" = 'image inspect' ] || exit 41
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
