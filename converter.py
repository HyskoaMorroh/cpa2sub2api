"""Offline conversion choices required by the user's scheduling specification.

Source records remain intact. Deliberate differences from CPA are explicit,
configurable and hashed; this module never probes providers or edits accounts.
"""
import copy
from datetime import datetime, timezone
import hashlib
import json
import re
import sys
from urllib.parse import urlsplit

import model_selection


DEFAULT_POLICY = {
    "priority_mode": "domain_buckets", "priority_step": 10,
    "model_mode": "source", "catalog_mode": "none",
    "cooldown_mode": "requirements", "zero_weight_mode": "inactive",
    "native_limitation_policy": "strict",
    "runtime_file_policy": "report",
    "cooldown_minutes": {"401": 30, "402": 15, "400": 1, "403": 1},
    "cooldown_keywords": {
        "401": ["unauthorized", "authentication", "invalid api key", "invalid_api_key", "error"],
        "402": ["balance", "billing", "payment", "credit", "quota", "余额", "error"],
        "400": ["upstream", "overload", "temporarily unavailable"],
        "403": ["forbidden", "permission", "access denied", "error"],
    },
    # The target applies an account's hold only when one keyword occurs in the
    # error body; a 401/402/403 that no rule matches puts the account into an
    # error state that only a manual action clears. These statuses therefore
    # also match the structure of any JSON or HTML body, in any language.
    # 400 is deliberately absent: a request mistake must not hold a provider.
    "cooldown_any_body_statuses": ["401", "402", "403"],
    "client_error_keywords": ["context window is full", "context length exceeded",
                              "maximum context length", "too many tokens",
                              "prompt is too long", "invalid tool", "invalid request"],
}
_ENUMS = {
    "priority_mode": {"domain_buckets", "source"},
    "model_mode": {"highest", "source"},
    "catalog_mode": {"fill_missing", "none"},
    "cooldown_mode": {"requirements", "source"},
    "zero_weight_mode": {"inactive", "source"},
    "native_limitation_policy": {"strict", "report"},
    "runtime_file_policy": {"report", "update_existing"},
}
# Characters every JSON object, array, string or HTML document contains.
BODY_STRUCTURE_MARKERS = ("{", "[", "<", '"')


class ConversionPolicyError(ValueError):
    pass


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
        separators=(",", ":"), allow_nan=False).encode("utf8")).hexdigest()


def normalize_policy(settings):
    if not isinstance(settings, dict):
        raise ConversionPolicyError("conversion settings must be an object")
    value = settings.get("conversion_policy", {})
    if not isinstance(value, dict) or set(value) - set(DEFAULT_POLICY):
        raise ConversionPolicyError("conversion_policy has unknown fields or is not an object")
    policy = copy.deepcopy(DEFAULT_POLICY)
    for key, item in value.items():
        if isinstance(policy[key], dict) and isinstance(item, dict):
            policy[key].update(copy.deepcopy(item))
        else:
            policy[key] = copy.deepcopy(item)
    for key, choices in _ENUMS.items():
        if not isinstance(policy[key], str) or policy[key] not in choices:
            raise ConversionPolicyError("invalid conversion_policy." + key)
    if type(policy["priority_step"]) is not int or not 1 <= policy["priority_step"] <= 1000:
        raise ConversionPolicyError("priority_step must be an integer between 1 and 1000")
    for key in ("cooldown_minutes", "cooldown_keywords"):
        if not isinstance(policy[key], dict):
            raise ConversionPolicyError(key + " must be an object")
        for code, item in policy[key].items():
            if not isinstance(code, str) or not code.isdecimal() or not 100 <= int(code) <= 599:
                raise ConversionPolicyError(key + " requires literal HTTP status keys")
            if key == "cooldown_minutes":
                if type(item) is not int or not 1 <= item <= 1440:
                    raise ConversionPolicyError("cooldown_minutes values must be integers from 1 to 1440")
            elif (not isinstance(item, list) or not item or
                  any(not isinstance(word, str) or not word.strip() for word in item)):
                raise ConversionPolicyError("cooldown_keywords values require nonempty string lists")
    statuses = policy["cooldown_any_body_statuses"]
    if (not isinstance(statuses, list) or len(set(map(str, statuses))) != len(statuses) or
            any(not isinstance(code, str) or code not in policy["cooldown_minutes"] for code in statuses)):
        raise ConversionPolicyError("cooldown_any_body_statuses must list distinct statuses that have cooldown_minutes")
    if (not isinstance(policy["client_error_keywords"], list) or
            any(not isinstance(word, str) or not word.strip() for word in policy["client_error_keywords"])):
        raise ConversionPolicyError("client_error_keywords must be a string list")
    return policy


