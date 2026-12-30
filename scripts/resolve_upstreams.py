#!/usr/bin/env python3
"""Resolve immutable source refs required by the image workflow."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Callable, Mapping, Optional


# `python scripts/resolve_upstreams.py` puts only ``scripts/`` on sys.path.
# The source-contract helpers live at the repository root, so make the checkout
# root importable before main() imports build_sub2api_release/dynamic_source_contract.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


REPOSITORY_KEYS = ("CPA_REPO", "SUB2API_REPO", "CPAMP_REPO")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
TAG_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,160}$")


def _repository(value: object, key: str) -> str:
    if (not isinstance(value, str) or not REPOSITORY_RE.fullmatch(value.strip())
            or any(part in {".", ".."} for part in value.strip().split("/"))):
        raise ValueError("missing or invalid repository variable: " + key)
    return value.strip()


def _commit(value: object, label: str) -> str:
    if not isinstance(value, str) or not COMMIT_RE.fullmatch(value):
        raise ValueError(label + " did not resolve to a 40-character commit SHA")
    return value


def resolve_upstreams(
    repositories: Mapping[str, str],
    latest_release_tag: Callable[[str], tuple[str, object]],
    revision_resolver: Callable[[dict], dict],
    default_repositories: Optional[Mapping[str, str]] = None,
) -> dict[str, str]:
    """Resolve the CPA release and the current default branches of both peers.

    Explicit repository variables take precedence. Empty or unset values fall
    back to the defaults supplied by the release module, so a missing GitHub
    Actions variable cannot disable updates for the official repositories. The
    source-contract helpers own network access, source verification, and commits.
    """
    defaults = default_repositories or {}
    repos = {}
    for key in REPOSITORY_KEYS:
        value = repositories.get(key)
        if not isinstance(value, str) or not value.strip():
            value = defaults.get(key)
        repos[key] = _repository(value, key)
    if len(set(value.lower() for value in repos.values())) != len(repos):
        raise ValueError("source repositories must be distinct")
    release_tag, metadata = latest_release_tag(repos["CPA_REPO"])
    if not isinstance(metadata, Mapping) or metadata.get("source") != "online":
        raise ValueError("latest release tag was not confirmed online")
    if not isinstance(release_tag, str) or not TAG_RE.fullmatch(release_tag):
        raise ValueError("CLIProxyAPI latest release tag is invalid")

    cpa = revision_resolver({"repo": repos["CPA_REPO"], "ref": release_tag})
    sub2api = revision_resolver({"repo": repos["SUB2API_REPO"], "ref": "HEAD"})
    cpamp = revision_resolver({"repo": repos["CPAMP_REPO"], "ref": "HEAD"})
    return {
        "cpa_commit": _commit(cpa.get("commit") if isinstance(cpa, dict) else None, "CLIProxyAPI"),
        "cpa_version": release_tag,
        "sub2api_commit": _commit(sub2api.get("commit") if isinstance(sub2api, dict) else None, "Sub2API"),
        "cpamp_commit": _commit(cpamp.get("commit") if isinstance(cpamp, dict) else None, "CPAMP"),
    }


def write_outputs(path: str | os.PathLike[str], outputs: Mapping[str, str], *,
                  repositories: Optional[Mapping[str, str]] = None) -> None:
    expected = {"cpa_commit", "cpa_version", "sub2api_commit", "cpamp_commit"}
    if set(outputs) != expected:
        raise ValueError("resolved upstream outputs are incomplete")
    rows = []
    for key in sorted(expected):
        value = outputs[key]
        if not isinstance(value, str) or not value or any(char in value for char in ("\r", "\n")):
            raise ValueError("resolved upstream output is invalid: " + key)
        rows.append(key + "=" + value + "\n")
    if repositories is not None:
        for key in REPOSITORY_KEYS:
            rows.append(key.lower() + "=" + _repository(repositories.get(key), key) + "\n")
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.writelines(rows)


def main() -> int:
    try:
        import build_sub2api_release as release
        import dynamic_source_contract as dynamic

        repository_defaults = {
            "CPA_REPO": release.CPA_REPO,
            "SUB2API_REPO": release.SUB2API_REPO,
            "CPAMP_REPO": release.CPAMP_REPO,
        }
        outputs = resolve_upstreams(
            os.environ,
            lambda repo: release._latest_release_tag(repo, offline=False, require_online=True),
            dynamic.resolve_revision,
            default_repositories=repository_defaults,
        )
        output_path = os.environ.get("GITHUB_OUTPUT", "").strip()
        if not output_path:
            raise ValueError("GITHUB_OUTPUT is unavailable")
        write_outputs(output_path, outputs, repositories=repository_defaults)
        print("Resolved upstream commits:")
        for key in ("cpa_commit", "cpa_version", "sub2api_commit", "cpamp_commit"):
            print("  %s=%s" % (key, outputs[key]))
        return 0
    except Exception as error:
        print("::error::upstream resolution failed (%s)" % type(error).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
