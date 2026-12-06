"""Pure, explicit provider policy; no provider requests or discovery."""
import copy
import hashlib
import ipaddress
import json
import re
from urllib.parse import urlsplit


_RULE_KEYS = frozenset({"id", "version", "enabled", "match", "anthropic_passthrough",
                        "anthropic_apikey_auth_scheme", "passthrough", "auth_scheme", "metadata", "source"})
_MATCH_KEYS = frozenset({"platform", "source_section", "base_url", "hostname"})
_BILLING_KEYS = ("upstream_billing_probe_enabled", "upstream_billing_rate_sync_enabled")
_META_KEY = "cpa2sub2api_provider_policy"
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_FIELD = re.compile(r"[a-z][a-z0-9_]{0,127}\Z")


class ProviderPolicyError(ValueError):
    def __init__(self, errors):
        self.errors = tuple(errors if isinstance(errors, (list, tuple)) else [errors])
        super().__init__("; ".join(self.errors))


def _digest(value):
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise ProviderPolicyError("provider policy metadata must be finite JSON data") from None
    return hashlib.sha256(raw).hexdigest()


def _hostname(value):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ProviderPolicyError("provider hostname must be a nonempty literal hostname")
    try:
        return ipaddress.ip_address(value).compressed.lower()
    except ValueError:
        pass
    if any(char in value for char in "*/:@?#\\[]"):
        raise ProviderPolicyError("provider hostname must not contain a wildcard, URL or port")
    try:
        host = value.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ProviderPolicyError("invalid provider hostname") from None
    labels = host.rstrip(".").split(".")
    if (len(host) > 254 or not labels or any(not re.fullmatch(
            r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):
        raise ProviderPolicyError("invalid provider hostname")
    return host


def _url(value):
    if not isinstance(value, str) or not value.strip() or "\\" in value:
        raise ProviderPolicyError("provider base_url must be an absolute HTTP URL")
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
        host = _hostname(parsed.hostname or "")
    except (ValueError, ProviderPolicyError):
        raise ProviderPolicyError("invalid provider base_url") from None
    if (parsed.scheme.lower() not in ("http", "https") or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise ProviderPolicyError("provider base_url must have no userinfo, query or fragment")
    authority = "[" + host + "]" if ":" in host else host
    if port is not None and port != {"http": 80, "https": 443}[parsed.scheme.lower()]:
        authority += ":" + str(port)
    return parsed.scheme.lower() + "://" + authority + parsed.path.rstrip("/"), host


def _verified_contracts(report):
    try:
        if not isinstance(report, dict):
            raise ValueError
        offline = (report.get("evidence_mode") == "reviewed_offline_generation"
                   and report.get("offline") is True and report.get("status") == "offline_reviewed")
        if offline:
            # Generation can use rehashed reviewed evidence without pretending
            # it is current. Destructive writes still require assert_current.
            import dynamic_source_contract
            try:
                dynamic_source_contract.assert_reviewed(report)
            except (ImportError, RuntimeError, ValueError, TypeError, KeyError):
                raise ValueError from None
        elif report.get("block_import") is not False:
            raise ValueError
        for kind in ("cpa", "sub2api"):
            if report["comparisons"][kind]["status"] != ("offline_reviewed" if offline else "verified_reviewed"):
                raise ValueError
        source = report["contracts"]["cpa"]
        target = report["contracts"]["sub2api"]
        if (not isinstance(source["derived"], dict) or not isinstance(target["derived"], dict)
                or any(not re.fullmatch(r"[0-9a-f]{64}", item["contract_id"]) for item in (source, target))):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ProviderPolicyError("verified provider source/target contract is unavailable or incompatible") from None
    return source, target


def _environment(report):
    if report is None:
        import dynamic_source_contract
        documented = dynamic_source_contract.load_reviewed_bundle()["contracts"]["sub2api"]["derived"]
        keys = {key for profile in documented.get("passthrough", {}).values()
                for key in profile.get("extra_keys", [])}
        return {"off_fields": sorted(keys), "auth_fields": {},
                "source_contract_id": None, "target_contract_id": None, "contract_sha256": None}
    source, target = _verified_contracts(report)
    try:
        passthrough = target["derived"]["passthrough"]
        if not isinstance(passthrough, dict):
            raise ValueError
        off_fields = set()
        for item in passthrough.values():
            keys = item["extra_keys"]
            if (not isinstance(keys, list) or not keys or len(set(keys)) != len(keys)
                    or any(not isinstance(key, str) or not _FIELD.fullmatch(key) for key in keys)):
                raise ValueError
            off_fields.update(keys)
            model_filter=item.get("forwarding",{}).get("optional_model_filter")
            if model_filter is not None:
                field=model_filter.get("extra_key")
                if not isinstance(field,str) or not _FIELD.fullmatch(field) or model_filter.get("default") is not False:raise ValueError
                off_fields.add(field)
        auth_fields = {value["field"]: value["platform"] for name, value in target["derived"].items()
                       if name.endswith("_auth") and isinstance(value, dict) and "field" in value}
        if any(not isinstance(key, str) or not _FIELD.fullmatch(key) for key in auth_fields):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ProviderPolicyError("verified provider source/target contract is unavailable or incompatible") from None
    env = {"off_fields": sorted(off_fields), "auth_fields": auth_fields,
           "source_contract_id": source["contract_id"], "target_contract_id": target["contract_id"]}
    env["contract_sha256"] = _digest(env)
    env["source"], env["target"] = source["derived"], target["derived"]
    env["source_context"] = {"dynamic_contract": report}
    return env


def _contract_view(env, match):
    try:
        platform = match.get("platform")
        if not any(isinstance(item, dict) and item.get("platform") == platform
                   for name, item in env["target"].items() if name.endswith("_auth")):
            import native_enum_roles
            platform, _ = native_enum_roles.wire_identity(env["source_context"], platform)
        profiles = [(name, item) for name, item in env["target"].items()
                    if name.endswith("_auth") and isinstance(item, dict)
                    and item.get("platform") == platform]
        if len(profiles) != 1:
            raise ValueError
        name, auth = profiles[0]
        passthrough = env["target"]["passthrough"][name[:-5]]
        keys, schemes = passthrough["extra_keys"], auth["allowed_values"]
        field = passthrough.get("primary_extra_key", keys[0] if len(keys) == 1 else None)
        sources = []
        for item in env["source"]["authentication"].values():
            sections = item.get("source_sections", [item.get("source_section")])
            if (not isinstance(sections, list) or not sections
                    or any(not isinstance(section, str) or not section for section in sections)):
                raise ValueError
            if match.get("source_section") in sections:
                sources.append(item)
        if (len(sources) != 1 or field not in keys
                or not isinstance(schemes, list) or not schemes
                or any(not isinstance(item, str) or not _FIELD.fullmatch(item) for item in schemes)
                or not all(isinstance(auth[key], str) and auth[key] for key in ("platform", "account_type"))):
            raise ValueError
        native = auth.get("native") is True
        if native:
            forwarding = passthrough["forwarding"]
            if (auth.get("verified") is not True or "field" in auth or forwarding.get("verified") is not True
                    or forwarding.get("native_auth_scheme") not in schemes
                    or forwarding.get("account_type") != auth["account_type"]
                    or type(forwarding.get("preserves_model_mapping")) is not bool
                    or type(forwarding.get("model_whitelist_verified")) is not bool):
                raise ValueError
            auth_field, native_scheme = None, forwarding["native_auth_scheme"]
            credential_roles=env["target"].get("account_credential_roles",{})
            model_mapping_field=credential_roles.get("by_platform",{}).get(auth["platform"],{}).get(auth["account_type"],{}).get("model_mapping")
            if credential_roles.get("verified") is not True or not isinstance(model_mapping_field,str) or not model_mapping_field:raise ValueError
        else:
            if passthrough.get("preserves_model_mapping") is not True or not _FIELD.fullmatch(auth["field"]):
                raise ValueError
            auth_field, native_scheme = auth["field"], None
    except (KeyError, AttributeError, TypeError, ValueError):
        raise ProviderPolicyError("unsupported or unverified provider platform/source authentication contract") from None
    view = {"platform": auth["platform"], "account_type": auth["account_type"],
            "source_section": match["source_section"], "field": field, "auth_field": auth_field,
            "schemes": schemes, "cpa_auth": sources[0].get("cpa_auth"), "native": native,
            "native_scheme": native_scheme,
            "preserves_model_mapping": forwarding["preserves_model_mapping"] if native else True,
            "model_whitelist_verified": forwarding["model_whitelist_verified"] if native else None,
             "model_mapping_field":model_mapping_field if native else None,
             "optional_model_filter":copy.deepcopy(forwarding.get("optional_model_filter")) if native else None,
            "source_contract_id": env["source_contract_id"], "target_contract_id": env["target_contract_id"]}
    view["contract_sha256"] = _digest(view)
    return view


def _check_native_auth(view):
    auth = view.get("cpa_auth")
    if (not isinstance(auth, dict) or auth.get("verified") is not True
            or auth.get("scheme") != view["native_scheme"]):
        raise ProviderPolicyError("native passthrough requires matching verified source and target authentication")


def _check_native_model_mapping(record, payload, view):
    if not view["native"] or view["preserves_model_mapping"]:
        return
    credentials = payload.get("credentials")
    if not isinstance(credentials, dict):
        raise ProviderPolicyError("native passthrough account credentials must be an object")
    mappings = [credentials.get(view["model_mapping_field"], {})]
    if "_conversion_model_mapping" in record:
        mappings.append(record["_conversion_model_mapping"])
    if any(not isinstance(mapping, dict) or any(not isinstance(key, str) or not isinstance(value, str) or key != value
               for key, value in mapping.items()) for mapping in mappings):
        raise ProviderPolicyError("native passthrough bypasses model mapping; nonidentity aliases require a verified routing adaptation")
    import runtime_fidelity
    if not runtime_fidelity.effective(record):return None
    finite=any(mapping for mapping in mappings) or record.get("models") or record.get("excluded")
    if not finite or view["model_whitelist_verified"] is True:return None
    option=view.get("optional_model_filter") or {}
    membership=option.get("literal_model_key_membership") or {}
    if (option.get("configured_selection_semantics_verified") is not True or membership.get("verified") is not True
            or membership.get("source_keys_only") is not True or membership.get("mapping_targets_ignored") is not True
            or membership.get("empty_mapping_allows_all") is not True or not isinstance(option.get("extra_key"),str)
            or not _FIELD.fullmatch(option["extra_key"])):
        raise ProviderPolicyError("native passthrough model selection requires a verified source-derived filter")
    suffix=membership.get("nonliteral_key_suffix")
    if not isinstance(suffix,str) or not suffix or not mappings[0]:
        raise ProviderPolicyError("native passthrough model selection has an unverified empty or wildcard domain")
    if any(key.endswith(suffix) for mapping in mappings for key in mapping):
        raise ProviderPolicyError("native passthrough model selection wildcard semantics are unverified")
    if any(set(mapping)!=set(mappings[0]) for mapping in mappings):
        raise ProviderPolicyError("native passthrough model selection producer lost source keys")
    return option["extra_key"]


def _check_auto_auth(view):
    auth = view.get("cpa_auth")
    try:
        first = auth["first_party"]
        if (auth.get("verified") is not True or first["reject_userinfo"] is not True
                or auth["first_party_scheme"] not in view["schemes"]
                or auth["third_party_scheme"] not in view["schemes"]):
            raise ValueError
        for key in ("schemes", "hostnames", "ports"):
            if (not isinstance(first[key], list) or not first[key]
                    or any(not isinstance(item, str) for item in first[key])):
                raise ValueError
        if (any(not item for item in first["schemes"])
                or any(not item for item in first["hostnames"])
                or any(item and not item.isdecimal() for item in first["ports"])):
            raise ValueError
        for host in first["hostnames"]:
            _hostname(host)
    except (KeyError, TypeError, ValueError, ProviderPolicyError):
        raise ProviderPolicyError("auto_from_cpa requires a verified code-derived authentication predicate") from None


def _compile(settings, report):
    if not isinstance(settings, dict):
        raise ProviderPolicyError("provider policy settings must be an object")
    values = settings.get("provider_policies", [])
    if not isinstance(values, list):
        raise ProviderPolicyError("provider_policies must be a list")
    env = _environment(report)
    if not values:
        return [], env
    if report is None:
        raise ProviderPolicyError("verified provider source/target contract is unavailable or incompatible")
    compiled, seen_ids, errors = [], set(), []
    for index, value in enumerate(values):
        path = "provider_policies[%d]" % index
        try:
            if not isinstance(value, dict) or set(value) - _RULE_KEYS:
                raise ProviderPolicyError("unknown rule keys or non-object rule")
            if not isinstance(value.get("id"), str) or not _IDENTIFIER.fullmatch(value["id"]):
                raise ProviderPolicyError("id must be a nonempty identifier")
            if value["id"] in seen_ids:
                raise ProviderPolicyError("duplicate policy id")
            seen_ids.add(value["id"])
            version = value.get("version")
            if not ((type(version) is int and version > 0) or
                    (isinstance(version, str) and _IDENTIFIER.fullmatch(version))):
                raise ProviderPolicyError("version must be a positive integer or identifier")
            toggle_keys = set(value) & {"passthrough", "anthropic_passthrough"}
            if (type(value.get("enabled")) is not bool or len(toggle_keys) != 1
                    or type(value[next(iter(toggle_keys))]) is not bool):
                raise ProviderPolicyError("enabled and exactly one passthrough selector must be booleans")
            passthrough_enabled = value[next(iter(toggle_keys))]
            match = value.get("match")
            if not isinstance(match, dict) or set(match) - _MATCH_KEYS:
                raise ProviderPolicyError("unknown match keys or non-object match")
            view = _contract_view(env, match)
            if "anthropic_passthrough" in value and view["native"]:
                raise ProviderPolicyError("legacy Anthropic passthrough selector cannot configure native authentication")
            if ("base_url" in match) == ("hostname" in match):
                raise ProviderPolicyError("match requires exactly one base_url or hostname")
            if "base_url" in match:
                selector, host = _url(match["base_url"])
                kind = "base_url"
            else:
                selector = host = _hostname(match["hostname"])
                kind = "hostname"
            scheme_keys = set(value) & {"auth_scheme", "anthropic_apikey_auth_scheme"}
            if len(scheme_keys) > 1 or (view["native"] and "anthropic_apikey_auth_scheme" in scheme_keys):
                raise ProviderPolicyError("authentication selector conflicts with native provider authentication")
            scheme = value[next(iter(scheme_keys))] if scheme_keys else "auto_from_cpa"
            if not isinstance(scheme, str) or scheme not in ["auto_from_cpa"] + view["schemes"]:
                raise ProviderPolicyError("unknown authentication scheme")
            if "source" in value and not isinstance(value["source"], str):
                raise ProviderPolicyError("source must be a statement string")
            if "metadata" in value and not isinstance(value["metadata"], dict):
                raise ProviderPolicyError("metadata must be an object")
            if value["enabled"] and passthrough_enabled:
                if view["native"]:
                    _check_native_auth(view)
                    if scheme != "auto_from_cpa" and scheme != view["native_scheme"]:
                        raise ProviderPolicyError("authentication selector conflicts with native provider authentication")
                elif scheme == "auto_from_cpa":
                    _check_auto_auth(view)
            compiled.append({"rule": value, "kind": kind, "selector": selector, "host": host,
                             "scheme": scheme, "passthrough_enabled": passthrough_enabled,
                             "view": view, "rule_sha256": _digest(value)})
        except ProviderPolicyError as exc:
            errors.append(path + ": " + str(exc))
    enabled = [item for item in compiled if item["rule"]["enabled"]]
    for index, first in enumerate(enabled):
        for second in enabled[index + 1:]:
            if (first["view"]["platform"] == second["view"]["platform"]
                    and first["view"]["source_section"] == second["view"]["source_section"]
                    and (first["kind"] == second["kind"] and first["selector"] == second["selector"] or
                         first["kind"] != second["kind"] and first["host"] == second["host"])):
                errors.append("provider policies have overlapping enabled selectors")
    if errors:
        raise ProviderPolicyError(errors)
    return compiled, env


def validate_provider_policies(settings, contract):
    """Return safe validation errors before any destructive reconciliation."""
    try:
        _compile(settings, contract)
    except ProviderPolicyError as exc:
        return list(exc.errors)
    return []


def _auto_scheme(base_url, view):
    _check_auto_auth(view)
    parsed = urlsplit(base_url.strip())
    authority = parsed.netloc.rsplit("@", 1)[-1]
    raw_port = authority.rsplit(":", 1)[-1] if ":" in authority and not authority.endswith("]") else ""
    first = view["cpa_auth"]["first_party"]
    first_party = (parsed.username is None and parsed.password is None
                   and parsed.scheme.casefold() in [item.casefold() for item in first["schemes"]]
                   and (parsed.hostname or "").casefold() in [item.casefold() for item in first["hostnames"]]
                   and raw_port in first["ports"])
    return view["cpa_auth"]["first_party_scheme" if first_party else "third_party_scheme"]


def _source_auth_view(env, record, payload):
    """Target field that selects the upstream authentication header, if any.

    The source chooses the header from the upstream authority alone. The target
    consumes its scheme field on ordinary forwarding as well as passthrough, so
    this is independent of any passthrough policy.
    """
    try:
        view = _contract_view(env, {"platform": payload.get("platform"),
                                    "source_section": record.get("source_section") or record.get("section")})
    except ProviderPolicyError:
        return None
    if (view["native"] or not view["auth_field"] or payload.get("platform") != view["platform"]
            or payload.get("type") != view["account_type"]):
        return None
    return view


def apply_provider_policy(record, account_payload, settings, contract):
    """Return a new payload and trace metadata; preserve models and runtime state."""
    rules, env = _compile(settings, contract)
    if not isinstance(record, dict) or not isinstance(account_payload, dict):
        raise ProviderPolicyError("record and account_payload must be objects")
    result = copy.deepcopy(account_payload)
    extra = result.setdefault("extra", {})
    if not isinstance(extra, dict):
        raise ProviderPolicyError("account extra must be an object")
    for field in env["off_fields"]:
        extra[field] = False
    for field, platform in env["auth_fields"].items():
        if platform != result.get("platform"):
            extra.pop(field, None)
    for key in _BILLING_KEYS:
        result[key] = extra[key] = False
    decision = {"schema": 1, "reason": "no_matching_policy", "source": "explicit_provider_policy",
                "rule_id": None, "rule_version": None, "rule_sha256": None,
                "contract_sha256": env["contract_sha256"],
                "source_contract_id": env["source_contract_id"],
                "target_contract_id": env["target_contract_id"],
                "auth_scheme": None, "warnings": []}
    matches = []
    for item in rules:
        value = item["rule"]
        if (not value["enabled"] or record.get("platform") != value["match"]["platform"]
                or (record.get("source_section") or record.get("section")) != value["match"]["source_section"]):
            continue
        canonical, host = _url(record.get("base_url"))
        if (canonical if item["kind"] == "base_url" else host) == item["selector"]:
            matches.append(item)
    if len(matches) > 1:
        raise ProviderPolicyError("record matches multiple enabled provider policies")
    if matches:
        item, value = matches[0], matches[0]["rule"]
        view = item["view"]
        source_platform, source_type = record.get("platform"), record.get("type", view["account_type"])
        if source_platform != view["platform"] or source_type != view["account_type"]:
            import native_enum_roles
            source_platform, source_type = native_enum_roles.wire_identity(
                {"dynamic_contract": contract}, source_platform, record.get("type"))
            if "type" not in record:
                source_type = view["account_type"]
        if (result.get("platform") != view["platform"] or result.get("type") != view["account_type"]
                or source_platform != view["platform"] or source_type != view["account_type"]):
            raise ProviderPolicyError("provider policy does not match the account platform/type")
        decision.update(reason="enabled" if item["passthrough_enabled"] else "explicit_off",
                        rule_id=value["id"], rule_version=value["version"], rule_sha256=item["rule_sha256"],
                        contract_sha256=view["contract_sha256"],
                        source_statement_sha256=_digest({"source": value.get("source"), "metadata": value.get("metadata")}))
        if item["passthrough_enabled"]:
            model_filter_field=_check_native_model_mapping(record, result, view)
            scheme = (view["native_scheme"] if view["native"] else
                      _auto_scheme(record["base_url"], view) if item["scheme"] == "auto_from_cpa" else item["scheme"])
            extra[view["field"]] = True
            if model_filter_field:extra[model_filter_field]=True
            if view["auth_field"]:
                extra[view["auth_field"]] = scheme
            decision["auth_scheme"] = scheme
            if view["native"]:
                decision.update(preserves_model_mapping=view["preserves_model_mapping"],
                                model_whitelist_verified=view["model_whitelist_verified"] or bool(model_filter_field),
                                model_filter_enabled=bool(model_filter_field))
    elif record.get("fingerprint") or record.get("cloak"):
        decision["warnings"].append("client profile present without an explicit provider policy; passthrough remains off")
    if decision["auth_scheme"] is None:
        source_view = _source_auth_view(env, record, result)
        if source_view is not None:
            try:
                scheme = _auto_scheme(record["base_url"], source_view)
            except (ProviderPolicyError, AttributeError, KeyError, TypeError):
                extra.pop(source_view["auth_field"], None)
                decision["warnings"].append("source upstream authentication is unverified; target default scheme kept")
            else:
                extra[source_view["auth_field"]] = scheme
                decision.update(auth_scheme=scheme, auth_scheme_source="source_authentication")
    extra[_META_KEY] = copy.deepcopy(decision)
    if matches and item["passthrough_enabled"] and model_filter_field:
        if extra.get(model_filter_field) is not True or any(extra[key] is not False for key in _BILLING_KEYS):
            raise ProviderPolicyError("native model selection filter conflicts with policy-owned metadata or disabled diagnostics")
    return result, decision


def validate_provider_payload(record, payload, settings, contract):
    """Check policy-owned fields using the same decision as generation.

    Destructive import gates must accept an approved passthrough rather than
    enforce a global false, and must reject stale/forged policy provenance.
    """
    try:
        expected, _ = apply_provider_policy(record, payload, settings, contract)
        env = _environment(contract)
        extra = payload.get("extra") or {}
        wanted = expected["extra"]
        keys = {_META_KEY, *env["off_fields"], *_BILLING_KEYS}
        keys.update(field for field, platform in env["auth_fields"].items()
                    if platform != payload.get("platform") or field in wanted)
        boolean_keys = {*env["off_fields"], *_BILLING_KEYS}
        if (any(type(extra.get(key)) is not bool for key in boolean_keys)
                or any(extra.get(key) != wanted.get(key) for key in keys)
                or any(payload.get(key) is not False for key in _BILLING_KEYS)):
            return ["account provider policy fields or provenance do not match current policy"]
    except (ProviderPolicyError, AttributeError, TypeError) as exc:
        return list(exc.errors) if isinstance(exc, ProviderPolicyError) else ["provider payload is malformed"]
    return []