def validate_conversion_policy(settings):
    try:
        normalize_policy(settings)
    except ConversionPolicyError as exc:
        return [str(exc)]
    return []


def _bucket_key(record):
    section = record.get("source_section") or record.get("section") or record.get("group")
    raw = record.get("base_url") or ""
    if not raw:
        return str(section), ""
    try:
        parsed = urlsplit(raw)
        if (parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            raise ValueError
        parsed.port
        host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    except (TypeError, ValueError, UnicodeError):
        raise ConversionPolicyError("a source record has an invalid upstream authority") from None
    return str(section), host


def _number(value):
    return value if type(value) is int else 0


def _deduplicate(records):
    """Collapse exact repeats; conflicting policies require source correction."""
    result, seen = [], {}
    for record in records:
        section = record.get("source_section") or record.get("section")
        key = (section, record.get("platform"), record.get("type"),
               record.get("base_url"), record.get("api_key"))
        if key in seen:
            if record != seen[key]:
                raise ConversionPolicyError("duplicate source credentials have conflicting parameters")
            continue
        seen[key] = record
        result.append(record)
    return result


def _excluded(alias, patterns):
    # CPA supports '*', not shell '?' or character-class expressions.
    return any(pattern.strip() and re.fullmatch(
        ".*".join(re.escape(part) for part in pattern.strip().casefold().split("*")),
        alias.casefold(), flags=re.DOTALL) is not None for pattern in patterns)


def _selected_mapping(record, policy, catalog, keep_plain=False):
    models = record.get("models_raw") or []
    if not isinstance(models, list):
        raise ConversionPolicyError("source model list is malformed")
    filled = False
    if not models and policy["catalog_mode"] == "fill_missing":
        section = record.get("source_section") or record.get("section")
        models = (catalog or {}).get(section) or []
        filled = bool(models)
    if any(not isinstance(model, dict) or not isinstance(model.get("name"), str)
           or not model["name"].strip() or
           (model.get("alias") is not None and not isinstance(model["alias"], str)) for model in models):
        raise ConversionPolicyError("source or verified catalogue model entries are malformed")
    # Aliases can be arbitrary routing IDs. Rank a recognized alias, otherwise
    # the wire model; never erase an opaque source-declared routing contract
    # merely because its spelling has no numeric generation to compare.
    candidates, unranked = [], []
    for model in models:
        alias = str(model.get("alias") or model["name"]).strip()
        wire = model["name"].strip()
        if (policy["model_mode"] == "highest"
                and (model_selection.is_low_tier(wire) or model_selection.is_low_tier(alias))):
            continue
        rank_name = alias if model_selection.model_family_version(alias)[1] is not None else wire
        item = dict(model)
        item["name"] = rank_name
        item["_exposed_alias"] = alias
        item["_wire_name"] = model["name"].strip()
        if (policy["model_mode"] == "highest"
                and model_selection.model_family_version(rank_name)[1] is None):
            if not model_selection.is_low_tier(alias):
                unranked.append(item)
        else:
            candidates.append(item)
    if policy["model_mode"] == "highest":
        candidates = model_selection.select_highest_models(candidates, record.get("platform"),
            source_section=record.get("source_section") or record.get("section"))
        candidates += unranked
    before_exclusion, mapping = {}, {}
    excluded = record.get("excluded") or []
    if not isinstance(excluded, list) or any(not isinstance(item, str) for item in excluded):
        raise ConversionPolicyError("source exclusions must be a string list")
    effective = record.get("_source_effective_alias_mapping")
    if isinstance(effective, dict):
        # A direct-name first winner may not be the raw wire attached to this
        # alias row. The proved effective map is the consumer result itself.
        return dict(effective), dict(record["_source_effective_alias_mapping_unexcluded"]), filled, len(unranked)
    from model_fidelity import target_alias_rows
    rows = [dict(model, name=model["_wire_name"], alias=model["_exposed_alias"]) for model in candidates]
    selection = record.get("_source_pool_selected_mapping")
    for patterns, target in (([], before_exclusion), (excluded, mapping)):
        for model in target_alias_rows(rows, patterns, keep_plain):
            wire = model["name"]
            alias = model.get("alias") or wire
            if _excluded(alias, patterns):
                continue
            if isinstance(selection, dict) and not _excluded(alias, excluded) and selection.get(alias) != wire:
                continue
            if alias in target and target[alias] != wire and not _excluded(alias, excluded):
                raise ConversionPolicyError("selected alias maps to multiple wire models; a single native account cannot preserve the source pool")
            target.setdefault(alias, wire)
    return mapping, before_exclusion, filled, len(unranked)


def _prefix_parameters(settings):
    force = settings.get("source_force_model_prefix", False)
    if type(force) is not bool:
        raise ConversionPolicyError("source force-model-prefix must be a boolean")
    contract = settings.get("source_model_prefix_contract")
    if contract is None:
        # The reviewed CPA algorithm is also available to legacy offline
        # callers. Importing still requires the current official-source gate.
        contract = {"separator": "/", "retain_unprefixed_if_prefix_equals_model": True,
                    "deduplicate": "first"}
    if not isinstance(contract, dict):
        raise ConversionPolicyError("source model prefix contract must be an object")
    separator = contract.get("separator")
    retain = contract.get("retain_unprefixed_if_prefix_equals_model")
    if (not isinstance(separator, str) or not separator or len(separator) > 64
            or any(ord(char) < 32 or ord(char) == 127 for char in separator)
            or type(retain) is not bool or contract.get("deduplicate") != "first"):
        raise ConversionPolicyError("source model prefix contract is incomplete or unsupported")
    preserve = contract.get("preserve_already_prefixed", False)
    if type(preserve) is not bool:
        raise ConversionPolicyError("source model prefix contract is incomplete or unsupported")
    return force, separator, retain, preserve


def _compile_prefix_mapping(mapping, prefix, force, separator, retain_equal, preserve_already_prefixed=False):
    """Publish the selected CPA aliases as native account whitelist keys.

    The upstream wire ID stays unchanged. CPA applies exclusions before
    prefix expansion and keeps the first occurrence of a published route.
    """
    if prefix is None:
        prefix = ""
    if not isinstance(prefix, str):
        raise ConversionPolicyError("source prefix must be a string")
    prefix = prefix.strip()
    if not prefix:
        return dict(mapping)
    result = {}
    for alias, wire in mapping.items():
        base = alias.strip()
        if not base:
            continue
        if preserve_already_prefixed and base.startswith(prefix + separator):
            result.setdefault(base, wire)
            continue
        if not force or (retain_equal and prefix == base):
            result.setdefault(base, wire)
        result.setdefault(prefix + separator + base, wire)
    return result


def compile_model_context(record, contract, source, synced_at, selected_mapping=None):
    """Compile explicit CPA model advertisements into a proven native snapshot.

    This describes configured limits for client catalogues, not a probed or
    inferred provider capability. Native metadata lookup uses the wire ID.
    """
    selected = selected_mapping if selected_mapping is not None else record.get("_conversion_model_mapping_base", {})
    if not isinstance(selected, dict):
        raise ConversionPolicyError("selected source model mapping must be an object")
    windows = {}
    for model in record.get("models_raw") or []:
        if "max-context-length" not in model:
            continue
        wire = model["name"].strip()
        alias = str(model.get("alias") or model["name"]).strip()
        if selected.get(alias) != wire:
            continue
        window = model["max-context-length"]
        if type(window) is not int or not -(1 << 63) <= window < (1 << 63):
            raise ConversionPolicyError("source max-context-length must be an int64")
        # CPA advertises an override only for positive configured values.
        if window <= 0:
            continue
        # Gin decodes extra through float64, then Go emits its shortest JSON
        # decimal. Even exact binary powers above the integer mantissa range
        # can be rewritten to a different decimal integer. Stay within the
        # guaranteed lossless integer range, derived from the numeric format.
        if window > (1 << sys.float_info.mant_dig) - 1:
            raise ConversionPolicyError("source context limit cannot survive the native JSON number transport")
        if wire in windows and windows[wire] != window:
            raise ConversionPolicyError("selected aliases have conflicting context limits for one wire model")
        windows[wire] = window
    if not windows:
        return None
    names = ("extra_field", "source_field", "synced_at_field", "models_field",
             "id_field", "context_window_field", "max_context_window_field")
    if (not isinstance(contract, dict) or contract.get("verified") is not True
            or contract.get("wire_keyed") is not True
            or any(not isinstance(contract.get(key), str) or not contract[key]
                   or any(ord(char) < 32 or ord(char) == 127 for char in contract[key]) for key in names)
            or len({contract[key] for key in names[1:4]}) != 3
            or len({contract[key] for key in names[4:]}) != 3):
        raise ConversionPolicyError("native model metadata contract is incomplete or unverified")
    platforms = contract.get("supported_platforms")
    if (not isinstance(platforms, list) or not platforms
            or any(not isinstance(platform, str) or not platform for platform in platforms)):
        raise ConversionPolicyError("native model metadata platform contract is incomplete")
    if record.get("platform") not in platforms:
        return None
    if (not isinstance(source, str) or not source.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in source)):
        raise ConversionPolicyError("source model metadata provenance must be a nonempty string")
    try:
        if not isinstance(synced_at, str):
            raise ValueError
        stamp = datetime.fromisoformat(synced_at.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError
        stamp = stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError):
        raise ConversionPolicyError("source model metadata timestamp requires an ISO timezone") from None
    models = {wire: {contract["id_field"]: wire,
                     contract["context_window_field"]: window,
                     contract["max_context_window_field"]: window}
              for wire, window in windows.items()}
    return {"extra_field": contract["extra_field"],
            "snapshot": {contract["source_field"]: source,
                         contract["synced_at_field"]: stamp,
                         contract["models_field"]: models}}


