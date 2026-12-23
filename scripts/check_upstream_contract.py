#!/usr/bin/env python3
"""Fail image publication when the current upstream source contract drifts."""
from __future__ import annotations

import os
import re
import sys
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


def check_contract(
    sub2api_commit: str,
    sub2api_repo: str,
    verify: Callable[..., Mapping[str, object]],
    *,
    cpa_commit: str | None = None,
    cpa_repo: str | None = None,
    cpamp_commit: str | None = None,
    cpamp_repo: str | None = None,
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

    report = verify(**verify_kwargs)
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
        import build_sub2api_release as release

        commit = os.environ.get("SUB2API_COMMIT", "").strip()
        repo = os.environ.get("SUB2API_REPO", "").strip()
        cpa_commit = os.environ.get("CPA_COMMIT", "").strip()
        cpa_repo = os.environ.get("CPA_REPO", "").strip()
        cpamp_commit = os.environ.get("CPAMP_COMMIT", "").strip()
        cpamp_repo = os.environ.get("CPAMP_REPO", "").strip()
        report = check_contract(commit, repo, release.verify_contract,
                                cpa_commit=cpa_commit, cpa_repo=cpa_repo,
                                cpamp_commit=cpamp_commit, cpamp_repo=cpamp_repo)
        print("Upstream source contract verified for %s, %s, and %s (%s source records)."
              % (cpa_commit[:12], commit[:12], cpamp_commit[:12], report.get("sources", 0)))
        return 0
    except Exception as error:
        print("::error::upstream contract check failed (%s)" % type(error).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
