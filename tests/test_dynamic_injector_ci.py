"""Contract tests for the dynamic cpa-injector filter image pipeline.

These tests never talk to GitHub, Docker or cpa-injector itself. They pin the
workflow/Dockerfile/dockerignore contract and exercise the artifact verifier
against synthetic checkouts, manifests and snapshot trees.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "docker-publish.yml"
DOCKERFILE = ROOT / "filter" / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"
GITIGNORE = ROOT / ".gitignore"
ROOT_DOCKERFILE = ROOT / "Dockerfile"

CORE_SUBDIR = "tools/agentrouter-codex-filter"
INJECTOR_REPO = "example/cpa-injector"
SOURCE_NAMES = (
    "magpie-compress-core",
    "magpie-save-xingchi-100",
    "magpie-pirten-turn-guard",
)
REFERENCE_NAMES = (
    "cc-haha",
    "agentrouter",
    "headroom",
    "cli-proxy-api",
    "cpamp",
    "sub2api",
)
UPSTREAMS = {"cpa": "a" * 40, "cpamp": "b" * 40, "sub2api": "c" * 40}
COMMIT_SHA_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")
TURN_WINDOW_FILES = (
    "turn-window/README.md",
    "turn-window/adaptive-limits.mjs",
    "turn-window/channel-config.js",
    "turn-window/control-service.mjs",
    "turn-window/gateway-url.mjs",
    "turn-window/integration-manifest.json",
    "turn-window/package.json",
    "turn-window/page/boot.js",
    "turn-window/page/icon.svg",
    "turn-window/page/index.html",
    "turn-window/page/ui.css",
    "turn-window/page/ui.html",
    "turn-window/page/ui.js",
    "turn-window/provider-config.mjs",
    "turn-window/source.json",
    "turn-window/turn-window-provider.mjs",
    "turn-window/turn-window.core.js",
    "turn-window/vendor/tokenx.js",
    "turn-window/vendor/tokenx.LICENSE",
)


def load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def workflow_document():
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = data.get("on")
    if triggers is None:
        triggers = data.get(True)
    return data, triggers


def steps_of(data, job):
    return data["jobs"][job].get("steps", [])


def step_with_use(data, job, needle):
    matches = [step for step in steps_of(data, job) if needle in str(step.get("uses", ""))]
    if len(matches) != 1:
        raise AssertionError("expected exactly one %s step in %s, found %d" % (needle, job, len(matches)))
    return matches[0]


def step_with_run(data, job, needle):
    matches = [step for step in steps_of(data, job) if needle in str(step.get("run", ""))]
    if len(matches) != 1:
        raise AssertionError("expected exactly one %r step in %s, found %d" % (needle, job, len(matches)))
    return matches[0]


def dockerignore_last_match(lines, path):
    """Small approximation of Docker's last-match-wins ignore matcher."""
    last = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        negated = stripped.startswith("!")
        pattern = stripped[1:] if negated else stripped
        regex = []
        cursor = 0
        while cursor < len(pattern):
            char = pattern[cursor]
            if char == "*":
                if cursor + 1 < len(pattern) and pattern[cursor + 1] == "*":
                    regex.append(".*")
                    cursor += 2
                    if cursor < len(pattern) and pattern[cursor] == "/":
                        cursor += 1
                    continue
                regex.append("[^/]*")
            elif char == "?":
                regex.append("[^/]")
            else:
                regex.append(re.escape(char))
            cursor += 1
        if re.match("^" + "".join(regex) + "$", path):
            last = (index, negated, pattern)
    return last


def git(cwd, *args):
    result = subprocess.run(["git", "-C", str(cwd), *args],
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), result.stderr.strip()))
    return result.stdout