def expand_source_model_pools(records, settings):
    """Represent source alias pools with the fewest native physical accounts.

    Every variant keeps the original model declarations. A private selector
    chooses one wire edge per public alias, while the union preserves all
    source edges. Concurrency/capacity are allocated, never multiplied.
    """
    mode = settings.get("source_model_pool_mode", "reject")
    if mode not in {"reject", "native_variants"}:
        raise ConversionPolicyError("source_model_pool_mode is invalid")
    if normalize_policy(settings)["model_mode"] != "source":
        if mode == "native_variants":
            raise ConversionPolicyError("native source pool variants require exact source model selection")
        return records
    import model_fidelity
    result = []
    for row in records:
        models = row.get("models_raw") or []
        excluded = row.get("excluded") or []
        if not isinstance(excluded, list) or any(not isinstance(pattern, str) for pattern in excluded):
            raise ConversionPolicyError("source pool exclusions must be a string list")
        pools = {}
        for model in model_fidelity.target_alias_rows(models, excluded, settings.get("keep_forced_alias_plain") is True):
            if (not isinstance(model, dict) or not isinstance(model.get("name"), str) or not model["name"].strip()
                    or (model.get("alias") is not None and not isinstance(model["alias"], str))):
                raise ConversionPolicyError("source model pool declarations are malformed")
            wire, alias = model["name"].strip(), str(model.get("alias") or model["name"]).strip()
            if _excluded(alias, excluded):
                continue
            pools.setdefault(alias, set()).add(wire)
        try:
            _, effective = model_fidelity.base_relations(row, settings)
        except model_fidelity.ModelFidelityError as error:
            raise ConversionPolicyError(str(error)) from None
        if effective != pools and all(len(wires) == 1 for wires in effective.values()):
            row["_source_effective_alias_mapping"] = {alias: next(iter(wires)) for alias, wires in effective.items()}
            unexcluded_row = dict(row, excluded=[])
            _, unexcluded = model_fidelity.base_relations(unexcluded_row, settings)
            row["_source_effective_alias_mapping_unexcluded"] = {
                alias: next(iter(wires)) for alias, wires in unexcluded.items()}
            result.append(row)
            continue
        count = max([len(wires) for wires in pools.values()] or [1])
        if count <= 1 or mode == "reject":
            result.append(row)
            continue
        capacity = row.get("concurrency", settings.get("default_concurrency", 3))
        if type(capacity) is not int or capacity < count:
            raise ConversionPolicyError("source alias pool cannot be split without increasing or unbounding concurrency")
        load = row.get("load_factor", settings.get("source_native_load_factor"))
        if load is None:
            contract = settings.get("source_native_capacity_contract")
            if (not isinstance(contract, dict) or contract.get("verified") is not True
                    or contract.get("load_factor_fallback") != "concurrency" or contract.get("minimum") != 1):
                raise ConversionPolicyError("native source pool load capacity fallback is unverified")
            load = capacity
        if type(load) is not int or load < count:
            raise ConversionPolicyError("source alias pool cannot preserve native load capacity")
        logical = model_fidelity.source_identity(row)
        for index in range(count):
            variant = copy.deepcopy(row)
            selection = {alias: sorted(wires)[index % len(wires)] for alias, wires in sorted(pools.items())}
            identifier = _digest({"logical_identity": logical, "wire_selection": selection})[:16]
            variant["_source_pool_selected_mapping"] = selection
            variant["_source_pool_variant"] = {"schema": 1, "logical_identity": logical,
                "id": identifier, "index": index + 1, "count": count,
                "source_concurrency": capacity, "source_load_factor": load}
            variant["_source_pool_concurrency"] = capacity // count + int(index < capacity % count)
            variant["_source_pool_load_factor"] = load // count + int(index < load % count)
            result.append(variant)
    return result


