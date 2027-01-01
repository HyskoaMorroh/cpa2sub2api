import importlib.util
import re
import shlex
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "docker-publish.yml"


def load_script(name):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UpstreamCIScriptTests(unittest.TestCase):
    def test_gateway_suites_are_not_hidden_behind_optional_legacy_fixtures(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        required = workflow.split("  test:\n", 1)[1].split("if [ ! -f tests/", 1)[0]
        for suite in ("gateway_headers", "preview_gateway_headers", "official_updater_policy",
                      "stream_abort", "image_normalize", "official_runtime_request_errors",
                      "persistent_effort_fallback", "one_shot_release"):
            self.assertIn("tests.test_" + suite, required)
            self.assertTrue((ROOT / "tests" / ("test_" + suite + ".py")).is_file())
        relay = required.split("tests.test_stream_abort", 1)[0].rsplit("- name:", 1)[1]
        self.assertIn("if: matrix.python != '3.9'", relay)
        self.assertNotIn("continue-on-error", relay)

    def test_container_shell_entrypoints_are_lf_on_windows_too(self):
        # Importing Python with an overridden entrypoint would miss a broken shebang.
        for relative in ("entrypoint.sh", "config-sync/entrypoint.sh", "scripts/auto_update_official_cpa.sh"):
            with self.subTest(script=relative):
                script = (ROOT / relative).read_bytes()
                self.assertTrue(script.startswith(b"#!/bin/sh\n"), relative)
                self.assertNotIn(b"\r", script, relative)
        self.assertIn("*.sh text eol=lf", (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines())

    def test_build_retries_only_dependency_transport_failures_and_compiles_once(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        stage = dockerfile.split(" AS cpa-pinned", 1)[1].split(" AS runtime", 1)[0]
        self.assertIn("go list -mod=readonly -deps ./cmd/server", stage)
        self.assertIn("checksum mismatch", stage)
        self.assertIn("unexpected EOF", stage)
        self.assertIn("for attempt in 1 2 3", stage)
        self.assertLess(stage.index("done;"), stage.index("go build -trimpath"))
        self.assertNotRegex(stage, r"GOSUMDB=off|GOINSECURE=")

    def test_latest_only_tracks_the_default_branch_for_runtime_sidecars_and_filter(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        tags = re.findall(r"(?m)^\s*(type=raw,value=latest[^\n]*)$", workflow)
        self.assertEqual(tags, ["type=raw,value=latest,enable={{is_default_branch}}"] * 4)
        actions = re.findall(r"(?m)^        uses: docker/metadata-action@[^\n]+\n        with:\n((?:          [^\n]*\n)+)", workflow)
        self.assertEqual(len(actions), 4)
        for action in actions:
            self.assertIn("flavor: latest=false", action)
            self.assertEqual(action.count(tags[0]), 1)

    def test_smoke_checks_resolved_repository_names_and_matching_contract_heads(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('expected_repos = {os.environ[name + "_REPO"]', workflow)
        self.assertIn('set(heads) == expected_repos', workflow)
        for name in ("cpa", "sub2api"):
            self.assertIn(f'summary["contract"]["{name}"] == heads[os.environ["{name.upper()}_REPO"]]', workflow)

    def test_every_python_script_invoked_by_the_release_workflow_exists(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        invoked = re.findall(r"(?m)^\s*run:\s*python\s+(scripts/[^\s]+)", workflow)
        self.assertTrue(invoked, "workflow has no direct Python entry points")
        missing = [relative for relative in invoked if not (ROOT / relative).is_file()]
        self.assertEqual(missing, [], "workflow calls missing scripts")

    def test_resolver_pins_cpa_release_and_both_default_branches(self):
        resolver = load_script("resolve_upstreams.py")
        releases = []
        revisions = []
        values = {
            ("example/cpa", "refs/tags/v9.1.0"): "a" * 40,
            ("example/sub2api", "HEAD"): "b" * 40,
            ("example/cpamp", "HEAD"): "c" * 40,
        }

        def latest_release(repo):
            releases.append(repo)
            return "v9.1.0", {"source": "online"}

        def revision(source):
            revisions.append(source)
            return {"commit": values[(source["repo"], source["ref"])]}

        result = resolver.resolve_upstreams(
            {"CPA_REPO": "example/cpa", "SUB2API_REPO": "example/sub2api",
             "CPAMP_REPO": "example/cpamp"}, latest_release, revision)

        self.assertEqual(result, {
            "cpa_commit": "a" * 40, "cpa_version": "v9.1.0",
            "sub2api_commit": "b" * 40, "cpamp_commit": "c" * 40,
        })
        self.assertEqual(releases, ["example/cpa"])
        self.assertEqual(revisions, [
            {"repo": "example/cpa", "ref": "refs/tags/v9.1.0"},
            {"repo": "example/sub2api", "ref": "HEAD"},
            {"repo": "example/cpamp", "ref": "HEAD"},
        ])

    def test_resolver_uses_release_module_defaults_for_empty_actions_variables(self):
        resolver = load_script("resolve_upstreams.py")
        defaults = {
            "CPA_REPO": "router-for-me/CLIProxyAPI",
            "SUB2API_REPO": "Wei-Shaw/sub2api",
            "CPAMP_REPO": "cpamp-hq/cpamp",
        }
        env = {key: "" for key in defaults}
        revisions = []
        commits = {
            (defaults["CPA_REPO"], "refs/tags/v9.1.0"): "a" * 40,
            (defaults["SUB2API_REPO"], "HEAD"): "b" * 40,
            (defaults["CPAMP_REPO"], "HEAD"): "c" * 40,
        }

        result = resolver.resolve_upstreams(
            env,
            lambda repo: ("v9.1.0", {"source": "online"}),
            lambda source: revisions.append(source) or {
                "commit": commits[(source["repo"], source["ref"])],
            },
            default_repositories=defaults,
        )

        self.assertEqual(revisions, [
            {"repo": defaults["CPA_REPO"], "ref": "refs/tags/v9.1.0"},
            {"repo": defaults["SUB2API_REPO"], "ref": "HEAD"},
            {"repo": defaults["CPAMP_REPO"], "ref": "HEAD"},
        ])
        self.assertEqual(result["cpa_commit"], "a" * 40)
        self.assertEqual(result["sub2api_commit"], "b" * 40)
        self.assertEqual(result["cpamp_commit"], "c" * 40)

    def test_resolver_fails_closed_on_invalid_repository_or_revision(self):
        resolver = load_script("resolve_upstreams.py")
        repositories = {"CPA_REPO": "example/cpa", "SUB2API_REPO": "example/sub2api",
                        "CPAMP_REPO": "example/cpamp"}
        with self.assertRaises(ValueError):
            resolver.resolve_upstreams({**repositories, "CPA_REPO": "https://example/cpa"},
                                       lambda _repo: ("v1", None), lambda _source: {"commit": "a" * 40})
        with self.assertRaises(ValueError):
            resolver.resolve_upstreams(repositories, lambda _repo: ("v1", {"source": "online"}),
                                       lambda _source: {"commit": "not-a-commit"})

    def test_output_writer_rejects_newline_injection(self):
        resolver = load_script("resolve_upstreams.py")
        with self.assertRaises(ValueError):
            resolver.write_outputs("unused", {
                "cpa_commit": "a" * 40, "cpa_version": "v1\nother=value",
                "sub2api_commit": "b" * 40, "cpamp_commit": "c" * 40,
            })

    def test_keepalive_contract_tracks_gateway_config_and_bounds(self):
        import build_sub2api_release as release
        source = 'viper.AutomaticEnv()\nviper.SetEnvKeyReplacer(strings.NewReplacer(".", "_"))\n'
        for field, name in [('StreamKeepaliveInterval', 'stream_keepalive_interval'),
                            ('ImageStreamKeepaliveInterval', 'image_stream_keepalive_interval'),
                            ('ImageNonstreamKeepaliveInterval', 'image_nonstream_keepalive_interval')]:
            source += (f'{field} int \x60mapstructure:"{name}"\x60\n'
                       f'viper.SetDefault("gateway.{name}", 17)\n'
                       f'if c.Gateway.{field} < 0 {{ return err }}\n'
                       f'if c.Gateway.{field} != 0 && (c.Gateway.{field} < 7 || c.Gateway.{field} > 73) {{ return err }}\n')
        parsed = release._stream_keepalive_contract(source)
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed['GATEWAY_IMAGE_NONSTREAM_KEEPALIVE_INTERVAL'],
                         {'default': 17, 'min': 7, 'max': 73, 'allow_zero': True})
        for original, changed in [('viper.AutomaticEnv()', '// viper.AutomaticEnv()'),
                                  ('StreamKeepaliveInterval int', 'Other int'),
                                  ('!= 0', '== 0'), ('> 73', '> 9'),
                                  ('".", "_"', '".", "-"'), ('viper.SetDefault', '// viper.SetDefault'),
                                  ('< 0', '< -1')]:
            with self.subTest(change=changed), self.assertRaises(release.ContractError):
                release._stream_keepalive_contract(source.replace(original, changed, 1))
        with self.assertRaises(release.ContractError):
            release._stream_keepalive_contract(source + source)

    def test_response_allowlist_is_read_from_the_resolved_gateway_sources(self):
        import build_sub2api_release as release
        texts = {
            'responseheaders.go': '''
var defaultAllowed = map[string]struct{}{
    "content-type": {}, // "x-cpa-route-id": {},
}
func CompileHeaderFilter(cfg config.ResponseHeaderConfig) *CompiledHeaderFilter {
 if cfg.Enabled { for _, key := range cfg.AdditionalAllowed { allowed[normalized] = struct{}{} } }
 if cfg.Enabled { for _, key := range cfg.ForceRemove { forceRemove[normalized] = struct{}{} } }
}
func FilterHeaders(src http.Header, filter *CompiledHeaderFilter) http.Header {
 if _, blocked := filter.forceRemove[lower]; blocked { continue }
 if _, ok := filter.allowed[lower]; !ok { continue }
}
''',
            'config.go': '''
viper.SetDefault("security.response_headers.enabled", true)
viper.SetDefault("security.response_headers.additional_allowed", []string{})
viper.SetDefault("security.response_headers.force_remove", []string{})
''',
            'response_header_filter.go': 'return responseheaders.CompileHeaderFilter(cfg.Security.ResponseHeaders)',
            'openai_gateway_service.go': 'responseHeaderFilter: compileResponseHeaderFilter(cfg),',
            'openai_gateway_passthrough.go': 'writeOpenAIPassthroughResponseHeaders(dst, src, s.responseHeaderFilter)\nresponseheaders.WriteFilteredHeaders(dst, src, filter)',
            'openai_gateway_response_handling.go': 'responseheaders.WriteFilteredHeaders(dst, src, s.responseHeaderFilter)',
        }
        def derive():
            return release._route_header_contract(texts)
        self.assertFalse(derive()['default_allowed'])
        self.assertTrue(derive()['configurable'])
        self.assertFalse(derive()['image_retry_default_allowed'])
        texts['config.go'] = texts['config.go'].replace('additional_allowed", []string{}',
                                                        'additional_allowed", []string{"X-CPA-Image-Retried"}')
        self.assertTrue(derive()['image_retry_default_allowed'])
        self.assertFalse(derive()['default_allowed'])
        texts['config.go'] = texts['config.go'].replace('force_remove", []string{}',
                                                        'force_remove", []string{"x-cpa-image-retried"}')
        self.assertFalse(derive()['image_retry_default_allowed'])
        texts['config.go'] = texts['config.go'].replace('force_remove", []string{"x-cpa-image-retried"}',
                                                        'force_remove", []string{}')
        texts['responseheaders.go'] = texts['responseheaders.go'].replace('// ', '')
        self.assertTrue(derive()['default_allowed'])
        texts['config.go'] = texts['config.go'].replace('force_remove", []string{}',
                                                        'force_remove", []string{"X-CPA-Route-ID"}')
        self.assertFalse(derive()['default_allowed'])
        texts['config.go'] = texts['config.go'].replace('enabled", true', 'enabled", false')
        self.assertTrue(derive()['default_allowed'])
        self.assertFalse(derive()['enabled_by_default'])
        self.assertFalse(derive()['image_retry_default_allowed'])
        texts['openai_gateway_passthrough.go'] = '// responseheaders.WriteFilteredHeaders(dst, src, filter)'
        with self.assertRaises(release.ContractError):
            derive()

    def test_contract_checker_requires_exact_commit_and_online_complete_report(self):
        checker = load_script("check_upstream_contract.py")
        commit = "d" * 40
        calls = []

        def verify(**kwargs):
            calls.append(kwargs)
            return {
                "refs": {"example/sub2api": commit}, "all_online": True,
                "platforms": {"openai": "openai"}, "header_blocked": {"authorization"},
                "header_platforms": {"openai"}, "v8_providers": {"codex": "codex-api-key"},
            }

        report = checker.check_contract(commit, "example/sub2api", verify)
        self.assertTrue(report["all_online"])
        self.assertEqual(calls, [{"sub2api_ref": commit, "offline": False, "current": True}])

        with self.assertRaises(ValueError):
            checker.check_contract(commit, "example/sub2api",
                                   lambda **_kwargs: {"refs": {}, "all_online": False})

    def test_contract_checker_retries_only_transient_source_transport_failures(self):
        checker = load_script("check_upstream_contract.py")
        commit = "d" * 40
        calls = []
        pauses = []

        def verify(**_kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("读取 GitHub 源码失败：URLError https://raw.githubusercontent.com/example/source")
            return {
                "refs": {"example/sub2api": commit}, "all_online": True,
                "platforms": {"openai": "openai"}, "header_blocked": {"authorization"},
                "header_platforms": {"openai"}, "v8_providers": {"codex": "codex-api-key"},
            }

        result = checker.check_contract(commit, "example/sub2api", verify, sleep=pauses.append)
        self.assertTrue(result["all_online"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(pauses, [1.0])

        with self.assertRaises(RuntimeError):
            checker.check_contract(
                commit, "example/sub2api",
                lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("upstream contract schema drift")),
                sleep=pauses.append,
            )
        self.assertEqual(pauses, [1.0])

    def test_ci_error_detail_is_actionable_and_redacts_credentials(self):
        checker = load_script("check_upstream_contract.py")
        error = RuntimeError(
            "Authorization: Bearer ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 "
            "读取 GitHub 源码失败：URLError https://raw.githubusercontent.com/example/file"
        )
        detail = checker.safe_error_detail(error)
        self.assertIn("URLError", detail)
        self.assertIn("raw.githubusercontent.com", detail)
        self.assertNotIn("ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456", detail)
        for value in ("Basic privatevalue", "github_pat_privatevalue", "password=privatevalue",
                      '"access_token": "privatevalue value"', 'https://u:privatevalue@github.com/org/repo',
                      'http://example.invalid/?api_key=privatevalue', 'Authorization: Bearer privatevalue'):
            with self.subTest(value=value):
                self.assertNotIn("privatevalue", checker.safe_error_detail(ValueError(value)))
        self.assertFalse(checker.is_transient_source_error(RuntimeError("读取 GitHub 源码失败：URLError certificate verify failed")))

    def test_cached_release_metadata_does_not_select_a_build_revision(self):
        resolver = load_script("resolve_upstreams.py")
        repositories = {key: "example/" + key for key in resolver.REPOSITORY_KEYS}
        with self.assertRaisesRegex(ValueError, "online"):
            resolver.resolve_upstreams(repositories, lambda _repo: ("v1", {"source": "cache"}),
                                       lambda _: self.fail("must not resolve a stale tag"))

    def test_workflow_scripts_import_root_helpers_when_run_from_a_clean_cwd(self):
        import os
        import subprocess
        import sys
        import tempfile
        # The workflow runs ``python scripts/<name>.py`` from the checkout root.
        # Python then puts scripts/, not the repo root, on sys.path. The scripts
        # import build_sub2api_release/dynamic_source_contract, so a regression
        # here fails both resolve and contract-check jobs before any build.
        env = {**os.environ, "CPA_REPO": "not-a-valid-repository",
               "SUB2API_REPO": "example/sub2api", "CPAMP_REPO": "example/cpamp"}
        env.pop("PYTHONPATH", None)
        for script, expected_error in (
                ("resolve_upstreams.py", "ValueError"),
                ("check_upstream_contract.py", "ValueError")):
            with tempfile.TemporaryDirectory(prefix="cpa2sub2api-ci-script-") as tmp:
                result = subprocess.run(
                    [sys.executable, str(ROOT / "scripts" / script)],
                    cwd=tmp, env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(expected_error, result.stderr)
            self.assertNotIn("ModuleNotFoundError", result.stderr)

    def test_ci_entry_points_import_project_from_isolated_python(self):
        import os
        import subprocess
        import sys
        for filename in ("resolve_upstreams.py", "check_upstream_contract.py"):
            result = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / filename)],
                                    env=dict(os.environ, CPA_REPO="invalid::", SUB2API_COMMIT="invalid"),
                                    cwd=ROOT.parent, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("ValueError", result.stderr)
            self.assertNotIn("ModuleNotFoundError", result.stderr)

    def test_contract_checker_binds_all_resolved_source_revisions(self):
        checker = load_script("check_upstream_contract.py")
        commits = {"example/cpa": "a" * 40,
                   "example/sub2api": "b" * 40,
                   "example/cpamp": "c" * 40}
        calls = []

        def verify(**kwargs):
            calls.append(kwargs)
            return {
                "refs": commits, "all_online": True,
                "platforms": {"openai": "openai"}, "header_blocked": {"authorization"},
                "header_platforms": {"openai"}, "v8_providers": {"codex": "codex-api-key"},
            }

        checker.check_contract(
            commits["example/sub2api"], "example/sub2api", verify,
            cpa_commit=commits["example/cpa"], cpa_repo="example/cpa",
            cpamp_commit=commits["example/cpamp"], cpamp_repo="example/cpamp")
        self.assertEqual(calls, [{
            "sub2api_ref": commits["example/sub2api"],
            "cpa_ref": commits["example/cpa"],
            "cpamp_ref": commits["example/cpamp"],
            "offline": False, "current": True,
        }])

        stale_refs = {**commits, "example/cpamp": "d" * 40}
        with self.assertRaises(ValueError):
            checker.check_contract(
                commits["example/sub2api"], "example/sub2api",
                lambda **_kwargs: {
                    "refs": stale_refs, "all_online": True,
                    "platforms": {"openai": "openai"},
                    "header_blocked": {"authorization"},
                    "header_platforms": {"openai"},
                    "v8_providers": {"codex": "codex-api-key"},
                },
                cpa_commit=commits["example/cpa"], cpa_repo="example/cpa",
                cpamp_commit=commits["example/cpamp"], cpamp_repo="example/cpamp")

        with self.assertRaises(ValueError):
            checker.check_contract(
                commits["example/sub2api"], "example/sub2api", verify,
                cpa_commit=commits["example/cpa"], cpa_repo="example/cpa")

    def test_release_verifier_uses_explicit_cpa_and_cpamp_commit_refs(self):
        from unittest.mock import patch

        path = ROOT / "build_sub2api_release.py"
        spec = importlib.util.spec_from_file_location("build_sub2api_release_exact_pins", path)
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        dynamic = importlib.import_module("dynamic_source_contract")
        refs = {"example/cpa": "a" * 40,
                "example/cpamp": "c" * 40,
                "example/sub2api": "b" * 40}

        def resolve(source):
            return {"commit": source["ref"] if source["ref"] != "HEAD" else refs[source["repo"]]}

        with patch.object(release, "CPA_REPO", "example/cpa"), \
             patch.object(release, "CPAMP_REPO", "example/cpamp"), \
             patch.object(release, "SUB2API_REPO", "example/sub2api"), \
             patch.object(dynamic, "resolve_revision", side_effect=resolve):
            actual, target = release._current_revisions(
                refs["example/sub2api"], cpa_ref=refs["example/cpa"],
                cpamp_ref=refs["example/cpamp"])

        self.assertEqual(actual, refs)
        self.assertEqual(target, refs["example/sub2api"])

    def test_release_checks_real_adapter_and_reuses_published_manifest(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        jobs = workflow.split("  build:\n", 1)[1]
        build, watcher = jobs.split("  config-sync:\n", 1)
        self.assertIn("image_digest: ${{ steps.publish.outputs.digest }}", build)
        self.assertLess(build.index("CPA2SUB2API_TEST_CPA_BINARY="), build.index("id: publish"))
        self.assertIn('CPA2SUB2API_TEST_CPA_COMMIT="$EXPECTED_COMMIT"', build)
        self.assertIn("--network none", build)
        command = next(line for line in build.replace(chr(92) + chr(10), " ").splitlines()
                       if line.strip().startswith("docker run --rm --network none"))
        self.assertEqual(shlex.split(command), [
            "docker", "run", "--rm", "--network", "none",
            "--mount", "type=bind,source=$source_dir,target=/src,readonly", "-w", "/src",
            "-e", "PYTHONPATH=/src", "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "CPA2SUB2API_TEST_CPA_BINARY=/CLIProxyAPI/CLIProxyAPI",
            "-e", "CPA2SUB2API_TEST_CPA_COMMIT=$EXPECTED_COMMIT",
            "--entrypoint", "python", "cpa2sub2api-ci:${GITHUB_SHA}",
            "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py",
        ])
        self.assertIn("unittest discover -s tests -p 'test_*.py'", build)
        self.assertIn("${{ needs.build.outputs.image_digest }}", watcher)
        self.assertIn("ghcr.io/${GITHUB_REPOSITORY,,}@$digest", watcher)
        self.assertNotIn("ghcr.io/${GITHUB_REPOSITORY,,}:latest", watcher)

    def test_release_workflow_checks_three_resolved_commits_and_ignores_tutorial_changes(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        contract_step = workflow.split("- name: 检查 Sub2API 上游配置与请求契约", 1)[1].split("run: python scripts/check_upstream_contract.py", 1)[0]
        for value in ("CPA_COMMIT: ${{ steps.resolve.outputs.cpa_commit }}",
                      "SUB2API_COMMIT: ${{ steps.resolve.outputs.sub2api_commit }}",
                      "CPAMP_COMMIT: ${{ steps.resolve.outputs.cpamp_commit }}"):
            self.assertIn(value, contract_step)

        push = workflow.split("  push:", 1)[1].split("  pull_request:", 1)[0]
        pull_request = workflow.split("  pull_request:", 1)[1].split("  workflow_dispatch:", 1)[0]
        self.assertIn('"tutorial.html"', push)
        self.assertIn('"tutorial.html"', pull_request)
        for key in ("cpa", "sub2api", "cpamp"):
            self.assertIn(key.upper() + "_REPO: ${{ steps.resolve.outputs." + key + "_repo }}", contract_step)
            repo_arg = key.upper() + "_REPO=${{ needs.resolve.outputs." + key + "_repo }}"
            commit_arg = key.upper() + "_SOURCE_COMMIT=${{ needs.resolve.outputs." + key + "_commit }}"
            self.assertEqual(workflow.count(repo_arg), 2)
            self.assertEqual(workflow.count(commit_arg), 3)
            build = workflow.split("  build:\n", 1)[1].split("  config-sync:\n", 1)[0]
            filter_job = workflow.split("  filter:\n", 1)[1]
            self.assertEqual(build.count(commit_arg), 2)
            self.assertEqual(filter_job.count(commit_arg), 1)
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("codeload.github.com/${CPA_REPO}/tar.gz/${CPA_SOURCE_COMMIT}", dockerfile)


if __name__ == "__main__":
    unittest.main()
