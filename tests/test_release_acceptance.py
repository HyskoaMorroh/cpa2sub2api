import contextlib
import copy
import io
import json
import os
import runpy
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

import build_sub2api_release as release
import dynamic_source_contract as dynamic
import official_cpa_runtime as runtime


REVIEWED = dynamic.load_reviewed_bundle()["contracts"]
CONTRACT = {
    "refs": {release.SUB2API_REPO: "v9.9.9", release.CPA_REPO: "v9.9.9"},
    "platforms": {"PlatformAnthropic": "anthropic", "PlatformOpenAI": "openai",
                  "PlatformGemini": "gemini"},
    "header_blocked": {"authorization", "x-api-key", "host", "session_id"},
    "header_platforms": {"anthropic", "openai"},
    "header_limits": {"entries": 64, "name": 200, "value": 8192},
    "v8_providers": {"codex": "codex-api-key", "claude": "claude-api-key", "gemini": "gemini-api-key",
                     "xai": "xai-api-key", "openai-compatibility": "openai-compatibility"},
    "notes": [], "offline": True, "all_online": False,
    "cpa_layout": REVIEWED["cpa"]["derived"],
    "model_prefix": REVIEWED["cpa"]["derived"]["model_prefix"],
    "model_metadata": REVIEWED["sub2api"]["derived"]["model_metadata"],
    "credential_weight": {"maximum": 1000000},
}


def entry(key, host, priority, **fields):
    return {"api-key": key, "base-url": "https://" + host, "priority": priority,
            "models": [{"name": "gpt-fixture", "alias": ""}], **fields}


def plan_for(document, mode):
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"CPA2SUB2API_OFFICIAL_RUNTIME": mode}):
        path = Path(directory) / "config.yaml"
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        bundle = {}
        plan = release.direct_plan(str(path), CONTRACT, {}, runtime_bundle=bundle)
        return plan, bundle