def validate_source_model_boolean_runtime(records, settings):
    """Reject active source boolean flags without an implemented native consumer."""
    active = []
    for row in records:
        if row.get("_conversion_block_all") or row.get("_conversion_zero_weight"):
            continue
        selected = row.get("_conversion_model_mapping_base") or {}
        for model in row.get("models_raw") or []:
            wire = model["name"].strip()
            alias = str(model.get("alias") or wire).strip()
            if selected.get(alias) != wire:
                continue
            flags = {key for key, value in model.items() if value is True}
            if flags:
                active.append((row.get("source_section") or row.get("section"), flags))
    if not active:
        return
    import dynamic_source_contract
    report = settings.get("dynamic_contract") or dynamic_source_contract.load_reviewed_bundle()
    try:
        candidates = dynamic_source_contract.model_boolean_candidates(report["contracts"]["cpa"]["derived"])
        if not any(flags.intersection(candidates.get(section, {})) for section, flags in active):
            return
        roles = dynamic_source_contract.reviewed_model_boolean_roles(report)
        for section, flags in active:
            for field in sorted(flags.intersection(roles.get(section, {}))):
                raise ConversionPolicyError("source model runtime flag lacks verified native consumer: "
                    + str(section) + "[]." + roles[section][field]["model_field"] + "[]." + field)
    except dynamic_source_contract.ContractError as error:
        raise ConversionPolicyError(str(error)) from None


