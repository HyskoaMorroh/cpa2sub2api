"""A direct rebuild must pin to the live image binary, never a newer upstream HEAD."""
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import build_sub2api_release as release
import official_cpa_runtime as runtime


class RebuildPinTests(unittest.TestCase):
    def test_direct_rebuild_overrides_head_with_embedded_binary_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "config.yaml"
            source.write_text("{}", encoding="utf-8")
            process = runtime.OfficialRuntime(
                root / "state", source, consumer_binary="/unused/CLIProxyAPI")
            staged = {"source_sha256": "staged-source", "binding": {},
                      "cpa_sources": {release.CPA_REPO: "a" * 40}}
            env = {
                "CPA_REPO": "fixture/cpa",
                "CPAMP_REPO": "fixture/cpamp",
                "SUB2API_REPO": "fixture/sub2api",
                "CPA_SOURCE_REF": "b" * 40,
                "CPA2SUB2API_ALLOW_SOURCE_PIN": "1",
            }
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(process, "_probe_consumer_binary",
                                 return_value=re.search(
                                     r"CLIProxyAPI Version:\s*(\S+).*?Commit:\s*([0-9a-f]+)",
                                     "CLIProxyAPI Version: v8.1.41, Commit: " + "a" * 40)) as probe, \
                    patch.object(runtime, "load_bundle",
                                 side_effect=[{"binding": {}}, staged, {"binding": {}}]), \
                    patch.object(process, "_source_matches", return_value=True), \
                    patch.object(runtime, "activate_bundle") as activate, \
                    patch.object(runtime.subprocess, "run",
                                 return_value=Mock(returncode=0)) as builder:
                process.rebuild_from_source()

            probe.assert_called_once_with()
            called_env = builder.call_args.kwargs["env"]
            self.assertEqual(called_env["CPA_SOURCE_REF"], "a" * 40)
            self.assertEqual(called_env["CPA2SUB2API_ALLOW_SOURCE_PIN"], "1")
            activate.assert_called_once()

    def test_rebuild_never_activates_a_replaced_or_unverifiable_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "config.yaml"
            source.write_text("{}", encoding="utf-8")
            process = runtime.OfficialRuntime(
                root / "state", source, consumer_binary="/unused/CLIProxyAPI")
            env = {"CPA_REPO": release.CPA_REPO, "CPAMP_REPO": "fixture/cpamp",
                   "SUB2API_REPO": "fixture/sub2api"}
            for refs in ({release.CPA_REPO: "b" * 40}, {}, {"other/cpa": "a" * 40}):
                staged = {"binding": {}, "cpa_sources": refs}
                with self.subTest(refs=refs), patch.dict(os.environ, env, clear=True), \
                        patch.object(process, "_probe_consumer_binary", return_value=(None, "v1.0.0", "a" * 40)), \
                        patch.object(runtime, "load_bundle", side_effect=[{"binding": {}}, staged, {}]), \
                        patch.object(process, "_source_matches", return_value=True), \
                        patch.object(runtime, "activate_bundle") as activate, \
                        patch.object(runtime.subprocess, "run", return_value=Mock(returncode=0)):
                    with self.assertRaisesRegex(runtime.OfficialRuntimeError, "official_cpa_(binary_commit_mismatch|source_identity_unverified)"):
                        process.rebuild_from_source()
                    activate.assert_not_called()

    def test_automatic_adoption_checks_cached_binary_before_changing_current(self):
        with tempfile.TemporaryDirectory() as directory:
            process = runtime.OfficialRuntime(Path(directory), consumer_binary="/unused/CLIProxyAPI")
            process.binary_commit = "a" * 40
            process.binary_version = "v1.0.0"
            for ref, valid in (("a" * 40, True), ("b" * 40, False), ("v1.0.0", True), ("v1.0.1", False), (None, False)):
                staged = {"binding": {}, "cpa_sources": {release.CPA_REPO: ref}}
                with self.subTest(ref=ref), patch.object(runtime, "load_bundle", side_effect=[{}, staged, staged]), \
                        patch.object(process, "_source_matches", side_effect=[False, True]), \
                        patch.object(runtime, "activate_bundle") as activate, \
                        patch.object(process, "_probe_consumer_binary") as probe:
                    if valid:
                        self.assertIs(process.bound_bundle(), staged)
                        activate.assert_called_once_with(staged, process.state_dir)
                    else:
                        with self.assertRaises(runtime.OfficialRuntimeError):
                            process.bound_bundle()
                        activate.assert_not_called()
                    probe.assert_not_called()

    def test_consumer_binary_without_full_commit_fails_before_building(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "config.yaml"
            source.write_text("{}", encoding="utf-8")
            process = runtime.OfficialRuntime(
                root / "state", source, consumer_binary="/unused/CLIProxyAPI")
            env = {"CPA_REPO": "fixture/cpa", "CPAMP_REPO": "fixture/cpamp",
                   "SUB2API_REPO": "fixture/sub2api"}
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(process, "_probe_consumer_binary",
                                 return_value=re.search(
                                     r"CLIProxyAPI Version:\s*(\S+).*?Commit:\s*([0-9a-f]+)",
                                     "CLIProxyAPI Version: v8.1.41, Commit: abc1234")), \
                    patch.object(runtime.subprocess, "run") as builder:
                with self.assertRaisesRegex(runtime.OfficialRuntimeError,
                                            "official_cpa_binary_commit_unverified"):
                    process.rebuild_from_source()
            builder.assert_not_called()


if __name__ == "__main__":
    unittest.main()
