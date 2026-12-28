"""Run a complete, unmodified CPA source behind source-bound Sub2API accounts."""
from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import hashlib
import hmac
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import ProxyHandler, build_opener

from relay.config import _atomic_write, _private_dir, _state_lock

try:
    import image_normalize
except ImportError:  # optional in minimal test environments
    image_normalize = None


FORMAT = "cpa2sub2api-official-runtime"
SCOPE_HEADER = "x-cpa-request-scope"
PIN_HEADER = "x-cpa2sub2api-pin"
PIN_REGISTRY = "/__cpa2sub2api/registry"
SCOPE_TEMPLATE = "{{user_id}}/{{api_key_id}}/{{request_id}}"
ROOT = Path(__file__).resolve().parent
HOP_HEADERS = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
                         "te", "trailer", "transfer-encoding", "upgrade"})

_IMAGE_LIMIT_RE = re.compile(
    r"(?:image|per[- ]image|each image)[^.!?\n]{0,100}"
    r"(?:larger than|exceeds|maximum(?:\s+size)?(?:\s+of)?|limit(?:ed)?(?:\s+(?:to|is))?|max(?:imum)?|must be (?:under|below|smaller than))"
    r"[^0-9]{0,40}(\d+)\s*bytes?"
    r"|(?:larger than|exceeds|maximum(?:\s+size)?(?:\s+of)?|limit(?:ed)?(?:\s+(?:to|is))?|max(?:imum)?|must be (?:under|below|smaller than))"
    r"[^.!?\n]{0,60}(?:image|per[- ]image|each image)[^0-9.!?\n]{0,40}(\d+)\s*bytes?"
    r"|(?:larger than|exceeds|maximum(?:\s+size)?(?:\s+of)?|limit(?:ed)?(?:\s+(?:to|is))?|max(?:imum)?|must be (?:under|below|smaller than))"
    r"[^0-9.!?\n]{0,100}(\d+)\s*bytes?[^.!?\n]{0,40}(?:per[- ]image|per image|image)", re.I)

def _image_limit_from_error(body: bytes) -> int | None:
    """Read the real per-image byte cap from an upstream 400/413 body."""
    try:
        text = body.decode("utf-8", "replace")
    except Exception:
        return None
    match = _IMAGE_LIMIT_RE.search(text)
    if not match:
        return None
    try:
        limit = int(next(group for group in match.groups() if group is not None))
    except ValueError:
        return None
    return limit if limit > 0 else None


def _persistent_effort_fallback_body(body: bytes, error_body: bytes | None = None) -> bytes | None:
    """Translate Codex GPT-6.3 Persistent mode for an upstream that rejects it.

    Codex sends reasoning.effort="disabled" (and may include
    reasoning.experimental.persistent) for its UI Persistent mode.  Some
    OpenAI-compatible upstreams accept it; others return HTTP 400 such as
    ``level "disabled" not supported, valid levels: low, medium, high, xhigh, max``.
    Only after that exact rejection, retry *this request* with effort max and
    without experimental.persistent.  Compatible upstreams still receive the
    original body untouched.  Returns the replacement JSON bytes, or None when
    the body/error is not a GPT-6.3 Persistent fallback case.
    """
    if error_body is not None:
        try:
            payload = json.loads(error_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, dict):
            return None
        message = str(error.get("message") or "").strip().lower()
        param = str(error.get("param") or "").strip().lower()
        level_message = re.search(r'\blevel\s+["\']disabled["\']\s+not supported\b', message)
        if param:
            if param != "reasoning.effort" or "disabled" not in message or "not supported" not in message:
                return None
        elif not level_message:
            return None
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    model = str(value.get("model") or "").strip().lower()
    if not re.match(r"^gpt[-.]6[.]3(?:[-.]|$)", model):
        return None
    reasoning = value.get("reasoning")
    if not isinstance(reasoning, dict) or str(reasoning.get("effort") or "").strip().lower() != "disabled":
        return None
    reasoning["effort"] = "max"
    experimental = reasoning.get("experimental")
    if isinstance(experimental, dict):
        experimental.pop("persistent", None)
        if not experimental:
            reasoning.pop("experimental", None)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

AUTH_HEADERS = frozenset({"authorization", "x-api-key", "x-goog-api-key"})


class OfficialRuntimeError(RuntimeError):
    pass


class RoutePinError(OfficialRuntimeError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _header_snapshot(headers):
    names = {}
    for name, value in headers.items():
        key = name.lower()
        if (not re.fullmatch(r"[!#$%&'*+.^_\x60|~0-9a-z-]+", key) or key in names
                or not isinstance(value, str) or any(mark in value for mark in ("\x00", "\r", "\n"))):
            raise RoutePinError("source_route_headers_invalid")
        names[key] = value
    snapshot = b"".join(key.encode() + b"\0" + names[key].encode() + b"\0" for key in sorted(names))
    return {"headers_sha256": hashlib.sha256(snapshot).hexdigest(), "header_names": sorted(names)}


def _pin_header(key, bundle, route_id, auth_id, credential_sha, headers_sha, method, request_uri):
    def encoded(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    payload = encoded(canonical({
        "v": 1, "generation": bundle["sha256"], "source_sha256": bundle["source_sha256"],
        "route_id": route_id, "auth_id": auth_id, "credential_sha256": credential_sha,
        "headers_sha256": headers_sha, "ts": int(time.time()), "nonce": os.urandom(16).hex(),
        "method": method, "request_uri": request_uri,
    }))
    signature = hmac.digest(key, b"cpa2sub2api-pin-v1." + payload, "sha256")
    return (payload + b"." + encoded(signature)).decode("ascii")


def _pin_routes(bundle, registry):
    import build_sub2api_release as release

    if (not isinstance(registry, dict) or registry.get("generation") != bundle["sha256"]
            or registry.get("source_sha256") != bundle["source_sha256"]
            or not isinstance(registry.get("entries"), list)):
        raise RoutePinError("source_route_registry_generation_mismatch")
    by_identity = {}
    for entry in registry["entries"]:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(field), str) and entry[field] for field in (
                "section", "base_url", "credential_sha256", "headers_sha256", "auth_id")):
            raise RoutePinError("source_route_registry_invalid")
        if any(not re.fullmatch(r"[0-9a-f]{64}", entry[field]) for field in ("credential_sha256", "headers_sha256")):
            raise RoutePinError("source_route_registry_invalid")
        identity = release._identity(entry["section"], entry["base_url"], entry["credential_sha256"])
        by_identity.setdefault((tuple(identity), entry["headers_sha256"]), []).append(entry["auth_id"])
    routes = {}
    for route_id, route in bundle["routes"].items():
        if route["disabled"]:
            continue
        pin = route.get("pin")
        matches = by_identity.get((tuple(route["identity"]), pin["headers_sha256"]), ()) if pin else ()
        if len(matches) != 1:
            raise RoutePinError("source_route_binding_missing_or_ambiguous")
        routes[route_id] = matches[0]
    return routes


def client_keys(document):
    access = document.get("access")
    keys = access.get("api-keys") if isinstance(access, dict) and "api-keys" in access else document.get("api-keys")
    if not isinstance(keys, list) or any(not isinstance(key, str) or not key.strip() for key in keys):
        return []
    return list(keys)


def available(document):
    return os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME", "auto").lower() != "native"


def _signing_key(document):
    keys = client_keys(document)
    if keys:
        return keys[0].encode("utf-8")
    private = []
    pending = [document]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {"api-key", "secret-key"} and isinstance(value, str) and value:
                    private.append(value)
                elif isinstance(value, (dict, list)):
                    pending.append(value)
        elif isinstance(node, list):
            pending.extend(node)
    return canonical(private or [document])


