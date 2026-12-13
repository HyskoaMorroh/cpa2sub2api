#!/usr/bin/env python3
"""Resolve latest upstream releases to exact commits for a reproducible build.

The image tag remains ``latest``; only the *build source* is resolved to an
exact commit so CI can verify what was compiled. No version is hardcoded.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request


REPOS = {
    "cpa": "router-for-me/CLIProxyAPI",
    "sub2api": "Wei-Shaw/sub2api",
    "cpamp": "seakee/CPA-Manager-Plus",
}


def _json(url: str):
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "cpa2sub2api-build-resolver",
        **({"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}
           if os.environ.get("GITHUB_TOKEN") else {}),
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def resolve(repo: str) -> dict:
    # Always build the current default-branch tip, not a possibly stale release
    # tag. The release tag is retained only as a human-readable version label.
    head = str(_json("https://api.github.com/repos/%s/commits?per_page=1" % repo)[0]["sha"])
    version = "latest"
    try:
        release = _json("https://api.github.com/repos/%s/releases/latest" % repo)
        tag = str(release.get("tag_name") or "").strip()
        if tag:
            ref = _json("https://api.github.com/repos/%s/git/ref/tags/%s" % (repo, tag))
            if str((ref.get("object") or {}).get("sha") or "") == head:
                version = tag
    except Exception:
        pass
    return {"version": version, "commit": head, "source": "head"}


def main() -> int:
    resolved = {name: resolve(repo) for name, repo in REPOS.items()}
    print(json.dumps(resolved, indent=2))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            for name, value in resolved.items():
                handle.write("%s_commit=%s\n" % (name, value["commit"]))
                handle.write("%s_version=%s\n" % (name, value["version"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