def apply_conversion_policy(records, settings, catalog=None):
    """Return copied records and a secret-free summary for plan generation.

    ``catalog`` must be the code-derived catalogue from the verified dynamic
    source contract. No model availability is inferred from another provider.
    """
    policy = normalize_policy(settings)
    force_prefix, prefix_separator, retain_equal_prefix, preserve_prefixed = _prefix_parameters(settings)
    if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
        raise ConversionPolicyError("conversion records must be an object list")
    if catalog is not None and not isinstance(catalog, dict):
        raise ConversionPolicyError("verified model catalogue must be an object")
    result = _deduplicate(copy.deepcopy(records))
    logical_records = len(result)
    result = expand_source_model_pools(result, settings)
    tiers = {}
    for row in result:
        key = _bucket_key(row)
        tiers[key] = max(tiers.get(key, _number(row.get("priority"))), _number(row.get("priority")))
    buckets = {}
    # CPA compares numeric source priorities globally; larger source numbers
    # win. Target numbers run in the opposite direction. Source section and
    # hostname only break equal-tier ties deterministically.
    keys = sorted(tiers, key=lambda key: (-tiers[key], key[0], key[1]))
    for rank, key in enumerate(keys, 1):
        buckets[key] = rank * policy["priority_step"]
    summary = {"schema": 1, "policy_sha256": _digest(policy), "policy": policy,
               "records": len(result), "logical_source_records": logical_records,
               "native_pool_variant_records": sum("_source_pool_variant" in row for row in result),
               "duplicate_records_removed": len(records) - logical_records,
               "domain_buckets": len(buckets),
               "filtered_records": 0, "blocked_records": 0, "catalog_filled_records": 0,
               "unranked_model_records": 0,
               "zero_weight_records": 0, "positive_weight_records": 0,
               "context_metadata_records": 0, "context_metadata_unsupported_platform_records": 0,
               "limitations": ["Native cooldown rules need a non-empty response body: a 401/402/403 with an empty body still leaves the account in the target's error state until it is cleared manually; credential-level 401 handling remains target-owned."]}
    for row in result:
        if policy["priority_mode"] == "domain_buckets":
            row["new_priority"] = buckets[_bucket_key(row)]
        mapping, unexcluded, filled, unranked = _selected_mapping(row, policy, catalog,
            settings.get("keep_forced_alias_plain") is True)
        row["_conversion_model_mapping_base"] = dict(mapping)
        row.pop("_conversion_model_context", None)
        row.pop("_conversion_model_context_unsupported_platform", None)
        metadata_contract = settings.get("source_model_metadata_contract")
        if metadata_contract is not None:
            context = compile_model_context(row, metadata_contract,
                settings.get("source_model_metadata_source"),
                settings.get("source_model_metadata_synced_at"), selected_mapping=mapping)
            if context:
                row["_conversion_model_context"] = context
                summary["context_metadata_records"] += 1
            elif (isinstance(metadata_contract, dict)
                    and row.get("platform") not in metadata_contract.get("supported_platforms", [])
                    and any(type(model.get("max-context-length")) is int and model["max-context-length"] > 0
                            and mapping.get(str(model.get("alias") or model["name"]).strip()) == model["name"].strip()
                            for model in row.get("models_raw") or [])):
                row["_conversion_model_context_unsupported_platform"] = True
                summary["context_metadata_unsupported_platform_records"] += 1
        mapping = _compile_prefix_mapping(mapping, row.get("prefix"), force_prefix,
            prefix_separator, retain_equal_prefix, preserve_prefixed)
        unexcluded = _compile_prefix_mapping(unexcluded, row.get("prefix"), force_prefix,
            prefix_separator, retain_equal_prefix, preserve_prefixed)
        row["_conversion_model_mapping"] = mapping
        row["_conversion_model_mapping_unexcluded"] = unexcluded
        row["_conversion_block_all"] = not mapping
        row["_conversion_zero_weight"] = (policy["zero_weight_mode"] == "inactive"
            and settings.get("routing_strategy") == "weighted-round-robin"
            and type(row.get("weight")) is int and row["weight"] <= 0)
        row["_conversion_policy"] = {"schema": 1, "policy_sha256": summary["policy_sha256"],
            "catalog_filled": filled, "unranked_models": unranked,
            "source_force_model_prefix": force_prefix,
            "prefix_applied": bool((row.get("prefix") or "").strip()),
            "model_mapping_sha256": _digest(mapping)}
        declared = {str(m.get("alias") or m.get("name")): str(m.get("name")) for m in row.get("models_raw") or []}
        declared = _compile_prefix_mapping(declared, row.get("prefix"), force_prefix,
            prefix_separator, retain_equal_prefix, preserve_prefixed)
        summary["filtered_records"] += int(set(mapping) != set(declared))
        summary["blocked_records"] += int(row["_conversion_block_all"])
        summary["catalog_filled_records"] += int(filled)
        summary["unranked_model_records"] += int(unranked > 0)
        summary["zero_weight_records"] += int(row["_conversion_zero_weight"])
        summary["positive_weight_records"] += int(type(row.get("weight")) is int and row["weight"] > 0)
    validate_source_model_boolean_runtime(result, settings)
    if summary["positive_weight_records"]:
        summary["limitations"].append("CPA positive weights are retained in the source snapshot; native target load_factor is capacity, not weighted-round-robin equivalence.")
    if summary["context_metadata_unsupported_platform_records"]:
        summary["limitations"].append("Some source model context advertisements have no verified native manifest consumer for their platform; no native metadata was generated.")
    if summary["unranked_model_records"]:
        summary["limitations"].append("Opaque source-declared model names are preserved; their highest-tier ordering cannot be inferred from numeric naming.")
    if any(not row.get("models_raw") and row["_conversion_block_all"] for row in result):
        summary["limitations"].append("No declared or verified catalogue model exists for some source records; they remain blocked rather than allowing every model.")
    return result, summary


