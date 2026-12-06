"""Source-bound, update-only completion of a protected native web import.

This module never creates/deletes accounts and never invokes a provider. Native
JSON is a staging projection; its missing state/groups/capacity are restored
only after an all-account preflight and a durable private backup.
"""
import copy
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import tempfile
import time
import traceback

import admin_io
import native_export
import runtime_fidelity
import tool


class NativeCalibrationError(ValueError):
    pass


_HOLD_FIELDS = ("error_message", "temp_unschedulable_until", "temp_unschedulable_reason",
                "rate_limit_reset_at", "overload_until", "deleted_at")
_BOOL_EXTRA_FIELDS = ("upstream_billing_probe_enabled", "upstream_billing_rate_sync_enabled")


def _expiry(value):
    if value is None:
        return 0
    if type(value) is int:
        return value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return int(parsed.timestamp())
        except (ValueError, OverflowError):
            pass
    raise NativeCalibrationError("native_expiry_readback_invalid")


def _value(account, field):
    if field == "expires_at":
        return _expiry(account.get(field))
    if field == "credentials":
        return account.get("_cpa2sub2api_raw_credentials", account.get(field))
    if field == "group_ids":
        direct = account.get("group_ids") if "group_ids" in account else None
        groups = account.get("groups") if "groups" in account else None
        if "group_ids" in account and (not isinstance(direct, list)
                or any(type(gid) is not int or gid <= 0 for gid in direct) or len(set(direct)) != len(direct)):
            raise NativeCalibrationError("native_group_ids_readback_invalid")
        if "groups" in account:
            if not isinstance(groups, list) or any(not isinstance(group, dict) or type(group.get("id")) is not int
                    or group["id"] <= 0 for group in groups):
                raise NativeCalibrationError("native_groups_readback_invalid")
            expanded = [group["id"] for group in groups]
            if len(set(expanded)) != len(expanded) or direct is not None and sorted(direct) != sorted(expanded):
                raise NativeCalibrationError("native_group_readback_conflict")
            return expanded
        # The native full Account DTO omits the Groups association when empty.
        # Missing nonempty expected groups still fail the equality check below.
        return direct if direct is not None else []
    if field in _BOOL_EXTRA_FIELDS:
        return account.get(field, (account.get("extra") or {}).get(field, False))
    return account.get(field)


def _contains(actual, wanted):
    if not isinstance(actual, dict) or not isinstance(wanted, dict) or any(key not in actual for key in wanted):
        return False
    # JSON proof distinguishes booleans from integer version/flag values;
    # Python dictionary equality alone treats True and 1 as interchangeable.
    return (native_export.canonical_json_sha256({key: actual[key] for key in wanted})
            == native_export.canonical_json_sha256(wanted))


def _matches(account, desired, marker_key, marker_required=True):
    for field, expected in desired.items():
        if field in ("platform", "proxy_key", "confirm_mixed_channel_risk", "skip_default_group_bind"):
            continue
        actual = _value(account, field)
        if field in ("extra", "credentials"):
            if field == "extra" and isinstance(actual, dict):
                actual = dict(actual)
                for flag in _BOOL_EXTRA_FIELDS:
                    if flag in expected:
                        # Creation deletes both managed flags and stores only
                        # an explicitly enabled probe; absence defaults false.
                        observed = _value(account, flag)
                        if type(observed) is not bool or observed is not expected[flag]:
                            return False
                        if flag not in actual and expected[flag] is False:
                            actual[flag] = False
            if not _contains(actual, expected):
                return False
        elif field == "expires_at":
            if actual != _expiry(expected):
                return False
        elif field == "group_ids":
            if not isinstance(actual, list) or sorted(actual) != sorted(expected):
                return False
        elif actual != expected:
            return False
    if not marker_required and marker_key in (account.get("extra") or {}):
        return False
    return True


def _clean_health(account):
    if any(account.get(field) not in (None, "", 0, False) for field in _HOLD_FIELDS):
        raise NativeCalibrationError("native_runtime_or_manual_hold")
    if (account.get("extra") or {}).get("model_rate_limits"):
        raise NativeCalibrationError("native_model_runtime_hold")