def settings(document):
    server = document.get("server") if isinstance(document.get("server"), dict) else {}
    port = server.get("port", document.get("port", 8317))
    if type(port) is not int or not 1 <= port <= 65535:
        raise OfficialRuntimeError("official_cpa_server_port_invalid")
    return {
        "base_url": os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL", "http://official-cpa-runtime:8381"),
        "cpa_base_url": os.environ.get("CPA2SUB2API_OFFICIAL_CPA_BASE_URL", "http://127.0.0.1:%d" % port),
    }


def state_directory():
    return Path(os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_STATE", str(ROOT / "state" / "official-cpa-runtime")))


def _origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment or parsed.path.rstrip("/")):
        raise OfficialRuntimeError("official_runtime_origin_invalid")
    return value.rstrip("/")


def require_ready(bundle):
    origin = os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN") or bundle["binding"]["base_url"]
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(_origin(origin) + "/health", timeout=35) as response:
            if response.status != 200:
                raise OfficialRuntimeError("official_cpa_runtime_health_unavailable")
            health = json.loads(response.read(65536))
    except HTTPError as exc:
        exc.close()
        raise OfficialRuntimeError("官方 CPA runtime 健康检查返回 HTTP %d，已停止同步。" % exc.code) from None
    except (OSError, ValueError, OfficialRuntimeError):
        raise OfficialRuntimeError("官方 CPA runtime 健康检查无法读取，已停止同步。") from None
    has_routes = bool(bundle.get("routes"))
    if (not isinstance(health, dict) or health.get("status") != "ready"
            or health.get("source_sha256") != bundle["source_sha256"]
            or (has_routes and (health.get("generation") != bundle.get("sha256")
                                or (health.get("consumer") or {}).get("pin_protocol") != 1))):
        raise OfficialRuntimeError("官方 CPA runtime 尚未 ready 或源配置不匹配，已停止同步。")


def build_plan(document, entries, seconds, contract, report, concurrency, keep_plain, empty, binding=None, *, source_yaml=None):
    scope_template = contract.get("request_scope_template")
    if not scope_template:
        if contract.get("current_heads"):
            raise OfficialRuntimeError("official_runtime_target_request_scope_unverified")
        scope_template = SCOPE_TEMPLATE
    import build_sub2api_release as release
    from model_fidelity import target_alias_rows

    binding = copy.deepcopy(binding or settings(document))
    if set(binding) != {"base_url", "cpa_base_url"}:
        raise OfficialRuntimeError("official_runtime_binding_invalid")
    binding = {key: _origin(value) for key, value in binding.items()}
    if source_yaml is None:
        import yaml
        source_yaml = yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
    if (not isinstance(source_yaml, str)
            or release._read_direct_cpa_document("<private-source>", source_text=source_yaml) != document):
        raise OfficialRuntimeError("official_runtime_source_changed_during_generation")
    signer = _signing_key(document)
    source_sha = digest(document)
    projected = []
    for entry in entries:
        item = copy.deepcopy(entry)
        # Keep Codex identity headers for Cloudflare-protected upstreams.
        item["headers"] = {
            name: value for name, value in (item.get("headers") or {}).items()
            if str(name).strip().lower() in {"user-agent", "originator", "version", "accept"}
        }
        item["rules"] = []
        item["proxy_configured"] = False
        item.pop("v8_fields", None)
        item.pop("model_metadata_source", None)
        # Apply Sub2API's public-name policy to actual CPA registrations.
        # A projection-only bare name has no corresponding CPA route.
        declared = {id(model) for model in item["models"]}
        item["models"] = [{key: value for key, value in model.items() if key in {"name", "alias"}}
                          for model in target_alias_rows(item["models"], item["excluded"], keep_plain)
                          if id(model) in declared]
        projected.append(item)
    plan = release._plan_entries(projected, seconds, contract, report, concurrency, keep_plain, empty)
    routes = {}
    for item in plan:
        identity = list(item["identity"])
        route_id = digest(identity)[:40]
        token = hmac.new(signer, canonical([FORMAT, identity]), hashlib.sha256).hexdigest()
        account = item["account"]
        mapping = account["credentials"]["model_mapping"]
        original = copy.deepcopy(account["extra"]["cpa2sub2api_source"])
        sources = [entry for entry in entries if release._identity(entry["section"], entry["base_url"],
                   hashlib.sha256(entry["api_key"].encode()).hexdigest()) == item["identity"]]
        source_entries = [{key: copy.deepcopy(value) for key, value in entry.items()
                           if key not in {"api_key", "headers", "v8_fields"}} for entry in sources]
        routes[route_id] = {"identity": identity, "token": token, "models": list(mapping), "model_mapping": mapping.copy(),
                            "disabled": account["extra"]["cpa2sub2api_desired_status"] == "inactive"}
        route_cooldown_rules = []
        if not routes[route_id]["disabled"]:
            snapshots = [_header_snapshot(entry["headers"]) for entry in sources]
            if not snapshots or any(snapshot != snapshots[0] for snapshot in snapshots):
                raise RoutePinError("source_route_headers_ambiguous")
            routes[route_id]["pin"] = snapshots[0]
            # Preserve only the source config's model-not-found behavior.
            # Transport and compatibility errors are exported for diagnosis,
            # but must not silently change Sub2API account selection.
            route_cooldown_rules = [
                rule for rule in account["credentials"].get("temp_unschedulable_rules", ())
                if rule["error_code"] == 404 and rule["scope"] == "model"
            ]
        route_headers = dict(account["credentials"].get("header_overrides") or {})
        route_headers[SCOPE_HEADER] = scope_template
        account["credentials"].update({"base_url": binding["base_url"] + "/r/" + route_id,
                                       "api_key": token,
                                       "header_override_enabled": True,
                                       "header_overrides": route_headers,
                                       "temp_unschedulable_enabled": bool(route_cooldown_rules),
                                       "temp_unschedulable_rules": route_cooldown_rules,
                                       "custom_error_codes_enabled": False, "custom_error_codes": []})
        account["extra"]["cpa2sub2api_official_runtime"] = {
            "format": 1, "source_sha256": source_sha, "route_id": route_id,
            "source": original, "source_entries": source_entries,
        }
        if account["platform"] == contract.get("platforms", {}).get("PlatformOpenAI"):
            account["extra"].update(openai_passthrough=True, openai_passthrough_model_filter=True)
        if account["platform"] == contract.get("platforms", {}).get("PlatformAnthropic"):
            account["extra"]["anthropic_passthrough"] = True
    bundle = {"format": FORMAT, "version": 1, "source_document": copy.deepcopy(document),
              "source_sha256": source_sha, "binding": binding, "routes": routes,
              "source_yaml": source_yaml,
              "cpa_sources": copy.deepcopy(contract.get("refs", {})),
              "control_token": hmac.new(signer, canonical([FORMAT, source_sha, "full-cpa"]), hashlib.sha256).hexdigest()}
    if contract.get("current_heads") and contract.get("header_variable_open"):
        bundle["scope_variable_open"] = contract["header_variable_open"]
    bundle["sha256"] = digest(bundle)
    report.pop("unrepresented_model_flags", None)
    report.pop("response_alias_mappings_unverified", None)
    # The native projection was discarded. These counts do not describe the final plan.
    for key in ("unsupported_platform_headers", "filtered_header_entries", "replaced_case_variant_headers",
                "headers_beyond_entry_limit", "dropped_variable_headers"):
        report.pop(key, None)
    report["official_cpa_runtime"] = {"source_sha256": source_sha, "accounts": len(plan),
                                       "source_fields": sum(1 for _ in field_paths(document)),
                                       "full_cpa_path": binding["base_url"] + "/cpa"}
    return plan, bundle