@contextlib.contextmanager
def health_server(state):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            payload = json.dumps(state["body"]).encode()
            self.send_response(state["http"] if self.path == "/health" else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield "http://127.0.0.1:%d" % server.server_port
        finally:
            server.shutdown()
            worker.join()


class ReleaseAcceptanceTests(unittest.TestCase):
    def test_multi_target_requires_explicit_https_shared_runtime_origin(self):
        args = SimpleNamespace(all_targets=True, target_url="", admin_key_file="")
        settings = {
            "sub2api_targets": [
                {"name": "ARM1", "base_url": "https://arm1.example.test", "admin_key_env": "KEY1"},
                {"name": "ARM2", "base_url": "https://arm2.example.test", "admin_key_env": "KEY2"},
            ],
        }
        with patch.dict(os.environ, {"KEY1": "fixture-1", "KEY2": "fixture-2",
                                     "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL": "http://official-cpa-runtime:8381"}, clear=False):
            with patch.object(release, "AdminClient", side_effect=lambda base, key, user_agent=None: SimpleNamespace(base=base.rstrip("/"), key=key)):
                with self.assertRaisesRegex(release.SyncError, "HTTPS"):
                    release.resolve_target_specs(args, settings)

        with patch.dict(os.environ, {"KEY1": "fixture-1", "KEY2": "fixture-2",
                                     "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL": "https://runtime.example.test/"}, clear=False):
            with patch.object(release, "AdminClient", side_effect=lambda base, key, user_agent=None: SimpleNamespace(base=base.rstrip("/"), key=key)):
                targets = release.resolve_target_specs(args, settings)
        self.assertEqual([target["name"] for target in targets], ["ARM1", "ARM2"])

    def test_legacy_and_v8_documents_produce_the_same_account_plan(self):
        legacy = {
            "codex-api-key": [
                entry("fixture-1", "one.invalid", 20),
                entry("fixture-2", "two.invalid", 8),
            ]
        }
        v8 = {
            "config-version": 8,
            "api-keys": {
                "codex": [
                    {
                        "name": "fixture-group",
                        "base-url": "https://one.invalid",
                        "priority": 20,
                        "models": [{"name": "gpt-fixture", "alias": ""}],
                        "keys": [{"api-key": "fixture-1", "priority": 20,
                                  "models": [{"name": "gpt-fixture", "alias": ""}]}],
                    },
                    {
                        "name": "second-group",
                        "base-url": "https://two.invalid",
                        "priority": 8,
                        "models": [{"name": "gpt-fixture", "alias": ""}],
                        "keys": [{"api-key": "fixture-2", "priority": 8,
                                  "models": [{"name": "gpt-fixture", "alias": ""}]}],
                    },
                ]
            },
        }
        legacy_plan, _ = plan_for(legacy, "native")
        v8_plan, _ = plan_for(v8, "native")
        self.assertEqual(
            [(row["section"], row["account"]["credentials"]["api_key"],
              row["account"].get("priority"))
             for row in legacy_plan],
            [(row["section"], row["account"]["credentials"]["api_key"],
              row["account"].get("priority"))
             for row in v8_plan],
        )

    def test_same_type_hostname_rejects_conflicts_across_ports_keys_and_duplicate_rows(self):
        for mode in ("native", "official"):
            for other in (entry("fixture-2", "ONE.invalid:9443/a", 8), entry("fixture-1", "one.invalid", 8)):
                with self.subTest(mode=mode, duplicate=other["api-key"] == "fixture-1"):
                    with self.assertRaisesRegex(release.LocalFileError, "priority"):
                        plan_for({"codex-api-key": [entry("fixture-1", "one.invalid", 20), other]}, mode)

    def test_same_type_same_host_uses_one_tier_and_types_rank_independently(self):
        codex = [entry("fixture-1", "one.invalid", 20), entry("fixture-2", "one.invalid", 20),
                 entry("fixture-3", "two.invalid", 14), entry("fixture-4", "three.invalid", 8),
                 entry("fixture-5", "four.invalid", 2)]
        claude = [entry("fixture-6", "one.invalid", 2), entry("fixture-7", "four.invalid", 8)]
        plan, _ = plan_for({"codex-api-key": codex, "claude-api-key": claude}, "native")
        self.assertEqual([x["account"]["priority"] for x in plan if x["section"] == "codex-api-key"],
                         [2, 2, 8, 14, 20])
        self.assertEqual([x["account"]["priority"] for x in plan if x["section"] == "claude-api-key"], [8, 2])

    def test_alias_policy_header_and_inactive_credential(self):
        aliases = [{"name": model, "alias": model + suffix, "force-mapping": True}
                   for model, suffix in (("base-1", "-agt"), ("base-2", "-any"), ("base-3", "-zcod"))]
        active = entry("fixture-1", "one.invalid", 8, models=aliases, headers={"X-Fixture": "test-value"})
        inactive = entry("fixture-2", "two.invalid", 2, weight=0, **{"excluded-models": ["*"], "models": [
            {"name": "cpa-disabled-placeholder", "alias": "cpa-disabled-placeholder"}]})
        plan, _ = plan_for({"codex-api-key": [active, inactive]}, "native")
        self.assertEqual(len(plan), 2)
        first, second = [row["account"] for row in plan]
        self.assertEqual(first["credentials"]["model_mapping"], {
            "base-1-agt": "base-1", "base-2-any": "base-2", "base-3": "base-3", "base-3-zcod": "base-3"})
        self.assertEqual(first["credentials"]["header_overrides"], {"x-fixture": "test-value"})
        self.assertEqual(second["credentials"]["api_key"], "fixture-2")
        self.assertEqual(second["credentials"]["model_mapping"], {})
        self.assertEqual(second["extra"]["cpa2sub2api_desired_status"], "inactive")

    def test_direct_plan_preserves_source_model_matrix_without_refiltering(self):
        """The direct sync projects the injector's final list; it must not re-run
        the retired single-generation/flash-exclusion selector.
        """
        source_models = {
            "codex-api-key": [
                "gpt-9.2-astra", "gpt-9.1-astra", "gpt-8.0-astra",
                "gpt-9.2-flash", "gpt-9.1-flash"],
            "claude-api-key": [
                "claude-opus-9-1", "claude-sonnet-9-1", "claude-haiku-9-1",
                "claude-opus-8-0"],
            "gemini-api-key": [
                "gemini-4-neon", "gemini-4-hydrogen", "gemini-3.5-flash",
                "gemini-4.1-flash"],
        }
        document = {section: [entry("fixture-model-key", section.replace("-api-key", "") + ".invalid",
                                    8, models=[{"name": name, "alias": ""} for name in names])]
                    for section, names in source_models.items()}
        plan, _bundle = plan_for(document, "native")
        by_section = {row["section"]: row["account"]["credentials"]["model_mapping"] for row in plan}
        for section, names in source_models.items():
            self.assertEqual(by_section[section], {name: name for name in names})

    def test_official_mode_builds_generation_for_native_compatible_input(self):
        source = {"codex-api-key": [entry("fixture-1", "one.invalid", 2, headers={"X-Fixture": "test"})]}
        native, native_bundle = plan_for(source, "native")
        official, bundle = plan_for(source, "official")
        self.assertFalse(native_bundle)
        self.assertEqual(native[0]["account"]["credentials"]["header_overrides"], {"x-fixture": "test"})
        self.assertEqual(bundle["source_sha256"], runtime.digest(source))
        self.assertEqual(bundle["source_document"], source)
        self.assertEqual(set(official[0]["account"]["credentials"]["header_overrides"]), {runtime.SCOPE_HEADER})

    def test_official_active_route_preserves_only_source_model_not_found_cooldown(self):
        active = entry("fixture-1", "one.invalid", 8)
        inactive = entry("fixture-2", "two.invalid", 2, **{"excluded-models": ["*"]})
        plan, _ = plan_for({"codex-api-key": [active, inactive]}, "official")
        enabled, disabled = [row["account"]["credentials"] for row in plan]
        self.assertTrue(enabled["temp_unschedulable_enabled"])
        rules = enabled["temp_unschedulable_rules"]
        self.assertEqual(len(rules), 1)
        by_code = {rule["error_code"]: rule for rule in rules}
        missing = next(rule for rule in rules if rule["error_code"] == 404)
        self.assertEqual((missing["scope"], missing["duration_minutes"]), ("model", 3))
        self.assertIn("model_not_found", missing["keywords"])
        self.assertIn("not available for this group", missing["keywords"])
        self.assertEqual(set(by_code), {404})
        self.assertFalse(enabled["custom_error_codes_enabled"])
        self.assertEqual(enabled["custom_error_codes"], [])
        self.assertFalse(disabled["temp_unschedulable_enabled"])
        self.assertEqual(disabled["temp_unschedulable_rules"], [])

    def test_classify_detects_stale_official_runtime_source_route_and_mapping(self):
        source = {"codex-api-key": [entry("fixture-1", "one.invalid", 8)]}
        plan, _bundle = plan_for(source, "official")
        item = plan[0]
        wanted = item["account"]
        route_id = wanted["extra"]["cpa2sub2api_official_runtime"]["route_id"]
        target = copy.deepcopy(wanted)
        target.update(id=4170, group_ids=[10], status="active", schedulable=True)
        groups = {item["group"]: 10}
        current = release.classify(plan, [copy.deepcopy(target)], groups)
        self.assertEqual((len(current["same"]), len(current["update"])), (1, 0))

        # A snapshot-left account whose marker still points at an older config
        # and whose mapping still contains a model removed from the source.
        stale = copy.deepcopy(target)
        stale["credentials"]["model_mapping"] = {"gpt-6.3-astra": "gpt-6.3-astra"}
        stale["credentials"]["base_url"] = stale["credentials"]["base_url"].replace(route_id, "f" * 40)
        stale["extra"]["cpa2sub2api_official_runtime"].update(
            source_sha256="02ab9d5d0222862a729f845246bfecce054597470b4f1929565db3080ba10940",
            route_id="f" * 40,
        )
        changes = release.classify(plan, [stale], groups)
        self.assertEqual(len(changes["update"]), 1)
        self.assertTrue({"credentials", "extra"} <= set(changes["update"][0]["fields"]),
                        changes["update"][0]["fields"])

        # Each stale runtime field alone is already a difference: source_sha256
        # and route_id live in extra, model_mapping lives in credentials.
        source_only = copy.deepcopy(target)
        source_only["extra"]["cpa2sub2api_official_runtime"]["source_sha256"] = "0" * 64
        self.assertEqual(release._differences(source_only, wanted, 10), ["extra"])
        route_only = copy.deepcopy(target)
        route_only["extra"]["cpa2sub2api_official_runtime"]["route_id"] = "f" * 40
        self.assertEqual(release._differences(route_only, wanted, 10), ["extra"])
        mapping_only = copy.deepcopy(target)
        mapping_only["credentials"]["model_mapping"] = {"gpt-6.3-astra": "gpt-6.3-astra"}
        self.assertEqual(release._differences(mapping_only, wanted, 10), ["credentials"])

    def test_activation_rejects_changed_staged_source_bytes(self):
        document = {"codex-api-key": [{"api-key": "synthetic-test-key",
                                       "base-url": "https://provider.example/v1",
                                       "models": [{"name": "gpt-fixture"}]}]}
        _, bundle = plan_for(document, "official")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime.export_bundle(bundle, root)
            expected = bundle["source_yaml"].encode("utf-8")
            self.assertEqual((root / "source.yaml").read_bytes(), expected)
            previous_current = (root / "CURRENT").read_bytes()
            staged = root / "generations" / bundle["sha256"] / "source.yaml"
            staged.write_bytes(expected + b"\n# staging annotation\n")
            with self.assertRaisesRegex(runtime.OfficialRuntimeError, "official_runtime_staged_source_changed"):
                runtime.activate_bundle(bundle, root)
            self.assertEqual((root / "CURRENT").read_bytes(), previous_current)
            self.assertEqual((root / "source.yaml").read_bytes(), expected)
            runtime.export_bundle(bundle, root)
            self.assertEqual(staged.read_bytes(), expected)
            self.assertEqual(runtime.activate_bundle(bundle, root)["generation"], bundle["sha256"])

    def test_runtime_rebuild_refuses_a_staged_generation_for_another_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "config.yaml"
            source.write_text("{}", encoding="utf-8")
            process = runtime.OfficialRuntime(root, source)
            current, staged = {"binding": {}}, {"source_sha256": "other-source"}
            env = {"CPA_REPO": "fixture/cpa", "SUB2API_REPO": "fixture/sub2api", "CPAMP_REPO": "fixture/cpamp"}
            with patch.dict(os.environ, env), patch.object(runtime, "load_bundle", side_effect=[current, staged]), \
                    patch.object(runtime.subprocess, "run", return_value=Mock(returncode=0)) as builder, \
                    patch.object(runtime, "activate_bundle") as activate:
                with self.assertRaisesRegex(runtime.OfficialRuntimeError, "source_binding_mismatch"):
                    process.rebuild_from_source()
                activate.assert_not_called()
                self.assertEqual(builder.call_args.kwargs["env"]["CPA2SUB2API_OFFICIAL_RUNTIME"], "official")

    def test_changed_runtime_origin_invalidates_old_binding_and_rebuilds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "config.yaml"
            source.write_text("codex-api-key: []\n", encoding="utf-8")
            process = runtime.OfficialRuntime(root, source)
            private = "http://official-cpa-runtime:8381"
            public = "https://runtime.example.test"
            setting = "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"
            env = {"CPA_REPO": "fixture/cpa", "CPAMP_REPO": "fixture/cpamp", "SUB2API_REPO": "fixture/sub2api",
                   setting: public + "/", "CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN": private}
            old = {"source_sha256": runtime.digest({"codex-api-key": []}), "binding": {"base_url": private}}
            new = {**old, "binding": {"base_url": public}}
            with patch.dict(os.environ, env, clear=True), patch.object(runtime, "activate_bundle") as activate:
                with patch.object(runtime, "load_bundle", return_value=old):
                    with self.assertRaisesRegex(runtime.OfficialRuntimeError, "source_binding_mismatch"):
                        process.bound_bundle()
                    activate.assert_not_called()
                with patch.object(runtime, "load_bundle", side_effect=[old, new, new]), \
                        patch.object(runtime.subprocess, "run", return_value=Mock(returncode=0)) as builder:
                    self.assertIs(process.rebuild_from_source(), new)
                    self.assertEqual(builder.call_args.kwargs["env"][setting], public)
                    self.assertEqual(builder.call_args.kwargs["env"]["CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN"], private)
                with patch.object(runtime, "load_bundle", side_effect=[old, new, new]):
                    self.assertIs(process.bound_bundle(), new)
                del os.environ[setting]
                with patch.object(runtime, "load_bundle", side_effect=[new, new, new]), \
                        patch.object(runtime.subprocess, "run", return_value=Mock(returncode=0)) as builder:
                    process.rebuild_from_source()
                    self.assertEqual(builder.call_args.kwargs["env"][setting], public)

    def test_runtime_rebuild_from_empty_state_keeps_configured_public_base_url(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "config.yaml"
            source.write_text("codex-api-key: []\n", encoding="utf-8")
            document = {"codex-api-key": []}
            public_base_url = "https://runtime.example.test"
            health_origin = "http://official-cpa-runtime:8381"
            process = runtime.OfficialRuntime(root, source)
            staged = {"source_sha256": runtime.digest(document), "binding": {"base_url": public_base_url}}
            active = {"binding": {"base_url": public_base_url}}
            env = {
                "CPA_REPO": "fixture/cpa",
                "SUB2API_REPO": "fixture/sub2api",
                "CPAMP_REPO": "fixture/cpamp",
                "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL": public_base_url,
                "CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN": health_origin,
            }
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(runtime, "load_bundle", side_effect=[runtime.OfficialRuntimeError("empty"), staged, active]), \
                    patch.object(runtime.subprocess, "run", return_value=Mock(returncode=0)) as builder, \
                    patch.object(runtime, "activate_bundle") as activate:
                result = process.rebuild_from_source()

            self.assertIs(result, active)
            self.assertEqual(builder.call_args.kwargs["env"]["CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"], public_base_url)
            self.assertEqual(builder.call_args.kwargs["env"]["CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN"], health_origin)
            activate.assert_called_once_with(staged, root)

    def test_restored_menu_18_requires_confirmation_before_subprocess(self):
        import tool

        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yaml"
            config.write_text("{}", encoding="utf-8")
            launcher = Path(release.__file__).parent / "run.py"
            with patch.object(tool, "OUT_DIR", directory), patch.object(tool, "load_settings", return_value=dict(tool.DEFAULTS)), \
                    patch.object(sys, "argv", [str(launcher), "--config", str(config)]), \
                    patch.object(sys, "stdin", io.StringIO("18\nNO\n")), patch("subprocess.call") as child, \
                    contextlib.redirect_stdout(io.StringIO()) as stdout:
                with self.assertRaises(SystemExit) as exit_code:
                    runpy.run_path(str(launcher), run_name="__main__")
                self.assertEqual(exit_code.exception.code, 0)
                self.assertIn("已取消", stdout.getvalue())
                child.assert_not_called()

    def test_official_health_gate_checks_http_status_state_and_source(self):
        state = {"http": 200, "body": {"status": "ready", "source_sha256": "fixture-digest"}}
        with health_server(state) as origin, patch.dict(os.environ, {"CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN": ""}):
            bundle = {"binding": {"base_url": origin}, "source_sha256": "fixture-digest"}
            runtime.require_ready(bundle)
            for http, status, source in ((200, "degraded", "fixture-digest"), (200, "ready", "old"),
                                         (503, "ready", "fixture-digest")):
                with self.subTest(http=http, status=status, source=source):
                    state.update(http=http, body={"status": status, "source_sha256": source})
                    with self.assertRaises(runtime.OfficialRuntimeError):
                        runtime.require_ready(bundle)

    def test_sync_stops_before_account_writes_when_runtime_is_degraded(self):
        state = {"http": 200, "body": {"status": "degraded", "source_sha256": "anything"}}
        with tempfile.TemporaryDirectory() as directory, health_server(state) as origin:
            config = Path(directory) / "config.yaml"
            config.write_text(yaml.safe_dump({"codex-api-key": [entry("fixture-1", "one.invalid", 2)]}), encoding="utf-8")
            client = Mock(base="https://target.invalid", **{"call.return_value": (200, {"version": "9.9.9"}, {})})
            env = {"CPA2SUB2API_OFFICIAL_RUNTIME": "official", "CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN": origin,
                   "CPA2SUB2API_OFFICIAL_RUNTIME_STATE": str(Path(directory) / "state")}
            with patch.dict(os.environ, env), patch.object(release, "_resolve_target", return_value=(client, "fixture", "fixture")), \
                    patch.object(release, "verify_contract", return_value=CONTRACT), patch.object(release, "sync") as apply, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = release.run(["--direct", "--config", str(config), "--output", str(Path(directory) / "release.json"),
                                    "--concurrency", "3", "--sync", "--yes"])
            self.assertEqual(code, 2)
            self.assertIn("runtime 尚未 ready", stderr.getvalue())
            client.call.assert_called_once_with("GET", "/admin/system/version")
            apply.assert_not_called()

    def test_two_target_sync_reuses_one_plan_and_public_runtime_base_url(self):
        source = {"codex-api-key": [entry("fixture-1", "provider.invalid", 2)]}
        public_base_url = "https://runtime.example.test"
        seen = []
        targets = [
            {"slug": "arm1", "name": "ARM1", "client": SimpleNamespace(base="https://arm1.example.test")},
            {"slug": "arm2", "name": "ARM2", "client": SimpleNamespace(base="https://arm2.example.test")},
        ]
        args = SimpleNamespace(
            sync=True, prune_foreign=False, mirror_upstreams=False, keep_state=False,
            concurrency=3, no_adopt=False, overload_cooldown_minutes=0, allow_mass_delete=False,
        )

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "CPA2SUB2API_OFFICIAL_RUNTIME": "official",
                "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL": public_base_url,
        }):
            config = Path(directory) / "config.yaml"
            config.write_text(yaml.safe_dump(source), encoding="utf-8")
            plan = release.direct_plan(str(config), CONTRACT)

            def capture_sync(client, passed_plan, **_kwargs):
                seen.append((client.base, passed_plan))
                return {"phase": "complete", "writes": 0}

            with patch.object(release, "sync", side_effect=capture_sync), \
                    patch.object(release, "_print_sync"), \
                    contextlib.redirect_stdout(io.StringIO()):
                result = release.sync_targets(targets, plan, args, CONTRACT, set(), directory)
                with patch.object(release, "sync", return_value={"phase": "preview", "writes": 0}) as preview:
                    with self.assertRaises(release.SyncError):
                        release.sync_targets(targets, plan, args, CONTRACT, set(), directory)
                    preview.assert_called_once()

        account_urls = [row["account"]["credentials"]["base_url"] for row in plan]
        self.assertEqual(result, 0)
        self.assertEqual([base for base, _ in seen], [target["client"].base for target in targets])
        self.assertTrue(all(passed_plan is plan for _, passed_plan in seen))
        self.assertTrue(all(url.startswith(public_base_url + "/r/") for url in account_urls))


if __name__ == "__main__":
    unittest.main()