def _read_account(api, aid):
    account = tool._unwrap_one(api._call("GET", "/api/v1/admin/accounts/%d" % aid))
    if not isinstance(account, dict) or type(account.get("id")) is not int or account["id"] != aid:
        raise NativeCalibrationError("native_account_identity_changed")
    account = tool._with_source_credentials(api, account)
    if not isinstance(_value(account, "credentials"), dict):
        raise NativeCalibrationError("native_full_credentials_unavailable")
    return account


WRITE_BOUNDARY_REUSE_SECONDS = 2.0


def _inventory_accounts(api, rows):
    """Bind one complete credential export to one complete account listing.

    The per-account reader issues two requests for every account. A whole-batch
    boundary check reads the same two official resources once instead, with the
    same identity binding as the one-ID export.
    """
    payload = tool._unwrap_one(api._role_call("accounts.export", query={"include_proxies": "false"}))
    items = payload.get("accounts") if isinstance(payload, dict) else None
    if (not isinstance(items, list) or payload.get("skipped_shadows", 0)
            or any(not isinstance(item, dict) for item in items)):
        raise NativeCalibrationError("native_full_credentials_unavailable")
    exported = {}
    for item in items:
        if item.get("name") in exported or not isinstance(item.get("credentials"), dict):
            raise NativeCalibrationError("native_full_credentials_unavailable")
        exported[item.get("name")] = item
    result = {}
    for row in rows:
        item = exported.get(row.get("name"))
        if item is None or any(item.get(key) != row.get(key) for key in ("name", "platform", "type", "notes")):
            raise NativeCalibrationError("native_account_identity_changed")
        account = copy.deepcopy(row)
        account["_cpa2sub2api_raw_credentials"] = copy.deepcopy(item["credentials"])
        result[row["id"]] = account
    return result


def _source_matches(account, record, desired, config):
    if (account.get("name") != record.get("name")
            or account.get("platform") != record.get("platform")
            or account.get("type") != record.get("type")
            or tool.account_source_scope(account, config) != record.get("_source_scope", "default")
            or not tool._strong_source_binding(account, record, config)):
        raise NativeCalibrationError("native_source_ownership_mismatch")
    raw = _value(account, "credentials")
    expected = desired.get("credentials") or {}
    import dynamic_source_contract as dynamic
    try:
        fields = dynamic.credential_field_roles(config.get("dynamic_contract"), account.get("platform"), account.get("type"))
    except dynamic.ContractError as error:
        raise NativeCalibrationError("native_credential_roles_unverified") from error
    if (raw.get(fields["api_key"]) != expected.get(fields["api_key"])
            or raw.get(fields["base_url"], "") != expected.get(fields["base_url"], "")
            or expected.get(fields["api_key"]) != record.get("api_key")
            or expected.get(fields["base_url"], "") != record.get("base_url", "")):
        raise NativeCalibrationError("native_full_source_credential_mismatch")


def _smart_partition(bundle, authorization):
    expected = {item["name"] for item in bundle["calibration_accounts"]}
    kept = authorization.get("kept_accounts")
    delta = authorization.get("delta_names")
    foreign = authorization.get("foreign_accounts")
    if (not isinstance(kept, list) or not isinstance(delta, list) or not isinstance(foreign, list)
            or any(not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0
                   or not isinstance(row.get("name"), str) or not row["name"] for row in kept + foreign)
            or any(not isinstance(name, str) or not name for name in delta)):
        raise NativeCalibrationError("native_smart_partition_invalid")
    kept_names, kept_ids = {row["name"] for row in kept}, {row["id"] for row in kept}
    foreign_names, foreign_ids = {row["name"] for row in foreign}, {row["id"] for row in foreign}
    if (len(kept_names) != len(kept) or len(kept_ids) != len(kept)
            or len(foreign_ids) != len(foreign)
            or len(set(delta)) != len(delta) or kept_names & set(delta)
            or kept_names | set(delta) != expected or foreign_names & expected or foreign_ids & kept_ids
            or set(authorization.get("desired_names") or []) != expected):
        raise NativeCalibrationError("native_smart_partition_changed")
    return kept_names, set(delta), kept_ids, foreign_ids