def build_cooldown(rules, settings):
    """Build integer-minute, model-scoped rules without a blanket client hold."""
    policy = normalize_policy(settings)
    result, omitted = [], []
    try:
        seconds = settings.get("source_cooldown_seconds", 300)
        if type(seconds) is not int or seconds < 1:
            raise ValueError
        source_minutes = max(1, (seconds + 59) // 60)
    except ValueError:
        raise ConversionPolicyError("source_cooldown_seconds must be a positive integer") from None
    for item in rules or []:
        if not isinstance(item, dict) or str(item.get("action") or "").lower() not in {"stop-and-cooldown", "continue-and-cooldown"}:
            continue
        code = item.get("status")
        if type(code) is not int or not 100 <= code <= 599:
            omitted.append("invalid source cooldown status")
            continue
        words = item.get("match") or []
        words = [words] if isinstance(words, str) else words
        if not isinstance(words, list) or any(not isinstance(word, str) for word in words):
            raise ConversionPolicyError("source cooldown keywords must be strings")
        if item.get("match-regexr"):
            omitted.append("source regex cooldown has no direct equivalent")
            continue
        words = [word.strip() for word in words if word.strip()]
        if policy["cooldown_mode"] == "requirements":
            safe = [word for word in words if not any(client.casefold() in word.casefold() for client in policy["client_error_keywords"])]
            if len(safe) != len(words):
                omitted.append("client-side request errors do not trigger provider cooldown")
            words = safe
        if not words:
            omitted.append("source keyword-free cooldown has no direct equivalent")
            continue
        duration = policy["cooldown_minutes"].get(str(code), source_minutes) if policy["cooldown_mode"] == "requirements" else source_minutes
        result.append({"error_code": code, "keywords": words, "duration_minutes": duration,
                       "scope": "model", "description": "Configured offline conversion cooldown"})
    if policy["cooldown_mode"] == "requirements":
        for code, duration in policy["cooldown_minutes"].items():
            words = list(policy["cooldown_keywords"].get(code) or ())
            if code in policy["cooldown_any_body_statuses"]:
                words += [marker for marker in BODY_STRUCTURE_MARKERS if marker not in words]
            if words:
                result.append({"error_code": int(code), "keywords": words, "duration_minutes": duration,
                               "scope": "model", "description": "Configured protection; body keyword match required"})
    # One duration per status prevents a source rule from shadowing a required hold.
    merged = {}
    for rule in result:
        key = (rule["error_code"], rule["duration_minutes"], rule["scope"])
        if key not in merged:
            merged[key] = rule
        else:
            merged[key]["keywords"] = list(dict.fromkeys(merged[key]["keywords"] + rule["keywords"]))
    return list(merged.values()), list(dict.fromkeys(omitted))