def field_paths(value, prefix=""):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from field_paths(child, prefix + ("." if prefix else "") + str(key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from field_paths(child, prefix + "[%d]" % index)
    else:
        yield prefix


def validate_bundle(bundle):
    required = {"format", "version", "source_document", "source_yaml", "source_sha256", "binding", "routes", "cpa_sources", "control_token", "sha256"}
    if (not isinstance(bundle, dict) or set(bundle) - {"scope_variable_open"} != required or bundle["format"] != FORMAT
            or type(bundle["version"]) is not int or bundle["version"] != 1
            or ("scope_variable_open" in bundle and
                (not isinstance(bundle["scope_variable_open"], str) or not bundle["scope_variable_open"]))
            or not isinstance(bundle["source_document"], dict) or not isinstance(bundle["routes"], dict)
            or digest(bundle["source_document"]) != bundle["source_sha256"]
            or digest({key: value for key, value in bundle.items() if key != "sha256"}) != bundle["sha256"]):
        raise OfficialRuntimeError("official_runtime_bundle_binding_invalid")
    import build_sub2api_release as release
    if (not isinstance(bundle["source_yaml"], str)
            or release._read_direct_cpa_document("<private-source>", source_text=bundle["source_yaml"]) != bundle["source_document"]):
        raise OfficialRuntimeError("official_runtime_source_yaml_invalid")
    signer = _signing_key(bundle["source_document"])
    if set(bundle["binding"]) != {"base_url", "cpa_base_url"}:
        raise OfficialRuntimeError("official_runtime_bundle_credentials_invalid")
    control = hmac.new(signer, canonical([FORMAT, bundle["source_sha256"], "full-cpa"]), hashlib.sha256).hexdigest()
    if not isinstance(bundle["control_token"], str) or not hmac.compare_digest(control, bundle["control_token"]):
        raise OfficialRuntimeError("official_runtime_control_token_invalid")
    for value in bundle["binding"].values():
        _origin(value)
    for route_id, route in bundle["routes"].items():
        if (not isinstance(route, dict) or set(route) - {"model_mapping", "pin"} != {"identity", "token", "models", "disabled"}
                or not isinstance(route["identity"], list) or len(route["identity"]) != 3
                or route_id != digest(route["identity"])[:40] or type(route["disabled"]) is not bool
                or not isinstance(route["models"], list) or any(not isinstance(model, str) for model in route["models"])):
            raise OfficialRuntimeError("official_runtime_route_invalid")
        if "model_mapping" in route and (not isinstance(route["model_mapping"], dict)
                or set(route["model_mapping"]) != set(route["models"])
                or any(not isinstance(target, str) or not target for target in route["model_mapping"].values())):
            raise OfficialRuntimeError("official_runtime_route_invalid")
        if "pin" in route:
            pin = route["pin"]
            if (not isinstance(pin, dict) or set(pin) != {"headers_sha256", "header_names"}
                    or not isinstance(pin["headers_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", pin["headers_sha256"])
                    or not isinstance(pin["header_names"], list)
                    or any(not isinstance(name, str) or name != name.lower() for name in pin["header_names"])):
                raise RoutePinError("source_route_binding_invalid")
        expected = hmac.new(signer, canonical([FORMAT, route["identity"]]), hashlib.sha256).hexdigest()
        if not isinstance(route["token"], str) or not hmac.compare_digest(expected, route["token"]):
            raise OfficialRuntimeError("official_runtime_route_token_invalid")
    return bundle


def export_bundle(bundle, state_dir=None):
    validate_bundle(bundle)
    root = Path(state_dir or state_directory())
    generation = root / "generations" / bundle["sha256"]
    source_path = generation / "source.yaml"
    source_bytes = bundle["source_yaml"].encode("utf-8")
    with _state_lock(root):
        try:
            current = load_bundle(root, staged=True)
            if current == bundle and source_path.read_bytes() == source_bytes:
                return {"state_dir": str(root), "source_sha256": bundle["source_sha256"], "generation": bundle["sha256"]}
        except (OfficialRuntimeError, OSError, ValueError):
            pass
        _private_dir(generation)
        _atomic_write(source_path, source_bytes)
        _atomic_write(generation / "bundle.json", canonical(bundle))
        if source_path.read_bytes() != source_bytes:
            raise OfficialRuntimeError("official_runtime_source_write_changed_data")
        _atomic_write(root / "STAGED", (bundle["sha256"] + "\n").encode("ascii"))
        if not (root / "CURRENT").exists():
            _atomic_write(root / "source.yaml", source_bytes)
            _atomic_write(root / "CURRENT", (bundle["sha256"] + "\n").encode("ascii"))
    return {"state_dir": str(root), "source_sha256": bundle["source_sha256"], "generation": bundle["sha256"]}


def load_bundle(state_dir, *, staged=False):
    root = Path(state_dir)
    generation = (root / ("STAGED" if staged else "CURRENT")).read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", generation):
        raise OfficialRuntimeError("official_runtime_generation_invalid")
    bundle = validate_bundle(json.loads((root / "generations" / generation / "bundle.json").read_text(encoding="utf-8")))
    if generation != bundle["sha256"]:
        raise OfficialRuntimeError("official_runtime_generation_binding_invalid")
    return bundle


def activate_bundle(bundle, state_dir=None):
    validate_bundle(bundle)
    root = Path(state_dir or state_directory())
    with _state_lock(root):
        if load_bundle(root, staged=True) != bundle:
            raise OfficialRuntimeError("official_runtime_staged_generation_changed")
        source_path = root / "generations" / bundle["sha256"] / "source.yaml"
        source_bytes = source_path.read_bytes()
        if source_bytes != bundle["source_yaml"].encode("utf-8"):
            raise OfficialRuntimeError("official_runtime_staged_source_changed")
        _atomic_write(root / "source.yaml", source_bytes)
        _atomic_write(root / "CURRENT", (bundle["sha256"] + "\n").encode("ascii"))
    return {"generation": bundle["sha256"], "source_sha256": bundle["source_sha256"]}


def _token(headers):
    authorization = headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return headers.get("x-api-key") or headers.get("x-goog-api-key") or ""


def _headers(headers, *, request=False, preserve_auth=False, preserve_scope=False):
    blocked = set(HOP_HEADERS)
    blocked.add(PIN_HEADER)
    blocked.update(part.strip().lower() for part in headers.get("Connection", "").split(",") if part.strip())
    if request:
        if not preserve_auth:
            blocked.update(AUTH_HEADERS)
        blocked.update({"host", "content-length"})
        if not preserve_scope:
            blocked.add(SCOPE_HEADER)
    return [(key, value) for key, value in headers.items() if key.lower() not in blocked]


def _append_route_id(headers, route_id):
    """Attach the opaque route identity to every route-scoped response.

    Successful streams already use this identity.  Error responses must carry
    it as well because the local Codex filter learns limit evidence from the
    response that actually failed.  The value is a route digest, never a source
    account name, credential, or token.
    """
    if not isinstance(route_id, str) or not re.fullmatch(r"[0-9a-f]{40}", route_id):
        return headers
    # The authenticated /r/<id>/ path is authoritative. Do not let an
    # upstream response spoof or stale this correlation value.
    filtered = [(key, value) for key, value in headers if str(key).lower() != "x-cpa-route-id"]
    filtered.append(("x-cpa-route-id", route_id))
    return filtered


_SSE_LIFECYCLE_EVENTS = frozenset({"response.created", "response.in_progress", "response.queued"})
_SSE_PREFIX_LIMIT = 64 * 1024


def _sse_event_parts(event_bytes: bytes) -> tuple[str, bytes, str]:
    text = event_bytes.decode("utf-8", "replace")
    event_name = ""
    data_lines = []
    for line in text.splitlines():
        if line.startswith("event:"):
            event_name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].lstrip())
    return event_name, "\n".join(data_lines).encode("utf-8"), text


async def _peek_sse_image_limit(upstream) -> tuple[int | None, bytes]:
    """Read only the pre-content SSE prefix; return (image_limit, bytes_to_forward).

    A streaming-only image rejection arrives as a 200 SSE response.failed.  We
    buffer lifecycle events until either an error or real output content is
    seen, so a retry never replays bytes the client already received.  On a
    normal stream the complete prefix is returned and forwarded unchanged.
    """
    buffered = bytearray()
    handled = 0
    async for chunk in upstream.content.iter_any():
        buffered.extend(chunk)
        while True:
            # SSE event boundary is a blank line (CRLF or LF).
            match = re.search(rb"\r?\n\r?\n", buffered[handled:])
            if match is None:
                break
            end = handled + match.end()
            event_bytes = bytes(buffered[handled:end])
            handled = end
            event_name, data_bytes, text = _sse_event_parts(event_bytes)
            if not data_bytes and not event_name:
                continue
            value = None
            try:
                value = json.loads(data_bytes) if data_bytes else None
            except (ValueError, TypeError, UnicodeError):
                pass
            value_type = value.get("type") if isinstance(value, dict) else ""
            is_error = (event_name in {"response.failed", "error"}
                        or value_type in {"response.failed", "error"}
                        or (isinstance(value, dict) and value.get("status") == "failed"))
            if is_error:
                limit = _image_limit_from_error(data_bytes) or _image_limit_from_error(text.encode("utf-8"))
                if limit:
                    return limit, bytes(buffered)
                return None, bytes(buffered)
            if value_type and value_type not in _SSE_LIFECYCLE_EVENTS:
                # First real output/status event; stop peeking and stream on.
                return None, bytes(buffered)
            if value is None and not event_name:
                return None, bytes(buffered)
        if len(buffered) >= _SSE_PREFIX_LIMIT:
            return None, bytes(buffered)
    return None, bytes(buffered)


def _image_retry_body(body: bytes, limit: int) -> tuple[bytes | None, int]:
    if image_normalize is None or not body or limit <= 0:
        return None, 0
    try:
        value = json.loads(body)
        value, changed = image_normalize.normalize(value, limit)
        if not changed:
            return None, 0
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), changed
    except Exception:
        return None, 0