def _smart_exact_match(account, desired, marker_key, marker_required=True):
    for flag in _BOOL_EXTRA_FIELDS:
        if flag in desired or flag in (desired.get("extra") or {}):
            actual, expected = _value(account, flag), _value(desired, flag)
            if type(actual) is not bool or type(expected) is not bool or actual is not expected:
                return False
    current, wanted = copy.deepcopy(account), copy.deepcopy(desired)
    current["extra"] = tool._billing_extra_comparison(current.get("extra"))
    wanted["extra"] = tool._billing_extra_comparison(wanted.get("extra"))
    if not _matches(current, wanted, marker_key, marker_required):
        return False
    for field in ("credentials", "extra"):
        actual = _value(current, field)
        expected = wanted.get(field)
        if native_export.canonical_json_sha256(actual) != native_export.canonical_json_sha256(expected):
            return False
    return True


def _finalize_response(record, account, config, *, response_groups=None, verify_stored=False):
    try:
        return tool.finalize_response_account(record, account, config, response_groups=response_groups,
                                              require_complete=True, verify_stored=verify_stored)
    except ValueError as error:
        raise NativeCalibrationError(str(error)) from None


def _verify_response_checkpoint(api, entry, account, expected, config, group_cache=None):
    if "response_groups" not in entry:
        # The protected web projection has no group association yet. Its
        # pending proof is covered by the exact staging/ownership checks.
        return
    groups = {}
    for gid in entry["response_groups"]:
        group = group_cache.get(gid) if group_cache is not None else None
        if group is None:
            group = tool._unwrap_one(api.get_group(gid))
            if not isinstance(group, dict) or type(group.get("id")) is not int or group["id"] != gid:
                raise NativeCalibrationError("native_response_group_identity_changed")
            if group_cache is not None:
                group_cache[gid] = copy.deepcopy(group)
        groups[gid] = copy.deepcopy(group)
    if expected.get("group_ids"):
        candidate = copy.deepcopy(account)
        candidate["group_ids"] = _value(account, "group_ids")
    else:
        # Validate the already signed complete destination before the first
        # protective pause or binding write; never restamp staged readback.
        candidate = copy.deepcopy(entry["response_desired"])
    try:
        selected = tool.response_groups_for_account(candidate, config, groups)
    except ValueError as error:
        raise NativeCalibrationError(str(error)) from None
    _finalize_response(entry["record"], candidate, config, response_groups=selected, verify_stored=True)


def calibrate_native(api, bundle, output_dir, preview=False, *, acknowledge_paused_ids=(),
                     source_path=None, authority_guard=None, smart_receipt_path=None, empty_receipt_path=None):
    return _calibrate_native(api, bundle, output_dir, preview,
        acknowledge_paused_ids=acknowledge_paused_ids, source_path=source_path,
        authority_guard=authority_guard, smart_receipt_path=smart_receipt_path,
        empty_receipt_path=empty_receipt_path,
        bundle_validator=native_export.validate_calibration_payload,
        plan_validator=runtime_fidelity.require_equivalent_plan)


