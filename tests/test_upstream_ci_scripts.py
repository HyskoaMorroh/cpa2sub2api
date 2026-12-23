import importlib.util
import os
import re
import subprocess
import sys
import tempfile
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
    def test_workflow_scripts_import_root_helpers_when_run_from_a_clean_cwd(self):
        # The workflow runs ``python scripts/<name>.py`` from the checkout root.
        # Python then puts scripts/, not the repo root, on sys.path. The scripts
        # import build_sub2api_release/dynamic_source_contract, so a regression
        # here fails both resolve and contract-check jobs before any build.
        env = {**os.environ, "CPA_REPO": "not-a-valid-repository",
               "SUB2API_REPO": "example/sub2api", "CPAMP_REPO": "example/cpamp"}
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
            ("example/cpa", "v9.1.0"): "a" * 40,
            ("example/sub2api", "HEAD"): "b" * 40,
            ("example/cpamp", "HEAD"): "c" * 40,
        }

        def latest_release(repo):
            releases.append(repo)
            return "v9.1.0", {"source": "fixture"}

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
            {"repo": "example/cpa", "ref": "v9.1.0"},
            {"repo": "example/sub2api", "ref": "HEAD"},
            {"repo": "example/cpamp", "ref": "HEAD"},
        ])

    def test_resolver_fails_closed_on_invalid_repository_or_revision(self):
        resolver = load_script("resolve_upstreams.py")
        repositories = {"CPA_REPO": "example/cpa", "SUB2API_REPO": "example/sub2api",
                        "CPAMP_REPO": "example/cpamp"}
        with self.assertRaises(ValueError):
            resolver.resolve_upstreams({**repositories, "CPA_REPO": "https://example/cpa"},
                                       lambda _repo: ("v1", None), lambda _source: {"commit": "a" * 40})
        with self.assertRaises(ValueError):
            resolver.resolve_upstreams(repositories, lambda _repo: ("v1", None),
                                       lambda _source: {"commit": "not-a-commit"})

    def test_output_writer_rejects_newline_injection(self):
        resolver = load_script("resolve_upstreams.py")
        with self.assertRaises(ValueError):
            resolver.write_outputs("unused", {
                "cpa_commit": "a" * 40, "cpa_version": "v1\nother=value",
                "sub2api_commit": "b" * 40, "cpamp_commit": "c" * 40,
            })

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


if __name__ == "__main__":
    unittest.main()
