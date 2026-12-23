#!/usr/bin/env python3
"""Resolve immutable source refs required by the image workflow."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Callable, Mapping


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
    if not isinstance(value, str) or not REPOSITORY_RE.fullmatch(value.strip()):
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
) -> dict[str, str]:
    """Resolve the CPA release and the current default branches of both peers.

    Repository names come from GitHub Actions repository variables. The existing
    source-contract helpers own the network transport, cache, and Git fallback.
    """
    repos = {key: _repository(repositories.get(key), key) for key in REPOSITORY_KEYS}
    release_tag = latest_release_tag(repos["CPA_REPO"])[0]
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


def write_outputs(path: str | os.PathLike[str], outputs: Mapping[str, str]) -> None:
    expected = {"cpa_commit", "cpa_version", "sub2api_commit", "cpamp_commit"}
    if set(outputs) != expected:
        raise ValueError("resolved upstream outputs are incomplete")
    rows = []
    for key in sorted(expected):
        value = outputs[key]
        if not isinstance(value, str) or not value or any(char in value for char in ("\r", "\n")):
            raise ValueError("resolved upstream output is invalid: " + key)
        rows.append(key + "=" + value + "\n")
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.writelines(rows)


def main() -> int:
    try:
        import build_sub2api_release as release
        import dynamic_source_contract as dynamic

        outputs = resolve_upstreams(
            os.environ,
            lambda repo: release._latest_release_tag(repo, offline=False),
            dynamic.resolve_revision,
        )
        output_path = os.environ.get("GITHUB_OUTPUT", "").strip()
        if not output_path:
            raise ValueError("GITHUB_OUTPUT is unavailable")
        write_outputs(output_path, outputs)
        print("Resolved upstream commits:")
        for key in ("cpa_commit", "cpa_version", "sub2api_commit", "cpamp_commit"):
            print("  %s=%s" % (key, outputs[key]))
        return 0
    except Exception as error:
        print("::error::upstream resolution failed (%s)" % type(error).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
