"""Source-authoritative, differential account synchronization.

Batch reads are independent of the number of unchanged accounts. Every changed
account retains the existing guarded write/retry boundary. This verifies native
configuration, not the availability or complete semantics of a provider.
"""
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import tempfile
from urllib.parse import urlencode

import admin_io
import native_calibration as calibration
import native_export
import tool


class SmartSyncError(ValueError):
    pass


_REQUEST_ONLY = frozenset(("confirm_mixed_channel_risk", "skip_default_group_bind"))
_IDENTITY = ("name", "platform", "type", "notes")


def _sha(value):
    return native_export.canonical_json_sha256(value)


def _identity(row):
    if (not isinstance(row, dict)
            or any(not isinstance(row.get(key), str) or not row[key] for key in _IDENTITY[:3])
            or row.get("notes") is not None and not isinstance(row.get("notes"), str)):
        raise SmartSyncError("smart_portable_identity_type_invalid")
    # Nil and empty notes are harmless native omission shapes; ambiguous pairs
    # use exact-one-ID exports rather than positional pairing.
    return tuple(row.get(key) or "" for key in _IDENTITY)


def _ids(rows):
    ids = [row.get("id") for row in rows]
    if (any(type(aid) is not int or aid <= 0 for aid in ids)
            or len(set(ids)) != len(ids)):
        raise SmartSyncError("smart_account_ids_invalid")
    return set(ids)


def _native_flag(account, field):
    values = []
    if field in account:
        values.append(account[field])
    if field in (account.get("extra") or {}):
        values.append(account["extra"][field])
    if any(type(value) is not bool for value in values) or len(set(values)) > 1:
        raise SmartSyncError("smart_native_boolean_conflict")
    # These two flags have reviewed native default-false consumers. No other
    # omitted boolean is given this interpretation.
    return values[0] if values else False


def _native_mode_extra(account, actual, wanted, config):
    """Compare source-derived option semantics without rewriting live data."""
    feature = config.get("source_native_option_contract")
    if feature is None:
        feature = (((config.get("dynamic_contract") or {}).get("contracts", {})
                   .get("sub2api", {}).get("derived", {}).get("account_boolean_features", {})
                   .get("websockets")))
    if not isinstance(feature, dict) or feature.get("verified") is not True:
        return actual
    spec = tool._native_websocket_spec(config, account)
    if spec is None or spec["mode_field"] not in wanted:
        return actual
    field = spec["mode_field"]
    boolean_fields = spec.get("boolean_fields")
    if not isinstance(boolean_fields, list) or not boolean_fields:
        raise SmartSyncError("smart_native_mode_precedence_unverified")
    value = actual.get(field)
    if value is not None and not isinstance(value, str):
        raise SmartSyncError("smart_native_mode_value_type_invalid")
    if isinstance(value, str):
        if spec.get("normalization_trim_space") is True:
            value = value.strip()
        if spec.get("normalization_lowercase") is True:
            value = value.lower()
        aliases = spec.get("mode_normalization", {})
        if not isinstance(aliases, dict):
            raise SmartSyncError("smart_native_mode_normalization_invalid")
        value = aliases.get(value)
    else:
        value = None
    if value is None:
        for flag in boolean_fields:
            if flag not in actual:
                continue
            if type(actual[flag]) is not bool:
                raise SmartSyncError("smart_native_mode_boolean_type_invalid")
            value = spec["true_mode"] if actual[flag] else spec["false_mode"]
            break
        if value is None:
            # Source defaults can be overridden by the deployed service.
            # An omitted account option has no proved runtime value: writing
            # the desired explicit mode once removes that ambiguity.
            value = None
    result = copy.deepcopy(actual)
    for flag in boolean_fields:
        if flag not in wanted:
            result.pop(flag, None)
    result[field] = value
    return result


def canonical_account(account, desired, config):
    """Only source-controlled native fields; JSON types remain significant."""
    result = {}
    for field, wanted in desired.items():
        if field in _REQUEST_ONLY or field == "proxy_key":
            continue
        actual = calibration._value(account, field)
        if field in calibration._BOOL_EXTRA_FIELDS:
            actual = _native_flag(account, field)
        if field == "extra":
            if actual is None and wanted is None:
                result[field] = None
                continue
            if not isinstance(actual, dict):
                raise SmartSyncError("smart_extra_invalid")
            actual = copy.deepcopy(actual)
            for flag in calibration._BOOL_EXTRA_FIELDS:
                if flag in wanted:
                    actual[flag] = _native_flag(account, flag)
            actual = _native_mode_extra(account, actual, wanted, config)
            actual = tool._billing_extra_comparison(actual)
        if field == "load_factor" and actual is None:
            capacity = ((config.get("dynamic_contract") or {}).get("contracts", {})
                        .get("sub2api", {}).get("derived", {}).get("capacity") or {})
            if (capacity.get("verified") is True and capacity.get("load_factor_fallback") == "concurrency"
                    and type(wanted) is int and wanted > 0
                    and type(account.get("concurrency")) is int and account["concurrency"] == wanted
                    and desired.get("concurrency") == wanted):
                actual = wanted
        if field == "group_ids":
            actual = sorted(actual)
        result[field] = copy.deepcopy(actual)
    return result


def _expected(desired):
    result = {key: copy.deepcopy(value) for key, value in desired.items()
              if key not in _REQUEST_ONLY and key != "proxy_key"}
    if "expires_at" in result:
        result["expires_at"] = calibration._expiry(result["expires_at"])
    if "group_ids" in result:
        result["group_ids"] = sorted(result["group_ids"])
    if isinstance(result.get("extra"), dict):
        result["extra"] = tool._billing_extra_comparison(result["extra"])
    return result


def business_digest(account, desired, config):
    return _sha(canonical_account(account, desired, config))


def account_matches(account, desired, config):
    return business_digest(account, desired, config) == _sha(_expected(desired))


def _snapshot_fields(config):
    derived = (config.get("dynamic_contract") or {}).get("contracts", {}).get("sub2api", {}).get("derived", {})
    keys = set(derived.get("create_account_fields", {})) | set(derived.get("update_account_fields", {}))
    keys |= {"name", "platform", "type", "notes", "credentials", "extra", "status", "schedulable", "group_ids", "expires_at"}
    return keys - _REQUEST_ONLY - {"account_ids", "proxy_key"}


def _snapshot_projection(row, config):
    fields = _snapshot_fields(config)
    wanted = {key: row.get(key) for key in fields}
    wanted["group_ids"] = calibration._value(row, "group_ids")
    wanted["expires_at"] = calibration._value(row, "expires_at")
    result = canonical_account(row, wanted, config)
    # Holds are meaningful mutable state. Natural usage/ops timestamps are not
    # written by this tool and do not invalidate an otherwise stable snapshot.
    for key in calibration._HOLD_FIELDS:
        result[key] = copy.deepcopy(row.get(key))
    return result


def group_business_digest(groups, config):
    derived = (config.get("dynamic_contract") or {}).get("contracts", {}).get("sub2api", {}).get("derived", {})
    schema = derived.get("group_write_schema") or {}
    fields = {"id", "name", "platform"}
    for kind in ("create", "update"):
        fields.update((schema.get(kind) or {}).keys())
    if len(fields) == 3:
        # Reviewed source fixtures may supply only their actual group fields.
        fields.update(key for row in groups for key in row if key not in ("created_at", "updated_at"))
    return _sha([{key: row.get(key) for key in sorted(fields)} for row in sorted(groups, key=lambda item: item["id"])])


def _list(api):
    rows, error = tool._fetch_all_accounts(api, require_total=True)
    if error or not isinstance(rows, list):
        raise SmartSyncError("smart_complete_account_list_unavailable")
    _ids(rows)
    if any(not isinstance(row.get("name"), str) or not row["name"] for row in rows):
        raise SmartSyncError("smart_account_name_invalid")
    return rows


def _raw_exports(api, rows, chunk_size, config):
    result = {}
    grouped = {}
    for row in rows:
        grouped.setdefault(_identity(row), []).append(row)
    unique = [items[0] for items in grouped.values() if len(items) == 1]
    for offset in range(0, len(unique), chunk_size):
        selected = unique[offset:offset + chunk_size]
        expected = {_identity(row): row for row in selected}
        query = urlencode({"ids": ",".join(str(row["id"]) for row in selected), "include_proxies": "false"})
        payload = tool._unwrap_one(api._call("GET", "/api/v1/admin/accounts/data?" + query))
        exported = payload.get("accounts") if isinstance(payload, dict) else None
        if (not isinstance(exported, list) or len(exported) != len(selected)
                or payload.get("skipped_shadows", 0) != 0):
            raise SmartSyncError("smart_bulk_credential_export_incomplete")
        seen = set()
        for row in exported:
            ident = _identity(row)
            if ident not in expected or ident in seen or not isinstance(row.get("credentials"), dict) or not row["credentials"]:
                raise SmartSyncError("smart_bulk_credential_identity_ambiguous")
            seen.add(ident)
            current = expected[ident]
            raw = row["credentials"]
            visible = {key: value for key, value in (current.get("credentials") or {}).items()
                       if key not in tool.native_sensitive_credential_fields(config, current)}
            if _sha(visible) != _sha({key: raw.get(key) for key in visible}):
                raise SmartSyncError("smart_visible_credential_parameters_changed")
            result[current["id"]] = copy.deepcopy(raw)
    # Duplicate portable identities cannot be joined by position. The existing
    # exact-one-ID reader validates its requested account before returning data.
    for items in grouped.values():
        if len(items) > 1:
            for row in items:
                result[row["id"]] = api.reveal_account_credentials(row)
    return result