def _calibrate_native(api, bundle, output_dir, preview=False, *, acknowledge_paused_ids=(),
                      source_path=None, authority_guard=None, smart_receipt_path=None, empty_receipt_path=None,
                      bundle_validator, plan_validator, proxy_context_factory=None,
                      authority_interval=0.0, inventory_guard=False):
    """Calibrate verified existing IDs; return a truthful private receipt.

    ``authority_interval`` (seconds, default 0 = every boundary) lets a caller
    whose source/bundle checks are expensive repeat the complete authority
    check at most once per interval between whole-batch boundaries. The target
    origin and the calibration budget are still checked at every boundary and
    every whole-batch boundary forces the complete check. ``inventory_guard``
    verifies a whole-batch boundary from one listing and one credential export
    instead of two requests per account.

    The caller refreshes/asserts the current native target contract. An optional
    authority_guard repeats that assertion at every existing write boundary.
    Paused clean staging IDs need individual, explicit acknowledgement because
    expiration cron and a manual schedulable=False have identical DTO state.
    """
    receipt = {"format": "native-web-calibration-receipt/1", "phase": "blocked", "account_created": 0,
               "account_deleted": 0, "prepared_ids": [], "released_ids": [], "paused_staging_ids": [],
               "unverified_write_ids": [], "errors": [], "requires_post_import_calibration": True}
    private_run = None
    entries = []
    active_write = None
    try:
        frozen = bundle_validator(bundle)
        try:
            plan_validator(frozen["plan"], frozen["cpa_config_snapshot"])
        except runtime_fidelity.RuntimeFidelityError as error:
            if str(error) != "runtime_fidelity_request_behavior_not_equivalent":
                raise
            # A report-only plan is an expected refusal before any artifacts.
            receipt["errors"].append(str(error))
            return receipt
        bundle_digest = native_export.canonical_json_sha256(bundle)
        marker_key, marker = frozen["marker_key"], frozen["marker"]
        receipt.update(generation_id=frozen["generation_id"], source_sha256=frozen["source_sha256"])
        smart = None
        authorization = None
        proxy_prepared = None
        proxy_source_ids = {}
        kept_names, delta_names, kept_ids, foreign_ids = set(), set(), set(), set()
        if smart_receipt_path is not None and empty_receipt_path is not None:
            raise NativeCalibrationError("native_preparation_modes_conflict")
        if smart_receipt_path is not None:
            import smart_sync as smart
            authorization = smart.validate_native_receipt(smart_receipt_path, api, frozen)
            kept_names, delta_names, kept_ids, foreign_ids = _smart_partition(frozen, authorization)
            authorization_sha = native_export.canonical_json_sha256(authorization)
            receipt.update(smart_receipt_sha256=authorization_sha, kept_ids=sorted(kept_ids),
                           delta_names=sorted(delta_names), full_account_count=len(frozen["calibration_accounts"]))
        elif empty_receipt_path is not None:
            import native_prepare
            authorization = native_prepare.validate_empty_target_receipt(empty_receipt_path, api, frozen)
            authorization_sha = native_export.canonical_json_sha256(authorization)
        acknowledged = set(acknowledge_paused_ids)
        if any(type(aid) is not int or aid <= 0 for aid in acknowledged):
            raise NativeCalibrationError("native_pause_acknowledgement_invalid")
        original_base = getattr(api, "base", None)
        settings = getattr(api, "s", {}) or {}
        path = source_path or settings.get("config_path") or (frozen["plan"].get("config") or {}).get("config_path")
        if not path:
            raise NativeCalibrationError("native_source_file_unavailable")
        path = Path(path)

        authority_checked = [None]

        def authority(force=False):
            if getattr(api, "base", None) != original_base:
                raise NativeCalibrationError("native_target_authority_changed")
            if (not force and authority_interval > 0 and authority_checked[0] is not None
                    and time.monotonic() - authority_checked[0] < authority_interval):
                calibration = getattr(api, "_admin_calibration", None)
                if calibration is not None:
                    calibration.check()
                return
            if native_export.canonical_json_sha256(bundle) != bundle_digest:
                raise NativeCalibrationError("native_bundle_changed")
            try:
                source_text = path.read_bytes().decode("utf-8-sig")
            except OSError:
                raise NativeCalibrationError("native_source_file_unavailable") from None
            if hashlib.sha256(source_text.encode("utf8")).hexdigest() != frozen["source_sha256"]:
                raise NativeCalibrationError("native_source_file_changed")
            plan_validator(frozen["plan"], source_text)
            if authority_guard is not None:
                authority_guard()
            if smart is not None:
                latest = smart.validate_native_receipt(smart_receipt_path, api, frozen)
                if native_export.canonical_json_sha256(latest) != authorization_sha:
                    raise NativeCalibrationError("native_smart_receipt_changed")
            elif empty_receipt_path is not None:
                latest = native_prepare.validate_empty_target_receipt(empty_receipt_path, api, frozen)
                if native_export.canonical_json_sha256(latest) != authorization_sha:
                    raise NativeCalibrationError("native_empty_receipt_changed")
            if proxy_prepared is not None:
                import proxy_contract
                current = proxy_contract.prepare(frozen["plan"],
                    proxy_contract.read_snapshot(api, proxy_prepared["contract"]), proxy_prepared["contract"])
                proxy_contract.calibration_bindings(frozen, current, proxy_source_ids)
            calibration = getattr(api, "_admin_calibration", None)
            if calibration is not None:
                calibration.check()
            authority_checked[0] = time.monotonic()

        authority()
        all_accounts, error = tool._fetch_all_accounts(api, require_total=True)
        if error:
            raise NativeCalibrationError("native_complete_account_list_unavailable")
        if smart is not None:
            verified = smart.verify_kept(api, frozen, authorization, current_rows=all_accounts)
            all_accounts = verified["accounts"]
        ids, names = [row.get("id") for row in all_accounts], [row.get("name") for row in all_accounts]
        if (any(type(aid) is not int or aid <= 0 for aid in ids) or len(set(ids)) != len(ids)
                or any(not isinstance(name, str) or not name for name in names)
                or (smart is None and len(set(names)) != len(names))):
            raise NativeCalibrationError("native_target_account_set_ambiguous")
        by_name = {}
        for row in all_accounts:
            if smart is not None and row["id"] in foreign_ids:
                continue
            if row["name"] in by_name:
                raise NativeCalibrationError("native_target_account_set_ambiguous")
            by_name[row["name"]] = row
        records = {record["name"]: record for record in frozen["plan"]["accounts_raw"]}
        if smart is not None:
            if ({row["name"] for row in all_accounts if row["id"] not in foreign_ids} != set(records)
                    or {row["id"] for row in all_accounts if row["name"] not in records} != foreign_ids):
                raise NativeCalibrationError("native_smart_full_source_set_changed")
        for row in all_accounts:
            other_marker = (row.get("extra") or {}).get(marker_key)
            if (isinstance(other_marker, dict) and other_marker.get("generation_id") == frozen["generation_id"]
                    and row["name"] not in records):
                raise NativeCalibrationError("native_import_generation_account_set_changed")
        target_inventory = {row["id"]: row["name"] for row in all_accounts}
        staged = (_inventory_accounts(api, [row for row in all_accounts if row["name"] in records])
                  if inventory_guard and smart is None else None)
        proxy_ids = {}
        if frozen["local_payload"]["proxies"] and proxy_context_factory is None:
            if authorization is None:
                raise NativeCalibrationError("native_proxy_preparation_receipt_required")
            import proxy_contract
            import smart_sync
            proxy_prepared, observed_proxy_ids = smart_sync._proxy_context(api, frozen["plan"])
            proxy_source_ids = authorization.get("proxy_ids") or {}
            if proxy_prepared is None or observed_proxy_ids != proxy_source_ids:
                raise NativeCalibrationError("native_proxy_preparation_binding_changed")
            proxy_ids = proxy_contract.calibration_bindings(frozen, proxy_prepared, proxy_source_ids)
        group_snapshots = tool._replacement_group_snapshots(api)
        group_names = [row.get("name") for row in group_snapshots]
        if len(set(group_names)) != len(group_names):
            raise NativeCalibrationError("native_target_group_names_ambiguous")
        groups_by_name = {row["name"]: row for row in group_snapshots}
        for payload in frozen["plan"]["groups"].values():
            expected_name = tool._group_payload_value(payload, "Name", settings)
            expected_platform = tool._group_payload_value(payload, "Platform", settings)
            if not isinstance(expected_name, str) or not isinstance(expected_platform, str):
                raise NativeCalibrationError("native_group_payload_invalid")
            old_group = groups_by_name.get(expected_name)
            if old_group is not None and old_group.get("platform") != expected_platform:
                raise NativeCalibrationError("native_group_platform_mismatch")
            if old_group is None and hasattr(api, "_validate_group_write"):
                api._validate_group_write(payload, "create")
        for item, projection in zip(frozen["calibration_accounts"], frozen["native_data"]["accounts"]):
            name = item["name"]
            if name not in by_name:
                raise NativeCalibrationError("native_expected_account_missing")
            if smart is not None and name in kept_names:
                if by_name[name]["id"] not in kept_ids or marker_key in (by_name[name].get("extra") or {}):
                    raise NativeCalibrationError("native_smart_kept_identity_changed")
                continue
            if staged is not None:
                current = staged[by_name[name]["id"]]
            else:
                current = copy.deepcopy(by_name[name]) if smart is not None else _read_account(api, by_name[name]["id"])
            record = records[name]
            _source_matches(current, record, item["release_dto"], frozen["plan"]["config"])
            _clean_health(current)
            if current.get("status") != "active" or type(current.get("schedulable")) is not bool:
                raise NativeCalibrationError("native_manual_state_changed")
            if (native_export.canonical_json_sha256((current.get("extra") or {}).get(marker_key))
                    != native_export.canonical_json_sha256(marker)):
                raise NativeCalibrationError("native_staging_marker_changed")
            wanted = copy.deepcopy(projection)
            wanted.pop("proxy_key", None)
            wanted["proxy_id"] = None
            wanted["group_ids"] = []
            matcher = _smart_exact_match if smart is not None else _matches
            if not matcher(current, wanted, marker_key):
                raise NativeCalibrationError("native_import_projection_changed")
            if (current["schedulable"] is False and item["release_dto"]["status"] == "active"
                    and item["release_dto"]["schedulable"] is True and current["id"] not in acknowledged):
                receipt["paused_staging_ids"].append(current["id"])
            checkpoint = copy.deepcopy(wanted)
            checkpoint.update(status=current["status"], schedulable=current["schedulable"])
            entries.append({"id": current["id"], "record": record, "item": item,
                            "initial": current, "checkpoint": checkpoint})
        expected_ids = {entry["id"] for entry in entries}
        if acknowledged - expected_ids:
            raise NativeCalibrationError("native_pause_acknowledgement_outside_import")
        if receipt["paused_staging_ids"]:
            raise NativeCalibrationError("native_paused_staging_needs_acknowledgement")
        receipt["account_ids"] = sorted(expected_ids)
        receipt["account_count"] = len(entries)
        if frozen["local_payload"]["proxies"] and proxy_context_factory is not None:
            # Account identity, projection, groups and manual holds must all
            # pass before the supported scope may create a source proxy.
            authority()
            proxy_prepared, proxy_source_ids = proxy_context_factory(frozen, preview)
            import proxy_contract
            proxy_ids = proxy_contract.calibration_bindings(frozen, proxy_prepared, proxy_source_ids)
        if preview:
            receipt["phase"] = "preview"
            return receipt
        if smart is not None and not entries:
            authority()
            smart.verify_kept(api, frozen, authorization)
            receipt.update(phase="complete", requires_post_import_calibration=False, no_upload_needed=True)
            return receipt
        authority()
        root = admin_io.private_directory(os.path.join(os.path.abspath(output_dir), ".native-calibration-private"))
        private_run = admin_io.private_directory(tempfile.mkdtemp(prefix="run-", dir=root))
        receipt["receipt_path"] = os.path.join(private_run, "receipt.json")
        receipt["backup_path"] = os.path.join(private_run, "before.json")
        admin_io.durable_json(receipt["backup_path"], {"format": "native-web-calibration-backup/1",
            "generation_id": frozen["generation_id"], "source_sha256": frozen["source_sha256"],
            "target_identity_sha256": hashlib.sha256(str(original_base).encode()).hexdigest(),
            "accounts": [copy.deepcopy(entry["initial"]) for entry in entries],
            "target_account_inventory": copy.deepcopy(all_accounts), "groups": group_snapshots})

        def save():
            admin_io.durable_json(receipt["receipt_path"], receipt)

        recent_groups = {"at": None, "groups": {}}

        def guarded(entry, expected=None, current=None, group_cache=None):
            if current is None:
                authority()
                current = _read_account(api, entry["id"])
                if inventory_guard and authority_interval > 0:
                    # Response-group snapshots are re-read at every whole-batch
                    # boundary and at most once per interval in between.
                    now = time.monotonic()
                    if recent_groups["at"] is None or now - recent_groups["at"] >= authority_interval:
                        recent_groups.update(at=now, groups={})
                    group_cache = recent_groups["groups"]
            _source_matches(current, entry["record"], entry["item"]["release_dto"], frozen["plan"]["config"])
            _clean_health(current)
            expected = entry["checkpoint"] if expected is None else expected
            matcher = _smart_exact_match if smart is not None else _matches
            if matcher(current, expected, marker_key, marker_required=marker_key in expected.get("extra", {})):
                _verify_response_checkpoint(api, entry, current, expected, frozen["plan"]["config"], group_cache)
                return current
            raise NativeCalibrationError("native_state_changed_at_write_boundary")

        def write(entry, patch, bulk=False):
            nonlocal active_write
            after = copy.deepcopy(entry["checkpoint"])
            after.update(copy.deepcopy(patch))
            if "proxy_id" in after and after["proxy_id"] == 0:
                after["proxy_id"] = None
            verified_at = [None]

            def guard():
                # Every retry needs the unchanged pre-write checkpoint. A
                # response lost after commit is uncertain, not authority to
                # reinterpret a manual pause as our anticipated post-state.
                # The transport consults this guard at each of its layers for
                # one send; in inventory mode those consecutive consultations
                # reuse a checkpoint read within the last two seconds. A retry
                # after any wait reads it again.
                if (inventory_guard and verified_at[0] is not None
                        and time.monotonic() - verified_at[0] < WRITE_BOUNDARY_REUSE_SECONDS):
                    return
                guarded(entry)
                verified_at[0] = time.monotonic()
            receipt["unverified_write_ids"] = [entry["id"]]
            active_write = entry["id"]
            save()
            with tool._guarded_admin_write(guard):
                if bulk:
                    api.bulk_update_accounts([entry["id"]], patch)
                else:
                    api.update_account(entry["id"], patch)
            current = guarded(entry, after)
            matcher = _smart_exact_match if smart is not None else _matches
            if not matcher(current, after, marker_key, marker_required=marker_key in after.get("extra", {})):
                raise NativeCalibrationError("native_write_readback_mismatch")
            entry["checkpoint"] = after
            active_write = None
            receipt["unverified_write_ids"] = []
            save()

        def all_guard():
            current_rows, error = tool._fetch_all_accounts(api, require_total=True,
                                                           propagate_rate_limit=inventory_guard)
            if (error or len(current_rows) != len(target_inventory)
                    or {row.get("id"): row.get("name") for row in current_rows} != target_inventory):
                raise NativeCalibrationError("native_target_inventory_changed")
            if smart is not None:
                smart.verify_kept(api, frozen, authorization, current_rows=current_rows)
            if not inventory_guard:
                for entry in entries:
                    guarded(entry)
                return
            authority(force=True)
            wanted = {entry["id"] for entry in entries}
            observed = _inventory_accounts(api, [row for row in current_rows if row.get("id") in wanted])
            group_cache = {}
            for entry in entries:
                if entry["id"] not in observed:
                    raise NativeCalibrationError("native_expected_account_missing")
                guarded(entry, current=observed[entry["id"]], group_cache=group_cache)

        receipt["phase"] = "prepare"
        save()
        started = getattr(authority_guard, "writes_started", None)
        if callable(started):
            started()
        with tool._admin_calibration_scope(api, settings, "原生导入校准", len(entries)) as calibration:
            with tool._guarded_admin_write(all_guard):
                group_map = tool._replacement_ensure_groups(api, frozen["plan"]["groups"])
            observed_groups = tool._replacement_group_snapshots(api)
            for entry in entries:
                current = guarded(entry)
                desired = copy.deepcopy(entry["item"]["prepare_dto"])
                desired["group_ids"] = [group_map[entry["item"]["group_ref"]]]
                desired["proxy_id"] = proxy_ids.get(desired.pop("proxy_key", None))
                desired["extra"] = dict(copy.deepcopy(current.get("extra") or {}), **desired["extra"])
                desired["credentials"] = dict(copy.deepcopy(_value(current, "credentials")), **desired["credentials"])
                try:
                    response_groups = tool.response_groups_for_account(desired, frozen["plan"]["config"], observed_groups)
                except ValueError as error:
                    raise NativeCalibrationError(str(error)) from None
                _finalize_response(entry["record"], desired, frozen["plan"]["config"], response_groups=response_groups)
                entry["response_groups"] = response_groups or {}
                entry["response_desired"] = copy.deepcopy(desired)
                desired.pop("platform", None)
                desired.pop("skip_default_group_bind", None)  # Create-only; groups are explicit here.
                desired.pop("schedulable", None)
                entry["prepare_desired"] = desired
            # Every destination proof must be complete before the first
            # account write, including records later in the batch.
            all_guard()
            for index, entry in enumerate(entries, 1):
                calibration.item(index, len(entries), entry["id"])
                desired = entry["prepare_desired"]
                # Explicitly own the preparation pause before touching groups or
                # capacity. Its checkpoint distinguishes our pause from the
                # unacknowledged pre-import manual/cron ambiguity.
                write(entry, {"status": entry["item"]["prepare_dto"]["status"], "schedulable": False}, bulk=True)
                write(entry, desired)
                receipt["prepared_ids"].append(entry["id"])
                save()
            # No account loses protection until every prepared DTO is read back.
            all_guard()
            receipt["phase"] = "release"
            save()
            calibration.phase("原生导入解除保护", len(entries))
            for index, entry in enumerate(entries, 1):
                calibration.item(index, len(entries), entry["id"])
                final = entry["item"]["release_dto"]
                # The target pauses expired auto-pause accounts on its own
                # timer. Enabling scheduling while the staging expiry is still
                # set races with that timer, so clear the expiry first: the
                # account stays unschedulable under our own preparation pause
                # until its source state is restored, and the staging marker
                # is removed last.
                write(entry, {"expires_at": final["expires_at"], "auto_pause_on_expired": final["auto_pause_on_expired"],
                              "status": final["status"]})
                write(entry, {"status": final["status"], "schedulable": final["schedulable"]}, bulk=True)
                current = guarded(entry)
                extra = copy.deepcopy(current.get("extra") or {})
                extra.pop(marker_key, None)
                write(entry, {"status": final["status"], "extra": extra})
                receipt["released_ids"].append(entry["id"])
                save()
            all_guard()
            receipt.update(phase="complete", requires_post_import_calibration=False)
            save()
            return receipt
    except Exception as error:
        # Management/source failures can include private origins or key fields.
        # Retain the actual traceback locally instead of discarding its cause.
        try:
            debug_root = admin_io.private_directory(os.path.join(os.path.abspath(output_dir), ".native-calibration-private"))
            debug_path = os.path.join(debug_root, "blocked-trace.private.json")
            admin_io.durable_json(debug_path, {"error_type": type(error).__name__,
                "reason": str(error), "traceback": traceback.format_exc(),
                "phase": receipt["phase"], "active_write_id": active_write})
            receipt["private_error_trace"] = debug_path
        except OSError:
            receipt["error_trace_persistence_failed"] = True
        receipt["phase"] = {"release": "release_failed", "prepare": "prepare_failed",
                            "complete": "receipt_failed"}.get(receipt["phase"], "blocked")
        reason = str(error) if isinstance(error, (NativeCalibrationError, native_export.NativeExportError,
                                                runtime_fidelity.RuntimeFidelityError)) else (
            tool._calibration_failure_reason(error, "native_calibration_result_unverified"))
        receipt["errors"].append(reason)
        if active_write is not None:
            receipt["unverified_write_ids"] = [active_write]
        if private_run is not None:
            try:
                admin_io.durable_json(receipt["receipt_path"], receipt)
            except OSError:
                receipt["errors"].append("native_receipt_persistence_failed")
        return receipt
