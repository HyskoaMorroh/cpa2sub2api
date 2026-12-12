#!/usr/bin/env python3
"""Fail fast when Sub2API adds a model-list endpoint or auth header we do not know.

This is not a substitute for an end-to-end test. It is the guard that turns a
silent runtime mismatch (the Gemini /v1beta/models incident) into a red CI run
with an actionable message.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

REPO = "Wei-Shaw/sub2api"
SOURCE = "backend/internal/service/upstream_models.go"
ACCEPTED_AUTH = {"authorization", "x-api-key", "x-goog-api-key"}


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={
        "User-Agent": "cpa2sub2api-contract-check",
        **({"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}
           if os.environ.get("GITHUB_TOKEN") else {}),
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def latest_commit() -> str:
    data = json.loads(fetch("https://api.github.com/repos/%s/commits?per_page=1" % REPO))
    return str(data[0]["sha"])


def main() -> int:
    commit = os.environ.get("SUB2API_COMMIT", "").strip() or latest_commit()
    source = fetch("https://raw.githubusercontent.com/%s/%s/%s" % (REPO, commit, SOURCE))

    # Every model-list literal in the current builders must end in /models.
    # The runtime deliberately handles any authenticated GET path ending in
    # /models, so a new versioned path is accepted without another hard-coded
    # pair in official_cpa_runtime.py.
    paths = sorted(set(re.findall(r'\"(/[^\"]*?/models)\"', source)))
    headers = sorted(set(re.findall(r'Header\.Set\(\"([^\"]+)\"', source)))
    auth_headers = {name.lower() for name in headers
                    if any(part in name.lower() for part in ("authorization", "api-key", "token"))}
    unknown_auth = sorted(auth_headers - ACCEPTED_AUTH)

    print("Sub2API commit:", commit)
    print("model-list paths:", ", ".join(paths) if paths else "(none found)")
    print("auth headers:", ", ".join(sorted(auth_headers)) if auth_headers else "(none found)")

    failed = False
    if not paths:
        print("::error::could not find any model-list paths in " + SOURCE, file=sys.stderr)
        failed = True
    bad_paths = [path for path in paths if not path.endswith("/models")]
    if bad_paths:
        print("::error::unsupported model-list paths: " + ", ".join(bad_paths), file=sys.stderr)
        failed = True
    if unknown_auth:
        print("::error::new auth header(s) require runtime _token support: " + ", ".join(unknown_auth),
              file=sys.stderr)
        failed = True
    if failed:
        print("Update official_cpa_runtime.py (and its tests) before building.", file=sys.stderr)
        return 1
    print("contract check: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