def fast_snapshot(api, config, current_rows=None):
    """Two bulk secret reads plus stable DTO lists, not one reveal per account."""
    before = copy.deepcopy(current_rows) if current_rows is not None else _list(api)
    _ids(before)
    size = config.get("smart_export_chunk_size", 200)
    if type(size) is not int or not 1 <= size <= 1000:
        raise SmartSyncError("smart_export_chunk_size_invalid")
    first = _raw_exports(api, before, size, config)
    middle = _list(api)
    if {row["id"]: _identity(row) for row in before} != {row["id"]: _identity(row) for row in middle}:
        raise SmartSyncError("smart_target_identity_changed_during_snapshot")
    second = _raw_exports(api, middle, size, config)
    after = _list(api)
    if _sha(first) != _sha(second) or {row["id"]: _identity(row) for row in middle} != {row["id"]: _identity(row) for row in after}:
        raise SmartSyncError("smart_target_credentials_changed_during_snapshot")
    by_id = {row["id"]: row for row in before}
    snapshots = []
    for row in after:
        if _sha(_snapshot_projection(by_id[row["id"]], config)) != _sha(_snapshot_projection(row, config)):
            raise SmartSyncError("smart_target_parameters_changed_during_snapshot")
        item = copy.deepcopy(row)
        item["credentials"] = copy.deepcopy(second[row["id"]])
        item["_cpa2sub2api_raw_credentials"] = copy.deepcopy(item["credentials"])
        item["group_ids"] = calibration._value(item, "group_ids")
        snapshots.append(item)
    return sorted(snapshots, key=lambda row: row["id"])


def _owned(row, scope, config):
    selected = tool.account_source_scope(row, config)
    if selected != scope:
        return False
    source = row["extra"]["cpa2sub2api_source"]
    raw = calibration._value(row, "credentials")
    import dynamic_source_contract as dynamic
    try:
        fields = dynamic.credential_field_roles(config.get("dynamic_contract"), row.get("platform"), row.get("type"))
    except dynamic.ContractError as error:
        raise SmartSyncError("smart_owned_credential_roles_unverified") from error
    key = raw.get(fields["api_key"]) if isinstance(raw, dict) else None
    if (not isinstance(key, str) or not key or hashlib.sha256(key.encode("utf8")).hexdigest() != source.get("key_sha256")
            or raw.get(fields["base_url"], "") != source.get("base_url") or row.get("parent_account_id") is not None):
        raise SmartSyncError("smart_owned_account_credential_identity_changed")
    return True


def _group_map(plan, groups):
    by_name = {}
    for row in groups:
        if row.get("name") in by_name:
            raise SmartSyncError("smart_group_name_ambiguous")
        by_name[row["name"]] = row
    result = {}
    for short, payload in plan["groups"].items():
        name = tool._group_payload_value(payload, "Name", plan["config"])
        platform = tool._group_payload_value(payload, "Platform", plan["config"])
        row = by_name.get(name)
        if row is not None:
            if row.get("platform") != platform:
                raise SmartSyncError("smart_group_platform_changed")
            result[short] = row["id"]
    return result


def _proxy_context(api, plan):
    if not plan.get("proxies"):
        return None, {}
    import dynamic_source_contract as dynamic
    import proxy_contract
    native=dynamic.refresh_native_contract(plan["config"],plan["config"].get("dynamic_contract"),offline=True)
    if not native.get("supported"):
        raise SmartSyncError("smart_native_proxy_source_contract_unavailable")
    contract=proxy_contract.load_proxy_contract(plan["config"],native)
    snapshot=proxy_contract.read_snapshot(api,contract)
    prepared=proxy_contract.prepare(plan,snapshot,contract)
    identifiers=dict(prepared["reuse"])
    # Negative IDs exist only in the read-only diff. They are replaced with
    # read-back native IDs before any account DTO is sent to the server.
    for index,url in enumerate(sorted(prepared["create"]),1):identifiers[url]=-index
    prepared["before"]=snapshot
    return prepared,identifiers


def desired_accounts(plan, groups, proxy_ids=None):
    if plan.get("proxies") and proxy_ids is None:
        raise SmartSyncError("smart_explicit_proxy_snapshot_required")
    result = {}
    import dynamic_source_contract as dynamic
    with dynamic.source_validation_scope(plan["config"].get("dynamic_contract")) as sealed:
        scoped_config = dict(plan["config"], dynamic_contract=sealed)
        group_map = _group_map(dict(plan, config=scoped_config), groups)
        observed_groups = _response_group_index(groups, scoped_config)
        fields = sealed.get("contracts", {}).get("sub2api", {}).get("derived", {}).get("create_account_fields", {})
        memberships = [name for name, field in fields.items()
                       if field.get("source_field") == "GroupIDs" and field.get("type") == "[]int64"]
        for record in plan["accounts_raw"]:
            row = tool.to_account(record, scoped_config, group_map, proxy_ids or {}, {})
            row.setdefault("status", "active")
            row.setdefault("schedulable", True)
            row.setdefault("expires_at", 0)
            if record["group"] in group_map:
                if len(memberships) != 1:
                    raise SmartSyncError("smart_group_membership_role_unverified")
                row[memberships[0]] = [group_map[record["group"]]]
            response_groups = _response_account_groups(row, scoped_config, observed_groups)
            tool.finalize_response_account(record, row, scoped_config, response_groups=response_groups)
            if row["name"] in result:
                raise SmartSyncError("smart_source_account_names_ambiguous")
            result[row["name"]] = row
    return result


def _response_group_index(groups, config):
    # Validate the complete input once; each account then receives only its
    # observed membership subset, without repeated scans of unrelated groups.
    tool.response_groups_for_account({}, config, groups)
    return dict(groups) if isinstance(groups, dict) else {group["id"]: group for group in groups}


def _response_account_groups(account, config, observed):
    fields = (((config.get("dynamic_contract") or {}).get("contracts", {}).get("sub2api", {})
               .get("derived", {}).get("create_account_fields", {})))
    names = [name for name, field in fields.items()
             if field.get("source_field") == "GroupIDs" and field.get("type") == "[]int64"]
    ids = account.get(names[0]) if len(names) == 1 else None
    subset = {gid: observed[gid] for gid in ids
              if type(gid) is int and gid > 0 and gid in observed} if isinstance(ids, list) else {}
    return tool.response_groups_for_account(account, config, subset)


def _fresh_response_groups(api, plan, account):
    config = plan["config"]
    # This rejects malformed membership IDs before any management read.
    tool.response_groups_for_account(account, config, {})
    fields = (((config.get("dynamic_contract") or {}).get("contracts", {}).get("sub2api", {})
               .get("derived", {}).get("create_account_fields", {})))
    names = [name for name, field in fields.items()
             if field.get("source_field") == "GroupIDs" and field.get("type") == "[]int64"]
    ids = account.get(names[0]) if len(names) == 1 else None
    if not isinstance(ids, list) or len(ids) != 1:
        return None
    result = {}
    for gid in ids:
        group = tool._unwrap_one(api.get_group(gid))
        if not isinstance(group, dict) or type(group.get("id")) is not int or group["id"] != gid:
            raise SmartSyncError("smart_response_group_read_identity_changed")
        result[gid] = group
    return result


def _response_source_identity(value):
    roles = ("scope", "source_section", "group", "base_url", "key_sha256", "pool_variant")
    return _sha({role: value.get(role) for role in roles})


def _response_record_index(plan):
    result = {}
    for record in plan["accounts_raw"]:
        identity = _response_source_identity(tool._record_source_metadata(record, plan["config"]))
        result.setdefault(identity, []).append(record)
    return result


def _response_record(plan, account, *, record=None, record_index=None):
    """Use full source ownership for both current names and safe renames."""
    config = plan["config"]
    if tool.account_source_scope(account, config) != tool._source_scope(config):
        raise SmartSyncError("smart_response_source_scope_unverified")
    value = (account.get("extra") or {}).get("cpa2sub2api_source")
    if not isinstance(value, dict) or value.get("kind") == "legacy_claim":
        raise SmartSyncError("smart_response_source_identity_unverified")
    identity = _response_source_identity(value)
    if record is not None:
        matches = [record] if _response_source_identity(tool._record_source_metadata(record, config)) == identity else []
    else:
        index = _response_record_index(plan) if record_index is None else record_index
        matches = index.get(identity, [])
    if (len(matches) != 1 or not tool._strong_source_binding(account, matches[0], config)
            or tool._visible_source_key(account, config) != str(matches[0].get("api_key") or "")):
        raise SmartSyncError("smart_response_source_record_unverified")
    return matches[0]


def _verify_response_account(plan, account, groups, *, record=None, record_index=None):
    record = _response_record(plan, account, record=record, record_index=record_index)
    observed = _response_group_index(groups, plan["config"]) if isinstance(groups, list) else groups
    selected = _response_account_groups(account, plan["config"], observed or {})
    tool.finalize_response_account(record, account, plan["config"], response_groups=selected,
                                   require_complete=True, verify_stored=True)


def _prevalidate_response_destinations(plan, changes, groups):
    """Prove every impending destination before any account is changed."""
    import runtime_fidelity
    records = _response_record_index(plan)
    observed = _response_group_index(groups, plan["config"])
    creates = {entry["name"] for entry in changes["create"]}
    for name, account in changes["desired"].items():
        record = _response_record(plan, account, record_index=records)
        if runtime_fidelity.effective(record) or name in creates:
            _verify_response_account(plan, account, observed, record=record)


