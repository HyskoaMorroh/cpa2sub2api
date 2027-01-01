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
INJECTOR_REPOSITORY_KEY = "CPA_INJECTOR_REPO"
# The filter core lives in this public repository. A repository variable with
# the same name may override it, but an empty or unset variable must keep
# resolving the public source so fork deployments do not silently lose the
# filter image.
DEFAULT_INJECTOR_REPOSITORY = "HyskoaMorroh/cpa-injector"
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


def resolve_repositories(
    repositories: Mapping[str, str],
    default_repositories: Optional[Mapping[str, str]] = None,
    *,
    include_injector: bool = False,
    injector_default: str = DEFAULT_INJECTOR_REPOSITORY,
) -> dict[str, str]:
    """Return the validated repository identities actually used for resolution.

    These values are also written as workflow outputs so overrides such as
    CPA_INJECTOR_REPO reach the checkout/contract steps instead of silently
    reverting to the defaults.
    """
    defaults = default_repositories or {}
    repository_keys = REPOSITORY_KEYS
    if include_injector:
        repository_keys = REPOSITORY_KEYS + (INJECTOR_REPOSITORY_KEY,)
    repos = {}
    for key in repository_keys:
        value = repositories.get(key)
        if not isinstance(value, str) or not value.strip():
            value = defaults.get(key)
        if (include_injector and key == INJECTOR_REPOSITORY_KEY
                and (not isinstance(value, str) or not value.strip())):
            value = injector_default
        repos[key] = _repository(value, key)
    if len(set(value.lower() for value in repos.values())) != len(repos):
        raise ValueError("source repositories must be distinct")
    return repos


def resolve_upstreams(
    repositories: Mapping[str, str],
    latest_release_tag: Callable[[str], tuple[str, object]],
    revision_resolver: Callable[[dict], dict],
    default_repositories: Optional[Mapping[str, str]] = None,
    *,
    include_injector: bool = False,
    injector_default: str = DEFAULT_INJECTOR_REPOSITORY,
) -> dict[str, str]:
    """Resolve the CPA release and the current default branches of both peers.

    Explicit repository variables take precedence. Empty or unset values fall
    back to the defaults supplied by the release module, so a missing GitHub
    Actions variable cannot disable updates for the official repositories. The
    source-contract helpers own network access, source verification, and commits.

    The filter image additionally needs the current default-branch commit of
    the public cpa-injector repository. It is resolved only when requested so
    callers that predate the filter image keep their exact output contract.
    """
    defaults = default_repositories or {}
    repos = resolve_repositories(
        repositories, defaults, include_injector=include_injector,
        injector_default=injector_default)
    release_tag, metadata = latest_release_tag(repos["CPA_REPO"])
    if not isinstance(metadata, Mapping) or metadata.get("source") != "online":
        raise ValueError("latest release tag was not confirmed online")
    if not isinstance(release_tag, str) or not TAG_RE.fullmatch(release_tag):
        raise ValueError("CLIProxyAPI latest release tag is invalid")

    # The release API names a tag. A branch with the same name is unrelated.
    cpa = revision_resolver({"repo": repos["CPA_REPO"], "ref": "refs/tags/" + release_tag})
    sub2api = revision_resolver({"repo": repos["SUB2API_REPO"], "ref": "HEAD"})
    cpamp = revision_resolver({"repo": repos["CPAMP_REPO"], "ref": "HEAD"})
    outputs = {
        "cpa_commit": _commit(cpa.get("commit") if isinstance(cpa, dict) else None, "CLIProxyAPI"),
        "cpa_version": release_tag,
        "sub2api_commit": _commit(sub2api.get("commit") if isinstance(sub2api, dict) else None, "Sub2API"),
        "cpamp_commit": _commit(cpamp.get("commit") if isinstance(cpamp, dict) else None, "CPAMP"),
    }
    if include_injector:
        injector = revision_resolver({"repo": repos[INJECTOR_REPOSITORY_KEY], "ref": "HEAD"})
        outputs["injector_commit"] = _commit(
            injector.get("commit") if isinstance(injector, dict) else None, "cpa-injector")
    return outputs


def write_outputs(path: str | os.PathLike[str], outputs: Mapping[str, str], *,
                  repositories: Optional[Mapping[str, str]] = None) -> None:
    expected = {"cpa_commit", "cpa_version", "sub2api_commit", "cpamp_commit"}
    if "injector_commit" in outputs:
        expected.add("injector_commit")
    if set(outputs) != expected:
        raise ValueError("resolved upstream outputs are incomplete")
    rows = []
    for key in sorted(expected):
        value = outputs[key]
        if not isinstance(value, str) or not value or any(char in value for char in ("\r", "\n")):
            raise ValueError("resolved upstream output is invalid: " + key)
        rows.append(key + "=" + value + "\n")
    if repositories is not None:
        repository_keys = REPOSITORY_KEYS
        if INJECTOR_REPOSITORY_KEY in repositories:
            repository_keys = repository_keys + (INJECTOR_REPOSITORY_KEY,)
        for key in repository_keys:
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
            INJECTOR_REPOSITORY_KEY: DEFAULT_INJECTOR_REPOSITORY,
        }
        resolved_repositories = resolve_repositories(
            os.environ, repository_defaults, include_injector=True)
        outputs = resolve_upstreams(
            os.environ,
            lambda repo: release._latest_release_tag(repo, offline=False, require_online=True),
            dynamic.resolve_revision,
            default_repositories=repository_defaults,
            include_injector=True,
        )
        output_path = os.environ.get("GITHUB_OUTPUT", "").strip()
        if not output_path:
            raise ValueError("GITHUB_OUTPUT is unavailable")
        write_outputs(output_path, outputs, repositories=resolved_repositories)
        print("Resolved upstream commits:")
        for key in ("cpa_commit", "cpa_version", "sub2api_commit", "cpamp_commit",
                    "injector_commit"):
            print("  %s=%s" % (key, outputs[key]))
        return 0
    except Exception as error:
        print("::error::upstream resolution failed (%s)" % type(error).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
