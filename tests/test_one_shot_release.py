"""One-shot generation and two-target gates. All connections are simulated or loopback."""
import asyncio
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml
import build_sub2api_release as release
import official_cpa_runtime as runtime
try:
    from .test_release_acceptance import CONTRACT, entry
except ImportError:  # Keep direct file execution working for focused debugging.
    from test_release_acceptance import CONTRACT, entry

COMMIT = "a" * 40
SYNC = ["--all-targets", "--sync", "--yes"]


class OneShotTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        enter = self.stack.enter_context
        self.folder = Path(enter(tempfile.TemporaryDirectory()))
        self.path = self.folder / "config.yaml"
        self.path.write_bytes(yaml.safe_dump({"codex-api-key": [entry("fixture", "model.invalid", 3)]}).encode())
        self.output = self.folder / "generated.json"
        self.args = ["--one-shot", "--direct", "--config", str(self.path), "--concurrency", "3",
                     "--output", str(self.output)]
        self.env = {"CPA2SUB2API_OFFICIAL_RUNTIME": "official", "CPA2SUB2API_EXPECTED_TARGETS": "2",
                    "CPA2SUB2API_OFFICIAL_RUNTIME_STATE": str(self.folder / "state"),
                    "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL": "https://bridge.invalid",
                    "CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN": "http://127.0.0.1:1",
                    "SUB2API_BASE_URL": "http://alpha.invalid:8080", "SUB2API_ADMIN_KEY": "alpha-fixture",
                    "SUB2API_SIFFCITY_BASE_URL": "https://beta.invalid", "SUB2API_SIFFCITY_ADMIN_KEY": "beta-fixture"}
        enter(patch.dict(os.environ, self.env))
        self.contract = copy.deepcopy(CONTRACT)
        self.contract["refs"][release.CPA_REPO] = COMMIT
        self.bundle = {}
        release.direct_plan(str(self.path), self.contract, {}, 3, runtime_bundle=self.bundle)
        self.raw = self.path.read_bytes()
        self.receipt = {"status": "ready", "generation": self.bundle["sha256"], "official_cpa": True,
                        "source_sha256": self.bundle["source_sha256"], "external_consumer": False,
                        "expected_commit": COMMIT, "binary_commit": COMMIT,
                        "consumer": {"commit": COMMIT, "pin_protocol": 1, "bound_routes": 1,
                                     "source_sha256": self.bundle["source_sha256"]}}
        self.call = enter(patch.object(release.AdminClient, "call", return_value=(200, {"version": "9.9.9"}, {})))
        self.verify = enter(patch.object(release, "verify_contract", return_value=self.contract))
        self.sync = enter(patch.object(release, "sync", return_value={"phase": "complete", "writes": 0}))
        self.stage = enter(patch.object(runtime, "export_bundle", side_effect=AssertionError("staged")))
        self.activate = enter(patch.object(runtime, "activate_bundle", side_effect=AssertionError("activated")))
        enter(patch.object(runtime, "require_ready", side_effect=AssertionError("mutating health")))
        enter(patch.object(release, "_print_sync"))
        self.stderr = enter(contextlib.redirect_stderr(io.StringIO()))
        self.stdout = enter(contextlib.redirect_stdout(io.StringIO()))

    def tearDown(self):
        self.stage.assert_not_called()
        self.activate.assert_not_called()
        self.assertEqual(self.raw, self.path.read_bytes())
        self.assertFalse((self.folder / "state").exists())
        for secret in ("alpha-fixture", "beta-fixture"):
            self.assertNotIn(secret, self.stdout.getvalue() + self.stderr.getvalue())

    @contextlib.contextmanager
    def health(self, replies=None):
        paths = []
        replies = list(replies or [self.receipt] * 3)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                body = replies.pop(0) if replies else 503
                if isinstance(body, int):
                    self.send_response(body)
                    if body == 302:
                        self.send_header("Location", "/health")
                    self.end_headers()
                    return
                payload = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN":
                                             "http://127.0.0.1:%d" % server.server_port}):
                    yield paths
            finally:
                server.shutdown()
                thread.join()
                self.assertTrue(all(p == "/health/current" for p in paths), paths)

    def test_default_only_generates_never_resolves_targets_or_exports(self):
        with patch.object(release, "_one_shot_targets", side_effect=AssertionError), \
                patch.object(release, "_one_shot_consumer", side_effect=AssertionError), \
                patch.dict(os.environ, {"SUB2API_ADMIN_KEY": "", "CPA2SUB2API_AUTO_SYNC": "1"}):
            self.assertEqual(release.run(self.args), 0, self.stderr.getvalue())
        self.assertEqual(len(json.loads(self.output.read_text("utf8"))["accounts"]), 1)
        self.assertTrue((self.folder / "generated.receipt.json").exists())
        self.assertFalse((self.folder / "targets").exists())
        self.call.assert_not_called()
        self.sync.assert_not_called()

    def test_flag_matrix_rejects_single_target_and_unreviewed_mutations(self):
        for extra in (["--sync", "--yes"], ["--all-targets"], ["--sync-preview"], ["--offline"],
                      [*SYNC, "--mirror-upstreams"], [*SYNC, "--prune-foreign"], [*SYNC, "--allow-mass-delete"]):
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                release.run(self.args + extra)
        self.call.assert_not_called()
        self.sync.assert_not_called()

    def test_two_distinct_target_bindings_required_before_contact(self):
        for field, value in (("SUB2API_SIFFCITY_BASE_URL", ""), ("SUB2API_ADMIN_KEY", ""),
                             ("SUB2API_SIFFCITY_ADMIN_KEY", "alpha-fixture"),
                             ("SUB2API_SIFFCITY_BASE_URL", "http://ALPHA.invalid.:8080/"),
                             ("SUB2API_SIFFCITY_BASE_URL", "https://beta.invalid/admin"),
                             ("CPA2SUB2API_EXPECTED_TARGETS", "1"),
                             ("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL", "http://runtime:8381")):
            with self.subTest(field=field), patch.dict(os.environ, {field: value}):
                self.assertNotEqual(release.run(self.args + SYNC), 0)
        self.call.assert_not_called()
        self.verify.assert_not_called()
        self.sync.assert_not_called()

    def test_version_mismatch_stops_before_build_and_writes(self):
        self.call.side_effect = [(200, {"version": "1.2"}, {}), (200, {"version": "1.3"}, {})]
        self.assertNotEqual(release.run(self.args + SYNC), 0)
        self.verify.assert_not_called()
        self.sync.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_old_unready_or_inconsistent_runtime_blocks_both_targets(self):
        receipts = [302, 404, 503, {}, dict(self.receipt, status="degraded"), dict(self.receipt, stale=True),
                    dict(self.receipt, external_consumer=True), dict(self.receipt, binary_commit=None),
                    dict(self.receipt, expected_commit="b" * 40), dict(self.receipt, generation="b" * 64),
                    dict(self.receipt, source_sha256="b" * 64)]
        for changes in ({"commit": COMMIT[:7]}, {"pin_protocol": True}, {"bound_routes": 2}, {"bound_routes": True}):
            receipts.append(dict(self.receipt, consumer=dict(self.receipt["consumer"], **changes)))
        for index, payload in enumerate(receipts):
            with self.subTest(index=index), self.health([payload, payload]) as paths:
                self.assertNotEqual(release.run(self.args + SYNC), 0)
                self.assertTrue(paths)
                self.sync.assert_not_called()

    def test_generation_rechecked_at_second_target(self):
        with self.health([self.receipt, self.receipt, dict(self.receipt, generation="b" * 64)]) as paths:
            self.assertNotEqual(release.run(self.args + SYNC), 0)
            self.assertEqual(len(paths), 3, self.stderr.getvalue())
        self.sync.assert_called_once()

    def test_failure_keeps_completed_report_and_does_not_retry(self):
        self.sync.side_effect = [{"phase": "complete", "writes": 1}, release.SyncError("fixture")]
        with self.health():
            self.assertNotEqual(release.run(self.args + SYNC), 0)
        self.assertEqual(self.sync.call_count, 2, self.stderr.getvalue())
        self.assertEqual(len(list(self.folder.glob("targets/*/" + release.SYNC_REPORT_NAME))), 1)

    def test_incomplete_report_stops_before_second_target(self):
        self.sync.return_value = {"phase": "partial", "writes": 0}
        with self.health():
            self.assertNotEqual(release.run(self.args + SYNC), 0)
        self.sync.assert_called_once()

    def test_both_targets_use_same_plan_only_when_current(self):
        with self.health() as paths:
            self.assertEqual(release.run(self.args + SYNC), 0, self.stderr.getvalue())
            self.assertEqual(len(paths), 3)
        self.assertEqual(self.verify.call_args.kwargs["cpa_ref"], COMMIT)
        first, second = self.sync.call_args_list
        self.assertIs(first.args[1], second.args[1])
        self.assertNotEqual(first.args[0].base, second.args[0].base)
        self.assertTrue(first.args[1][0]["account"]["credentials"]["base_url"].startswith("https://bridge.invalid/r/"))
        self.assertEqual(len(list(self.folder.glob("targets/*/" + release.SYNC_REPORT_NAME))), 2)

    def test_both_targets_enforce_plan_concurrency_with_or_without_cli_override(self):
        for extra, expected in [([], 7), (["--concurrency", "9"], 9)]:
            with self.subTest(extra=extra), self.health(), patch("tool.load_settings", return_value={"default_concurrency": 7}):
                self.sync.reset_mock()
                args = self.args[:4] + self.args[6:] + extra + SYNC
                self.assertEqual(release.run(args), 0, self.stderr.getvalue())
                first, second = self.sync.call_args_list
                self.assertIs(first.args[1], second.args[1])
                for call in (first, second):
                    self.assertTrue(call.kwargs["enforce_concurrency"])
                    self.assertEqual(call.args[1][0]["account"]["concurrency"], expected)

    def test_busy_activation_exposes_pin_without_waiting_or_claiming_ready(self):
        obj = runtime.OfficialRuntime(self.folder, self.path, consumer_binary=self.folder / "consumer")
        obj.consumer_generation = "b" * 64
        obj.expected_commit = "c" * 40
        obj.binary_commit = COMMIT

        async def inspect():
            async with obj.activate_lock:
                with patch.object(obj, "bound_bundle", return_value=self.bundle), \
                        patch.object(obj, "_ensure_consumer", side_effect=AssertionError):
                    result = await asyncio.wait_for(obj.health(None), timeout=1)
                    self.assertEqual(result.status, 503)
                    body = json.loads(result.body)
                    self.assertEqual(body["status"], "starting")
                    self.assertEqual(body["binary_commit"], COMMIT)
                    self.assertEqual(body["pending_generation"], self.bundle["sha256"])
                    self.assertEqual(body["expected_commit"], obj.expected_commit)
                    self.assertNotIn("source_document", body)
                    obj.consumer = SimpleNamespace(returncode=None)
                    obj.active = 1
                    obj.consumer_proof = self.receipt["consumer"]
                    draining = json.loads((await obj.health(None)).body)
                    self.assertEqual(draining["status"], "draining")
                    self.assertEqual(draining["active_requests"], 1)
                    self.assertEqual(draining["binary_commit"], COMMIT)
                    self.assertTrue(obj.activate_lock.locked())
                    self.assertEqual(obj.active, 1)
        asyncio.run(inspect())

    def test_current_inspection_never_adopts_staged_or_starts_consumer(self):
        obj = runtime.OfficialRuntime(self.folder, self.path, consumer_binary=self.folder / "consumer")
        obj.consumer = SimpleNamespace(returncode=None)
        obj.consumer_generation = self.bundle["sha256"]
        obj.consumer_proof = self.receipt["consumer"]
        obj.expected_commit = obj.binary_commit = COMMIT
        obj.consumer_pin = b"fixture"
        obj.consumer_routes = {key: "fixture" for key in self.bundle["routes"]}
        current = self.folder / "CURRENT"
        current.write_bytes(obj.consumer_generation.encode())
        (self.folder / "STAGED").write_bytes(b"b" * 64)
        with patch.object(runtime, "load_bundle", return_value=self.bundle) as loaded, \
                patch.object(obj, "bound_bundle", side_effect=AssertionError), \
                patch.object(obj, "_ensure_consumer", side_effect=AssertionError):
            result = asyncio.run(obj.current_health(None))
            self.assertEqual(result.status, 200)
            self.assertEqual(json.loads(result.body), self.receipt)
            with patch.object(release, 'CPA_REPO', 'Example/Proxy'):
                with patch.dict(self.bundle, cpa_sources={'example/proxy': COMMIT}):
                    self.assertEqual(asyncio.run(obj.current_health(None)).status, 200)
                with patch.dict(self.bundle, cpa_sources={'other/proxy': COMMIT}):
                    self.assertEqual(asyncio.run(obj.current_health(None)).status, 503)
                with patch.dict(self.bundle, cpa_sources={'example/proxy': COMMIT, 'Example/Proxy': COMMIT}):
                    self.assertEqual(asyncio.run(obj.current_health(None)).status, 503)
            with patch.object(obj, "_source_matches", return_value=False):
                self.assertEqual(asyncio.run(obj.current_health(None)).status, 503)
            obj.consumer.returncode = 1
            self.assertEqual(asyncio.run(obj.current_health(None)).status, 503)
            self.assertTrue(all(call.args == (self.folder,) and not call.kwargs for call in loaded.call_args_list))
            self.assertEqual(current.read_text(), obj.consumer_generation)
            self.assertEqual((self.folder / "STAGED").read_bytes(), b"b" * 64)

    def test_example_compose_explicit_mode_and_isolated_storage(self):
        doc = yaml.safe_load((Path(__file__).resolve().parents[1] / "docs/official-cpa.compose.example.yml").read_bytes())
        service = doc["services"]["cpa2sub2api-release"]
        self.assertEqual(service["environment"]["CPA2SUB2API_ONESHOT_SYNC"], "0")
        self.assertEqual(str(service["environment"]["CPA2SUB2API_EXPECTED_TARGETS"]), "2")
        self.assertEqual(service.get("restart", "no"), "no")
        command = str(service.get("entrypoint")) + str(service.get("command"))
        self.assertIn("--one-shot", command)
        self.assertEqual(service["profiles"], ["official-cpa-release"])
        self.assertIn("official-cpa-runtime", doc["services"]["official-cpa-runtime"]["profiles"])
        self.assertLess(command.index("--help"), command.index("mktemp"))
        self.assertIn("exit 64", command)
        self.assertIn("1) set -- --all-targets --sync --yes", command)
        self.assertNotIn("--activate-staged", command)
        self.assertIn("cpa2sub2api-one-shot-state:/app/state", service["volumes"])
        self.assertIn("cpa2sub2api-one-shot-out:/app/out", service["volumes"])