def plan_changes(plan, accounts, groups, proxy_ids=None):
    """Linear name/digest index; no capacity or model data is inherited."""
    config = plan["config"]
    scope = tool._source_scope(config)
    wanted = desired_accounts(plan, groups, proxy_ids)
    records = {row["name"]: row for row in plan["accounts_raw"]}
    managed, foreign = {}, []
    for row in accounts:
        if _owned(row, scope, config):
            if row["name"] in managed:
                raise SmartSyncError("smart_managed_account_name_ambiguous")
            managed[row["name"]] = row
        else:
            foreign.append(row)
    foreign_names = {row["name"] for row in foreign}
    if foreign_names & set(wanted):
        raise SmartSyncError("smart_source_name_conflicts_with_foreign_account")
    same, update, create, delete = [], [], [], []
    def source_identity(value):
        return _sha({key: item for key, item in value.items()
                     if key not in ("account_name", "identity_sha256", "pool_wire_selection_sha256")})
    identities = {}
    for row in managed.values():
        value = row["extra"]["cpa2sub2api_source"]
        identities.setdefault(source_identity(value), []).append(row)
    used_ids = set()
    for name, desired in wanted.items():
        current = managed.get(name)
        renamed = False
        if current is None:
            matches = identities.get(source_identity(desired["extra"]["cpa2sub2api_source"]), [])
            matches = [row for row in matches if row["id"] not in used_ids]
            if len(matches) > 1:
                raise SmartSyncError("smart_source_identity_ambiguous_after_rename")
            if matches:
                current, renamed = matches[0], True
        if current is None:
            create.append({"name": name, "record": records[name], "desired": desired})
            continue
        used_ids.add(current["id"])
        if not renamed and not tool._strong_source_binding(current, records[name], config):
            raise SmartSyncError("smart_source_credential_binding_changed")
        if current.get("platform") != desired["platform"] or current.get("type") != desired["type"]:
            raise SmartSyncError("smart_account_protocol_requires_explicit_repair")
        old_disabled = (current.get("extra") or {}).get("cpa2sub2api_source_disabled") is True
        # Runtime/manual holds are preserved, not treated as a sync abort.
        healthy = tool._source_stop_healthy(current) and not current.get("deleted_at")
        running = current.get("status") == "active" and current.get("schedulable") is True
        owned_stop = old_disabled and current.get("status") == "inactive" and current.get("schedulable") is False
        held = not healthy or not (running or owned_stop)
        if held:
            desired = copy.deepcopy(desired)
            desired["status"] = current.get("status")
            desired["schedulable"] = current.get("schedulable")
            if "cpa2sub2api_source_disabled" in desired.get("extra", {}):
                desired["extra"]["cpa2sub2api_source_disabled"] = old_disabled and owned_stop
        item = {"id": current["id"], "name": name, "record": records[name], "before": copy.deepcopy(current),
                "desired": desired, "held": held}
        (same if account_matches(current, desired, config) else update).append(item)
    for name, current in managed.items():
        if current["id"] not in used_ids:
            delete.append({"id": current["id"], "name": name, "before": copy.deepcopy(current)})
    return {"scope": scope, "desired": wanted, "same": same, "update": update, "create": create,
            "proxy_ids":copy.deepcopy(proxy_ids or {}),
            "delete": sorted(delete, key=lambda row: row["id"]), "foreign": foreign,
            "groups": copy.deepcopy(groups), "missing_groups": set(plan["groups"]) - set(_group_map(plan, groups))}


def _bind_actual_before(changes, snapshots, config):
    """Keep journal-adopted comparison states separate from write snapshots."""
    actual_by_id = {row["id"]: row for row in snapshots}
    for kind in ("same", "update"):
        for entry in changes[kind]:
            entry["before"] = copy.deepcopy(actual_by_id[entry["id"]])
    for entry in list(changes["same"]):
        if not account_matches(entry["before"], entry["desired"], config):
            changes["same"].remove(entry)
            changes["update"].append(entry)
    return changes


def _preflight(plan):
    if plan.get("accounts_raw"):
        tool._replacement_preflight(plan)
        return
    if plan.get("config_incomplete") or not isinstance(plan.get("accounts_raw"), list):
        raise SmartSyncError("smart_complete_source_required")
    import dynamic_source_contract as dynamic
    report = plan["config"].get("dynamic_contract")
    dynamic.assert_current(report)
    if report.get("block_import") or not report.get("required_sources_verified"):
        raise SmartSyncError("smart_verified_empty_source_required")
    text, _ = tool.fetch_cpa_text(plan["config"])
    if hashlib.sha256(text.encode("utf8")).hexdigest() != plan["meta"]["config_sha256"]:
        raise SmartSyncError("smart_source_changed")
    assert_complete_empty_source(plan, text)


def assert_complete_empty_source(plan, text):
    """Prove a typed empty source without granting target-write authority."""
    import dynamic_source_contract as dynamic
    report = plan.get("config", {}).get("dynamic_contract") or {}
    if plan.get("accounts_raw") != [] or plan.get("config_incomplete") or plan.get("groups"):
        raise SmartSyncError("smart_verified_empty_source_required")
    # Offline native export also needs this shape proof. Destructive online
    # authority remains in _preflight and the per-write _guard boundary.
    dynamic.assert_reviewed(report)
    document = tool._replacement_source_document(text)
    derived = report.get("contracts", {}).get("cpa", {}).get("derived") or {}
    sections = set(derived.get("managed_sections") or {}) | set(derived.get("key_families") or {})
    for auth in (derived.get("authentication") or {}).values():
        if isinstance(auth, dict):
            sections.update(auth.get("source_sections") or [])
            if auth.get("source_section"):
                sections.add(auth["source_section"])
    # Empty deletion is a positive proof about explicitly supplied families;
    # a blank file, missing lists or an unsupported family cannot imply it.
    if not isinstance(document, dict) or not sections or dynamic.validate_document(document, report):
        raise SmartSyncError("smart_explicit_complete_empty_source_required")
    normalized = dynamic.normalize_document(document, report)
    # CPA's omitted optional slices are empty. A typed {} is a valid empty
    # configuration; YAML null, blank/comment-only input and malformed rows
    # cannot be interpreted as it. Unknown fields were rejected above.
    records, omitted = tool.collect(normalized)
    if records or omitted:
        raise SmartSyncError("smart_empty_source_still_has_credentials")
    structs = derived.get("structs") or {}
    roles = dynamic.reviewed_cpa_credential_roles(report)
    secret_by_struct = roles.get("by_struct")
    if roles.get("verified") is not True or not isinstance(secret_by_struct, dict) or not secret_by_struct:
        raise SmartSyncError("smart_empty_credential_role_unverified")
    for kind, names in secret_by_struct.items():
        if (not isinstance(names, list) or len(names) != 1
                or not isinstance(structs.get(kind), dict)
                or any(not isinstance(name, str) or structs[kind].get(name, {}).get("type") != "string" for name in names)):
            raise SmartSyncError("smart_empty_credential_role_unverified")
    def has_secret(kind, seen=()):
        if kind in seen or not isinstance(structs.get(kind), dict):
            return False
        fields = structs[kind]
        return bool(secret_by_struct.get(kind)) or any(
            isinstance(field.get("type"), str) and field["type"].startswith("[]")
            and has_secret(field["type"][2:], seen + (kind,)) for field in fields.values())
    def empty_nodes(values, struct_name):
        if values in (None, []):
            return
        if not isinstance(values, list) or not isinstance(structs.get(struct_name), dict):
            raise SmartSyncError("smart_empty_credential_shape_unverified")
        fields = structs[struct_name]
        secret = secret_by_struct.get(struct_name) or []
        nested = [(name, field["type"][2:]) for name, field in fields.items()
                  if isinstance(field.get("type"), str) and field["type"].startswith("[]") and has_secret(field["type"][2:])]
        for entry in values:
            if not isinstance(entry, dict) or secret:
                # A declared credential with an absent/empty key is malformed,
                # not a positive instruction to remove older credentials.
                raise SmartSyncError("smart_empty_source_has_incomplete_key_record")
            if not nested:
                raise SmartSyncError("smart_empty_credential_shape_unverified")
            for name, target in nested:
                empty_nodes(entry.get(name), target)
    for name in sections:
        entries = normalized.get(name, [])
        if entries in (None, []):
            continue
        definition = (derived.get("managed_sections") or {}).get(name) or {}
        kind = definition.get("struct")
        if kind is None:
            config_field = (structs.get("Config") or {}).get(name) or {}
            kind = str(config_field.get("type") or "").removeprefix("[]")
        empty_nodes(entries, kind)


def _guard(api, plan, authority_guard=None):
    tool._replacement_assert_current(plan)
    tool._replacement_target_identity(api, plan)
    if authority_guard is not None:
        authority_guard()


def _read(api, row):
    current = calibration._read_account(api, row["id"])
    if current.get("name") != row["name"]:
        raise SmartSyncError("smart_account_identity_changed")
    return current


class _RelocatedJournal(dict):
    """A verified journal's local file view; its original bytes remain intact."""


def _confined_artifact(directory, relative, error):
    root = Path(directory).absolute()
    if (root.is_symlink() or not isinstance(relative, str) or not relative or "\\" in relative
            or ":" in relative or PurePosixPath(relative).is_absolute()
            or any(part in ("", ".", "..") for part in relative.split("/"))):
        raise SmartSyncError(error)
    candidate = root
    for part in relative.split("/"):
        candidate = candidate / part
        if candidate.is_symlink():
            raise SmartSyncError(error)
    if not candidate.resolve().is_relative_to(root.resolve()) or not candidate.is_file():
        raise SmartSyncError(error)
    return candidate.absolute()