async def _stream_response(request, upstream, *, route_id=None, prefix=b""):
    import aiohttp
    from aiohttp import web

    if route_id is None:
        raw_path = getattr(getattr(request, "rel_url", None), "raw_path", "")
        match = re.fullmatch(r"/r/([0-9a-f]{40})/.*", str(raw_path))
        route_id = match[1] if match else None
    response_headers = _headers(upstream.headers)
    # The route id is already present in the authenticated /r/<id>/ URL.
    # Returning the same opaque digest lets the local context guard associate
    # limit evidence with one stable upstream route without exposing an API key,
    # credential token, or source account name.
    response_headers = _append_route_id(response_headers, route_id)
    response = web.StreamResponse(status=upstream.status, headers=response_headers)
    await response.prepare(request)
    try:
        if prefix:
            await response.write(prefix)
        async for chunk in upstream.content.iter_any():
            await response.write(chunk)
    except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
        # Headers may already be committed. End the incomplete stream without
        # trying to send a second HTTP status; callers can detect the missing
        # protocol completion event and apply their own bounded retry policy.
        response.force_close()
        print(f"[runtime] upstream response interrupted error={type(exc).__name__}; closing incomplete response",
              file=sys.stderr)
        return response
    await response.write_eof()
    return response


def _bounded_timeout_seconds(name, default):
    try:
        value = float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(value) or value <= 0:
        return float(default)
    return min(value, 3600.0)


def _upstream_client_timeout():
    import aiohttp

    connect = _bounded_timeout_seconds("CPA2SUB2API_UPSTREAM_CONNECT_TIMEOUT", 30.0)
    read = _bounded_timeout_seconds("CPA2SUB2API_UPSTREAM_READ_TIMEOUT", 300.0)
    # Keep total unset so a healthy long generation can finish. Connection and
    # per-read idle limits still release a lease when an upstream stalls.
    return aiohttp.ClientTimeout(total=None, connect=connect, sock_connect=connect, sock_read=read)


def _path(path):
    decoded = unquote(path)
    if (any(part in {".", ".."} for part in decoded.split("/")) or "\\" in decoded
            or not (any(decoded == root or decoded.startswith(root + "/") for root in
                        ("/v1/models", "/v1/responses", "/v1/messages", "/v1/chat/completions", "/v1beta/models"))
                    or decoded.endswith("/models"))):
        raise OfficialRuntimeError("official_runtime_path_invalid")
    return path


def _registered_model(route, model):
    if not isinstance(model, str) or model.startswith(("__cpa", "cpa-disabled-placeholder")):
        raise ValueError("source_model_unavailable")
    mapping = route.get("model_mapping", {})
    if model in route["models"]:
        if mapping.get(model, model) != model and model in mapping.values():
            raise ValueError("source_model_ambiguous")
        return model
    # Some Sub2API protocols apply the target before forwarding. CPA itself
    # accepts the registered public name and handles the final upstream call.
    matches = [public for public, wire in mapping.items() if wire == model]
    if len(matches) == 1:
        return matches[0]
    raise ValueError("source_model_ambiguous" if matches else "source_model_unavailable")