def write_file(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Path.write_text(newline=...) is Python 3.10+; the workflow's test matrix
    # still includes 3.9, so open the file explicitly instead.
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


class WorkflowAndImageContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow_text = WORKFLOW.read_text(encoding="utf-8")
        cls.dockerfile = DOCKERFILE.read_text(encoding="utf-8")
        cls.data, cls.triggers = workflow_document()

    def test_triggers_keep_existing_events_and_add_injector_dispatch(self):
        self.assertEqual(set(self.triggers), {"schedule", "push", "pull_request",
                                              "workflow_dispatch", "repository_dispatch"})
        self.assertEqual(self.triggers["repository_dispatch"], {"types": ["injector-updated"]})
        push = self.triggers["push"]
        self.assertEqual(set(push["branches"]), {"master", "main"})
        self.assertEqual(push["tags"], ["v*"])
        for ignored in ("docs/**", "tutorial.html", "README.md"):
            self.assertIn(ignored, push["paths-ignore"])
        self.assertIn("pull_request", self.triggers)
        self.assertEqual(self.triggers["pull_request"]["branches"], ["master", "main"])
        self.assertIn("platforms", self.triggers["workflow_dispatch"]["inputs"])
        self.assertIn("legacy_regressions", self.triggers["workflow_dispatch"]["inputs"])
        concurrency = self.data["concurrency"]
        self.assertTrue(concurrency["cancel-in-progress"])
        self.assertIn("repository_dispatch", concurrency["group"])
        self.assertIn("'injector'", concurrency["group"])
        self.assertIn("'release'", concurrency["group"])

    def test_resolve_job_dynamically_resolves_injector_commit_and_repo(self):
        resolve = self.data["jobs"]["resolve"]
        self.assertIn("injector_commit", resolve["outputs"])
        self.assertIn("injector_repo", resolve["outputs"])
        step = resolve["steps"][1]
        self.assertEqual(step.get("id"), "resolve")
        self.assertEqual(step["env"]["CPA_INJECTOR_REPO"], "${{ vars.CPA_INJECTOR_REPO }}")
        self.assertEqual(step["run"], "python scripts/resolve_upstreams.py")
        self.assertNotRegex(self.workflow_text, r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")
        # The repository default lives in resolve_upstreams.py; the workflow
        # must only pass the repository variable/expression and resolved ref.
        self.assertNotIn("repository: HyskoaMorroh", self.workflow_text)

    def test_injector_job_checks_out_public_repo_and_runs_npm_lifecycle(self):
        job = self.data["jobs"]["injector"]
        self.assertEqual(job["needs"], ["resolve"])
        self.assertEqual(job["permissions"], {"contents": "read"})
        self.assertEqual(job["env"], {"CPA_IMAGE_PYTHON": "python3"})
        checkout = next(step for step in job["steps"]
                        if "actions/checkout@" in str(step.get("uses", ""))
                        and step.get("with", {}).get("repository"))
        self.assertEqual(checkout["with"]["repository"], "${{ needs.resolve.outputs.injector_repo }}")
        self.assertEqual(checkout["with"]["ref"], "${{ needs.resolve.outputs.injector_commit }}")
        self.assertEqual(checkout["with"]["path"], "injector-src")
        self.assertIs(checkout["with"]["persist-credentials"], False)
        self.assertNotIn("token", checkout["with"])
        job_text = yaml.safe_dump(job, allow_unicode=True, sort_keys=False)
        self.assertNotIn("secrets.", job_text)
        self.assertNotIn("actions/cache", job_text)
        self.assertIn("git -C injector-src rev-parse HEAD", job_text)
        step = step_with_run(self.data, "injector", "verify_injector_artifact.py source")
        self.assertIn("--checkout injector-src", step["run"])
        self.assertIn("--expected-commit \"$INJECTOR_COMMIT\"", step["run"])
        self.assertIn("cp -a injector-src/tools/agentrouter-codex-filter/.", step["run"])
        self.assertIn("rm -rf \"$dst\"", step["run"])

        npm_ci = step_with_run(self.data, "injector", "npm ci")
        self.assertEqual(npm_ci["run"], "npm ci --no-audit --no-fund")
        self.assertEqual(npm_ci["working-directory"], "third_party/cpa-injector")
        pillow = step_with_run(self.data, "injector", "python3-pil")
        for token in ("sudo apt-get update", "python3-pil", "python3 -c 'import PIL"):
            self.assertIn(token, pillow["run"])
        build_step = step_with_run(self.data, "injector", "scripts/retry_command.py")
        self.assertIn("--retries 3", build_step["run"])
        self.assertIn("--backoff-seconds 10", build_step["run"])
        self.assertIn("--cwd third_party/cpa-injector -- npm run build", build_step["run"])
        self.assertNotIn("working-directory", build_step)
        npm_test = next(step for step in job["steps"] if step.get("run") == "npm test")
        self.assertEqual(npm_test["working-directory"], "third_party/cpa-injector")
        setup_node = step_with_use(self.data, "injector", "actions/setup-node@v4")
        self.assertEqual(str(setup_node["with"]["node-version"]), "24")
        step_order = [id(step) for step in job["steps"]]
        self.assertLess(step_order.index(id(setup_node)), step_order.index(id(npm_ci)))
        self.assertLess(step_order.index(id(pillow)), step_order.index(id(npm_ci)))
        self.assertLess(step_order.index(id(npm_ci)), step_order.index(id(build_step)))
        self.assertLess(step_order.index(id(build_step)), step_order.index(id(npm_test)))
        # Only npm run build is retried; tests and verification are fail-fast.
        self.assertEqual(self.workflow_text.count("scripts/retry_command.py"), 1)
        self.assertNotIn("retry", npm_test["run"].lower())
        build_verifier = step_with_run(self.data, "injector", "verify_injector_artifact.py build")
        self.assertIn("--write-build-info", build_verifier["run"])
        self.assertIn("--checkout injector-src", build_verifier["run"])
        self.assertGreater(step_order.index(id(build_verifier)), step_order.index(id(npm_test)))
        artifact_verifier = step_with_run(self.data, "injector", "verify_injector_artifact.py artifact")
        self.assertGreater(step_order.index(id(artifact_verifier)), step_order.index(id(build_verifier)))
        for name in ("CPA_COMMIT", "CPAMP_COMMIT", "SUB2API_COMMIT"):
            self.assertIn("--upstream", build_verifier["run"])
            self.assertIn(name, build_verifier["env"])
            self.assertIn(name, artifact_verifier["env"])

        upload = step_with_use(self.data, "injector", "actions/upload-artifact@v4")
        self.assertEqual(upload["with"]["name"], "cpa-injector-core")
        self.assertEqual(upload["with"]["path"], "third_party/cpa-injector")
        self.assertIs(upload["with"]["include-hidden-files"], True)
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        self.assertIn(".runtime/upstreams", job_text)
        self.assertIn("node_modules", job_text)
        self.assertIn("upstream-sync.lock", job_text)

    def test_filter_job_is_independent_and_publishes_tagged_images(self):
        job = self.data["jobs"]["filter"]
        self.assertEqual(set(job["needs"]), {"resolve", "test", "injector"})
        self.assertNotIn("build", job["needs"])
        self.assertNotIn("if", job)
        self.assertEqual(job["permissions"]["packages"], "write")
        self.assertEqual(job["permissions"]["contents"], "read")
        download = step_with_use(self.data, "filter", "actions/download-artifact@v4")
        self.assertEqual(download["with"]["name"], "cpa-injector-core")
        self.assertEqual(download["with"]["path"], "third_party/cpa-injector")
        verifier = step_with_run(self.data, "filter", "verify_injector_artifact.py artifact")
        self.assertIn("--expected-commit \"$INJECTOR_COMMIT\"", verifier["run"])
        self.assertNotIn("--checkout", verifier["run"])
        for name in ("INJECTOR_REPO", "INJECTOR_COMMIT", "CPA_COMMIT", "CPAMP_COMMIT", "SUB2API_COMMIT"):
            self.assertIn(name, verifier["env"])

        meta = step_with_use(self.data, "filter", "docker/metadata-action@v5")
        images = meta["with"]["images"]
        self.assertIn("ghcr.io/${{ github.repository }}-filter", images)
        self.assertIn("format('{0}/{1}-filter', env.DOCKERHUB_USER, env.DOCKERHUB_REPO)", images)
        self.assertIn("flavor: latest=false", yaml.safe_dump(meta["with"]))
        tags = [line.strip() for line in meta["with"]["tags"].splitlines() if line.strip()]
        self.assertEqual(tags, ["type=raw,value=latest,enable={{is_default_branch}}",
                                "type=sha,prefix=sha-,format=long"])
        labels = meta["with"]["labels"]
        for expected in (
            "io.cpa2sub2api.source.injector=${{ needs.resolve.outputs.injector_commit }}",
            "io.cpa2sub2api.source.cpa=${{ needs.resolve.outputs.cpa_commit }}",
            "io.cpa2sub2api.source.cpamp=${{ needs.resolve.outputs.cpamp_commit }}",
            "io.cpa2sub2api.source.sub2api=${{ needs.resolve.outputs.sub2api_commit }}",
        ):
            self.assertIn(expected, labels)

        publish = step_with_use(self.data, "filter", "docker/build-push-action@v6")
        self.assertEqual(publish["with"]["context"], ".")
        self.assertEqual(publish["with"]["file"], "./filter/Dockerfile")
        self.assertEqual(publish["with"]["push"], "${{ github.event_name != 'pull_request' }}")
        self.assertIn("linux/amd64,linux/arm64", publish["with"]["platforms"])
        build_args = publish["with"]["build-args"]
        self.assertIn("NODE_IMAGE=${{ vars.NODE_IMAGE || 'node:24-bookworm-slim' }}", build_args)
        for expected in (
            "INJECTOR_REPO=${{ needs.resolve.outputs.injector_repo }}",
            "INJECTOR_SOURCE_COMMIT=${{ needs.resolve.outputs.injector_commit }}",
            "CPA_SOURCE_COMMIT=${{ needs.resolve.outputs.cpa_commit }}",
            "CPAMP_SOURCE_COMMIT=${{ needs.resolve.outputs.cpamp_commit }}",
            "SUB2API_SOURCE_COMMIT=${{ needs.resolve.outputs.sub2api_commit }}",
        ):
            self.assertIn(expected, build_args)
        self.assertNotIn("cache-from", publish["with"])
        self.assertNotIn("cache-to", publish["with"])
        logins = [step for step in job["steps"] if "docker/login-action@v3" in str(step.get("uses", ""))]
        self.assertEqual(len(logins), 2)
        self.assertEqual(logins[0]["with"]["registry"], "ghcr.io")
        self.assertEqual(logins[0]["if"], "github.event_name != 'pull_request'")
        self.assertIn("DOCKERHUB_READY == 'yes'", logins[1]["if"])
        build_job = self.data["jobs"]["build"]
        self.assertEqual(build_job["if"], "github.event_name != 'repository_dispatch'")
        self.assertEqual(build_job["needs"], ["test", "resolve"])
        config_sync = self.data["jobs"]["config-sync"]
        self.assertEqual(config_sync["needs"], ["build", "resolve"])
        self.assertEqual(config_sync["if"], "github.event_name != 'pull_request'")

    def test_runtime_image_and_jobs_stay_isolated_from_injector(self):
        build_job = yaml.safe_dump(self.data["jobs"]["build"], allow_unicode=True, sort_keys=False)
        self.assertNotIn("cpa-injector", build_job)
        self.assertNotIn("filter/Dockerfile", build_job)
        self.assertNotIn("verify_injector_artifact", build_job)
        dockerfile = ROOT_DOCKERFILE.read_text(encoding="utf-8")
        self.assertNotIn("cpa-injector", dockerfile)
        self.assertNotIn("io.cpa2sub2api.source.injector", dockerfile)
        self.assertNotIn("remote-filter", dockerfile)
        for label in ("io.cpa2sub2api.source.cpa=", "io.cpa2sub2api.source.cpamp=",
                      "io.cpa2sub2api.source.sub2api="):
            self.assertIn(label, dockerfile)

    def test_filter_dockerfile_is_self_contained_and_non_root(self):
        dockerfile = self.dockerfile
        self.assertIn("ARG NODE_IMAGE=node:24-bookworm-slim", dockerfile)
        self.assertGreaterEqual(dockerfile.count("FROM ${NODE_IMAGE}"), 3)
        self.assertIn("RUN npm ci --omit=dev --no-audit --no-fund", dockerfile)
        self.assertIn("COPY third_party/cpa-injector/package.json third_party/cpa-injector/package-lock.json ./", dockerfile)
        self.assertIn("COPY --from=deps /deps/node_modules ./node_modules", dockerfile)
        self.assertIn("COPY third_party/cpa-injector/ ./", dockerfile)
        self.assertIn("COPY --from=verify --chown=node:node /app/injector/ /app/injector/", dockerfile)
        copies = [re.sub(r"\s+", " ", line.strip()) for line in dockerfile.splitlines()
                  if line.strip().upper().startswith("COPY ")]
        self.assertEqual(copies, [
            "COPY third_party/cpa-injector/package.json third_party/cpa-injector/package-lock.json ./",
            "COPY --from=deps /deps/node_modules ./node_modules",
            "COPY third_party/cpa-injector/ ./",
            "COPY --from=verify --chown=node:node /app/injector/ /app/injector/",
        ])
        self.assertNotIn("COPY . ", dockerfile)
        self.assertNotIn("ADD ", dockerfile)
        self.assertNotRegex(dockerfile, r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")

        verify = dockerfile.split(" AS verify\n", 1)[1].split(" AS runtime\n", 1)[0]
        runtime = dockerfile.split(" AS runtime\n", 1)[1]
        for token in (
            "test -f remote-filter.cjs;",
            "test -f remote-context-guard.json;",
            "test -f .runtime/upstream-sync.json;",
            "test -d .runtime/upstream-modules;",
            "test -f injector-build.json;",
            "test -f image-recovery.py;",
            "test -f image-recovery.cjs;",
            "test -f turn-window/README.md;",
            "test -f turn-window/integration-manifest.json;",
            "test -f turn-window/source.json;",
            "test -f turn-window/package.json;",
            "node --check remote-filter.cjs;",
            "node --check image-recovery.cjs;",
            "node remote-filter.cjs --self-check;",
            "REMOTE_FILTER_UPSTREAM=http://sub2api:8080",
            "REMOTE_FILTER_STATE_DIR=\"$selfcheck\"",
            "REMOTE_FILTER_POLICY_PATH=/app/injector/remote-context-guard.json",
            "injector provenance mismatch",
            "s.injectorCommit!==commit",
        ):
            self.assertIn(token, verify)
        self.assertNotIn("USER node", verify)
        self.assertIn('selfcheck="$(mktemp -d)"', verify)
        self.assertIn("trap 'rm -rf \"$selfcheck\"' EXIT", verify)

        self.assertIn("USER node", runtime)
        self.assertIn("EXPOSE 8080", runtime)
        self.assertIn("STOPSIGNAL SIGTERM", runtime)
        self.assertIn('ENTRYPOINT ["node", "/app/injector/remote-filter.cjs"]', runtime)
        self.assertIn('CMD ["node", "/app/injector/remote-filter.cjs", "--healthcheck"]', runtime)
        self.assertIn("HEALTHCHECK", runtime)
        self.assertIn("REMOTE_FILTER_PORT=8080", runtime)
        self.assertIn("REMOTE_FILTER_STATE_DIR=/data", runtime)
        self.assertIn("REMOTE_FILTER_POLICY_PATH=/app/injector/remote-context-guard.json", runtime)
        self.assertIn("REMOTE_FILTER_BUILD_COMMIT=${INJECTOR_SOURCE_COMMIT}", runtime)
        self.assertIn("CPA_IMAGE_PYTHON=python3", runtime)
        self.assertNotIn("REMOTE_FILTER_UPSTREAM=", runtime)
        self.assertIn("chown node:node /data", runtime)
        for token in (
            "apt-get update",
            "apt-get install -y --no-install-recommends python3 python3-pil ca-certificates",
            "python3 -c 'from PIL import Image'",
            "rm -rf /var/lib/apt/lists/*",
        ):
            self.assertIn(token, runtime)
        for label in (
            "io.cpa2sub2api.source.injector=${INJECTOR_SOURCE_COMMIT}",
            "io.cpa2sub2api.source.injector.repo=${INJECTOR_REPO}",
            "io.cpa2sub2api.source.cpa=${CPA_SOURCE_COMMIT}",
            "io.cpa2sub2api.source.cpamp=${CPAMP_SOURCE_COMMIT}",
            "io.cpa2sub2api.source.sub2api=${SUB2API_SOURCE_COMMIT}",
        ):
            self.assertIn(label, runtime)

    def test_dockerignore_and_gitignore_exclude_local_state_but_allow_ci_artifact(self):
        lines = DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        first_rule = next(line.strip() for line in lines
                          if line.strip() and not line.strip().startswith("#"))
        self.assertEqual(first_rule, "**")
        self.assertIn("third_party/cpa-injector/", GITIGNORE.read_text(encoding="utf-8"))
        for included in (
            "third_party/cpa-injector/remote-filter.cjs",
            "third_party/cpa-injector/remote-context-guard.json",
            "third_party/cpa-injector/image-recovery.py",
            "third_party/cpa-injector/image-recovery.cjs",
            "third_party/cpa-injector/injector-build.json",
            "third_party/cpa-injector/.runtime/upstream-sync.json",
            "third_party/cpa-injector/.runtime/upstream-modules/magpie-compress-core/"
            + "a" * 40 + "/source/pipeline.js",
            *("third_party/cpa-injector/" + relative for relative in TURN_WINDOW_FILES),
            "filter/Dockerfile",
            "filter/README.md",
            "Dockerfile",
            "tool.py",
        ):
            match = dockerignore_last_match(lines, included)
            self.assertIsNotNone(match, included)
            self.assertTrue(match[1], "%s should be included by !%s" % (included, match[2]))
        for excluded in (
            ".env",
            ".env.local",
            "config.yaml",
            "accounts.txt",
            "third_party/cpa-injector/.env",
            "third_party/cpa-injector/.env.local",
            "third_party/cpa-injector/config.yaml",
            "third_party/cpa-injector/accounts.txt",
            "third_party/cpa-injector/filter.log",
            "third_party/cpa-injector/proxy.cjs.bak-dsh-20261213",
            "third_party/cpa-injector/README.md.history-20261210",
            "third_party/cpa-injector/.git/config",
            "third_party/cpa-injector/node_modules/stream-json/package.json",
            "third_party/cpa-injector/__pycache__/x.pyc",
            "third_party/cpa-injector/turn-window/__pycache__/x.pyc",
            "third_party/cpa-injector/.pytest_cache/v/cache/lastfailed",
            "third_party/cpa-injector/.runtime/upstreams/magpie-compress-core/README.md",
            "third_party/cpa-injector/.runtime/context-guard-windows.json",
            "third_party/cpa-injector/.runtime/context-guard-learned.json",
            "third_party/cpa-injector/.runtime/context-guard.json",
            "third_party/cpa-injector/.runtime/session-affinity.json",
            "third_party/cpa-injector/.runtime/metrics.json",
            "third_party/cpa-injector/.runtime/ccr-store.json",
            "third_party/cpa-injector/.runtime/routes.json",
            "third_party/cpa-injector/.runtime/service.json",
            "third_party/cpa-injector/.runtime/dashboard-token",
        ):
            match = dockerignore_last_match(lines, excluded)
            self.assertIsNotNone(match, excluded)
            self.assertFalse(match[1], "%s should be excluded by %s" % (excluded, match[2]))
        for required in (
            "!third_party/cpa-injector/",
            "!third_party/cpa-injector/**",
            "!third_party/cpa-injector/.runtime/",
            "!third_party/cpa-injector/.runtime/**",
            "!filter/Dockerfile",
        ):
            self.assertIn(required, [line.strip() for line in lines])

    def test_dynamic_injector_contract_suite_is_registered_in_workflow(self):
        matches = [step for step in steps_of(self.data, "test")
                   if "tests.test_dynamic_injector_ci" in str(step.get("run", ""))]
        self.assertEqual(len(matches), 1)


class UpstreamResolverInjectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resolver = load_script("resolve_upstreams.py")

    def _resolver(self, repositories, revisions, commits):
        def revision(source):
            revisions.append(dict(source))
            return {"commit": commits[source["repo"]]}

        return lambda: self.resolver.resolve_upstreams(
            repositories,
            lambda _repo: ("v9.9.9", {"source": "online"}),
            revision,
            include_injector=True,
        )

    def test_injector_default_repository_is_public_and_variable_can_override(self):
        self.assertEqual(self.resolver.DEFAULT_INJECTOR_REPOSITORY,
                         "HyskoaMorroh/cpa-injector")

    def test_injector_resolves_default_branch_head_without_changing_three_repo_contract(self):
        base = {"CPA_REPO": "example/cpa", "SUB2API_REPO": "example/sub2api",
                "CPAMP_REPO": "example/cpamp"}
        commits = {"example/cpa": "a" * 40, "example/sub2api": "b" * 40,
                   "example/cpamp": "c" * 40, "example/injector": "d" * 40,
                   self.resolver.DEFAULT_INJECTOR_REPOSITORY: "e" * 40}
        revisions = []
        # Backwards compatible: the three-repo call site ignores CPA_INJECTOR_REPO
        # and returns exactly the old keys/revisions.
        legacy = self.resolver.resolve_upstreams(
            {**base, "CPA_INJECTOR_REPO": "example/injector"},
            lambda _repo: ("v9.9.9", {"source": "online"}),
            lambda source: revisions.append(dict(source)) or {"commit": commits[source["repo"]]},
        )
        self.assertEqual(set(legacy), {"cpa_commit", "cpa_version", "sub2api_commit", "cpamp_commit"})
        self.assertEqual([item["repo"] for item in revisions],
                         ["example/cpa", "example/sub2api", "example/cpamp"])

        revisions.clear()
        result = self.resolver.resolve_upstreams(
            {**base, "CPA_INJECTOR_REPO": "example/injector"},
            lambda _repo: ("v9.9.9", {"source": "online"}),
            lambda source: revisions.append(dict(source)) or {"commit": commits[source["repo"]]},
            include_injector=True,
        )
        self.assertEqual(result, {
            "cpa_commit": "a" * 40, "cpa_version": "v9.9.9",
            "sub2api_commit": "b" * 40, "cpamp_commit": "c" * 40,
            "injector_commit": "d" * 40,
        })
        self.assertEqual(revisions, [
            {"repo": "example/cpa", "ref": "refs/tags/v9.9.9"},
            {"repo": "example/sub2api", "ref": "HEAD"},
            {"repo": "example/cpamp", "ref": "HEAD"},
            {"repo": "example/injector", "ref": "HEAD"},
        ])

    def test_empty_injector_variable_falls_back_to_public_default(self):
        default = self.resolver.DEFAULT_INJECTOR_REPOSITORY
        repositories = {"CPA_REPO": "example/cpa", "SUB2API_REPO": "example/sub2api",
                        "CPAMP_REPO": "example/cpamp", "CPA_INJECTOR_REPO": ""}
        defaults = {"CPA_REPO": "example/cpa", "SUB2API_REPO": "example/sub2api",
                    "CPAMP_REPO": "example/cpamp", "CPA_INJECTOR_REPO": default}
        commits = {"example/cpa": "a" * 40, "example/sub2api": "b" * 40,
                   "example/cpamp": "c" * 40, default: "d" * 40}
        revisions = []
        result = self.resolver.resolve_upstreams(
            repositories,
            lambda _repo: ("v1", {"source": "online"}),
            lambda source: revisions.append(dict(source)) or {"commit": commits[source["repo"]]},
            default_repositories=defaults,
            include_injector=True,
        )
        self.assertEqual(result["injector_commit"], "d" * 40)
        self.assertEqual(revisions[-1], {"repo": default, "ref": "HEAD"})

    def test_injector_repository_must_be_distinct_valid_and_resolvable(self):
        base = {"CPA_REPO": "example/cpa", "SUB2API_REPO": "example/sub2api",
                "CPAMP_REPO": "example/cpamp"}
        with self.assertRaisesRegex(ValueError, "distinct"):
            self.resolver.resolve_upstreams(
                {**base, "CPA_INJECTOR_REPO": "example/cpa"},
                lambda _repo: ("v1", {"source": "online"}),
                lambda _source: {"commit": "a" * 40}, include_injector=True)
        with self.assertRaises(ValueError):
            self.resolver.resolve_upstreams(
                {**base, "CPA_INJECTOR_REPO": "https://github.com/example/injector"},
                lambda _repo: ("v1", {"source": "online"}),
                lambda _source: {"commit": "a" * 40}, include_injector=True)
        with self.assertRaisesRegex(ValueError, "cpa-injector"):
            self.resolver.resolve_upstreams(
                {**base, "CPA_INJECTOR_REPO": "example/injector"},
                lambda _repo: ("v1", {"source": "online"}),
                lambda source: {"commit": None if source["repo"] == "example/injector" else "a" * 40},
                include_injector=True)

    def test_output_writer_emits_injector_commit_and_repository(self):
        repositories = {"CPA_REPO": "example/cpa", "SUB2API_REPO": "example/sub2api",
                        "CPAMP_REPO": "example/cpamp", "CPA_INJECTOR_REPO": "example/injector"}
        outputs = {"cpa_commit": "a" * 40, "cpa_version": "v1",
                   "sub2api_commit": "b" * 40, "cpamp_commit": "c" * 40,
                   "injector_commit": "d" * 40}
        with tempfile.TemporaryDirectory(prefix="cpa2sub2api-resolver-") as temporary:
            path = Path(temporary) / "github-output.txt"
            self.resolver.write_outputs(path, outputs, repositories=repositories)
            rows = path.read_text(encoding="utf-8").splitlines()
        self.assertIn("injector_commit=" + "d" * 40, rows)
        self.assertIn("cpa_injector_repo=example/injector", rows)
        self.assertEqual(len(rows), 9)
        with self.assertRaises(ValueError):
            self.resolver.write_outputs("unused", {**outputs, "injector_commit": "bad\nother=value"})

    def test_repository_overrides_reach_checkout_outputs(self):
        defaults = {
            "CPA_REPO": "router-for-me/CLIProxyAPI",
            "SUB2API_REPO": "Wei-Shaw/sub2api",
            "CPAMP_REPO": "cpamp-hq/cpamp",
            "CPA_INJECTOR_REPO": "HyskoaMorroh/cpa-injector",
        }
        resolved = self.resolver.resolve_repositories(
            {"CPA_REPO": "override/cpa", "SUB2API_REPO": "",
             "CPAMP_REPO": "example/cpamp", "CPA_INJECTOR_REPO": "fork/injector"},
            defaults, include_injector=True)
        self.assertEqual(resolved, {
            "CPA_REPO": "override/cpa",
            "SUB2API_REPO": "Wei-Shaw/sub2api",
            "CPAMP_REPO": "example/cpamp",
            "CPA_INJECTOR_REPO": "fork/injector",
        })
        outputs = {"cpa_commit": "a" * 40, "cpa_version": "v1",
                   "sub2api_commit": "b" * 40, "cpamp_commit": "c" * 40,
                   "injector_commit": "d" * 40}
        with tempfile.TemporaryDirectory(prefix="cpa2sub2api-resolver-override-") as temporary:
            path = Path(temporary) / "github-output.txt"
            self.resolver.write_outputs(path, outputs, repositories=resolved)
            rows = path.read_text(encoding="utf-8").splitlines()
        self.assertIn("cpa_repo=override/cpa", rows)
        self.assertIn("sub2api_repo=Wei-Shaw/sub2api", rows)
        self.assertIn("cpamp_repo=example/cpamp", rows)
        self.assertIn("cpa_injector_repo=fork/injector", rows)


class RetryCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.retry = load_script("retry_command.py")

    def test_only_failed_build_attempts_are_retried_with_linear_backoff(self):
        calls = []
        sleeps = []
        logs = []
        codes = iter([2, 7, 0])

        def runner(command, cwd=None):
            calls.append((command, cwd))
            return SimpleNamespace(returncode=next(codes))

        result = self.retry.run_with_retries(
            ["npm", "run", "build"], cwd="third_party/cpa-injector",
            retries=3, backoff_seconds=10, sleep=sleeps.append, runner=runner, echo=logs.append)
        self.assertEqual(result, 0)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(command == ["npm", "run", "build"] for command, _ in calls))
        self.assertTrue(all(cwd == "third_party/cpa-injector" for _, cwd in calls))
        self.assertEqual(sleeps, [10, 20])
        self.assertTrue(any("succeeded on attempt 3/4" in line for line in logs))
        self.assertTrue(any("attempt 1/4" in line for line in logs))

    def test_exhausted_retries_return_last_failure_code(self):
        calls = []
        sleeps = []
        logs = []
        codes = iter([5, 6, 7, 8])

        def runner(_command, cwd=None):
            calls.append(1)
            return SimpleNamespace(returncode=next(codes))

        result = self.retry.run_with_retries(
            ["npm", "run", "build"], retries=3, backoff_seconds=10,
            sleep=sleeps.append, runner=runner, echo=logs.append)
        self.assertEqual(result, 8)
        self.assertEqual(len(calls), 4)
        self.assertEqual(sleeps, [10, 20, 30])
        self.assertTrue(any("failed after 4 attempt(s) with exit code 8" in line for line in logs))

    def test_success_on_first_attempt_does_not_sleep_or_retry(self):
        calls = []
        sleeps = []
        result = self.retry.run_with_retries(
            ["true"], retries=3, sleep=sleeps.append,
            runner=lambda command, cwd=None: calls.append(command) or SimpleNamespace(returncode=0),
            echo=lambda _message: None)
        self.assertEqual(result, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_zero_retries_runs_once_and_missing_command_is_not_retried(self):
        calls = []
        result = self.retry.run_with_retries(
            ["false"], retries=0, sleep=lambda _delay: self.fail("must not sleep"),
            runner=lambda command, cwd=None: calls.append(command) or SimpleNamespace(returncode=9),
            echo=lambda _message: None)
        self.assertEqual(result, 9)
        self.assertEqual(len(calls), 1)
        calls.clear()
        result = self.retry.run_with_retries(
            ["missing-command"], retries=3, sleep=lambda _delay: self.fail("must not sleep"),
            runner=lambda command, cwd=None: (_ for _ in ()).throw(FileNotFoundError()),
            echo=lambda _message: None)
        self.assertEqual(result, 127)
        self.assertEqual(calls, [])

    def test_cli_retries_failing_command_and_returns_last_exit_code(self):
        with tempfile.TemporaryDirectory(prefix="cpa-retry-cli-") as temporary:
            result = subprocess.run([
                sys.executable, str(ROOT / "scripts" / "retry_command.py"),
                "--retries", "2", "--backoff-seconds", "0", "--cwd", temporary,
                "--", sys.executable, "-c", "import sys; sys.exit(3)",
            ], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 3)
        self.assertIn("attempt 1/3", result.stderr)
        self.assertIn("attempt 3/3", result.stderr)
        self.assertIn("failed after 3 attempt(s) with exit code 3", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_cli_accepts_a_successful_command_without_retrying(self):
        with tempfile.TemporaryDirectory(prefix="cpa-retry-cli-ok-") as temporary:
            result = subprocess.run([
                sys.executable, str(ROOT / "scripts" / "retry_command.py"),
                "--retries", "3", "--backoff-seconds", "0", "--cwd", temporary,
                "--", sys.executable, "-c", "print('build ok')",
            ], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("build ok", result.stdout)
        self.assertIn("succeeded on attempt 1/4", result.stderr)
        self.assertNotIn("retrying", result.stderr)


class FixtureMixin:
    """Synthetic cpa-injector checkout + generated build artifacts."""

    @staticmethod
    def _core_files():
        policy = {
            "enabled": True,
            "turnLimit": 90,
            "inputItemLimit": 800,
            "contextWindowTokens": 1000000,
            "autoCompactTokenLimit": 950000,
            "agents": ["codex"],
            "protocols": ["responses"],
            "models": [],
            "bufferAlwaysModels": ["gpt-6.3-astra", "gpt-6-luna", "gpt-6.2-sol"],
            "bufferMinTurns": 60,
            "compression": {
                "enabled": True,
                "maxBytes": 8388608,
                "strategies": {"ccr": {"enabled": False}},
            },
        }
        package = {
            "name": "agentrouter-codex-filter",
            "version": "12.8.0",
            "private": True,
            "scripts": {
                "build": "node upstream-sync.cjs --build",
                "check": "node --check remote-filter.cjs && node --check remote-filter.test.cjs",
                "test": "node --test remote-filter.test.cjs",
            },
            "dependencies": {"stream-json": "^3.9.0"},
        }
        sources = {
            "version": 2,
            "cacheDirectory": ".runtime/upstreams",
            "sources": [{"name": name, "url": "https://github.com/example/" + name}
                        for name in SOURCE_NAMES],
            "references": [{"name": name, "url": "https://github.com/example/" + name,
                            "files": [{"path": "README.md", "contains": ["fixture"]}]}
                           for name in REFERENCE_NAMES],
        }
        return {
            "remote-filter.cjs": "'use strict';\n",
            "remote-filter.test.cjs": "'use strict';\n",
            "remote-context-guard.json": json.dumps(policy, indent=2) + "\n",
            "package.json": json.dumps(package, indent=2) + "\n",
            "package-lock.json": json.dumps({
                "name": "agentrouter-codex-filter", "version": "12.8.0",
                "lockfileVersion": 3, "packages": {},
            }, indent=2) + "\n",
            "upstream-sources.json": json.dumps(sources, indent=2) + "\n",
            "proxy.cjs": "'use strict';\n",
            "context-guard.cjs": "'use strict';\n",
            "compression.cjs": "'use strict';\n",
            "image-recovery.cjs": "'use strict';\n",
            "image-recovery.py": "import sys\n",
            "turn-window.cjs": "'use strict';\n",
            **{relative: "fixture\n" for relative in TURN_WINDOW_FILES},
        }

    def _make_checkout(self, root: Path):
        repo = root / "injector-src"
        core = repo / CORE_SUBDIR
        for relative, content in self._core_files().items():
            write_file(core / relative, content)
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "ci@example.invalid")
        git(repo, "config", "user.name", "CI")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "fixture")
        commit = git(repo, "rev-parse", "HEAD").strip()
        return repo, commit

    def _copy_core(self, repo: Path, name: str):
        target = repo.parent / name
        shutil.copytree(repo / CORE_SUBDIR, target)
        return target

    def _add_runtime(self, core: Path):
        verifier = self.verifier
        runtime = core / ".runtime"
        modules = runtime / "upstream-modules"
        (runtime / "upstreams" / "magpie-compress-core" / ".git").mkdir(parents=True)
        write_file(runtime / "upstreams" / "magpie-compress-core" / "README.md", "cache\n")
        write_file(runtime / ".transactions" / "keep", "")
        write_file(runtime / "test-leftover" / "filter.log", "private-ish\n")
        write_file(runtime / ".verify-abc123" / "x", "")
        (core / "node_modules" / "stream-json").mkdir(parents=True)
        write_file(core / "node_modules" / "stream-json" / "package.json", "{}")
        results = []
        for name in SOURCE_NAMES:
            commit = hashlib.sha1(("source:" + name).encode("utf-8")).hexdigest()
            source_root = modules / name / commit / "source"
            write_file(source_root / "package.json",
                       json.dumps({"name": name, "type": "module"}) + "\n")
            write_file(source_root / "pipeline.js", "export const ok = true;\n")
            results.append({
                "name": name,
                "url": "https://github.com/example/" + name + ".git",
                "ok": True,
                "commit": commit,
                "checkedModules": 1,
                "snapshotSha256": verifier.snapshot_digest(source_root),
            })
        # Simulate an older build in the same workspace; the build phase prunes it.
        stale_commit = "f" * 40
        write_file(modules / "magpie-compress-core" / stale_commit / "source" / "old.js",
                   "export const old = true;\n")
        references = []
        for name in REFERENCE_NAMES:
            commit = hashlib.sha1(("reference:" + name).encode("utf-8")).hexdigest()
            references.append({
                "name": name,
                "ok": True,
                "commit": commit,
                "files": [{"path": "README.md",
                           "sha256": hashlib.sha256(b"fixture\n").hexdigest()}],
            })
        manifest = {
            "version": 2,
            "cacheDirectory": str(runtime / "upstreams"),
            "results": results,
            "references": references,
            "updatedAt": "2026-12-31T00:00:00.000Z",
            "lastSuccessfulAt": "2026-12-31T00:00:00.000Z",
        }
        write_file(runtime / "upstream-sync.json", json.dumps(manifest, indent=2) + "\n")
        return manifest

    @staticmethod
    def _cleanup_generated(core: Path):
        if (core / "node_modules").exists():
            shutil.rmtree(core / "node_modules")
        for relative in (".runtime/upstreams", ".runtime/.transactions"):
            target = core / relative
            if target.exists():
                shutil.rmtree(target)
        runtime = core / ".runtime"
        if runtime.is_dir():
            for entry in list(runtime.iterdir()):
                if entry.is_dir() and (entry.name.startswith("test-")
                                       or entry.name.startswith(".verify-")
                                       or entry.name.startswith("upstream-sync-test-")):
                    shutil.rmtree(entry)

    def _artifact_ready(self, root: Path):
        # setUp() already created self.repo/self.commit; reuse them so each
        # test builds a fresh core copy from the same pinned checkout.
        repo, commit = self.repo, self.commit
        core = self._copy_core(repo, "core-ready")
        before = self._add_runtime(core)
        self.verifier.verify_core(core, "build", commit, checkout=repo, injector_repo=INJECTOR_REPO,
                                  upstreams=UPSTREAMS, write_build_info=True)
        self._cleanup_generated(core)
        report = self.verifier.verify_core(core, "artifact", commit, checkout=repo,
                                           injector_repo=INJECTOR_REPO, upstreams=UPSTREAMS)
        self.assertEqual(report["phase"], "artifact")
        return repo, core, commit, before


@unittest.skipUnless(shutil.which("git"), "git is required for checkout verification")
class InjectorArtifactVerifierTests(FixtureMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.verifier = load_script("verify_injector_artifact.py")

    def setUp(self):
        # Only synthetic repositories belong to this fixture. On Windows a
        # prior environment restore can lose empty inherited Git configuration
        # values while leaving the count in place for child processes.
        isolated_git = patch.dict(os.environ, {"GIT_CONFIG_COUNT": "0", "GIT_CONFIG_GLOBAL": os.devnull,
                                               "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})
        isolated_git.start()
        self.addCleanup(isolated_git.stop)
        temporary = tempfile.TemporaryDirectory(prefix="cpa2sub2api-injector-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo, self.commit = self._make_checkout(self.root)

    def test_source_phase_accepts_exact_checkout_copy(self):
        core = self._copy_core(self.repo, "core-source")
        report = self.verifier.verify_core(core, "source", self.commit, checkout=self.repo,
                                           injector_repo=INJECTOR_REPO)
        self.assertEqual(report["commit"], self.commit)
        self.assertEqual(report["trackedCoreFiles"], len(self._core_files()))
        self.assertEqual(report["generatedFiles"], 0)
        self.assertEqual(report["repository"], INJECTOR_REPO)

    def test_verifier_requires_complete_turn_window_tree_and_image_worker(self):
        required = {name for name in self.verifier.REQUIRED_CORE_FILES
                    if name.startswith("turn-window/")}
        self.assertEqual(required, set(TURN_WINDOW_FILES))
        self.assertIn("turn-window/README.md", required)
        self.assertIn("image-recovery.py", self.verifier.REQUIRED_CORE_FILES)
        self.assertIn("image-recovery.cjs", self.verifier.REQUIRED_CORE_FILES)

    def test_source_phase_rejects_private_state_and_checked_in_runtime(self):
        cases = [
            (".env", "secret"),
            (".env.local", "secret"),
            ("accounts.txt", "secret"),
            ("config.yaml", "secret"),
            ("context-guard-windows.json", "{}"),
            (".local-settings.json", "{}"),
            ("remote-filter.log", "log"),
            (".runtime/upstream-sync.json", "{}"),
            ("node_modules/stream-json/package.json", "{}"),
            ("injector-build.json", "{}"),
        ]
        for relative, content in cases:
            with self.subTest(relative=relative):
                core = self._copy_core(self.repo, "core-state-" + hashlib.sha1(relative.encode()).hexdigest()[:8])
                write_file(core / relative, content)
                with self.assertRaises(self.verifier.VerificationError) as caught:
                    self.verifier.verify_core(core, "source", self.commit, injector_repo=INJECTOR_REPO)
                self.assertTrue(str(caught.exception))
                shutil.rmtree(core)

    def test_source_phase_rejects_tracked_modifications_and_extra_files(self):
        modified = self._copy_core(self.repo, "core-modified")
        with (modified / "remote-filter.cjs").open("a", encoding="utf-8") as handle:
            handle.write("// changed after checkout\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "differs from the checked-out commit"):
            self.verifier.verify_core(modified, "source", self.commit, checkout=self.repo,
                                      injector_repo=INJECTOR_REPO)

        extra = self._copy_core(self.repo, "core-extra")
        write_file(extra / "unexpected.txt", "x")
        with self.assertRaisesRegex(self.verifier.VerificationError, "unexpected file"):
            self.verifier.verify_core(extra, "source", self.commit, checkout=self.repo,
                                      injector_repo=INJECTOR_REPO)

        missing = self._copy_core(self.repo, "core-missing")
        (missing / "turn-window.cjs").unlink()
        with self.assertRaisesRegex(self.verifier.VerificationError, "missing required file"):
            self.verifier.verify_core(missing, "source", self.commit, injector_repo=INJECTOR_REPO)

        missing_worker = self._copy_core(self.repo, "core-missing-worker")
        (missing_worker / "image-recovery.py").unlink()
        with self.assertRaisesRegex(self.verifier.VerificationError, "image-recovery.py"):
            self.verifier.verify_core(missing_worker, "source", self.commit, injector_repo=INJECTOR_REPO)

        missing_turn_readme = self._copy_core(self.repo, "core-missing-turn-readme")
        (missing_turn_readme / "turn-window" / "README.md").unlink()
        with self.assertRaisesRegex(self.verifier.VerificationError, "turn-window/README.md"):
            self.verifier.verify_core(missing_turn_readme, "source", self.commit,
                                      injector_repo=INJECTOR_REPO)

    def test_source_phase_rejects_wrong_checkout_commit(self):
        core = self._copy_core(self.repo, "core-wrong")
        with self.assertRaisesRegex(self.verifier.VerificationError, "does not match resolved commit"):
            self.verifier.verify_core(core, "source", "0" * 40, checkout=self.repo,
                                      injector_repo=INJECTOR_REPO)

    def test_source_phase_requires_remote_filter_coverage_and_safe_policy(self):
        shorthand = self._copy_core(self.repo, "core-scripts")
        package = json.loads((shorthand / "package.json").read_text(encoding="utf-8"))
        package["scripts"]["test"] = "node --test filter.test.cjs"
        write_file(shorthand / "package.json", json.dumps(package, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "npm test does not run remote-filter.test.cjs"):
            self.verifier.verify_core(shorthand, "source", self.commit, injector_repo=INJECTOR_REPO)

        syntax = self._copy_core(self.repo, "core-check")
        package = json.loads((syntax / "package.json").read_text(encoding="utf-8"))
        package["scripts"]["check"] = "node --check filter.cjs"
        write_file(syntax / "package.json", json.dumps(package, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "npm run check does not syntax-check remote-filter.cjs"):
            self.verifier.verify_core(syntax, "source", self.commit, injector_repo=INJECTOR_REPO)

        policy_core = self._copy_core(self.repo, "core-policy")
        policy = json.loads((policy_core / "remote-context-guard.json").read_text(encoding="utf-8"))
        policy["compression"]["strategies"]["ccr"]["enabled"] = True
        write_file(policy_core / "remote-context-guard.json", json.dumps(policy, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "CCR store disabled"):
            self.verifier.verify_core(policy_core, "source", self.commit, injector_repo=INJECTOR_REPO)

    def test_build_phase_stamps_manifest_writes_build_info_and_prunes_stale_snapshot(self):
        core = self._copy_core(self.repo, "core-build")
        before = self._add_runtime(core)
        report = self.verifier.verify_core(core, "build", self.commit, checkout=self.repo,
                                           injector_repo=INJECTOR_REPO, upstreams=UPSTREAMS,
                                           write_build_info=True)
        self.assertTrue(report["buildInfoWritten"])
        self.assertEqual(report.get("prunedSnapshots"), 1)
        manifest = json.loads((core / ".runtime" / "upstream-sync.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["injectorCommit"], self.commit)
        self.assertEqual(manifest["injectorRepository"], INJECTOR_REPO)
        self.assertEqual(manifest["results"], before["results"])
        self.assertEqual(manifest["references"], before["references"])
        self.assertEqual(manifest["lastSuccessfulAt"], before["lastSuccessfulAt"])
        stale = core / ".runtime" / "upstream-modules" / "magpie-compress-core" / ("f" * 40)
        self.assertFalse(stale.exists())
        info = json.loads((core / "injector-build.json").read_text(encoding="utf-8"))
        self.assertEqual(info["schema"], 1)
        self.assertEqual(info["commit"], self.commit)
        self.assertEqual(info["repository"], INJECTOR_REPO)
        self.assertEqual(info["resolvedUpstreams"], UPSTREAMS)
        self.assertEqual(info["policy"]["sha256"],
                         hashlib.sha256((core / "remote-context-guard.json").read_bytes()).hexdigest())
        self.assertEqual(info["upstreamSync"]["references"],
                         {row["name"]: row["commit"] for row in before["references"]})
        self.assertEqual(info["upstreamSync"]["sources"],
                         {row["name"]: {"commit": row["commit"],
                                        "snapshotSha256": row["snapshotSha256"]}
                          for row in before["results"]})
        # Repeated verification with the same commit is idempotent.
        second = self.verifier.verify_core(core, "build", self.commit, checkout=self.repo,
                                           injector_repo=INJECTOR_REPO, upstreams=UPSTREAMS,
                                           write_build_info=True)
        self.assertTrue(second["buildInfoWritten"])
        self.assertEqual(second.get("prunedSnapshots", 0), 0)

    def test_artifact_phase_accepts_pruned_artifact_and_cli(self):
        core = self._copy_core(self.repo, "core-artifact")
        self._add_runtime(core)
        self.verifier.verify_core(core, "build", self.commit, checkout=self.repo,
                                  injector_repo=INJECTOR_REPO, upstreams=UPSTREAMS,
                                  write_build_info=True)
        self._cleanup_generated(core)
        report = self.verifier.verify_core(core, "artifact", self.commit, checkout=self.repo,
                                           injector_repo=INJECTOR_REPO, upstreams=UPSTREAMS)
        self.assertEqual(report["phase"], "artifact")
        self.assertEqual(report["resolvedUpstreams"], UPSTREAMS)
        result = subprocess.run([
            sys.executable, str(ROOT / "scripts" / "verify_injector_artifact.py"), "artifact",
            "--core", str(core),
            "--subdir", CORE_SUBDIR,
            "--expected-commit", self.commit,
            "--injector-repo", INJECTOR_REPO,
            "--upstream", "cpa=" + UPSTREAMS["cpa"],
            "--upstream", "cpamp=" + UPSTREAMS["cpamp"],
            "--upstream", "sub2api=" + UPSTREAMS["sub2api"],
        ], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("phase=artifact", result.stdout)
        self.assertIn("commit=" + self.commit, result.stdout)

    def test_artifact_phase_rejects_missing_or_stale_build_info(self):
        repo, core, commit, _ = self._artifact_ready(self.root)
        info_path = core / "injector-build.json"
        original = info_path.read_text(encoding="utf-8")
        info_path.unlink()
        with self.assertRaisesRegex(self.verifier.VerificationError, "injector-build.json is missing"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)
        info = json.loads(original)
        info["commit"] = "1" * 40
        write_file(info_path, json.dumps(info, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "commit does not match"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)
        info = json.loads(original)
        info["resolvedUpstreams"]["cpa"] = "9" * 40
        write_file(info_path, json.dumps(info, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "provenance"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)
        write_file(info_path, original)
        with self.assertRaisesRegex(self.verifier.VerificationError, "provenance"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams={**UPSTREAMS, "cpamp": "8" * 40})

    def test_artifact_phase_rejects_node_modules_cache_state_and_tampering(self):
        repo, core, commit, _ = self._artifact_ready(self.root)
        write_file(core / "node_modules" / "x" / "package.json", "{}")
        with self.assertRaisesRegex(self.verifier.VerificationError, "node_modules must not be shipped"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)
        shutil.rmtree(core / "node_modules")

        write_file(core / ".runtime" / "upstreams" / "magpie-compress-core" / "README.md", "cache\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "unexpected entry"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)
        shutil.rmtree(core / ".runtime" / "upstreams")

        write_file(core / ".runtime" / "context-guard-windows.json", "{}")
        with self.assertRaisesRegex(self.verifier.VerificationError, "unexpected entry"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)
        (core / ".runtime" / "context-guard-windows.json").unlink()

        # Stale extra snapshot version is not allowed in the published artifact.
        stale = core / ".runtime" / "upstream-modules" / "magpie-compress-core" / ("e" * 40) / "source"
        write_file(stale / "old.js", "export {};\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "snapshot commits do not match"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)
        shutil.rmtree(stale.parent)

        # Tampering with a module file breaks the manifest snapshot digest.
        manifest = json.loads((core / ".runtime" / "upstream-sync.json").read_text(encoding="utf-8"))
        row = manifest["results"][0]
        snapshot_file = (core / ".runtime" / "upstream-modules" / row["name"] / row["commit"]
                         / "source" / "pipeline.js")
        write_file(snapshot_file, "export const tampered = true;\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "digest mismatch"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)

        # A manifest that does not name the resolved checkout commit is rejected.
        manifest = json.loads((core / ".runtime" / "upstream-sync.json").read_text(encoding="utf-8"))
        manifest["injectorCommit"] = "2" * 40
        write_file(core / ".runtime" / "upstream-sync.json", json.dumps(manifest, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "injectorCommit"):
            self.verifier.verify_core(core, "artifact", commit, injector_repo=INJECTOR_REPO,
                                      upstreams=UPSTREAMS)

    def test_build_and_artifact_manifest_checks_fail_closed(self):
        core = self._copy_core(self.repo, "core-manifest")
        manifest = self._add_runtime(core)
        manifest["references"] = manifest["references"][:-1]
        write_file(core / ".runtime" / "upstream-sync.json", json.dumps(manifest, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "missing verified references"):
            self.verifier.verify_core(core, "build", self.commit, injector_repo=INJECTOR_REPO)

        core = self._copy_core(self.repo, "core-manifest-ok")
        manifest = self._add_runtime(core)
        manifest["references"][-1]["ok"] = False
        write_file(core / ".runtime" / "upstream-sync.json", json.dumps(manifest, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "did not succeed"):
            self.verifier.verify_core(core, "build", self.commit, injector_repo=INJECTOR_REPO)

        core = self._copy_core(self.repo, "core-manifest-source")
        manifest = self._add_runtime(core)
        manifest["results"][0]["snapshotSha256"] = "0" * 64
        write_file(core / ".runtime" / "upstream-sync.json", json.dumps(manifest, indent=2) + "\n")
        with self.assertRaisesRegex(self.verifier.VerificationError, "digest mismatch"):
            self.verifier.verify_core(core, "build", self.commit, injector_repo=INJECTOR_REPO)

    def test_snapshot_digest_matches_documented_node_ordering(self):
        with tempfile.TemporaryDirectory(prefix="cpa-snapshot-digest-") as temporary:
            root = Path(temporary) / "source"
            write_file(root / "b.txt", "B")
            write_file(root / "a" / "x.txt", "X")
            write_file(root / ".git" / "config", "ignored")
            expected = hashlib.sha256()
            for relative, content in (("a/x.txt", "X"), ("b.txt", "B")):
                expected.update(json.dumps(
                    [relative, hashlib.sha256(content.encode("utf-8")).hexdigest()],
                    separators=(",", ":")).encode("utf-8"))
            self.assertEqual(self.verifier.snapshot_digest(root), expected.hexdigest())

            (root / "a" / "link.txt").symlink_to(root / "b.txt")
            with self.assertRaisesRegex(self.verifier.VerificationError, "unsupported snapshot entry"):
                self.verifier.snapshot_digest(root)

    def test_cli_failure_is_actionable_and_has_no_traceback(self):
        result = subprocess.run([
            sys.executable, str(ROOT / "scripts" / "verify_injector_artifact.py"), "source",
            "--core", str(self.root / "missing-core"),
            "--expected-commit", "a" * 40,
        ], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 2)
        self.assertIn("::error::injector artifact verification failed:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("a" * 40, result.stderr)


if __name__ == "__main__":
    unittest.main()