def _artifact_locator(path, directory):
    root = Path(directory).absolute()
    try:
        relative = Path(path).absolute().relative_to(root).as_posix()
    except (TypeError, ValueError):
        raise SmartSyncError("smart_artifact_locator_outside_output") from None
    candidate = _confined_artifact(root, relative, "smart_artifact_locator_invalid")
    return {"relative_path": relative, "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest()}


def _located_artifact(reference, directory, field, error):
    """Resolve sealed file locations within this output root, never by basename."""
    locator = reference.get(field[:-5] + "_locator")
    expected = reference.get(field[:-5] + "_sha256")
    legacy_moved = False
    if locator is not None:
        if (not isinstance(locator, dict) or set(locator) != {"relative_path", "sha256"}
                or not isinstance(locator.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", locator["sha256"])
                or expected is not None and expected != locator["sha256"]):
            raise SmartSyncError(error)
        expected = locator["sha256"]
        candidate = _confined_artifact(directory, locator["relative_path"], error)
    else:
        value = reference.get(field)
        if not isinstance(value, str) or not value:
            raise SmartSyncError(error)
        root = Path(directory).absolute()
        try:
            relative = Path(value).absolute().relative_to(root).as_posix()
        except ValueError:
            relative = None
        if relative is not None and Path(value).is_file():
            candidate = _confined_artifact(directory, relative, error)
        else:
            # Only the former managed run layout is a relocation candidate.
            parts = (PureWindowsPath(value) if "\\" in value or PureWindowsPath(value).drive
                     else PurePosixPath(value)).parts
            filenames = {"journal_path": "journal.json", "backup_path": "before.json"}
            if field == "delta_file_path" and parts and parts[-1] == "sub2api-native-web-import-delta.json":
                relative = parts[-1]
            elif (field not in filenames or len(parts) < 3 or parts[-3] != ".smart-sync-private"
                    or not re.fullmatch(r"run-[A-Za-z0-9_-]+", parts[-2])
                    or parts[-1] != filenames[field]):
                raise SmartSyncError(error)
            else:
                relative = "/".join(parts[-3:])
            candidate = _confined_artifact(directory, relative, error)
            legacy_moved = True
    data, digest = __import__("native_prepare")._artifact(str(candidate), error)
    if expected is not None and digest != expected:
        raise SmartSyncError(error)
    if legacy_moved and expected is None:
        if field == "delta_file_path":
            if (not isinstance(reference.get("delta_native_sha256"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", reference["delta_native_sha256"])
                    or _sha(data) != reference["delta_native_sha256"]):
                raise SmartSyncError(error)
            return data, digest, str(candidate)
        # Old pointers had no raw-file digest. Their existing canonical seal
        # and source/target bindings are still mandatory before relocation.
        if (field != "journal_path" or data.get("operation") != "smart-sync"
                or data.get("journal_sha256") != _sha({key: value for key, value in data.items()
                                                       if key != "journal_sha256"})
                or not reference.get("target_hash") or not reference.get("source_sha256")
                or any(data.get(key) != reference[key] for key in ("target_hash", "source_sha256"))):
            raise SmartSyncError(error)
    return data, digest, str(candidate)


def _archive_relocation(receipt):
    if not isinstance(receipt, _RelocatedJournal) or getattr(receipt, "_archived", False):
        return
    original = receipt._original_bytes
    digest = hashlib.sha256(original).hexdigest()
    path = Path(receipt["journal_path"]).with_name("relocated-original-" + digest + ".json")
    admin_io.private_directory(path.parent)
    if not path.exists():
        with path.open("xb") as stream:
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise SmartSyncError("smart_relocated_original_archive_changed")
    receipt.setdefault("artifact_relocations", []).append({
        "original_locator": path.relative_to(receipt._output_root).as_posix(),
        "original_sha256": digest, "original_journal_sha256": receipt._original_seal,
        "original_journal_path": receipt._original_path})
    receipt._archived = True


def _save(receipt):
    _archive_relocation(receipt)
    unsigned = {key: value for key, value in receipt.items() if key != "journal_sha256"}
    receipt["journal_sha256"] = _sha(unsigned)
    admin_io.durable_json(receipt["journal_path"], receipt)
    if receipt.get("pointer_path"):
        locator = _artifact_locator(receipt["journal_path"], Path(receipt["pointer_path"]).parent)
        admin_io.durable_json(receipt["pointer_path"], {"journal_path": receipt["journal_path"],
            "journal_locator": locator, "journal_sha256": locator["sha256"],
            "target_hash": receipt["target_hash"], "source_sha256": receipt["source_sha256"]})


def _action_digest(plan):
    # Group IDs are target associations, resolved and verified independently.
    # Source/target authority IDs remain inside each generated account payload.
    import dynamic_source_contract as dynamic
    import native_enum_roles
    native_enum_roles.reviewed_contract(plan["config"])
    with dynamic.source_validation_scope(plan["config"]["dynamic_contract"]) as sealed:
        scoped_config = dict(plan["config"], dynamic_contract=sealed)
        result = _sha([tool.to_account(record, scoped_config, {}, {}, {}) for record in plan["accounts_raw"]])
    return result


def _journal_from_reference(reference, directory):
    data, digest, path = _located_artifact(reference, directory, "journal_path", "smart_resume_journal_unavailable")
    if (data.get("operation") != "smart-sync"
            or data.get("journal_sha256") != _sha({key: value for key, value in data.items() if key != "journal_sha256"})):
        raise SmartSyncError("smart_resume_journal_integrity_changed")
    if any(reference.get(key) is not None and data.get(key) != reference[key]
           for key in ("target_hash", "source_sha256")):
        raise SmartSyncError("smart_resume_journal_binding_changed")
    if os.path.normcase(os.path.abspath(data.get("journal_path") or path)) != os.path.normcase(path):
        original = Path(path).read_bytes()
        if hashlib.sha256(original).hexdigest() != digest:
            raise SmartSyncError("smart_resume_journal_integrity_changed")
        relocated = _RelocatedJournal(data)
        relocated._original_bytes, relocated._original_seal = original, data["journal_sha256"]
        relocated._original_path, relocated._output_root = data.get("journal_path"), Path(directory).absolute()
        if data.get("backup_path"):
            _, _, backup_path = _located_artifact(data, directory, "backup_path", "smart_resume_backup_unavailable")
            relocated["backup_path"] = backup_path
        relocated.update(journal_path=path, pointer_path=str(Path(directory).absolute() / "smart-sync-current.json"))
        return relocated
    return data


def _journal(path):
    local = Path(path).absolute()
    if local.parent.parent.name == ".smart-sync-private":
        return _journal_from_reference({"journal_path": str(local)}, local.parents[2])
    data, _ = __import__("native_prepare")._artifact(str(path), "smart_resume_journal_unavailable")
    if (data.get("operation") != "smart-sync"
            or data.get("journal_sha256") != _sha({key: value for key, value in data.items() if key != "journal_sha256"})):
        raise SmartSyncError("smart_resume_journal_integrity_changed")
    return data


def _rollback_apply(api, plan, receipt, key, item, before, after, body, bulk, authority_guard):
    done = receipt.setdefault("rollback_stages", [])
    if key in done:
        return
    pending = receipt.get("rollback_pending")
    current = calibration._read_account(api, item["id"])
    if pending and pending.get("key") == key:
        if account_matches(current, after, plan["config"]):
            done.append(key)
            receipt.pop("rollback_pending", None)
            _save(receipt)
            return
        if not account_matches(current, before, plan["config"]):
            raise SmartSyncError("smart_rollback_pending_state_changed")
    elif not account_matches(current, before, plan["config"]):
        raise SmartSyncError("smart_rollback_before_state_changed")
    if account_matches(before, after, plan["config"]):
        # Native update DTOs may omit state-only fields. Do not send an
        # effect-free scalar update before the separate state inverse; an
        # uncertain response from it cannot establish a changed post state.
        done.append(key)
        receipt.pop("rollback_pending", None)
        _save(receipt)
        return
    receipt["rollback_pending"] = {"key": key, "id": item["id"], "before": before, "after": after}
    _save(receipt)
    def guard():
        _guard(api, plan, authority_guard)
        fresh = calibration._read_account(api, item["id"])
        calibration._clean_health(fresh)
        if not account_matches(fresh, before, plan["config"]):
            raise SmartSyncError("smart_rollback_state_changed_at_write_boundary")
    with tool._guarded_admin_write(guard):
        if bulk:
            api.bulk_update_accounts([item["id"]], body)
        else:
            api.update_account(item["id"], body)
    if not account_matches(calibration._read_account(api, item["id"]), after, plan["config"]):
        raise SmartSyncError("smart_rollback_readback_failed")
    done.append(key)
    receipt.pop("rollback_pending", None)
    _save(receipt)


def _reconcile_resume(api, plan, receipt, snapshots):
    """Adopt only recorded before/post states, never replay an uncertain POST."""
    if (receipt.get("source_sha256") != plan["meta"]["config_sha256"]
            or receipt.get("target_hash") != tool._replacement_target_hash(api)
            or receipt.get("source_action_sha256") != _action_digest(plan)):
        raise SmartSyncError("smart_resume_source_generation_changed")
    if receipt.get("backup_path"):
        backup = tool._load_replacement_backup(receipt["backup_path"], api)
        if hashlib.sha256(Path(receipt["backup_path"]).read_bytes()).hexdigest() != receipt.get("backup_sha256"):
            raise SmartSyncError("smart_resume_original_backup_changed")
    else:
        backup = {"accounts": receipt.get("initial_accounts") or []}
    live = {row["id"]: row for row in snapshots}
    latest = {}
    deleted = set(receipt.get("deleted_ids") or [])
    for action in receipt.get("inverse_actions") or []:
        if action["operation"] == "update":
            latest[action["id"]] = action["after"]
        elif action["operation"] == "delete":
            deleted.add(action["id"])
    pending = receipt.get("pending")
    adopted_pending = False
    if pending:
        current = live.get(pending["id"])
        if pending["operation"] == "delete":
            if current is None:
                receipt["inverse_actions"].append(pending)
                deleted.add(pending["id"])
                receipt["deleted_ids"] = sorted(deleted)
                adopted_pending = True
            elif _sha(_snapshot_projection(current, plan["config"])) != _sha(_snapshot_projection(pending["before"], plan["config"])):
                raise SmartSyncError("smart_resume_pending_delete_changed")
        elif current is None:
            raise SmartSyncError("smart_resume_pending_update_missing")
        elif account_matches(current, pending["after"], plan["config"]):
            receipt["inverse_actions"].append(pending)
            latest[pending["id"]] = pending["after"]
            adopted_pending = True
        elif not account_matches(current, pending["before"], plan["config"]):
            raise SmartSyncError("smart_resume_pending_update_changed")
    for old in backup["accounts"]:
        aid = old["id"]
        if aid in deleted:
            if aid in live:
                raise SmartSyncError("smart_resume_deleted_account_reappeared")
            continue
        current = live.get(aid)
        if current is None:
            raise SmartSyncError("smart_resume_original_account_missing")
        if aid in latest:
            if not account_matches(current, latest[aid], plan["config"]):
                raise SmartSyncError("smart_resume_updated_account_changed")
        elif _sha(_snapshot_projection(current, plan["config"])) != _sha(_snapshot_projection(old, plan["config"])):
            raise SmartSyncError("smart_resume_original_account_changed")
    original_ids = {row["id"] for row in backup["accounts"]}
    created = {row["id"]: row["name"] for row in receipt.get("created_accounts") or []}
    intent_names = set(receipt.get("create_intent_names") or [])
    records = {row["name"]: row for row in plan["accounts_raw"]}
    groups = tool._replacement_group_snapshots(api)
    proxy_ids = receipt.get("proxy_ids")
    if proxy_ids is None and plan.get("proxies"):
        # A proxy POST can commit before its response is journaled. Only a
        # freshly source-bound complete snapshot supplies planning identities.
        _, proxy_ids = _proxy_context(api, plan)
    wanted = desired_accounts(plan, groups, proxy_ids)
    for aid in set(live) - original_ids:
        row = live[aid]
        name = row["name"]
        if name not in intent_names or name not in records or not tool._strong_source_binding(row, records[name], plan["config"]):
            raise SmartSyncError("smart_resume_unrecorded_account_created")
        desired = wanted[name]
        if not account_matches(row, desired, plan["config"]):
            shield = tool._source_create_payload(desired, plan["config"])
            shield.update(status="active", schedulable=True, expires_at=0)
            if (desired.get("status") != "inactive" or not account_matches(row, shield, plan["config"])):
                raise SmartSyncError("smart_resume_created_account_changed")
            # Reconciliation is read-only, including a --preview continuation.
            # The normal update path finalizes this exact create shield later.
            latest[aid] = copy.deepcopy(shield)
        created[aid] = name
    if any(aid not in live or live[aid]["name"] != name for aid, name in created.items()):
        raise SmartSyncError("smart_resume_created_identity_missing")
    receipt["created_accounts"] = [{"id": aid, "name": name} for aid, name in sorted(created.items())]
    if adopted_pending:
        receipt.pop("pending", None)
    return latest


def _backup(api, plan, snapshots, groups, run):
    text, _ = tool.fetch_cpa_text(plan["config"])
    if hashlib.sha256(text.encode("utf8")).hexdigest() != plan["meta"]["config_sha256"]:
        raise SmartSyncError("smart_source_changed_during_backup")
    report = plan["config"]["dynamic_contract"]
    accounts = [{key: copy.deepcopy(value) for key, value in row.items() if key != "_cpa2sub2api_raw_credentials"}
                for row in snapshots]
    backup = {"type": "cpa2sub2api-all-upstreams-backup", "version": 1, "accounts": accounts,
              "groups": copy.deepcopy(groups), "source_text": text, "source_sha256": plan["meta"]["config_sha256"],
              "contract_id": report.get("contract_id"), "target_sha256": tool._replacement_target_hash(api),
              "target_contract_id": report["contracts"]["sub2api"]["contract_id"],
              "target_schema_sha256": tool._source_digest(report["contracts"]["sub2api"]["derived"]),
              "target_identity": copy.deepcopy(plan["config"].get("_replacement_target_evidence")),
              "restoration_limits": "Differential rollback preserves kept IDs; recreating a deleted account produces a new ID. Full restore must never be used as a differential rollback."}
    backup["payload_sha256"] = tool._source_digest(backup)
    path = os.path.join(run, "before.json")
    admin_io.durable_json(path, backup)
    verified = tool._load_replacement_backup(path, api)
    # Only this scope will be restored; unrelated native users/groups/accounts
    # are backed up but are not subjected to a destructive full restoration.
    scoped = dict(verified, accounts=[row for row in accounts if _owned(row, tool._source_scope(plan["config"]), plan["config"])])
    tool._replacement_restore_preflight(scoped, plan["config"])
    return path


def _write(api, plan, receipt, item, patch, *, bulk=False, authority_guard=None):
    before = copy.deepcopy(item["checkpoint"])
    after = copy.deepcopy(before)
    after.update(copy.deepcopy(patch))
    if after.get("proxy_id") == 0:
        after["proxy_id"] = None
    intended = item.get("_response_desired")
    pause_only = (isinstance(intended, dict) and patch.get("schedulable") is False
                  and set(patch) <= {"status", "schedulable"})
    intent = {"operation": "update", "id": item["id"], "name": item["name"], "before": before, "after": after}
    receipt["pending"] = intent
    _save(receipt)
    def check():
        _guard(api, plan, authority_guard)
        current = _read(api, item)
        calibration._clean_health(current)
        if not account_matches(current, before, plan["config"]):
            raise SmartSyncError("smart_account_changed_at_write_boundary")
        _response_record(plan, current, record=item.get("_response_record"))
        groups = _fresh_response_groups(api, plan, intended if pause_only else after)
        _verify_response_account(plan, intended if pause_only else after, groups, record=item.get("_response_record"))
    with tool._guarded_admin_write(check):
        if bulk:
            api.bulk_update_accounts([item["id"]], patch)
        else:
            api.update_account(item["id"], patch)
    after_identity = {"id": item["id"], "name": after.get("name", item["name"])}
    current = _read(api, after_identity)
    calibration._clean_health(current)
    _response_record(plan, current, record=item.get("_response_record"))
    _verify_response_account(plan, intended if pause_only else current, _fresh_response_groups(api, plan, intended if pause_only else current),
                             record=item.get("_response_record"))
    if not account_matches(current, after, plan["config"]):
        raise SmartSyncError("smart_write_readback_changed")
    item["checkpoint"] = after
    item["name"] = after_identity["name"]
    receipt["inverse_actions"].append(intent)
    receipt.pop("pending", None)
    _save(receipt)


def _update(api, plan, receipt, entry, authority_guard):
    current, wanted = entry["before"], entry["desired"]
    controlled_extra = _native_mode_extra(current, tool._billing_extra_comparison(current.get("extra")),
                                         wanted.get("extra") or {}, plan["config"])
    unknown_extra = set(controlled_extra) - set(wanted.get("extra") or {})
    unknown_credentials = set(calibration._value(current, "credentials")) - set(wanted["credentials"])
    if unknown_extra or unknown_credentials:
        raise SmartSyncError("smart_unowned_account_parameter_requires_review")
    fields = plan["config"]["dynamic_contract"]["contracts"]["sub2api"]["derived"]["update_account_fields"]
    item = {"id": entry["id"], "name": current["name"], "checkpoint": copy.deepcopy(wanted),
            "_response_record": entry["record"], "_response_desired": wanted}
    # Start from the actual full source-controlled projection, not the desired
    # state, so the initial pause and every retry have an exact before image.
    item["checkpoint"] = canonical_account(current, wanted, plan["config"])
    if current.get("schedulable") is not False:
        _write(api, plan, receipt, item, {"status": wanted["status"], "schedulable": False}, bulk=True,
               authority_guard=authority_guard)
    patch = {key: copy.deepcopy(value) for key, value in wanted.items()
             if key in fields and key not in _REQUEST_ONLY and key != "schedulable"}
    patch = tool._replacement_wire_values(patch, fields, require_required=False)
    tool._replacement_validate_wire(patch, plan["config"]["dynamic_contract"], "update")
    _write(api, plan, receipt, item, patch, authority_guard=authority_guard)
    if item["checkpoint"].get("schedulable") != wanted["schedulable"]:
        _write(api, plan, receipt, item, {"status": wanted["status"], "schedulable": wanted["schedulable"]}, bulk=True,
               authority_guard=authority_guard)
    actual = _read(api, entry)
    if not account_matches(actual, wanted, plan["config"]):
        raise SmartSyncError("smart_updated_account_incomplete")
    receipt["updated_ids"].append(entry["id"])
    _save(receipt)


def _verify_final(api, plan, changes, *, prepare_only=False, authority_guard=None):
    _guard(api, plan, authority_guard)
    actual = fast_snapshot(api, plan["config"])
    groups = tool._replacement_group_snapshots(api)
    proxy_ids=changes.get("proxy_ids") or {}
    if plan.get("proxies"):
        import proxy_contract
        prepared,actual_proxy_ids=_proxy_context(api,plan)
        if prepared["create"] or actual_proxy_ids!=proxy_ids:
            raise SmartSyncError("smart_final_proxy_identity_changed")
    wanted = desired_accounts(plan, groups, proxy_ids)
    response_records = _response_record_index(plan)
    response_groups = _response_group_index(groups, plan["config"])
    scope = tool._source_scope(plan["config"])
    managed = {row["name"]: row for row in actual if _owned(row, scope, plan["config"])}
    expected_names = set(wanted) - ({row["name"] for row in changes["create"]} if prepare_only else set())
    if len(managed) != len([row for row in actual if _owned(row, scope, plan["config"])]) or set(managed) != expected_names:
        raise SmartSyncError("smart_final_managed_account_set_changed")
    for entry in changes["same"] + changes["update"]:
        if managed[entry["name"]]["id"] != entry["id"]:
            raise SmartSyncError("smart_final_retained_account_id_changed")
    if any(entry["id"] in _ids(actual) for entry in changes["delete"]):
        raise SmartSyncError("smart_final_removed_account_remains")
    for entry in changes.get("created_accounts", []):
        if entry["name"] not in managed or managed[entry["name"]]["id"] != entry["id"]:
            raise SmartSyncError("smart_final_created_account_id_changed")
    held_accounts = {entry["name"]: entry for entry in changes["same"] + changes["update"] if entry.get("held")}
    for name, row in managed.items():
        if name not in held_accounts:
            calibration._clean_health(row)
        else:
            held = held_accounts[name]["desired"]
            wanted[name].update(status=held["status"], schedulable=held["schedulable"])
            if "cpa2sub2api_source_disabled" in held.get("extra", {}):
                wanted[name]["extra"]["cpa2sub2api_source_disabled"] = held["extra"]["cpa2sub2api_source_disabled"]
        _verify_response_account(plan, row, response_groups, record_index=response_records)
        if not account_matches(row, wanted[name], plan["config"]):
            raise SmartSyncError("smart_final_source_parameters_changed")
    foreign = [row for row in actual if not _owned(row, scope, plan["config"])]
    if (_sha([_snapshot_projection(row, plan["config"]) | {"id": row["id"]} for row in foreign])
            != _sha([_snapshot_projection(row, plan["config"]) | {"id": row["id"]} for row in changes["foreign"]])):
        raise SmartSyncError("smart_foreign_account_changed")
    old_groups = {row["id"] for row in changes["groups"]}
    retained_groups = [row for row in groups if row["id"] in old_groups]
    if group_business_digest(retained_groups, plan["config"]) != group_business_digest(changes["groups"], plan["config"]):
        raise SmartSyncError("smart_original_group_business_changed")
    return actual, groups, wanted


def _native_authorization(api, frozen, plan, changes, receipt, snapshots, groups, output_dir):
    names = [row["name"] for row in changes["create"]]
    delta = copy.deepcopy(frozen["native_data"])
    delta["accounts"] = [row for row in delta["accounts"] if row["name"] in set(names)]
    if len(delta["accounts"]) != len(names):
        raise SmartSyncError("smart_native_delta_account_set_changed")
    delta_path = os.path.join(output_dir, "sub2api-native-web-import-delta.json")
    admin_io.durable_json(delta_path, delta)
    wanted = desired_accounts(plan, groups, changes.get("proxy_ids"))
    scope = tool._source_scope(plan["config"])
    kept = [row for row in snapshots if _owned(row, scope, plan["config"])]
    foreign = [row for row in snapshots if not _owned(row, scope, plan["config"])]
    artifact_locators = {}
    for field, value in (("journal_path", receipt["journal_path"]),
                         ("backup_path", receipt.get("backup_path")), ("delta_file_path", delta_path)):
        if value:
            artifact_locators[field] = _artifact_locator(value, output_dir)
    authorization = {"type": "cpa2sub2api-native-smart-target", "version": 1,
        "phase": "ready_for_native_upload" if names else "no_upload_needed",
        "generation_id": frozen["generation_id"], "source_sha256": frozen["source_sha256"],
        "native_export_sha256": frozen["native_export_sha256"], "calibration_sha256": _sha(frozen),
        "target_hash": tool._replacement_target_hash(api), "scope": scope,
        "proxy_ids": copy.deepcopy(changes.get("proxy_ids") or {}),
        "kept_accounts": [{"id": row["id"], "name": row["name"], "business_sha256": business_digest(row, wanted[row["name"]], plan["config"])} for row in kept],
        "foreign_accounts": [{"id": row["id"], "name": row["name"], "business_sha256": _sha(_snapshot_projection(row, plan["config"]))} for row in foreign],
        "desired_names": sorted(wanted), "delta_names": names, "delta_native_sha256": _sha(delta),
        "delta_file_path": delta_path, "backup_path": receipt.get("backup_path"),
        "backup_sha256": artifact_locators["backup_path"]["sha256"] if receipt.get("backup_path") else None,
        "journal_path": receipt["journal_path"], "journal_sha256": artifact_locators["journal_path"]["sha256"],
        "group_business_sha256": group_business_digest(groups, plan["config"]),
        "provider_requests": 0, "configuration_verified": True,
        "call_equivalence": {"status": "not_proven", "provider_requests": 0}}
    for field, locator in artifact_locators.items():
        authorization[field[:-5] + "_locator"] = locator
    path = os.path.join(output_dir, "native-smart-target-receipt.json")
    admin_io.durable_json(path, authorization)
    return dict(receipt, **authorization, smart_receipt_path=path)


def sync(api, plan, output_dir, preview=False, prepare_only=False, bundle=None, authority_guard=None, resume_path=None):
    """Preserve matching IDs; update/create/remove only this verified scope."""
    import runtime_fidelity
    runtime_fidelity.require_current_equivalent_plan(plan)
    _preflight(plan)
    frozen = native_export.validate_calibration_payload(bundle) if bundle is not None else None
    if prepare_only and frozen is None:
        raise SmartSyncError("smart_native_full_bundle_required")
    if frozen is not None:
        runtime_fidelity.require_equivalent_plan(frozen["plan"], frozen["cpa_config_snapshot"])
        import native_runtime
        native_runtime.assert_current_bundle_payload(plan, frozen)
    receipt = {"operation": "smart-sync", "phase": "preflight", "source_sha256": plan["meta"]["config_sha256"],
               "target_hash": tool._replacement_target_hash(api), "updated_ids": [], "deleted_ids": [],
               "created_accounts": [], "inverse_actions": [], "failures": [], "provider_requests": 0,
               "configuration_verified": False, "call_equivalence": {"status": "not_proven", "provider_requests": 0}}
    with tool._replacement_lock(api):
        _guard(api, plan, authority_guard)
        tool._replacement_target_identity(api, plan)
        snapshots = fast_snapshot(api, plan["config"])
        groups = tool._replacement_group_snapshots(api)
        proxy_prepared,proxy_ids=_proxy_context(api,plan)
        pointer_path = os.path.join(os.path.abspath(output_dir), "smart-sync-current.json")
        previous = None
        if resume_path is None and Path(pointer_path).is_file():
            pointer, _ = __import__("native_prepare")._artifact(pointer_path, "smart_resume_pointer_invalid")
            if pointer.get("target_hash") != receipt["target_hash"]:
                raise SmartSyncError("smart_resume_target_changed")
            previous = _journal_from_reference(pointer, os.path.dirname(pointer_path))
            if previous.get("phase") not in ("complete", "prepared", "rolled_back"):
                resume_path = previous["journal_path"]
            else:
                previous = None
        if resume_path is not None and previous is None:
            previous = _journal_from_reference({"journal_path": str(resume_path),
                "target_hash": receipt["target_hash"]}, os.path.dirname(pointer_path))
        superseded = None
        historical = plan
        if previous is not None and (previous.get("source_sha256") != plan["meta"]["config_sha256"]
                or previous.get("source_action_sha256") != _action_digest(plan)):
            historical = previous.get("source_plan")
            if not isinstance(historical, dict):
                raise SmartSyncError("smart_historical_resume_context_unavailable")
            # Historical authority is comparison evidence only. No historical
            # flags/TTL are changed and every actual write uses the fresh plan.
            superseded = {"journal_path": previous["journal_path"], "journal_sha256": previous["journal_sha256"],
                          "source_sha256": previous["source_sha256"]}
        resumed_latest = _reconcile_resume(api, historical, previous, snapshots) if previous is not None else {}
        if superseded is not None:
            previous = None
        comparison = copy.deepcopy(snapshots)
        wanted = desired_accounts(plan, groups, proxy_ids)
        for row in comparison:
            if row["id"] in resumed_latest and row["name"] in wanted:
                # Only journal-verified pauses made by this transaction may be
                # resumed. A coincidentally similar manual pause is rejected in
                # _reconcile_resume before this comparison-only projection.
                row["status"] = wanted[row["name"]]["status"]
                row["schedulable"] = wanted[row["name"]]["schedulable"]
        changes = plan_changes(plan, comparison, groups, proxy_ids)
        _bind_actual_before(changes, snapshots, plan["config"])
        receipt.update(kept_count=len(changes["same"]), update_count=len(changes["update"]),
                       create_count=len(changes["create"]), delete_count=len(changes["delete"]),
                       total_planned=len(changes["desired"]))
        if proxy_prepared is not None:
            receipt.update(proxy_reuse_count=len(proxy_prepared["reuse"]),proxy_create_count=len(proxy_prepared["create"]))
        if preview:
            return dict(receipt, phase="preview")
        if previous is not None:
            receipt = previous
            run = os.path.dirname(receipt["journal_path"])
            history_path = os.path.join(run, "resume-before-%d.json" % len(receipt.get("resume_history", [])))
            admin_io.durable_json(history_path, receipt)
            receipt.setdefault("resume_history", []).append({"prior_phase": receipt["phase"], "archive_path": history_path})
            receipt.update(phase="resuming", configuration_verified=False)
            if receipt.get("backup_path"):
                original = tool._load_replacement_backup(receipt["backup_path"], api)
                changes["groups"] = original["groups"]
                changes["foreign"] = [row for row in original["accounts"] if not _owned(row, changes["scope"], plan["config"])]
        else:
            run = admin_io.private_directory(tempfile.mkdtemp(prefix="run-", dir=admin_io.private_directory(os.path.join(os.path.abspath(output_dir), ".smart-sync-private"))))
            receipt.update(journal_path=os.path.join(run, "journal.json"), pointer_path=pointer_path,
                           source_action_sha256=_action_digest(plan), initial_accounts=copy.deepcopy(snapshots),
                           prepare_only=bool(prepare_only), source_plan=copy.deepcopy(plan))
            if superseded is not None:
                receipt["supersedes"] = superseded
        _save(receipt)
        try:
            if proxy_prepared is not None:
                import proxy_contract
                receipt.setdefault("proxy_before",copy.deepcopy(proxy_prepared["before"]))
                receipt.setdefault("proxy_actions",[])
                _save(receipt)
                def proxy_progress(item):
                    receipt["proxy_actions"].append(copy.deepcopy(item));_save(receipt)
                proxy_ids=proxy_contract.ensure(api,proxy_prepared,lambda:_guard(api,plan,authority_guard),progress=proxy_progress)
                receipt["proxy_ids"]=copy.deepcopy(proxy_ids)
                receipt["shared_proxies_preserved"]=True
                _save(receipt)
                changes=plan_changes(plan,comparison,groups,proxy_ids)
                _bind_actual_before(changes,snapshots,plan["config"])
            if changes["update"] or changes["delete"] or changes["create"] or changes["missing_groups"]:
                if not receipt.get("backup_path"):
                    receipt["backup_path"] = _backup(api, plan, snapshots, groups, run)
                    receipt["backup_sha256"] = hashlib.sha256(Path(receipt["backup_path"]).read_bytes()).hexdigest()
                    _save(receipt)
                # Backups and plans are not authority to overwrite later edits.
                if _sha([_snapshot_projection(row, plan["config"]) | {"id": row["id"]} for row in fast_snapshot(api, plan["config"])]) != _sha([_snapshot_projection(row, plan["config"]) | {"id": row["id"]} for row in snapshots]):
                    raise SmartSyncError("smart_target_changed_after_backup")
                if changes["missing_groups"]:
                    with tool._guarded_admin_write(lambda: _guard(api, plan, authority_guard)):
                        tool._replacement_ensure_groups(api, plan["groups"])
                    groups = tool._replacement_group_snapshots(api)
                    changes = plan_changes(plan, comparison, groups, proxy_ids)
                    _bind_actual_before(changes,snapshots,plan["config"])
                _guard(api, plan, authority_guard)
                _prevalidate_response_destinations(plan, changes, groups)
                receipt["phase"] = "updating"
                _save(receipt)
                for entry in changes["update"]:
                    _update(api, plan, receipt, entry, authority_guard)
                receipt["phase"] = "deleting"
                _save(receipt)
                for entry in changes["delete"]:
                    before = entry["before"]
                    def delete_guard(entry=entry, before=before):
                        _guard(api, plan, authority_guard)
                        current = _read(api, entry)
                        if _sha(_snapshot_projection(current, plan["config"])) != _sha(_snapshot_projection(before, plan["config"])):
                            raise SmartSyncError("smart_removed_account_changed_at_write_boundary")
                        if not _owned(current, changes["scope"], plan["config"]):
                            raise SmartSyncError("smart_removed_account_ownership_changed")
                    receipt["pending"] = {"operation": "delete", "id": entry["id"], "name": entry["name"], "before": before}
                    _save(receipt)
                    with tool._guarded_admin_write(delete_guard):
                        api.delete_account(entry["id"])
                    if entry["id"] in _ids(_list(api)):
                        raise SmartSyncError("smart_removed_account_still_present")
                    receipt["inverse_actions"].append(receipt.pop("pending"))
                    receipt["deleted_ids"].append(entry["id"])
                    _save(receipt)
                if not prepare_only and changes["create"]:
                    receipt["phase"] = "creating"
                    receipt["create_intent_names"] = sorted(set(receipt.get("create_intent_names") or [])
                        | {row["name"] for row in changes["create"]})
                    _save(receipt)
                    def progress(created):
                        known = {row["id"]: row for row in receipt["created_accounts"]}
                        known.update({row["id"]: copy.deepcopy(row) for row in created})
                        receipt["created_accounts"] = [known[key] for key in sorted(known)]
                        _save(receipt)
                    created, failures = tool._replacement_create(api, [row["record"] for row in changes["create"]], plan["config"],
                        _group_map(plan, groups), proxy_ids, progress=progress,
                        before_write=lambda: _guard(api, plan, authority_guard))
                    progress(created)
                    if failures:
                        receipt["failures"].extend(failures)
                        raise SmartSyncError("smart_created_account_result_unverified")
            receipt["phase"] = "verifying"
            _save(receipt)
            changes["created_accounts"] = copy.deepcopy(receipt["created_accounts"])
            actual, final_groups, wanted = _verify_final(api, plan, changes, prepare_only=prepare_only, authority_guard=authority_guard)
            receipt.update(phase="prepared" if prepare_only else "complete", configuration_verified=True,
                           kept_ids=[row["id"] for row in actual if _owned(row, changes["scope"], plan["config"])],
                           desired_sha256=_sha(wanted), final_account_sha256=_sha(actual))
            _save(receipt)
            if prepare_only:
                return _native_authorization(api, frozen, plan, changes, receipt, actual, final_groups, output_dir)
            return receipt
        except Exception as error:
            receipt.update(phase="interrupted", configuration_verified=False)
            receipt["failures"].append({"error_class": type(error).__name__, "reason": str(error) if isinstance(error, SmartSyncError) else "smart_result_unverified"})
            _save(receipt)
            return receipt


def validate_native_receipt(path, api, bundle):
    frozen = native_export.validate_calibration_payload(bundle)
    authorization, _ = __import__("native_prepare")._artifact(str(path), "smart_native_receipt_invalid")
    expected = {"type": "cpa2sub2api-native-smart-target", "version": 1,
                "generation_id": frozen["generation_id"], "source_sha256": frozen["source_sha256"],
                "native_export_sha256": frozen["native_export_sha256"], "calibration_sha256": _sha(frozen),
                "target_hash": tool._replacement_target_hash(api)}
    if any(type(authorization.get(key)) is not type(value) or authorization.get(key) != value for key, value in expected.items()):
        raise SmartSyncError("smart_native_generation_binding_changed")
    desired_names = {row["name"] for row in frozen["calibration_accounts"]}
    kept, delta = authorization.get("kept_accounts"), authorization.get("delta_names")
    if (not isinstance(kept, list) or not isinstance(delta, list) or any(not isinstance(row, dict) for row in kept)
            or len({row.get("name") for row in kept}) != len(kept) or len(set(delta)) != len(delta)
            or set(delta) & {row["name"] for row in kept} or set(delta) | {row["name"] for row in kept} != desired_names
            or sorted(desired_names) != authorization.get("desired_names")):
        raise SmartSyncError("smart_native_partition_invalid")
    _ids(kept)
    artifact_directory = Path(path).absolute().parent
    journal, journal_sha, journal_path = _located_artifact(
        authorization, artifact_directory, "journal_path", "smart_native_journal_unavailable")
    if (journal_sha != authorization.get("journal_sha256") or journal.get("phase") != "prepared"
            or journal.get("source_sha256") != frozen["source_sha256"] or journal.get("target_hash") != expected["target_hash"]
            or journal.get("configuration_verified") is not True
            or journal.get("journal_sha256") != _sha({key: value for key, value in journal.items() if key != "journal_sha256"})):
        raise SmartSyncError("smart_native_preparation_journal_changed")
    if (authorization.get("proxy_ids") or {}) != (journal.get("proxy_ids") or {}):
        raise SmartSyncError("smart_native_proxy_journal_binding_changed")
    if authorization.get("backup_path"):
        backup, digest, backup_path = _located_artifact(
            authorization, artifact_directory, "backup_path", "smart_native_backup_unavailable")
        if digest != authorization.get("backup_sha256") or tool._load_replacement_backup(backup_path, api) != backup:
            raise SmartSyncError("smart_native_complete_backup_changed")
        authorization["backup_path"] = backup_path
    data, _, delta_path = _located_artifact(
        authorization, artifact_directory, "delta_file_path", "smart_native_delta_unavailable")
    expected_delta = copy.deepcopy(frozen["native_data"])
    expected_delta["accounts"] = [row for row in expected_delta["accounts"] if row["name"] in set(delta)]
    if _sha(data) != _sha(expected_delta) or _sha(data) != authorization.get("delta_native_sha256"):
        raise SmartSyncError("smart_native_delta_changed")
    authorization.update(journal_path=journal_path, delta_file_path=delta_path)
    return authorization


def verify_kept(api, bundle, authorization, current_rows=None):
    frozen = native_export.validate_calibration_payload(bundle)
    config = frozen["plan"]["config"]
    groups = tool._replacement_group_snapshots(api)
    if group_business_digest(groups, config) != authorization.get("group_business_sha256"):
        raise SmartSyncError("smart_native_group_business_changed")
    rows = fast_snapshot(api, config, current_rows=current_rows)
    _, proxy_ids = _proxy_context(api, frozen["plan"])
    if proxy_ids != (authorization.get("proxy_ids") or {}):
        raise SmartSyncError("smart_native_proxy_identity_changed")
    wanted = desired_accounts(frozen["plan"], groups, proxy_ids)
    response_records = _response_record_index(frozen["plan"])
    response_groups = _response_group_index(groups, config)
    scope = tool._source_scope(config)
    if scope != authorization.get("scope"):
        raise SmartSyncError("smart_native_scope_changed")
    by_name = {}
    foreign = []
    for row in rows:
        if _owned(row, scope, config):
            if row["name"] in by_name or row["name"] not in wanted:
                raise SmartSyncError("smart_native_managed_set_polluted")
            by_name[row["name"]] = row
        else:
            foreign.append(row)
    kept = []
    for item in authorization["kept_accounts"]:
        row = by_name.get(item["name"])
        if (row is None or row["id"] != item["id"] or native_export.STAGING_MARKER_KEY in (row.get("extra") or {})
                or not account_matches(row, wanted[item["name"]], config)
                or business_digest(row, wanted[item["name"]], config) != item.get("business_sha256")):
            raise SmartSyncError("smart_native_kept_account_changed")
        calibration._clean_health(row)
        _verify_response_account(frozen["plan"], row, response_groups, record_index=response_records)
        kept.append(row)
    observed_foreign = [{"id": row["id"], "name": row["name"], "business_sha256": _sha(_snapshot_projection(row, config))} for row in foreign]
    if _sha(observed_foreign) != _sha(authorization.get("foreign_accounts")):
        raise SmartSyncError("smart_native_foreign_account_changed")
    if set(by_name) - {item["name"] for item in authorization["kept_accounts"]} - set(authorization["delta_names"]):
        raise SmartSyncError("smart_native_unknown_managed_account")
    return {"accounts": rows, "kept_accounts": kept, "foreign_accounts": foreign,
            "group_business_sha256": group_business_digest(groups, config)}


def _rollback_once(api, plan, journal_path, preview=False, authority_guard=None):
    """Inverse only this transaction; unchanged IDs and foreign rows stay put."""
    receipt = _journal(journal_path)
    if receipt.get("target_hash") != tool._replacement_target_hash(api):
        raise SmartSyncError("smart_rollback_binding_changed")
    with tool._replacement_lock(api):
        _guard(api, plan, authority_guard)
        rows = fast_snapshot(api, plan["config"])
        original = tool._load_replacement_backup(receipt["backup_path"], api) if receipt.get("backup_path") else {
            "accounts": receipt.get("initial_accounts") or [], "groups": tool._replacement_group_snapshots(api)}
        if receipt.get("backup_path") and hashlib.sha256(Path(receipt["backup_path"]).read_bytes()).hexdigest() != receipt.get("backup_sha256"):
            raise SmartSyncError("smart_rollback_original_backup_changed")
        touched = {action["id"] for action in receipt["inverse_actions"]}
        if receipt.get("pending"):
            touched.add(receipt["pending"]["id"])
        by_id = {row["id"]: row for row in rows}
        for before in original["accounts"]:
            if before["id"] not in touched:
                current = by_id.get(before["id"])
                if current is None or _sha(_snapshot_projection(current, plan["config"])) != _sha(_snapshot_projection(before, plan["config"])):
                    raise SmartSyncError("smart_rollback_kept_or_foreign_account_changed")
        if (not receipt.get("rollback_actions") and not receipt.get("rollback_stages")
                and not receipt.get("rollback_pending") and not receipt.get("rollback_remove_pending")
                and not receipt.get("rollback_recreate_pending")):
            historical = receipt.get("source_plan") or plan
            _reconcile_resume(api, historical, receipt, rows)
        if preview:
            return {"phase": "rollback_preview", "inverse_count": len(receipt["inverse_actions"]),
                    "created_count": len(receipt["created_accounts"]), "management_writes": 0}
        historical = receipt.get("source_plan") or plan
        proxy_ids = receipt.get("proxy_ids")
        if proxy_ids is None and historical.get("proxies"):
            _, proxy_ids = _proxy_context(api, historical)
        wanted = desired_accounts(historical, tool._replacement_group_snapshots(api), proxy_ids)
        receipt.setdefault("rollback_actions", [])
        try:
            for created in reversed(receipt["created_accounts"]):
                if {"operation": "remove_created", "id": created["id"]} in receipt["rollback_actions"]:
                    continue
                present = created["id"] in _ids(_list(api))
                pending_remove = receipt.get("rollback_remove_pending")
                if not present:
                    if not pending_remove or pending_remove != created:
                        raise SmartSyncError("smart_rollback_created_identity_missing")
                    receipt["rollback_actions"].append({"operation": "remove_created", "id": created["id"]})
                    receipt.pop("rollback_remove_pending", None)
                    _save(receipt)
                    continue
                receipt["rollback_remove_pending"] = copy.deepcopy(created)
                _save(receipt)
                def created_guard(created=created):
                    _guard(api, plan, authority_guard)
                    current = _read(api, created)
                    calibration._clean_health(current)
                    desired = wanted[created["name"]]
                    if not account_matches(current, desired, plan["config"]):
                        shield = tool._source_create_payload(desired, plan["config"])
                        shield.update(status="active", schedulable=True, expires_at=0)
                        if desired.get("status") != "inactive" or not account_matches(current, shield, plan["config"]):
                            raise SmartSyncError("smart_rollback_created_account_changed")
                with tool._guarded_admin_write(created_guard):
                    api.delete_account(created["id"])
                if created["id"] in _ids(_list(api)):
                    raise SmartSyncError("smart_rollback_created_account_remains")
                receipt["rollback_actions"].append({"operation": "remove_created", "id": created["id"]})
                receipt.pop("rollback_remove_pending", None)
                _save(receipt)
            actions = list(reversed(receipt["inverse_actions"]))
            start = sum(row.get("operation") == "inverse" for row in receipt["rollback_actions"])
            for index, action in enumerate(actions[start:], start):
                _guard(api, plan, authority_guard)
                if action["operation"] == "update":
                    item = {"id": action["id"], "name": action["name"]}
                    before, after = action["before"], action["after"]
                    fields = plan["config"]["dynamic_contract"]["contracts"]["sub2api"]["derived"]["update_account_fields"]
                    body = {key: copy.deepcopy(value) for key, value in before.items() if key in fields and key not in _REQUEST_ONLY}
                    body = tool._replacement_wire_values(body, fields, require_required=False)
                    tool._replacement_validate_wire(body, plan["config"]["dynamic_contract"], "update")
                    state = {key: before[key] for key in ("status", "schedulable") if key in before}
                    interim = copy.deepcopy(after)
                    interim.update(body)
                    _rollback_apply(api, plan, receipt, "inverse-%d-body" % index, item, after, interim, body, False, authority_guard)
                    final = copy.deepcopy(interim)
                    final.update(state)
                    _rollback_apply(api, plan, receipt, "inverse-%d-state" % index, item, interim, final, state, True, authority_guard)
                    if not account_matches(calibration._read_account(api, item["id"]), before, plan["config"]):
                        raise SmartSyncError("smart_rollback_update_readback_failed")
                else:
                    old = action["before"]
                    current_rows = _list(api)
                    found = [row for row in current_rows if row["name"] == old["name"]]
                    pending_recreate = receipt.get("rollback_recreate_pending")
                    if any(row["id"] == old["id"] for row in current_rows) or len(found) > 1:
                        raise SmartSyncError("smart_rollback_removed_identity_conflict")
                    if found:
                        if not pending_recreate or pending_recreate.get("index") != index:
                            raise SmartSyncError("smart_rollback_unrecorded_recreation")
                        current = calibration._read_account(api, found[0]["id"])
                        fields = plan["config"]["dynamic_contract"]["contracts"]["sub2api"]["derived"]
                        keys = set(fields["create_account_fields"]) | set(fields["update_account_fields"]) | set(fields["bulk_update_account_fields"])
                        expected = {key: value for key, value in old.items() if key in keys and key != "id"}
                        if not account_matches(current, expected, plan["config"]):
                            wire = tool._replacement_wire_values({key: copy.deepcopy(value) for key, value in old.items()
                                if key in fields["create_account_fields"]}, fields["create_account_fields"])
                            wire.update(group_ids=[], status="active", schedulable=True)
                            wire.pop("skip_default_group_bind", None)
                            wire.setdefault("extra", {}).update(openai_passthrough=False, anthropic_passthrough=False)
                            wire["credentials"]["model_mapping"] = {tool.BLOCK_ALL_SENTINEL: tool.BLOCK_ALL_SENTINEL}
                            paused = dict(copy.deepcopy(wire), status="inactive", schedulable=False)
                            if account_matches(current, paused, plan["config"]):
                                wire = paused
                            elif not account_matches(current, wire, plan["config"]):
                                raise SmartSyncError("smart_rollback_recreation_incomplete_or_changed")
                            item = {"id": current["id"], "name": old["name"]}
                            body = {key: value for key, value in expected.items() if key in fields["update_account_fields"]
                                    and key not in ("status", "schedulable", "credentials", "extra", "group_ids") and key not in _REQUEST_ONLY}
                            body = tool._replacement_wire_values(body, fields["update_account_fields"], require_required=False)
                            tool._replacement_validate_wire(body, plan["config"]["dynamic_contract"], "update")
                            interim = copy.deepcopy(wire)
                            interim.update(body)
                            _rollback_apply(api, plan, receipt, "recreate-%d-body" % index, item, wire, interim, body, False, authority_guard)
                            state = {key: expected[key] for key in ("status", "schedulable", "credentials", "extra", "group_ids") if key in expected}
                            state = tool._replacement_wire_values(state, fields["bulk_update_account_fields"], require_required=False)
                            tool._replacement_validate_wire(dict(state, account_ids=[item["id"]]), plan["config"]["dynamic_contract"], "bulk_update")
                            final = copy.deepcopy(interim)
                            final.update(state)
                            _rollback_apply(api, plan, receipt, "recreate-%d-state" % index, item, interim, final, state, True, authority_guard)
                            current = calibration._read_account(api, current["id"])
                            if not account_matches(current, expected, plan["config"]):
                                raise SmartSyncError("smart_rollback_recreated_readback_failed")
                        receipt.setdefault("recreated_accounts", []).append({"old_id": old["id"], "id": current["id"], "name": old["name"]})
                        receipt["rollback_actions"].append({"operation": "inverse", "index": index})
                        receipt.pop("rollback_recreate_pending", None)
                        _save(receipt)
                        continue
                    receipt["rollback_recreate_pending"] = {"index": index, "old_id": old["id"], "name": old["name"]}
                    _save(receipt)
                    fields = plan["config"]["dynamic_contract"]["contracts"]["sub2api"]["derived"]
                    wire = tool._replacement_wire_values({key: copy.deepcopy(value) for key, value in old.items()
                        if key in fields["create_account_fields"]}, fields["create_account_fields"])
                    wire.update(group_ids=[], skip_default_group_bind=True)
                    wire.pop("status", None)
                    wire.pop("schedulable", None)
                    wire.setdefault("extra", {}).update(openai_passthrough=False, anthropic_passthrough=False)
                    wire["credentials"]["model_mapping"] = {tool.BLOCK_ALL_SENTINEL: tool.BLOCK_ALL_SENTINEL}
                    def create_guard(old=old):
                        _guard(api, plan, authority_guard)
                        if any(row["name"] == old["name"] for row in _list(api)):
                            raise SmartSyncError("smart_rollback_create_already_committed_or_changed")
                    with tool._guarded_admin_write(create_guard):
                        response = tool._unwrap_one(api.batch_accounts([wire]))
                    results = response.get("results") if isinstance(response, dict) else None
                    if not isinstance(results, list) or len(results) != 1 or results[0].get("success") is not True:
                        raise SmartSyncError("smart_rollback_removed_create_unverified")
                    aid = results[0].get("id")
                    if type(aid) is not int or aid <= 0 or results[0].get("name") != old["name"]:
                        raise SmartSyncError("smart_rollback_removed_create_identity_changed")
                    # Re-enter the same signed inverse with a known orphan; the
                    # branch above applies every scalar/state through row guards.
                    return dict(receipt, phase="continue_inverse")
                receipt["rollback_actions"].append({"operation": "inverse", "index": index})
                _save(receipt)
            final = fast_snapshot(api, plan["config"])
            recreated = {row["old_id"]: row["id"] for row in receipt.get("recreated_accounts") or []}
            expected_ids = {recreated.get(row["id"], row["id"]) for row in original["accounts"]}
            if _ids(final) != expected_ids:
                raise SmartSyncError("smart_rollback_final_account_ids_changed")
            actual_by_id = {row["id"]: row for row in final}
            for before in original["accounts"]:
                aid = recreated.get(before["id"], before["id"])
                if _sha(_snapshot_projection(actual_by_id[aid], plan["config"])) != _sha(_snapshot_projection(before, plan["config"])):
                    raise SmartSyncError("smart_rollback_final_original_parameters_changed")
            existing_groups = {row["id"] for row in original["groups"]}
            groups = [row for row in tool._replacement_group_snapshots(api) if row["id"] in existing_groups]
            if group_business_digest(groups, plan["config"]) != group_business_digest(original["groups"], plan["config"]):
                raise SmartSyncError("smart_rollback_original_group_business_changed")
            receipt.update(phase="rolled_back", configuration_verified=False,
                           rollback_limits="Deleted rows were recreated with new IDs; unchanged rows retained their IDs.")
            _save(receipt)
            return receipt
        except Exception as error:
            receipt["phase"] = "rollback_interrupted"
            receipt["failures"].append({"error_class": type(error).__name__, "reason": str(error) if isinstance(error, SmartSyncError) else "smart_rollback_unverified"})
            _save(receipt)
            return receipt


def rollback(api, plan, journal_path, preview=False, authority_guard=None):
    while True:
        result = _rollback_once(api, plan, journal_path, preview=preview, authority_guard=authority_guard)
        if result.get("phase") != "continue_inverse":
            return result