class OfficialRuntime:
    def __init__(self, state_dir, source_config=None, consumer_binary=None, consumer_workdir=None):
        self.state_dir = Path(state_dir)
        self.source_config = Path(source_config) if source_config else None
        self.client = None
        self.errors = {}
        self.pending = {}
        self.pending_refs = {}
        self.pending_guard = asyncio.Lock()
        self.consumer_binary = Path(consumer_binary).resolve() if consumer_binary else None
        self.consumer_workdir = Path(consumer_workdir).resolve() if consumer_workdir else None
        self.consumer = None
        self.consumer_proof = None
        self.binary_commit = None
        self.expected_commit = None
        self.consumer_generation = None
        self.consumer_pin = None
        self.consumer_routes = {}
        self.consumer_home = None
        self.consumer_run = None
        self.last_consumer_error = None
        self.last_rebuild_error = None
        self._watch_task = None
        self.activate_lock = asyncio.Lock()
        try:
            drain_warning_after = float(os.environ.get("CPA2SUB2API_CONSUMER_DRAIN_TIMEOUT", "15"))
            self.consumer_drain_timeout = (drain_warning_after if math.isfinite(drain_warning_after)
                                           and drain_warning_after >= 0 else 15.0)
        except (TypeError, ValueError):
            self.consumer_drain_timeout = 15.0
        self.active = 0
        # Per bundle route/model accounts that rejected Codex Persistent as "disabled".
        # The next request for that exact route degrades before sending; a new bundle hash resets it.
        self._persistent_downgrades = set()

    async def _acquire_scope(self, scope_key):
        """Serialize the same request scope without retaining idle lock entries."""
        if scope_key is None:
            return None
        async with self.pending_guard:
            lock = self.pending.get(scope_key)
            if lock is None:
                lock = asyncio.Lock()
                self.pending[scope_key] = lock
                self.pending_refs[scope_key] = 0
            self.pending_refs[scope_key] += 1
        try:
            await lock.acquire()
        except BaseException:
            await self._release_scope_ref(scope_key, lock, acquired=False)
            raise
        return lock

    async def _release_scope_ref(self, scope_key, lock, *, acquired):
        if acquired:
            lock.release()
        async with self.pending_guard:
            if self.pending.get(scope_key) is not lock:
                return
            remaining = self.pending_refs.get(scope_key, 1) - 1
            if remaining <= 0:
                self.pending.pop(scope_key, None)
                self.pending_refs.pop(scope_key, None)
            else:
                self.pending_refs[scope_key] = remaining

    async def _release_scope(self, scope_key, lock):
        if scope_key is not None and lock is not None:
            await self._release_scope_ref(scope_key, lock, acquired=True)

    def _source_document(self, bundle):
        import build_sub2api_release as release

        source_path = self.source_config or self.state_dir / "generations" / bundle["sha256"] / "source.yaml"
        try:
            return release._read_direct_cpa_document(str(source_path))
        except release.LocalFileError:
            raise OfficialRuntimeError("official_cpa_source_invalid") from None

    def _source_matches(self, bundle):
        if digest(self._source_document(bundle)) != bundle["source_sha256"]:
            return False
        for key, setting in (("base_url", "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"),
                             ("cpa_base_url", "CPA2SUB2API_OFFICIAL_CPA_BASE_URL")):
            configured = os.environ.get(setting, "").strip()
            actual = bundle.get("binding", {}).get(key)
            if configured and (not actual or _origin(configured) != _origin(actual)):
                return False
        return True

    def bound_bundle(self):
        bundle = load_bundle(self.state_dir)
        if self._source_matches(bundle):
            return bundle
        # A release only exports STAGED until something activates it.  Adopt the
        # staged batch when it matches the mounted source, so generating a batch
        # cannot leave /health stuck on the previous generation.
        try:
            staged = load_bundle(self.state_dir, staged=True)
        except (OfficialRuntimeError, OSError, ValueError):
            staged = None
        if staged is not None and self._source_matches(staged):
            activate_bundle(staged, self.state_dir)
            return load_bundle(self.state_dir)
        raise OfficialRuntimeError("official_cpa_source_binding_mismatch")

    def rebuild_from_source(self):
        """Regenerate and activate the batch from --source-config in this image."""
        if not self.source_config:
            raise OfficialRuntimeError("official_cpa_source_unavailable")
        script = ROOT / "build_sub2api_release.py"
        output = self.state_dir / "generated-release.json"
        _private_dir(self.state_dir)
        env = dict(os.environ)
        env["CPA2SUB2API_OFFICIAL_RUNTIME_STATE"] = str(self.state_dir)
        env["CPA2SUB2API_OFFICIAL_RUNTIME"] = "official"
        missing = [name for name in ("SUB2API_REPO", "CPA_REPO", "CPAMP_REPO") if not env.get(name)]
        if missing:
            raise OfficialRuntimeError("official_cpa_rebuild_env_missing: " + ",".join(missing))
        try:
            binding = load_bundle(self.state_dir)["binding"]
        except (OfficialRuntimeError, OSError, ValueError):
            binding = {}
        if env.get("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL", "").strip():
            env["CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"] = _origin(env["CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"].strip())
        elif binding.get("base_url"):
            env["CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"] = binding["base_url"]
        else:
            env.pop("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL", None)
        if env.get("CPA2SUB2API_OFFICIAL_CPA_BASE_URL", "").strip():
            env["CPA2SUB2API_OFFICIAL_CPA_BASE_URL"] = _origin(env["CPA2SUB2API_OFFICIAL_CPA_BASE_URL"].strip())
        elif binding.get("cpa_base_url"):
            env["CPA2SUB2API_OFFICIAL_CPA_BASE_URL"] = binding["cpa_base_url"]
        else:
            env.pop("CPA2SUB2API_OFFICIAL_CPA_BASE_URL", None)
        result = subprocess.run(
            [sys.executable, str(script), "--direct", "--config", str(self.source_config),
             "--output", str(output)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=900, env=env,
        )
        if result.returncode:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            raise OfficialRuntimeError(
                "official_cpa_source_rebuild_failed: "
                + (detail[-1][:300] if detail else "exit %d" % result.returncode))
        staged = load_bundle(self.state_dir, staged=True)
        if not self._source_matches(staged):
            raise OfficialRuntimeError("official_cpa_source_binding_mismatch")
        activate_bundle(staged, self.state_dir)
        return load_bundle(self.state_dir)

    def _source_stamp(self):
        if not self.source_config:
            return None
        stat = self.source_config.stat()
        return stat.st_mtime_ns, stat.st_size

    @staticmethod
    def _source_watch_enabled():
        """Whether this process should rebuild the batch when config.yaml changes.

        The config-sync sidecar is the sole writer/activator when it is present;
        leaving this watcher enabled makes both containers build and activate
        different generations from the same shared state directory. Keep the
        default enabled for standalone runtime deployments.
        """
        return os.environ.get(
            "CPA2SUB2API_OFFICIAL_RUNTIME_SOURCE_WATCH", "1"
        ).strip().lower() not in {"0", "false", "no", "off"}

    async def _watch_source(self, last):
        last_attempt = 0.0
        while True:
            await asyncio.sleep(2)
            try:
                stamp = self._source_stamp()
            except OSError:
                continue
            changed = stamp != last
            retry = bool(self.last_rebuild_error) and time.monotonic() - last_attempt >= 60
            if not (changed or retry):
                continue
            if changed:
                last = stamp
                await asyncio.sleep(1)
            last_attempt = time.monotonic()
            try:
                await asyncio.to_thread(self.rebuild_from_source)
                self.last_rebuild_error = None
            except Exception as exc:  # keep the previous batch, retry in 60s
                self.last_rebuild_error = str(exc)

    async def start(self, _app):
        import aiohttp

        self.client = aiohttp.ClientSession(trust_env=False, auto_decompress=False,
            cookie_jar=aiohttp.DummyCookieJar(), timeout=_upstream_client_timeout(),
            skip_auto_headers={"User-Agent", "Content-Type"})
        if self.source_config:
            watch_enabled = self._source_watch_enabled()
            if watch_enabled:
                try:
                    self.bound_bundle()
                except (OfficialRuntimeError, OSError, ValueError):
                    try:
                        await asyncio.to_thread(self.rebuild_from_source)
                        self.last_rebuild_error = None
                    except Exception as exc:
                        self.last_rebuild_error = str(exc)
            elif self.consumer_binary is not None:
                # config-sync is the sole generation writer in this mode.  Use a
                # read-only binary probe so its /health 503 still advertises the
                # immutable commit that the release contract must pin.
                try:
                    await asyncio.to_thread(self._probe_consumer_binary)
                except Exception as exc:
                    self.last_consumer_error = type(exc).__name__
            if watch_enabled:
                self._watch_task = asyncio.create_task(self._watch_source(self._source_stamp()))

    async def close(self, _app):
        if self._watch_task is not None:
            self._watch_task.cancel()
            try:
                await self._watch_task
            except asyncio.CancelledError:
                pass
            self._watch_task = None
        if self.client is not None:
            await self.client.close()
        await self._stop_consumer()

    async def _stop_consumer(self):
        if self.consumer is not None:
            if self.consumer.returncode is None:
                self.consumer.terminate()
                try:
                    await asyncio.wait_for(self.consumer.wait(), timeout=10)
                except asyncio.TimeoutError:
                    self.consumer.kill()
                    await self.consumer.wait()
            self.consumer = None
        self.consumer_generation = None
        self.consumer_pin = None
        self.consumer_routes.clear()
        self.consumer_proof = None
        if self.consumer_run is not None:
            self.consumer_run.unlink(missing_ok=True)
            self.consumer_run = None

    def _probe_consumer_binary(self):
        """Read the immutable consumer version/commit without starting it."""
        if self.consumer_binary is None:
            return None
        response = subprocess.run([str(self.consumer_binary), "-h"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
        output = response.stdout.decode("utf-8", errors="replace")
        version = re.search(r"CLIProxyAPI Version:\s*([^,\s]+).*?Commit:\s*([^,\s]+)", output)
        if version is None:
            raise OfficialRuntimeError("official_cpa_binary_version_unverified")
        self.binary_commit = version[2]
        return version

    async def _wait_for_active_requests(self):
        warning_deadline = time.monotonic() + self.consumer_drain_timeout
        warned = False
        while self.active:
            if not warned and time.monotonic() >= warning_deadline:
                print("[runtime] active request drain exceeded warning threshold; "
                      "keeping the current consumer until all streams finish", file=sys.stderr)
                warned = True
            await asyncio.sleep(0.05)

    async def _ensure_consumer(self, bundle):
        if self.consumer_binary is None:
            if any(not route["disabled"] for route in bundle["routes"].values()):
                raise RoutePinError("source_route_adapter_unavailable")
            return
        async with self.activate_lock:
            if (self.consumer_generation == bundle["sha256"] and self.consumer is not None
                    and self.consumer.returncode is None):
                return
            # Check the immutable binary before waiting for active streams.
            # A commit mismatch is a configuration/pinning decision, not a
            # reason to wait forever for clients; config-sync must be able to
            # see it and pin the contract while old streams are still alive.
            version = await asyncio.to_thread(self._probe_consumer_binary)
            expected = bundle["cpa_sources"].get("router-for-me/CLIProxyAPI", "")
            self.expected_commit = expected
            if re.fullmatch(r"[0-9a-f]{40}", expected) and (not re.fullmatch(r"[0-9a-f]{7,40}", version[2]) or not expected.startswith(version[2])):
                raise OfficialRuntimeError("official_cpa_binary_commit_mismatch")
            if re.fullmatch(r"v\d+\.\d+\.\d+", expected) and version[1].lstrip("v") != expected.lstrip("v"):
                raise OfficialRuntimeError("official_cpa_binary_version_mismatch")
            await self._wait_for_active_requests()
            await self._stop_consumer()
            generation = self.state_dir / "generations" / bundle["sha256"]
            workdir = self.consumer_workdir or self.consumer_binary.parent
            descriptor, config_name = tempfile.mkstemp(prefix=".cpa2sub2api-" + bundle["sha256"][:16] + "-", suffix=".yaml", dir=workdir)
            os.close(descriptor)
            self.consumer_run = Path(config_name)
            import yaml
            source_path = self.consumer_run
            # The source config often points auth-dir at /root/.cli-proxy-api,
            # which the image's app user cannot read.  The execution copy uses
            # a private writable auth directory; the source document and bundle
            # binding remain authoritative for all other fields.
            execution_document = copy.deepcopy(bundle["source_document"])
            # Always point the execution copy at a writable auth directory.
            # The source config is commonly /root/.cli-proxy-api, which uid 1000
            # cannot read; an absent auth-dir also defaults to an inaccessible path.
            execution_auth = self.state_dir / "consumer-auth"
            _private_dir(execution_auth)
            origin = urlsplit(bundle["binding"]["cpa_base_url"])
            if origin.hostname not in {"127.0.0.1", "::1"} or origin.scheme != "http" or origin.port is None:
                raise RoutePinError("source_route_adapter_must_use_loopback")
            server = oauth = execution_document
            if execution_document.get("config-version") == 8 or isinstance(execution_document.get("api-keys"), dict):
                server, oauth = (execution_document.setdefault(section, {}) for section in ("server", "oauth"))
                if not isinstance(server, dict) or not isinstance(oauth, dict):
                    raise OfficialRuntimeError("official_cpa_execution_layout_invalid")
            oauth["auth-dir"] = str(execution_auth)
            server.update(host=origin.hostname, port=origin.port)
            if isinstance(server.get("tls"), dict):
                server["tls"]["enable"] = False
            proxy_url = os.environ.get("CPA2SUB2API_OFFICIAL_PROXY_URL", "").strip()
            if proxy_url:
                requests_config = execution_document.get("requests")
                if not isinstance(requests_config, dict):
                    requests_config = {}
                    execution_document["requests"] = requests_config
                requests_config["proxy-url"] = proxy_url
            source_bytes = yaml.safe_dump(execution_document, sort_keys=False, allow_unicode=True).encode("utf-8")
            _atomic_write(source_path, source_bytes)
            if yaml.safe_load(source_path.read_bytes()) != execution_document:
                raise OfficialRuntimeError("official_cpa_execution_copy_mismatch")
            self.consumer_home = self.state_dir / "consumer-home"
            _private_dir(self.consumer_home)
            env = dict(os.environ)
            pin_key = os.urandom(32)
            env.update(CPA2SUB2API_PINNING_KEY=pin_key.hex(), CPA2SUB2API_PINNING_GENERATION=bundle["sha256"],
                       CPA2SUB2API_PINNING_SOURCE_SHA256=bundle["source_sha256"])
            env["HOME"] = str(self.consumer_home)
            if os.name == "nt":
                env["USERPROFILE"] = str(self.consumer_home)
            self.consumer = await asyncio.create_subprocess_exec(str(self.consumer_binary), "-config", str(source_path),
                cwd=str(workdir), env=env,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            required = {model for route in bundle["routes"].values() if not route["disabled"] for model in route["models"]}
            deadline = time.monotonic() + 30
            keys = client_keys(bundle["source_document"])
            auth = {"Authorization": "Bearer " + keys[0]} if keys else {}
            # The session disables transparent decompression for proxy fidelity;
            # ask this internal registry probe for an uncompressed body so
            # listing.json() can decode it.
            auth["Accept-Encoding"] = "identity"
            while time.monotonic() < deadline and self.consumer.returncode is None:
                try:
                    import aiohttp
                    async with self.client.get(bundle["binding"]["cpa_base_url"] + "/v1/models",
                        headers=auth,
                        allow_redirects=False, timeout=aiohttp.ClientTimeout(total=3)) as listing:
                        value = await listing.json()
                        names = {model.get("id") for model in value.get("data", []) if isinstance(model, dict)}
                        if listing.status != 200 or not required <= names:
                            await asyncio.sleep(0.1)
                            continue
                    pin = _pin_header(pin_key, bundle, "registry", "", "", "", "GET", PIN_REGISTRY)
                    async with self.client.get(bundle["binding"]["cpa_base_url"] + PIN_REGISTRY,
                                               headers={PIN_HEADER: pin, "Accept-Encoding": "identity"},
                                               allow_redirects=False, timeout=aiohttp.ClientTimeout(total=3)) as response:
                        if response.status != 200:
                            raise RoutePinError("source_route_registry_unavailable")
                        selected = _pin_routes(bundle, await response.json())
                    self.consumer_generation = bundle["sha256"]
                    self.consumer_pin, self.consumer_routes = pin_key, selected
                    self.consumer_proof = {"version": version[1], "commit": version[2], "pin_protocol": 1,
                                           "bound_routes": len(selected),
                                           "binary_sha256": hashlib.sha256(self.consumer_binary.read_bytes()).hexdigest(),
                                           "source_sha256": bundle["source_sha256"], "execution_copy_sha256": hashlib.sha256(source_bytes).hexdigest()}
                    return
                except Exception as exc:
                    self.last_consumer_error = str(exc) if isinstance(exc, RoutePinError) else type(exc).__name__
                await asyncio.sleep(0.1)
            await self._stop_consumer()
            detail = (": " + self.last_consumer_error) if self.last_consumer_error else ""
            raise OfficialRuntimeError("official_cpa_model_registry_not_ready" + detail)

    def _stale_bundle(self, error):
        """Keep the last activated generation serving through a transient rebuild failure."""
        if os.environ.get("CPA2SUB2API_RUNTIME_ALLOW_STALE", "1").strip().lower() in {"0", "false", "no"}:
            raise error
        try:
            bundle = load_bundle(self.state_dir)
        except (OfficialRuntimeError, OSError, ValueError):
            raise error
        return bundle

    async def health(self, _request):
        from aiohttp import web

        try:
            bundle = self.bound_bundle()
            consumer_alive = self.consumer is not None and self.consumer.returncode is None
            if consumer_alive and self.active and self.consumer_generation != bundle["sha256"]:
                return web.json_response({"status": "draining", "active_requests": self.active,
                                          "generation": self.consumer_generation,
                                          "pending_generation": bundle["sha256"], "official_cpa": True,
                                          "consumer": self.consumer_proof,
                                          "external_consumer": self.consumer_binary is None,
                                          "drain_warning_after_seconds": self.consumer_drain_timeout})
            # A config change or binary upgrade can leave a request waiting
            # inside _ensure_consumer (draining old streams, probing the new
            # binary, or starting the new consumer).  Do not make the pin probe
            # wait behind that work: config-sync needs the immutable binary
            # commit *before* it can build the matching generation.  Returning
            # the pin immediately breaks the health-timeout deadlock while the
            # normal ready response remains authoritative once activation ends.
            activation_pending = (self.consumer is None or self.consumer.returncode is not None
                                  or self.consumer_generation != bundle["sha256"])
            if activation_pending and self.activate_lock.locked() and (self.binary_commit or self.consumer_proof):
                return web.json_response({"status": "starting", "official_cpa": True,
                                          "generation": self.consumer_generation,
                                          "pending_generation": bundle["sha256"],
                                          "source_sha256": bundle["source_sha256"],
                                          "binary_commit": self.binary_commit,
                                          "expected_commit": self.expected_commit,
                                          "consumer": self.consumer_proof,
                                          "active_requests": self.active,
                                          "external_consumer": self.consumer_binary is None,
                                          "drain_warning_after_seconds": self.consumer_drain_timeout},
                                         status=503)
            await self._ensure_consumer(bundle)
        except (OfficialRuntimeError, OSError, ValueError) as exc:
            try:
                bundle = self._stale_bundle(exc)
                await self._ensure_consumer(bundle)
            except (OfficialRuntimeError, OSError, ValueError):
                return web.json_response({"status": "unavailable",
                                          "error": str(exc) or type(exc).__name__,
                                          "rebuild_error": self.last_rebuild_error,
                                          "binary_commit": self.binary_commit,
                                          "expected_commit": self.expected_commit}, status=503)
            return web.json_response({"status": "degraded",
                                      "stale": True,
                                      "error": str(exc) or type(exc).__name__,
                                      "rebuild_error": self.last_rebuild_error,
                                      "source_sha256": bundle["source_sha256"],
                                      "generation": bundle["sha256"],
                                      "official_cpa": True,
                                      "consumer": self.consumer_proof,
                                      "external_consumer": self.consumer_binary is None}, status=200)
        return web.json_response({"status": "ready", "source_sha256": bundle["source_sha256"],
                                  "generation": bundle["sha256"], "official_cpa": True,
                                  "consumer": self.consumer_proof, "external_consumer": self.consumer_binary is None,
                                  "active_requests": self.active,
                                  "drain_warning_after_seconds": self.consumer_drain_timeout})

    async def forward(self, request):
        from aiohttp import WSServerHandshakeError, web
        from yarl import URL

        leased = False
        try:
            try:
                bundle = self.bound_bundle()
            except (OfficialRuntimeError, OSError, ValueError) as exc:
                bundle = self._stale_bundle(exc)
            raw = request.rel_url.raw_path
            token = _token(request.headers)
            full = raw.startswith("/cpa/")
            route = None
            route_id = None
            if full:
                path = raw[4:]
                if not any(hmac.compare_digest(token, key) for key in client_keys(bundle["source_document"]) + [bundle["control_token"]]):
                    return web.json_response({"error": "authentication_required"}, status=401)
            else:
                match = re.fullmatch(r"/r/([0-9a-f]{40})(/.*)", raw)
                if not match:
                    raise OfficialRuntimeError("official_runtime_route_invalid")
                route_id = match[1]
                route = bundle["routes"].get(route_id)
                path = match[2]
                if route is None or not hmac.compare_digest(token, route["token"]):
                    try:
                        staged = load_bundle(self.state_dir, staged=True)["routes"].get(match[1])
                        if staged is not None and hmac.compare_digest(token, staged["token"]):
                            return web.json_response({"error": "source_generation_pending_activation"}, status=503)
                    except (OfficialRuntimeError, OSError, ValueError):
                        pass
                    return web.json_response({"error": "authentication_required"}, status=401)
                if route["disabled"]:
                    return web.json_response({"error": "source_account_inactive"}, status=403)
                if not route.get("pin"):
                    return web.json_response({"error": "source_route_binding_missing"}, status=403)
            try:
                await self._ensure_consumer(bundle)
            except RoutePinError:
                if route is not None:
                    return web.json_response({"error": "source_route_binding_invalid"}, status=403)
                raise
            self.active += 1
            leased = True
            if route is not None and (self.consumer_generation != bundle["sha256"] or not self.consumer_pin
                                      or route_id not in self.consumer_routes):
                return web.json_response({"error": "source_route_binding_missing"}, status=403)
            path = _path(path)
            # Every authenticated model-list endpoint returns the same
            # synthetic catalog. This is deliberately suffix-based, not a
            # hard-coded /v1/models + /v1beta/models pair: Sub2API has already
            # moved Gemini to /v1beta/models and may add another versioned
            # list path later. A future model-list path must not fall through
            # to the consumer as if it were a generation request.
            if request.method == "GET" and path.endswith("/models") and route is not None:
                return web.json_response({"object": "list", "data": [
                    {"id": model, "object": "model", "owned_by": "cpa"} for model in route["models"]]})
            body = await request.read()
            websocket = request.headers.get("Upgrade", "").lower() == "websocket"
            if route is not None and not websocket:
                if path.startswith("/v1beta/models/"):
                    resource, separator, operation = path[len("/v1beta/models/"):].rpartition(":")
                    model = unquote(resource if separator else operation)
                else:
                    try:
                        value = json.loads(body) if body else {}
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        return web.json_response({"error": {
                            "type": "invalid_request_error",
                            "code": "invalid_json",
                            "message": "Request body must be valid JSON.",
                        }}, status=400)
                    model = value.get("model") if isinstance(value, dict) else None
                try:
                    registered = _registered_model(route, model)
                except ValueError as error:
                    return web.json_response({"error": str(error)}, status=400)
                if registered != model:
                    if path.startswith("/v1beta/models/"):
                        path = "/v1beta/models/" + quote(registered, safe="") + (separator + operation if separator else "")
                    else:
                        value["model"] = registered
                        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                # If this same pinned route+model previously rejected Codex's
                # Persistent wire value, only that route's request is degraded
                # proactively. Other routes keep effort=disabled and can use
                # Persistent natively.
                if (bundle["sha256"], route_id, registered) in self._persistent_downgrades:
                    fallback_body = _persistent_effort_fallback_body(body)
                    if fallback_body is not None:
                        body = fallback_body
            query = "&".join(part for part in request.rel_url.raw_query_string.split("&")
                             if unquote(part.split("=", 1)[0]).lower() not in {"key", "api_key", "api-key"})
            target = URL(bundle["binding"]["cpa_base_url"] + path + ("?" + query if query else ""), encoded=True)
            keys = client_keys(bundle["source_document"])
            original_auth = full and token in keys
            headers = _headers(request.headers, request=True, preserve_auth=original_auth, preserve_scope=full)

            def attempt_headers():
                result = list(headers)
                if route is not None:
                    snapshot = route["pin"]
                    result = [(name, value) for name, value in result if name.lower() not in snapshot["header_names"]]
                    result.append((PIN_HEADER, _pin_header(
                        self.consumer_pin, bundle, route_id, self.consumer_routes[route_id],
                        route["identity"][2], snapshot["headers_sha256"], request.method, target.raw_path_qs)))
                elif keys and not original_auth:
                    result.append(("Authorization", "Bearer " + keys[0]))
                return result

            if websocket:
                try:
                    return await self._websocket(request, target, attempt_headers(), route)
                except WSServerHandshakeError as exc:
                    if route is not None and exc.status in {401, 403}:
                        return web.Response(status=exc.status)
                    raise
            scope = request.headers.get(SCOPE_HEADER, "") if route is not None else ""
            scope_key = ((bundle["sha256"], route_id, scope)
                         if scope and bundle.get("scope_variable_open", "{{") not in scope else None)
            # Serialize concurrent calls sharing one request scope, but do not
            # retain completed transient errors. Sub2API may retry the same
            # request ID against this account after a 429/5xx; a completed-error
            # cache would replay the first failure instead of allowing a retry.
            scope_lock = await self._acquire_scope(scope_key)
            try:
                async with self.client.request(request.method, target, data=body, headers=attempt_headers(), allow_redirects=False) as response:
                    response_headers = _append_route_id(_headers(response.headers), route_id)
                    if response.status >= 400:
                        status = response.status
                        response_body = await response.read()
                        # Compatibility for mixed upstreams: try the original
                        # Persistent request first. Only if the selected route
                        # rejects effort "disabled" do we retry this one
                        # request with effort max; compatible routes are never
                        # rewritten and keep native Persistent.
                        if response.status == 400 and route is not None and body:
                            persistent_body = _persistent_effort_fallback_body(body, response_body)
                            if persistent_body is not None:
                                print(f"[runtime] persistent_effort_unsupported model={registered}; retrying once", file=sys.stderr)
                                async with self.client.request(request.method, target, data=persistent_body,
                                                               headers=attempt_headers(), allow_redirects=False) as retried:
                                    if retried.status < 400:
                                        self._persistent_downgrades.add((bundle["sha256"], route_id, registered))
                                        return await _stream_response(request, retried)
                                    response_headers = _append_route_id(_headers(retried.headers), route_id)
                                    response_body = await retried.read()
                                    status = retried.status
                                    body = persistent_body
                        if response.status in (400, 413) and image_normalize is not None and body:
                            limit = _image_limit_from_error(response_body)
                            retry_body = None
                            if limit:
                                try:
                                    value = json.loads(body)
                                    value, changed = image_normalize.normalize(value, limit)
                                    if changed:
                                        retry_body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                                        print(f"[runtime] upstream image limit {limit} bytes; "
                                              f"downscaled {changed} inline image(s) and retrying", file=sys.stderr)
                                except (ValueError, TypeError, UnicodeError):
                                    retry_body = None
                            if retry_body is not None:
                                async with self.client.request(request.method, target, data=retry_body,
                                                               headers=attempt_headers(), allow_redirects=False) as retried:
                                    if retried.status < 400:
                                        return await _stream_response(request, retried)
                                    retry_headers = _append_route_id(_headers(retried.headers), route_id)
                                    retry_body_response = await retried.read()
                                    response_body = retry_body_response
                                    response_headers = retry_headers
                                    status = retried.status
                        # A client-side 400/413 (for example an oversized image)
                        # belongs to this attempt only.  Never cache it for the
                        # session scope, or a later valid request would inherit
                        # the previous failure for an hour.
                        return web.Response(status=status, headers=response_headers, body=response_body)
                    content_type = str(response.headers.get("Content-Type")
                                       or response.headers.get("content-type") or "").lower()
                    if (response.status < 300 and route is not None and body and image_normalize is not None
                            and not websocket and "text/event-stream" in content_type):
                        limit, prefix = await _peek_sse_image_limit(response)
                        if limit:
                            retry_body, changed = _image_retry_body(body, limit)
                            if retry_body is not None:
                                response.close()
                                print(f"[runtime] upstream image limit {limit} bytes; "
                                      f"downscaled {changed} inline image(s) and retrying", file=sys.stderr)
                                async with self.client.request(request.method, target, data=retry_body,
                                                               headers=attempt_headers(),
                                                               allow_redirects=False) as retried:
                                    if retried.status < 400:
                                        return await _stream_response(request, retried)
                                    retry_headers = _append_route_id(_headers(retried.headers), route_id)
                                    return web.Response(status=retried.status, headers=retry_headers,
                                                        body=await retried.read())
                        return await _stream_response(request, response, prefix=prefix)
                    return await _stream_response(request, response)


            finally:
                await self._release_scope(scope_key, scope_lock)
        except (OfficialRuntimeError, KeyError, OSError, TypeError, ValueError):
            return web.json_response({"error": "official_cpa_runtime_source_or_request_invalid"}, status=503)
        finally:
            if leased:
                self.active -= 1

    async def _websocket(self, request, target, headers, route):
        import aiohttp
        from aiohttp import web

        blocked = {"sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions", "sec-websocket-protocol"}
        headers = [(key, value) for key, value in headers if key.lower() not in blocked]
        protocols = tuple(value.strip() for value in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if value.strip())
        async with self.client.ws_connect(target, headers=headers, protocols=protocols, autoping=False, max_msg_size=0) as upstream:
            downstream = web.WebSocketResponse(protocols=(upstream.protocol,) if upstream.protocol else (), autoping=False, max_msg_size=0)
            await downstream.prepare(request)

            async def pump(source, destination):
                async for message in source:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        if source is downstream and route is not None:
                            try:
                                value = json.loads(message.data)
                            except ValueError:
                                value = None
                            if isinstance(value, dict) and "model" in value:
                                try:
                                    registered = _registered_model(route, value["model"])
                                except ValueError as error:
                                    reason = str(error).encode("ascii")
                                    await destination.close(code=1008, message=reason)
                                    await source.close(code=1008, message=reason)
                                    break
                                if registered != value["model"]:
                                    value["model"] = registered
                                    await destination.send_str(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
                                    continue
                        await destination.send_str(message.data)
                    elif message.type == aiohttp.WSMsgType.BINARY:
                        await destination.send_bytes(message.data)
                    elif message.type == aiohttp.WSMsgType.PING:
                        await destination.ping(message.data)
                    elif message.type == aiohttp.WSMsgType.PONG:
                        await destination.pong(message.data)
                    elif message.type == aiohttp.WSMsgType.ERROR:
                        break
                await destination.close(code=source.close_code or 1000)

            tasks = [asyncio.create_task(pump(downstream, upstream)), asyncio.create_task(pump(upstream, downstream))]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            return downstream


def create_app(runtime):
    from aiohttp import web

    app = web.Application(client_max_size=0)
    app.on_startup.append(runtime.start)
    app.on_cleanup.append(runtime.close)
    app.router.add_get("/health", runtime.health)
    app.router.add_route("*", "/{path:.*}", runtime.forward)
    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description="使用官方 CPA 完整源配置执行请求，按来源绑定 Sub2API 账号。")
    parser.add_argument("--state-dir", default=str(state_directory()))
    parser.add_argument("--source-config", default="", help="复用既有官方 CPA 时填写其实际挂载的配置；默认使用私有 source.yaml。")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8381)
    parser.add_argument("--consumer-binary", default=os.environ.get("CPA2SUB2API_OFFICIAL_CPA_BINARY", ""),
                        help="官方 CPA 二进制路径；填写后由本项目启动并排空更新完整源执行副本。")
    parser.add_argument("--consumer-workdir", default="", help="官方 CPA 的工作目录，保留源配置相对资源路径。")
    parser.add_argument("--activate-staged", action="store_true", help="目标同步完成后激活已暂存的完整源批次。")
    options = parser.parse_args(argv)
    if not options.source_config:
        mounted_source = Path("/app/config.yaml")
        if mounted_source.is_file():
            options.source_config = str(mounted_source)
    if options.activate_staged:
        result = activate_bundle(load_bundle(options.state_dir, staged=True), options.state_dir)
        print(json.dumps(result))
        return 0
    from aiohttp import web

    runtime = OfficialRuntime(options.state_dir, options.source_config or None,
                              options.consumer_binary or None, options.consumer_workdir or None)
    web.run_app(create_app(runtime), host=options.listen, port=options.port, access_log=None, print=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
