#!/usr/bin/env python3
"""Verify the dynamically checked-out cpa-injector core and final image artifact.

The cpa2sub2api filter image is built from a CI artifact, not from a checked-in
copy of cpa-injector.  This module is the trust boundary between the two
workflows:

* ``source``   validates the fresh checkout and copied core before npm runs;
* ``build``    validates the generated ``.runtime`` manifest/snapshots after
               ``npm run build`` and ``npm test``, then stamps the injector
               commit into the manifest and writes a small build record;
* ``artifact`` validates the pruned artifact after upload/download, so a stale
  or incomplete artifact can never be published under a new injector commit.

Only the Python standard library is used so the script runs on the GitHub
Actions runner without installing project requirements.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

CORE_SUBDIR = "tools/agentrouter-codex-filter"
BUILD_INFO_NAME = "injector-build.json"
BUILD_INFO_SCHEMA = 1
MANIFEST_RELATIVE = Path(".runtime") / "upstream-sync.json"
MODULES_RELATIVE = Path(".runtime") / "upstream-modules"
SNAPSHOT_DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
COMMIT_RE = re.compile(r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$")
RESOLVED_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SOURCE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$", re.I)
PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.@+-]+$")

REQUIRED_CORE_FILES = (
    "remote-filter.cjs",
    "remote-filter.test.cjs",
    "remote-context-guard.json",
    "package.json",
    "package-lock.json",
    "upstream-sources.json",
    "proxy.cjs",
    "context-guard.cjs",
    "compression.cjs",
    "image-recovery.cjs",
    "image-recovery.py",
    "turn-window.cjs",
)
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
REQUIRED_CORE_FILES = REQUIRED_CORE_FILES + TURN_WINDOW_FILES
REQUIRED_UPSTREAM_REFERENCES = ("cli-proxy-api", "cpamp", "sub2api")
REQUIRED_UPSTREAM_SOURCES = (
    "magpie-compress-core",
    "magpie-save-xingchi-100",
    "magpie-pirten-turn-guard",
)
RESOLVED_UPSTREAM_KEYS = ("cpa", "cpamp", "sub2api")
REQUIRED_NPM_SCRIPTS = ("build", "check", "test")
REMOTE_FILTER_CHECK = "remote-filter.cjs"
REMOTE_FILTER_TEST = "remote-filter.test.cjs"
POLICY_RELATIVE = "remote-context-guard.json"

# Files that carry live state, credentials, logs or machine-local snapshots.
# They are rejected from the copied core/artifact at every phase.  Build caches
# and test scratch directories are handled separately by the phase allowlists.
FORBIDDEN_EXACT = {
    ".env",
    "accounts.txt",
    "config.yaml",
    "settings.json",
    "设置.json",
    "context-guard-windows.json",
    "context-guard-learned.json",
    "context-guard.json",
    "session-affinity.json",
    "metrics.json",
    "ccr-store.json",
    "routes.json",
    "service.json",
    "dashboard-token",
    "codex-observer.json",
    "codex-observer-state.json",
    "upstream-sync.lock",
}
FORBIDDEN_PREFIXES = (".env.", ".local-", "settings.json.", "设置.json.")
FORBIDDEN_SUFFIXES = (".log", ".pid", ".pem", ".key", ".p12", ".pyc", ".pyo")
FORBIDDEN_DIRECTORIES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
# A template is public documentation, not a local .env file.
ALLOWED_ENV_TEMPLATES = {".env.example"}

ARTIFACT_RUNTIME_ENTRIES = {
    "upstream-sync.json",
    "upstream-sync.previous.json",
    "upstream-modules",
}
BUILD_SCRATCH_PREFIXES = ("test-", ".verify-", "upstream-sync-test-")


class VerificationError(ValueError):
    """A stable, user-facing verification failure."""


def _fail(message: str) -> None:
    raise VerificationError(message)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _fail("missing %s: %s" % (label, path.name))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        _fail("invalid %s (%s)" % (label, type(error).__name__))


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                             dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _validate_repository(value: str, label: str) -> str:
    if not isinstance(value, str) or not REPOSITORY_RE.fullmatch(value.strip()):
        _fail("missing or invalid %s" % label)
    repository = value.strip()
    if any(part in {".", ".."} for part in repository.split("/")):
        _fail("missing or invalid %s" % label)
    return repository


def _validate_subdir(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail("missing checkout subdirectory")
    normalized = value.strip().replace("\\", "/").strip("/")
    parts = normalized.split("/")
    if not parts or any(part in {"", ".", ".."} or not PATH_SEGMENT_RE.fullmatch(part) for part in parts):
        _fail("invalid checkout subdirectory")
    return "/".join(parts)


def _validate_commit(value: str, label: str, *, require_sha1: bool = False) -> str:
    pattern = RESOLVED_COMMIT_RE if require_sha1 else COMMIT_RE
    if not isinstance(value, str) or not pattern.fullmatch(value):
        _fail("%s must be a full lowercase commit SHA" % label)
    return value


def parse_upstreams(items: Iterable[str]) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            _fail("--upstream must be NAME=COMMIT")
        name, value = item.split("=", 1)
        if name not in RESOLVED_UPSTREAM_KEYS:
            _fail("unsupported resolved upstream: " + name)
        if name in resolved:
            _fail("duplicate resolved upstream: " + name)
        resolved[name] = _validate_commit(value, "resolved upstream " + name, require_sha1=True)
    return resolved


def _require_resolved_upstreams(values: Mapping[str, str], *, required: bool = True) -> dict[str, str]:
    if set(values) - set(RESOLVED_UPSTREAM_KEYS):
        _fail("resolved upstream labels contain unsupported names")
    if required and set(values) != set(RESOLVED_UPSTREAM_KEYS):
        _fail("all three resolved upstream commits are required: cpa, cpamp, sub2api")
    return dict(values)


def _git(checkout: Path, *args: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
    except OSError as error:
        _fail("git is required to verify the checkout (%s)" % type(error).__name__)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        _fail("git verification failed: " + (detail[-1][:200] if detail else "unknown error"))
    return result.stdout


def _checkout_head(checkout: Path, expected_commit: str) -> None:
    if not checkout.is_dir():
        _fail("cpa-injector checkout directory is missing")
    actual = _git(checkout, "rev-parse", "HEAD").decode("ascii", "replace").strip()
    if actual != expected_commit:
        _fail("cpa-injector checkout HEAD %s does not match resolved commit %s"
              % (actual[:12], expected_commit[:12]))


def _tracked_core_files(checkout: Path, subdir: str) -> dict[str, bytes]:
    raw = _git(checkout, "ls-files", "-z", "--", subdir)
    tracked: dict[str, bytes] = {}
    prefix = subdir + "/"
    for item in raw.split(b"\0"):
        if not item:
            continue
        full = item.decode("utf-8", "replace")
        if not full.startswith(prefix):
            _fail("tracked path escaped the configured core subdirectory")
        relative = full[len(prefix):]
        if not relative or relative.startswith("/") or ".." in relative.split("/"):
            _fail("tracked path is invalid: " + relative)
        source = checkout / full
        if source.is_symlink() or not source.is_file():
            _fail("tracked core entry is not a regular file: " + relative)
        tracked[relative] = source.read_bytes()
    if not tracked:
        _fail("cpa-injector core subdirectory has no tracked files")
    return tracked


def _extras_allowed(phase: str, relative: str) -> bool:
    if phase == "source":
        return False
    if relative == BUILD_INFO_NAME:
        return True
    if phase == "build":
        return relative.startswith("node_modules/") or relative.startswith(".runtime/")
    if phase == "artifact":
        return relative.startswith(".runtime/")
    return False


def _compare_with_checkout(core: Path, checkout: Path, subdir: str, phase: str) -> tuple[int, int]:
    """Compare copied core files byte-for-byte with the pinned git checkout."""
    tracked = _tracked_core_files(checkout, subdir)
    for relative, expected in tracked.items():
        target = core.joinpath(*relative.split("/"))
        if target.is_symlink() or not target.is_file():
            _fail("core file missing from artifact: " + relative)
        if target.read_bytes() != expected:
            _fail("core file differs from the checked-out commit: " + relative)
    extra_count = 0
    for path in core.rglob("*"):
        if path.is_dir() and not path.is_symlink():
            continue
        relative = path.relative_to(core).as_posix()
        if path.is_symlink():
            _fail("symbolic links are not allowed in the injector core: " + relative)
        if relative in tracked:
            continue
        if not _extras_allowed(phase, relative):
            _fail("unexpected file in injector core (%s): %s" % (phase, relative))
        extra_count += 1
    return len(tracked), extra_count


def _check_symlinks_and_private_state(core: Path, phase: str) -> None:
    skip_prefixes: list[str] = []
    if phase == "build":
        skip_prefixes = ["node_modules", ".runtime/upstreams", ".runtime/.transactions",
                         ".runtime/upstream-modules", ".runtime/upstream-sync-test-",
                         ".runtime/test-", ".runtime/.verify-"]
    elif phase == "artifact":
        skip_prefixes = [".runtime/upstream-modules"]
    for root, dirs, files in os.walk(core, topdown=True, followlinks=False):
        root_path = Path(root)
        rel_root = root_path.relative_to(core).as_posix()
        rel_root = "" if rel_root == "." else rel_root
        kept: list[str] = []
        for name in sorted(dirs):
            relative = name if not rel_root else rel_root + "/" + name
            full = root_path / name
            if name == ".git" and not any(relative == prefix.rstrip("/") or relative.startswith(prefix)
                                          for prefix in skip_prefixes):
                _fail("repository metadata is not allowed in the injector core: " + relative)
            if name.lower() in FORBIDDEN_DIRECTORIES and not any(
                    relative == prefix.rstrip("/") or relative.startswith(prefix)
                    for prefix in skip_prefixes):
                _fail("local build cache is not allowed in the injector core: " + relative)
            if full.is_symlink():
                if not any(relative == prefix or relative.startswith(prefix) for prefix in skip_prefixes):
                    _fail("symbolic links are not allowed in the injector core: " + relative)
                continue
            if any(relative == prefix.rstrip("/") or relative.startswith(prefix)
                   for prefix in skip_prefixes):
                continue
            kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            relative = name if not rel_root else rel_root + "/" + name
            full = root_path / name
            if name == ".git":
                _fail("repository metadata is not allowed in the injector core: " + relative)
            if full.is_symlink():
                _fail("symbolic links are not allowed in the injector core: " + relative)
            if _forbidden_name(name):
                _fail("private/local state is not allowed in the injector core: " + relative)


def _forbidden_name(name: str) -> bool:
    lowered = name.lower()
    if lowered in ALLOWED_ENV_TEMPLATES:
        return False
    if lowered in FORBIDDEN_EXACT:
        return True
    if any(lowered.startswith(prefix) for prefix in FORBIDDEN_PREFIXES):
        return True
    if any(lowered.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
        return True
    return False


def _check_runtime_entries(core: Path, phase: str) -> None:
    runtime = core / ".runtime"
    if phase == "source":
        if runtime.exists() or runtime.is_symlink():
            _fail("a checked-in .runtime directory is not allowed; CI must generate it")
        return
    if runtime.is_symlink() or not runtime.is_dir():
        _fail("generated .runtime directory is missing")
    entries = sorted(entry.name for entry in runtime.iterdir())
    if phase == "build":
        allowed_exact = {"upstream-modules", "upstream-sync.json",
                         "upstream-sync.previous.json", "upstreams", ".transactions"}
        for name in entries:
            if name in allowed_exact or name.startswith(BUILD_SCRATCH_PREFIXES):
                continue
            _fail("unexpected entry in generated .runtime (%s): %s" % (phase, name))
        for required in ("upstream-modules", "upstream-sync.json"):
            if required not in entries:
                _fail("generated .runtime is missing " + required)
        return
    # Final artifact: no clone cache, no test scratch, only verified build data.
    unexpected = [name for name in entries if name not in ARTIFACT_RUNTIME_ENTRIES]
    if unexpected:
        _fail("unexpected entry in published .runtime: " + ", ".join(unexpected[:8]))
    for required in ("upstream-modules", "upstream-sync.json"):
        if required not in entries:
            _fail("published .runtime is missing " + required)
    modules = runtime / "upstream-modules"
    if modules.is_symlink() or not modules.is_dir():
        _fail("published .runtime/upstream-modules is not a directory")


def _ensure_absent(core: Path, relative: str, phase: str, message: str) -> None:
    path = core / relative
    if path.exists() or path.is_symlink():
        _fail(message + " (%s)" % phase)


def _validate_required_files(core: Path) -> None:
    for relative in REQUIRED_CORE_FILES:
        target = core / relative
        if target.is_symlink() or not target.is_file():
            _fail("cpa-injector core is missing required file: " + relative)


def _validate_package(core: Path) -> dict[str, Any]:
    package = _read_json(core / "package.json", "package.json")
    if not isinstance(package, dict) or not isinstance(package.get("name"), str):
        _fail("package.json is not a valid package manifest")
    scripts = package.get("scripts")
    if not isinstance(scripts, dict):
        _fail("package.json has no scripts")
    for name in REQUIRED_NPM_SCRIPTS:
        if not isinstance(scripts.get(name), str) or not scripts[name].strip():
            _fail("package.json is missing the %s script" % name)
    if REMOTE_FILTER_CHECK not in scripts["check"]:
        _fail("npm run check does not syntax-check remote-filter.cjs")
    if REMOTE_FILTER_TEST not in scripts["test"]:
        _fail("npm test does not run remote-filter.test.cjs")
    if "upstream-sync.cjs" not in scripts["build"]:
        _fail("npm run build does not use the pinned upstream synchronizer")
    lock = core / "package-lock.json"
    if not lock.is_file():
        _fail("package-lock.json is required for npm ci")
    return package


def _validate_policy(core: Path) -> dict[str, Any]:
    policy = _read_json(core / POLICY_RELATIVE, "remote context guard policy")
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        _fail("remote-context-guard.json must enable the remote context guard")
    agents = policy.get("agents")
    protocols = policy.get("protocols")
    if not isinstance(agents, list) or "codex" not in agents:
        _fail("remote-context-guard.json must scope agents to codex")
    if not isinstance(protocols, list) or "responses" not in protocols:
        _fail("remote-context-guard.json must scope protocols to responses")
    compression = policy.get("compression")
    if not isinstance(compression, dict) or compression.get("enabled") is not True:
        _fail("remote-context-guard.json must enable compression")
    strategies = compression.get("strategies")
    ccr = strategies.get("ccr") if isinstance(strategies, dict) else None
    if not isinstance(ccr, dict) or ccr.get("enabled") is not False:
        _fail("remote-context-guard.json must keep the cross-tenant CCR store disabled")
    return policy


def _normalize_github_url(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail("missing GitHub source URL in " + label)
    url = value.strip().rstrip("/")
    if url.lower().endswith(".git"):
        url = url[:-4]
    if not url.startswith("https://github.com/"):
        _fail("source URL is not a public GitHub repository: " + label)
    repository = url[len("https://github.com/"):]
    _validate_repository(repository, label + " repository")
    return "https://github.com/" + repository


def _load_upstream_sources(core: Path) -> tuple[dict[str, str], dict[str, str]]:
    config = _read_json(core / "upstream-sources.json", "upstream-sources.json")
    if not isinstance(config, dict):
        _fail("upstream-sources.json is not an object")
    sources = config.get("sources")
    references = config.get("references")
    if not isinstance(sources, list) or not sources or not isinstance(references, list) or not references:
        _fail("upstream-sources.json must declare sources and references")
    source_urls: dict[str, str] = {}
    reference_urls: dict[str, str] = {}
    for label, rows, target in (("source", sources, source_urls),
                                ("reference", references, reference_urls)):
        for row in rows:
            if not isinstance(row, dict):
                _fail("invalid %s entry in upstream-sources.json" % label)
            name = row.get("name")
            if not isinstance(name, str) or not SOURCE_NAME_RE.fullmatch(name):
                _fail("invalid %s name in upstream-sources.json" % label)
            if name in target:
                _fail("duplicate %s in upstream-sources.json: %s" % (label, name))
            target[name] = _normalize_github_url(row.get("url"), name)
    missing_sources = [name for name in REQUIRED_UPSTREAM_SOURCES if name not in source_urls]
    if missing_sources:
        _fail("upstream-sources.json is missing required sources: " + ", ".join(missing_sources))
    missing_references = [name for name in REQUIRED_UPSTREAM_REFERENCES
                          if name not in reference_urls]
    if missing_references:
        _fail("upstream-sources.json is missing required references: "
              + ", ".join(missing_references))
    return source_urls, reference_urls


def _valid_iso_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def snapshot_digest(root: Path) -> str:
    """Reproduce cpa-injector's snapshotDigest() over a module source tree."""
    root = root.resolve()
    if root.is_symlink() or not root.is_dir():
        _fail("snapshot root is not a directory")
    digest = hashlib.sha256()

    def visit(parts: tuple[str, ...]) -> None:
        directory = root.joinpath(*parts) if parts else root
        try:
            names = sorted(os.listdir(directory), key=lambda name: name.encode("utf-16-be"))
        except OSError as error:
            _fail("cannot read snapshot directory (%s)" % type(error).__name__)
        for name in names:
            if name == ".git":
                continue
            full = directory / name
            relative = "/".join(parts + (name,))
            try:
                mode = os.lstat(full).st_mode
            except OSError as error:
                _fail("cannot inspect snapshot entry (%s)" % type(error).__name__)
            if stat.S_ISDIR(mode):
                visit(parts + (name,))
            elif stat.S_ISREG(mode):
                try:
                    content = hashlib.sha256(full.read_bytes()).hexdigest()
                except OSError as error:
                    _fail("cannot read snapshot file (%s)" % type(error).__name__)
                payload = json.dumps([relative, content], ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")
                digest.update(payload)
            else:
                _fail("unsupported snapshot entry: " + relative)

    visit(())
    return digest.hexdigest()


def _validate_manifest(core: Path, expected_commit: str, injector_repo: str,
                       *, require_stamp: bool,
                       allow_extra_versions: bool = False) -> dict[str, Any]:
    manifest_path = core / MANIFEST_RELATIVE
    manifest = _read_json(manifest_path, ".runtime/upstream-sync.json")
    if not isinstance(manifest, dict) or manifest.get("version") != 2:
        _fail("upstream-sync.json is not a version 2 build manifest")
    if not isinstance(manifest.get("results"), list) or not isinstance(manifest.get("references"), list):
        _fail("upstream-sync.json is missing results or references")
    if not _valid_iso_timestamp(manifest.get("lastSuccessfulAt")):
        _fail("upstream-sync.json has no valid lastSuccessfulAt timestamp")
    source_urls, reference_urls = _load_upstream_sources(core)

    if "injectorCommit" in manifest:
        if manifest["injectorCommit"] != expected_commit:
            _fail("upstream-sync.json injectorCommit does not match the resolved checkout")
    elif require_stamp:
        _fail("upstream-sync.json is missing the stamped injectorCommit")
    if "injectorRepository" in manifest and injector_repo:
        if manifest["injectorRepository"] != injector_repo:
            _fail("upstream-sync.json injectorRepository does not match the resolved repository")

    results = manifest["results"]
    rows: dict[str, dict[str, Any]] = {}
    for row in results:
        if not isinstance(row, dict):
            _fail("invalid result row in upstream-sync.json")
        name = row.get("name")
        if not isinstance(name, str) or name not in source_urls:
            _fail("unexpected source result in upstream-sync.json")
        if name in rows:
            _fail("duplicate source result in upstream-sync.json: " + name)
        if row.get("ok") is not True:
            _fail("upstream source build did not succeed: " + name)
        commit = row.get("commit")
        if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
            _fail("upstream source result has an invalid commit: " + name)
        if _normalize_github_url(row.get("url"), name) != source_urls[name]:
            _fail("upstream source URL drifted from upstream-sources.json: " + name)
        if not isinstance(row.get("checkedModules"), int) or row["checkedModules"] < 1:
            _fail("upstream source result has no validated modules: " + name)
        snapshot_hash = row.get("snapshotSha256")
        if not isinstance(snapshot_hash, str) or not SNAPSHOT_DIGEST_RE.fullmatch(snapshot_hash):
            _fail("upstream source result has an invalid snapshot digest: " + name)
        rows[name] = row
    if set(rows) != set(source_urls):
        missing = sorted(set(source_urls) - set(rows))
        _fail("upstream-sync.json is missing source results: " + ", ".join(missing))

    modules_root = core / MODULES_RELATIVE
    if modules_root.is_symlink() or not modules_root.is_dir():
        _fail(".runtime/upstream-modules is missing")
    module_dirs = sorted(entry.name for entry in modules_root.iterdir())
    if module_dirs != sorted(rows):
        _fail(".runtime/upstream-modules does not match the manifest source set")
    for name, row in sorted(rows.items()):
        name_dir = modules_root / name
        if name_dir.is_symlink() or not name_dir.is_dir():
            _fail("upstream snapshot directory is not a directory: " + name)
        versions = sorted(entry.name for entry in name_dir.iterdir())
        if row["commit"] not in versions:
            _fail("upstream snapshot commits do not match upstream-sync.json: " + name)
        extra_versions = [version for version in versions if version != row["commit"]]
        if extra_versions and not allow_extra_versions:
            _fail("upstream snapshot commits do not match upstream-sync.json: " + name)
        for version in extra_versions:
            candidate = name_dir / version
            if (candidate.is_symlink() or not candidate.is_dir()
                    or not COMMIT_RE.fullmatch(version)):
                _fail("upstream snapshot contains an unexpected entry: " + name)
        snapshot_root = name_dir / row["commit"] / "source"
        if snapshot_root.is_symlink() or not snapshot_root.is_dir():
            _fail("upstream snapshot source is missing: " + name)
        entries = sorted(entry.name for entry in (name_dir / row["commit"]).iterdir())
        if entries != ["source"]:
            _fail("upstream snapshot contains unexpected entries: " + name)
        actual = snapshot_digest(snapshot_root)
        if actual != row["snapshotSha256"]:
            _fail("upstream snapshot digest mismatch: " + name)

    reference_rows: dict[str, dict[str, Any]] = {}
    for row in manifest["references"]:
        if not isinstance(row, dict):
            _fail("invalid reference row in upstream-sync.json")
        name = row.get("name")
        if not isinstance(name, str) or name not in reference_urls:
            _fail("unexpected reference in upstream-sync.json")
        if name in reference_rows:
            _fail("duplicate reference in upstream-sync.json: " + name)
        if row.get("ok") is not True:
            _fail("upstream reference verification did not succeed: " + name)
        commit = row.get("commit")
        if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
            _fail("upstream reference has an invalid commit: " + name)
        # Reference rows record only name/ok/commit/files (+ parsed policy), not
        # the URL; when a future manifest adds one, it must not drift.
        if "url" in row and _normalize_github_url(row.get("url"), name) != reference_urls[name]:
            _fail("upstream reference URL drifted from upstream-sources.json: " + name)
        files = row.get("files")
        if not isinstance(files, list) or not files:
            _fail("upstream reference has no verified files: " + name)
        for entry in files:
            if (not isinstance(entry, dict) or not isinstance(entry.get("path"), str)
                    or not entry["path"] or entry["path"].startswith("/")
                    or ".." in entry["path"].split("/") or "" in entry["path"].split("/")
                    or not isinstance(entry.get("sha256"), str)
                    or not SNAPSHOT_DIGEST_RE.fullmatch(entry["sha256"])):
                _fail("upstream reference has an invalid verified file entry: " + name)
        reference_rows[name] = row
    if set(reference_rows) != set(reference_urls):
        missing = sorted(set(reference_urls) - set(reference_rows))
        _fail("upstream-sync.json is missing verified references: " + ", ".join(missing))

    return {
        "manifest": manifest,
        "manifestSha256": _sha256_file(manifest_path),
        "sources": {name: {"commit": rows[name]["commit"],
                           "snapshotSha256": rows[name]["snapshotSha256"]}
                    for name in sorted(rows)},
        "references": {name: reference_rows[name]["commit"]
                       for name in sorted(reference_rows)},
    }


def _prune_unreferenced_versions(core: Path, manifest: Mapping[str, Any]) -> int:
    """Drop older verified module snapshots after a rebuild in one workspace."""
    modules_root = core / MODULES_RELATIVE
    keep = {(row["name"], row["commit"]) for row in manifest["results"]}
    removed = 0
    for name_dir in modules_root.iterdir():
        if name_dir.is_symlink() or not name_dir.is_dir():
            continue
        for version in list(name_dir.iterdir()):
            if (name_dir.name, version.name) in keep:
                continue
            if version.is_symlink() or not version.is_dir():
                _fail("upstream snapshot contains an unexpected entry: " + name_dir.name)
            shutil.rmtree(version)
            removed += 1
    return removed


def _build_info_payload(core: Path, expected_commit: str, injector_repo: str, subdir: str,
                        manifest_summary: Mapping[str, Any], upstreams: Mapping[str, str]) -> dict[str, Any]:
    package = _read_json(core / "package.json", "package.json")
    policy_hash = _sha256_file(core / POLICY_RELATIVE)
    return {
        "schema": BUILD_INFO_SCHEMA,
        "repository": injector_repo,
        "commit": expected_commit,
        "subdirectory": subdir,
        "package": {
            "name": package.get("name"),
            "version": package.get("version"),
            "lockSha256": _sha256_file(core / "package-lock.json"),
        },
        "policy": {"path": POLICY_RELATIVE, "sha256": policy_hash},
        "upstreamSync": {
            "manifestSha256": manifest_summary["manifestSha256"],
            "lastSuccessfulAt": manifest_summary["manifest"].get("lastSuccessfulAt"),
            "injectorCommit": expected_commit,
            "references": manifest_summary["references"],
            "sources": manifest_summary["sources"],
        },
        "resolvedUpstreams": dict(upstreams),
    }


def _verify_build_info(core: Path, expected_commit: str, injector_repo: str, subdir: str,
                       manifest_summary: Mapping[str, Any],
                       expected_upstreams: Mapping[str, str]) -> dict[str, Any]:
    info_path = core / BUILD_INFO_NAME
    if info_path.is_symlink() or not info_path.is_file():
        _fail("injector-build.json is missing from the published artifact")
    info = _read_json(info_path, BUILD_INFO_NAME)
    if not isinstance(info, dict) or info.get("schema") != BUILD_INFO_SCHEMA:
        _fail("injector-build.json has an unsupported schema")
    if info.get("commit") != expected_commit:
        _fail("injector-build.json commit does not match the resolved injector commit")
    stored_repo = _validate_repository(info.get("repository", ""), "injector-build repository")
    if injector_repo and stored_repo != injector_repo:
        _fail("injector-build.json repository does not match the resolved repository")
    if info.get("subdirectory") != subdir:
        _fail("injector-build.json subdirectory does not match the core layout")
    package = _read_json(core / "package.json", "package.json")
    expected_package = {
        "name": package.get("name"),
        "version": package.get("version"),
        "lockSha256": _sha256_file(core / "package-lock.json"),
    }
    if info.get("package") != expected_package:
        _fail("injector-build.json package/lock digest does not match the artifact")
    expected_policy = {"path": POLICY_RELATIVE, "sha256": _sha256_file(core / POLICY_RELATIVE)}
    if info.get("policy") != expected_policy:
        _fail("injector-build.json policy digest does not match the artifact")
    expected_sync = {
        "manifestSha256": manifest_summary["manifestSha256"],
        "lastSuccessfulAt": manifest_summary["manifest"].get("lastSuccessfulAt"),
        "injectorCommit": expected_commit,
        "references": manifest_summary["references"],
        "sources": manifest_summary["sources"],
    }
    if info.get("upstreamSync") != expected_sync:
        _fail("injector-build.json upstream manifest summary does not match .runtime/upstream-sync.json")
    resolved = info.get("resolvedUpstreams")
    if not isinstance(resolved, dict):
        _fail("injector-build.json is missing resolvedUpstreams")
    _require_resolved_upstreams(resolved, required=True)
    for name, value in resolved.items():
        _validate_commit(value, "build-info resolved upstream " + name, require_sha1=True)
    if expected_upstreams:
        wanted = _require_resolved_upstreams(expected_upstreams, required=True)
        if resolved != wanted:
            _fail("injector-build.json upstream provenance does not match this workflow run")
    return info


def verify_core(core: Path, phase: str, expected_commit: str, *,
                checkout: Optional[Path] = None,
                subdir: str = CORE_SUBDIR,
                injector_repo: str = "",
                upstreams: Optional[Mapping[str, str]] = None,
                write_build_info: bool = False) -> dict[str, Any]:
    """Validate one lifecycle phase and return a small JSON-safe report."""
    if phase not in {"source", "build", "artifact"}:
        raise ValueError("unsupported verification phase")
    core = Path(core)
    if core.is_symlink() or not core.is_dir():
        _fail("injector core directory is missing or is a symbolic link")
    expected_commit = _validate_commit(expected_commit, "expected injector commit", require_sha1=True)
    subdir = _validate_subdir(subdir)
    if injector_repo:
        injector_repo = _validate_repository(injector_repo, "injector repository")
    upstreams = dict(upstreams or {})
    if upstreams:
        _require_resolved_upstreams(upstreams, required=False)
    if write_build_info and phase != "build":
        _fail("--write-build-info is only valid in the build phase")

    _validate_required_files(core)
    package = _validate_package(core)
    policy = _validate_policy(core)
    report: dict[str, Any] = {
        "phase": phase,
        "commit": expected_commit,
        "repository": injector_repo,
        "package": package.get("name"),
        "policySha256": _sha256_file(core / POLICY_RELATIVE),
    }

    if checkout is not None:
        checkout = Path(checkout)
        _checkout_head(checkout, expected_commit)
        tracked_count, extra_count = _compare_with_checkout(core, checkout, subdir, phase)
        report["trackedCoreFiles"] = tracked_count
        report["generatedFiles"] = extra_count

    if phase == "source":
        _ensure_absent(core, ".runtime", phase,
                       "a checked-in .runtime directory is not allowed; CI must generate it")
        _ensure_absent(core, "node_modules", phase, "checked-in node_modules is not allowed")
        _ensure_absent(core, BUILD_INFO_NAME, phase, "stale injector-build.json is not allowed")
    elif phase == "build":
        _check_runtime_entries(core, phase)
        if not write_build_info:
            _ensure_absent(core, BUILD_INFO_NAME, phase,
                           "a pre-existing injector-build.json is not allowed")
        manifest_summary = _validate_manifest(core, expected_commit, injector_repo,
                                              require_stamp=False, allow_extra_versions=True)
        if write_build_info:
            if not injector_repo:
                _fail("--injector-repo is required to write injector-build.json")
            _require_resolved_upstreams(upstreams, required=True)
            manifest = manifest_summary["manifest"]
            pruned = _prune_unreferenced_versions(core, manifest)
            manifest["injectorCommit"] = expected_commit
            if injector_repo:
                manifest["injectorRepository"] = injector_repo
            _write_json(core / MANIFEST_RELATIVE, manifest)
            manifest_summary = _validate_manifest(core, expected_commit, injector_repo,
                                                  require_stamp=True)
            info = _build_info_payload(core, expected_commit, injector_repo, subdir,
                                       manifest_summary, upstreams)
            _write_json(core / BUILD_INFO_NAME, info)
            report["buildInfoWritten"] = True
            if pruned:
                report["prunedSnapshots"] = pruned
        report["manifestSha256"] = manifest_summary["manifestSha256"]
        report["upstreamReferences"] = manifest_summary["references"]
        report["upstreamSources"] = manifest_summary["sources"]
    else:  # artifact
        _check_runtime_entries(core, phase)
        _ensure_absent(core, "node_modules", phase,
                       "node_modules must not be shipped in the filter artifact")
        manifest_summary = _validate_manifest(core, expected_commit, injector_repo,
                                              require_stamp=True)
        expected_upstreams = _require_resolved_upstreams(upstreams, required=False)
        _verify_build_info(core, expected_commit, injector_repo, subdir,
                           manifest_summary, expected_upstreams)
        report["manifestSha256"] = manifest_summary["manifestSha256"]
        report["upstreamReferences"] = manifest_summary["references"]
        report["upstreamSources"] = manifest_summary["sources"]
        if expected_upstreams:
            report["resolvedUpstreams"] = expected_upstreams

    _check_symlinks_and_private_state(core, phase)
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify the cpa-injector artifact used by the cpa2sub2api filter image.")
    parser.add_argument("phase", choices=("source", "build", "artifact"))
    parser.add_argument("--core", required=True, help="path to the copied cpa-injector core")
    parser.add_argument("--checkout", default="", help="cpa-injector git checkout to compare against")
    parser.add_argument("--subdir", default=CORE_SUBDIR, help="core directory inside the checkout")
    parser.add_argument("--expected-commit", required=True, help="resolved cpa-injector commit")
    parser.add_argument("--injector-repo", default="", help="resolved owner/repo of cpa-injector")
    parser.add_argument("--upstream", action="append", default=[], metavar="NAME=COMMIT",
                        help="resolved cpa2sub2api upstream commits (cpa, cpamp, sub2api)")
    parser.add_argument("--write-build-info", action="store_true",
                        help="stamp injectorCommit and write injector-build.json (build phase)")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        upstreams = parse_upstreams(args.upstream)
        report = verify_core(
            Path(args.core), args.phase, args.expected_commit,
            checkout=Path(args.checkout) if args.checkout else None,
            subdir=args.subdir,
            injector_repo=args.injector_repo,
            upstreams=upstreams,
            write_build_info=args.write_build_info,
        )
    except Exception as error:  # noqa: BLE001 - CI error must stay a short safe line
        message = str(error) if isinstance(error, (VerificationError, ValueError, OSError)) else type(error).__name__
        print("::error::injector artifact verification failed: " + message.replace("\n", " ")[:600],
              file=sys.stderr)
        return 2
    summary = [
        "injector artifact verified: phase=%s commit=%s" % (report["phase"], report["commit"]),
        "  repository=%s core=%s" % (report.get("repository") or "-", args.core),
        "  policySha256=%s" % report["policySha256"],
    ]
    if "manifestSha256" in report:
        summary.append("  manifestSha256=%s" % report["manifestSha256"])
        summary.append("  upstreamReferences=%s" % json.dumps(report["upstreamReferences"], sort_keys=True))
        summary.append("  upstreamSources=%s" % json.dumps(report["upstreamSources"], sort_keys=True))
    if report.get("resolvedUpstreams"):
        summary.append("  resolvedUpstreams=%s" % json.dumps(report["resolvedUpstreams"], sort_keys=True))
    print("\n".join(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
