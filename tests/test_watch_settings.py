import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch, mock_open
import build_sub2api_release as release


class WatchSettings(unittest.TestCase):
    def setUp(self):
        self.script = (Path(__file__).resolve().parents[1] / "config-sync/entrypoint.sh").read_text(encoding="utf8")
        self.code = self.script.split("write_settings() {", 1)[1].split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]

    def execute(self, mode, count, sites, repeated=False):
        env = {"CPA2SUB2API_AUTO_SYNC": mode, "CPA2SUB2API_EXPECTED_TARGETS": count}
        for prefix in ("SUB2API_", "SUB2API_SIFFCITY_")[:sites]:
            env[prefix+"ADMIN_KEY"] = "test-only-secret"
            env[prefix+"BASE_URL"] = "https://" + ("fixture" if repeated else prefix.lower().replace("_", "")) + ".invalid"
        with patch.dict(os.environ, env, clear=True), patch("sys.argv", ["python", "settings.json"]), patch("os.makedirs"), patch("os.replace") as replace, patch("builtins.open", mock_open()) as output:
            exec(self.code, {})
            replace.assert_called_once()
            text = "".join(x.args[0] for x in output().write.call_args_list)
            self.assertNotIn("test-only-secret", text)
            return json.loads(text)

    def test_off_by_default(self):
        self.assertIn('CPA2SUB2API_AUTO_SYNC:-0', self.script)
        self.assertIn('if [ "$AUTO_SYNC" = 1 ]; then', self.script)
        # AUTO_SYNC=1 must build/activate/sync in one command; a second build or
        # a post-sync activation races the shared generation files.
        self.assertEqual(self.script.count("build_sub2api_release.py --direct --sync"), 1)
        self.assertIn('if probe_runtime_pin; then', self.script)
        probe = self.script.split("probe_runtime_pin() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('if [ -z "${LAST_RUNTIME_PIN:-}" ]; then', probe)
        self.assertIn('return 2', probe)
        self.assertLess(probe.index('return 2'), probe.index('write_settings'))
        self.assertIn('waiting for a verifiable runtime binary commit', self.script)
        self.assertNotIn("<<'PY' || true", self.script.split('write_settings() {',1)[1].split('\nPY\n',1)[0])
        self.assertEqual(len(self.execute('0', '2', 1)['sub2api_targets']), 1)

    def test_dual(self):
        self.assertEqual(len(self.execute('1', '2', 2)['sub2api_targets']), 2)
        self.assertEqual(len(self.execute('1', '1', 1)['sub2api_targets']), 1)
    def test_status_writer_uses_a_writer_specific_atomic_temp_path(self):
        status = self.script.split("write_status() {", 1)[1].split("\nPY\n", 1)[0]
        code = status.split("<<'PY' 2>/dev/null || true\n", 1)[1]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "config-sync-status.json")
            audit = os.path.join(folder, "config-audit.json")
            argv = ["python", path, "syncing", "a" * 64, "", audit]
            with patch.dict(os.environ, {"CPA2SUB2API_AUTO_SYNC": "0"}, clear=True), \
                    patch("sys.argv", argv), patch("builtins.open", mock_open()), \
                    patch("os.getpid", return_value=12345), patch("os.replace") as replace:
                exec(code, {})
            replace.assert_called_once_with(path + ".tmp.12345", path)

    def test_status_writer_records_the_matching_receipt_source_sha(self):
        status = self.script.split("write_status() {", 1)[1].split("\nPY\n", 1)[0]
        code = status.split("<<'PY' 2>/dev/null || true\n", 1)[1]
        self.assertIn('"$AUDIT" "$RECEIPT"', self.script)
        self.assertIn("CPA2SUB2API_RELEASE_RECEIPT:-/app/out/generated-release.receipt.json", self.script)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "config-sync-status.json")
            audit = os.path.join(folder, "config-audit.json")
            receipt = os.path.join(folder, "generated-release.receipt.json")
            raw_sha, source_sha = "a" * 64, "b" * 64
            Path(receipt).write_text(json.dumps(
                {"source_sha256": source_sha, "source_file_sha256": raw_sha}), encoding="utf-8")

            def run(state):
                argv = ["python", path, state, raw_sha, "", audit, receipt]
                with patch.dict(os.environ, {"CPA2SUB2API_AUTO_SYNC": "1"}, clear=True), \
                        patch("sys.argv", argv):
                    exec(code, {})
                return json.loads(Path(path).read_text(encoding="utf-8"))

            ready = run("ready")
            self.assertEqual((ready["status"], ready["targets_synced"], ready["source_sha256"]),
                             ("ready", True, source_sha))
            syncing = run("syncing")
            self.assertNotIn("source_sha256", syncing)

            # A receipt left by an earlier config must not be attached to this
            # ready status when the raw config sha no longer matches it.
            Path(receipt).write_text(json.dumps(
                {"source_sha256": "c" * 64, "source_file_sha256": "d" * 64}), encoding="utf-8")
            mismatch = run("ready")
            self.assertEqual(mismatch["status"], "ready")
            self.assertNotIn("source_sha256", mismatch)

    def test_partial_or_bad(self):
        for arg in [('1','2',0),('1','2',1),('1','2',2,True),('invalid','1',1)]:
            with self.subTest(arg=arg), self.assertRaises(SystemExit):
                self.execute(*arg)

    def test_no_legacy_fallback(self):
        args = SimpleNamespace(all_targets=True,target_url=None,admin_key_file=None)
        for env,targets in [({'CPA2SUB2API_AUTO_SYNC':'1'}, []), ({'CPA2SUB2API_EXPECTED_TARGETS':'2'}, [{}])]:
            with patch.dict(os.environ,env,clear=True), patch.object(release, '_resolve_target') as legacy, self.assertRaises(release.SyncError):
                release.resolve_target_specs(args, {'sub2api_targets':targets})
            legacy.assert_not_called()

    def test_build_activates_before_target_sync_only(self):
        source = (Path(__file__).resolve().parents[1] / "build_sub2api_release.py").read_text(encoding="utf8")
        self.assertEqual(source.count("activate_bundle(runtime_bundle)"), 1)
        # The isolated service must exit before the legacy readiness/activation path.
        isolated = source.index("return sync_targets(targets, plan, args")
        normal = source.index("completed = sync_targets(targets, plan, args")
        activation = source.index("activate_bundle(runtime_bundle)")
        self.assertLess(isolated, activation)
        self.assertLess(activation, normal)
        self.assertIn("before_target=verify_running_generation", source[isolated:activation])
