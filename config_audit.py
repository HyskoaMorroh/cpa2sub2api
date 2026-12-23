#!/usr/bin/env python3
"""Report upstream credentials that routing will not select.

The audit is intentionally read-only and never prints API keys.  It mirrors
the latest CLIProxyAPI rules:

* ``weight`` omitted means 1;
* under ``weighted-round-robin`` a non-positive weight excludes the credential;
* ``openai-compatibility`` providers may use an explicit ``disabled: true``;
* an ``excluded-models`` entry of ``*`` removes every model from the route.

Both the legacy flat sections and the V8 ``api-keys`` group layout are read.
The result is meant to make implicit ``weight: 0`` state visible before
config-sync builds a release.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

import yaml

FLAT_SECTIONS = (
    "codex-api-key",
    "claude-api-key",
    "gemini-api-key",
    "interactions-api-key",
    "xai-api-key",
    "openai-compatibility",
    "vertex-api-key",
    "meta-api-key",
)


def _host(value: Any) -> str:
    try:
        return urlsplit(str(value or "")).hostname or "?"
    except ValueError:
        return "?"


def _weight(value: Any) -> int | None:
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _excluded_all(entry: dict) -> bool:
    return any(isinstance(item, str) and item.strip() == "*"
               for item in (entry.get("excluded-models") or ()))


def _record(
    section: str,
    index: int,
    entry: dict,
    strategy: str,
    *,
    key_index: int | None = None,
    inherited: dict | None = None,
) -> dict:
    """Build one sanitized audit row without touching the credential value."""
    merged = dict(inherited or {})
    merged.update(entry)
    weight = _weight(merged.get("weight"))
    models = merged.get("models")
    model_count = len(models) if isinstance(models, list) else 0
    reasons: list[str] = []

    credential = merged.get("api-key")
    if not isinstance(credential, str) or not credential.strip():
        reasons.append("api-key=missing")
    if merged.get("disabled") is True:
        reasons.append("disabled")
    if strategy == "weighted-round-robin" and (weight is None or weight <= 0):
        reasons.append("weight<=0")
    if _excluded_all(merged):
        reasons.append("excluded-models=*")
    if model_count == 0:
        reasons.append("models=empty")

    return {
        "section": section,
        "index": index,
        "key_index": key_index,
        "host": _host(merged.get("base-url")),
        "priority": merged.get("priority"),
        "weight": weight,
        "models": model_count,
        "reasons": reasons,
    }


def _flat_rows(document: dict, strategy: str) -> Iterable[dict]:
    for section in FLAT_SECTIONS:
        entries = document.get(section)
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            nested = entry.get("api-key-entries")
            if isinstance(nested, list):
                # In OpenAI-compatibility, the parent is a provider group.
                # Only child api-key-entries are routable credentials.
                for key_index, key in enumerate(nested):
                    if isinstance(key, dict):
                        yield _record(section, index, key, strategy,
                                      key_index=key_index, inherited=entry)
                continue
            yield _record(section, index, entry, strategy)


def _v8_rows(document: dict, strategy: str) -> Iterable[dict]:
    groups = document.get("api-keys")
    if not isinstance(groups, dict):
        return
    for provider, entries in groups.items():
        if not isinstance(entries, list):
            continue
        for index, group in enumerate(entries):
            if not isinstance(group, dict):
                continue
            keys = group.get("keys") or ()
            if not keys:
                yield _record("api-keys." + str(provider), index, group, strategy)
                continue
            for key_index, key in enumerate(keys):
                if isinstance(key, dict):
                    yield _record("api-keys." + str(provider), index, key, strategy,
                                  key_index=key_index, inherited=group)


def audit_document(document: dict) -> dict:
    strategy = str(((document.get("routing") or {}).get("strategy") or "round-robin"))
    rows = list(_flat_rows(document, strategy)) + list(_v8_rows(document, strategy))
    inactive = [row for row in rows if row["reasons"]]
    reasons = Counter(reason for row in inactive for reason in row["reasons"])
    by_section = Counter(row["section"] for row in inactive)
    return {
        "routing_strategy": strategy,
        "summary": {
            "total": len(rows),
            "active": len(rows) - len(inactive),
            "inactive": len(inactive),
            "reasons": dict(sorted(reasons.items())),
            "sections": dict(sorted(by_section.items())),
        },
        "inactive": sorted(inactive, key=lambda row: (
            row["section"], row["host"], row["index"],
            -1 if row["key_index"] is None else row["key_index"])),
    }


def audit_file(path: str) -> dict:
    class UniqueSourceLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            seen = set()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                key = self.construct_object(key_node, deep=deep)
                try:
                    if key in seen:
                        raise ValueError("source configuration contains duplicate YAML fields")
                    seen.add(key)
                except TypeError:
                    raise ValueError("source configuration contains an invalid YAML mapping key") from None
            return super().construct_mapping(node, deep=deep)

    try:
        document = yaml.load(Path(path).read_text(encoding="utf-8"), Loader=UniqueSourceLoader)
    except ValueError:
        raise ValueError("config contains duplicate or invalid YAML mapping keys") from None
    except yaml.YAMLError:
        raise ValueError("config YAML is invalid") from None
    if not isinstance(document, dict):
        raise ValueError("config root must be a mapping")
    return audit_document(document)


def _summary_line(result: dict) -> str:
    summary = result["summary"]
    reasons = ", ".join("%s=%d" % item for item in summary["reasons"].items()) or "none"
    return ("config audit: total=%d active=%d inactive=%d; reasons: %s"
            % (summary["total"], summary["active"], summary["inactive"], reasons))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    result = audit_file(args.config)
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    if not args.quiet:
        print(_summary_line(result))
        for row in result["inactive"][:20]:
            print("  %s[%s] host=%s reasons=%s weight=%s models=%s"
                  % (row["section"], row["index"], row["host"],
                     ",".join(row["reasons"]), row["weight"], row["models"]))
        if len(result["inactive"]) > 20:
            print("  ... %d more in %s" % (len(result["inactive"]) - 20, path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
