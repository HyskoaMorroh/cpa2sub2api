#!/usr/bin/env python3
"""Fail image publication when the current upstream source contract drifts."""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from typing import Callable, Mapping


# Same entry-point rule as resolve_upstreams.py: the workflow invokes this file
# directly, so only scripts/ is on sys.path by default. Add the checkout root
# so build_sub2api_release and its root-level helpers can be imported.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REQUIRED_FIELDS = ("platforms", "header_blocked", "header_platforms", "v8_providers")
SOURCE_CHECK_RETRY_DELAYS = (1.0, 2.0)


def is_transient_source_error(error: BaseException) -> bool:
    """Retry transport failures only; source incompatibility stays fail-closed."""
    message = str(error).lower()
    source_failure = (
        "读取 github 源码失败" in message
        or "无法核对 github 提交" in message
        or "github source request failed" in message
    )
    if not source_failure or any(marker in message for marker in (
        "certificate_verify_failed", "certificate verify failed", "invalid certificate", "sslerror",
    )):
        return False
    return any(marker in message for marker in (
        "urlerror", "timeout", "timed out", "connection reset", "connection refused", "connectionreseterror",
        "remotedisconnected", "incompleteread", "public source request failed",
        "http 408", "http 425", "http 429", "http 500", "http 502", "http 503", "http 504",
    ))


def safe_error_detail(error: BaseException) -> str:
    """Keep a short actionable failure reason while redacting credential-like text."""
    message = re.sub(r"[\r\n\t]+", " ", str(error))
    message = re.sub(r"(?i)(https?://)[^\s/?#@]+@", r"\1[REDACTED]@", message)
    message = re.sub(r"(?i)\b(bearer|basic)\s+[^\s,;]+", r"\1 [REDACTED]", message)
    message = re.sub(r"(?i)\b(?:gh[pousr]_|github_pat_)[a-z0-9_]+", "[REDACTED]", message)
    message = re.sub(
        r'''(?i)\b(api[_-]?key|(?:access[_-]?|github[_-]?)?token|secret|password|authorization)(["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)''',
        r"\1\2[REDACTED]", message)
    return message[:360].replace("%", "%25") if message else "no diagnostic detail"


def check_contract(
    sub2api_commit: str,
    sub2api_repo: str,
    verify: Callable[..., Mapping[str, object]],
    *,
    cpa_commit: str | None = None,
    cpa_repo: str | None = None,
    cpamp_commit: str | None = None,
    cpamp_repo: str | None = None,
    sleep: Callable[[float], object] = time.sleep,
) -> Mapping[str, object]:
    """Verify the resolved source revisions against one online contract report.

    The optional CPA and CPAMP pairs preserve direct callers that only check a
    Sub2API revision. Release CI supplies all three pairs so its checked source
    set is identical to the commits used by the runtime and config-sync images.
    This checks source contracts and does not claim to test a running VPS.
    """
    if not isinstance(sub2api_commit, str) or not COMMIT_RE.fullmatch(sub2api_commit):
        raise ValueError("SUB2API_COMMIT must be a 40-character lowercase commit SHA")
    if not isinstance(sub2api_repo, str) or not REPOSITORY_RE.fullmatch(sub2api_repo):
        raise ValueError("SUB2API_REPO is missing or invalid")
    expected_refs = {sub2api_repo: sub2api_commit}

    source_pairs = (("CPA_COMMIT", cpa_commit, "CPA_REPO", cpa_repo),
                    ("CPAMP_COMMIT", cpamp_commit, "CPAMP_REPO", cpamp_repo))
    supplied = [value is not None for _, value, _, _ in source_pairs]
    supplied += [repo is not None for _, _, _, repo in source_pairs]
    if any(supplied) and not all(supplied):
        raise ValueError("CPA and CPAMP commits and repositories must be supplied together")
    verify_kwargs = {"sub2api_ref": sub2api_commit, "offline": False, "current": True}
    if all(supplied):
        for commit_name, commit, repo_name, repo in source_pairs:
            if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
                raise ValueError(commit_name + " must be a 40-character lowercase commit SHA")
            if not isinstance(repo, str) or not REPOSITORY_RE.fullmatch(repo):
                raise ValueError(repo_name + " is missing or invalid")
            expected_refs[repo] = commit
            verify_kwargs[{"CPA_COMMIT": "cpa_ref", "CPAMP_COMMIT": "cpamp_ref"}[commit_name]] = commit
        if len(expected_refs) != 3:
            raise ValueError("CPA, CPAMP, and Sub2API repositories must be distinct")

    for attempt in range(len(SOURCE_CHECK_RETRY_DELAYS) + 1):
        try:
            report = verify(**verify_kwargs)
            break
        except Exception as error:
            if attempt >= len(SOURCE_CHECK_RETRY_DELAYS) or not is_transient_source_error(error):
                raise
            sleep(SOURCE_CHECK_RETRY_DELAYS[attempt])
    if not isinstance(report, Mapping):
        raise ValueError("upstream contract verification returned no report")
    refs = report.get("refs")
    if not isinstance(refs, Mapping) or any(refs.get(repo) != commit for repo, commit in expected_refs.items()):
        raise ValueError("upstream contract report did not bind every resolved source commit")
    if report.get("all_online") is not True:
        raise ValueError("upstream source contract was incomplete or used stale evidence")
    for field in REQUIRED_FIELDS:
        value = report.get(field)
        if not isinstance(value, (dict, list, set, tuple)) or not value:
            raise ValueError("upstream contract did not verify required field: " + field)
    return report


def main() -> int:
    try:
        # Direct invocation puts scripts/, not the repository root, on sys.path.
        import build_sub2api_release as release

        commit = os.environ.get("SUB2API_COMMIT", "").strip()
        repo = release.SUB2API_REPO
        cpa_commit = os.environ.get("CPA_COMMIT", "").strip()
        cpa_repo = release.CPA_REPO
        cpamp_commit = os.environ.get("CPAMP_COMMIT", "").strip()
        cpamp_repo = release.CPAMP_REPO
        report = check_contract(commit, repo, release.verify_contract,
                                cpa_commit=cpa_commit, cpa_repo=cpa_repo,
                                cpamp_commit=cpamp_commit, cpamp_repo=cpamp_repo)
        header = report.get("response_route_header") or {}
        if header.get("commit") != commit or type(header.get("default_allowed")) is not bool:
            raise ValueError("missing response route header contract for the resolved Sub2API commit")
        if (header.get("image_retry_header") != "x-cpa-image-retried" or
                type(header.get("image_retry_default_allowed")) is not bool):
            raise ValueError("missing image retry header contract for the resolved Sub2API commit")
        for key, spec in sorted(header["keepalive"].items()):
            print("Sub2API %s (source only): default %d, 0 or %d-%d seconds" %
                  (key, spec["default"], spec["min"], spec["max"]))
        print("Sub2API x-cpa-route-id default allowed (source only):", header["default_allowed"])
        print("Sub2API x-cpa-image-retried default allowed (source only):", header["image_retry_default_allowed"])
        print("Upstream source contract verified for %s, %s, and %s (%s source records)."
              % (cpa_commit[:12], commit[:12], cpamp_commit[:12], report.get("sources", 0)))
        return 0
    except Exception as error:
        print("::error::upstream contract check failed (%s): %s"
              % (type(error).__name__, safe_error_detail(error)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
