"""Second and later runs: bring an existing target in line with config.yaml.

The web import of Sub2API only ever creates accounts, so repeating
"export -> upload -> calibrate" on a target that already holds an earlier
batch leaves duplicates, never updates changed parameters and never removes
upstreams deleted from config.yaml. This command closes that gap inside the
explicit supported scope, using only official admin routes resolved from the
current online source:

  * account still in config.yaml  -> updated in place (same ID, usage kept)
  * account no longer in config   -> deleted (only accounts carrying this
                                     tool's signed ownership marker)
  * new in config.yaml            -> created directly in its final state
  * anything else in the target   -> never touched, listed in the report

Runtime holds (rate limits, cool-downs, error state) are preserved. A backup
of every target account is written before the first write. It sends no model
requests. ``--preview`` is read-only; writes need ``--yes``.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys
import time
import traceback
from unittest.mock import patch

import admin_io
import dynamic_source_contract as dynamic
import native_calibration
import native_export
from native_supported_calibration import (SupportedAuthority, bundle_sub2api_ref,
                                          supported_currency_check, validate_bundle)
from native_supported_export import CurrentSchemaScope, acquire_current_schema_scope, source_refs
import tool

BOOL_EXTRA = ("upstream_billing_probe_enabled", "upstream_billing_rate_sync_enabled")
HOLD_FIELDS = ("rate_limited_at", "rate_limit_reset_at", "overload_until",
               "temp_unschedulable_until", "error_message")
OWNED_PREFIX = "cpa2sub2api_"
WRITE_PAUSE_SECONDS = 1.1          # the target allows 60 admin-key writes a minute
RATE_LIMIT_RETRIES = 8


class SyncError(ValueError):
    pass


def _digest(value):
    return native_export.canonical_json_sha256(value)


def _final(item, marker_key):
    """The account as config.yaml wants it once staging is over."""
    final = copy.deepcopy(item["release_dto"])
    final["extra"] = {k: v for k, v in (final.get("extra") or {}).items() if k != marker_key}
    return final


def owned_extra_keys(bundle):
    """Every extra key this converter can write for a platform in this batch.

    A key in this set that a given account no longer wants is stale converter
    output and is removed; any other key in the target is the target's own
    (runtime state, operator settings) and is kept.
    """
    keys = {}
    for item in bundle["calibration_accounts"]:
        platform = item["release_dto"]["platform"]
        keys.setdefault(platform, set()).update(item["release_dto"].get("extra") or {})
        keys[platform].update((item.get("prepare_dto") or {}).get("extra") or {})
    return keys


def merged_extra(current, wanted, owned):
    result = {k: copy.deepcopy(v) for k, v in (current or {}).items()
              if k not in owned and not k.startswith(OWNED_PREFIX)}
    result.update(copy.deepcopy(wanted))
    return result


def _group_ids(account):
    return sorted(native_calibration._value(account, "group_ids"))


def differences(account, final, group_id, owned):
    """Names of config-determined fields where the target differs."""
    changed = []
    for field in ("notes", "priority", "concurrency"):
        if account.get(field) != final.get(field) and not (
                field == "notes" and not account.get(field) and not final.get(field)):
            changed.append(field)
    if _digest(native_calibration._value(account, "credentials")) != _digest(final["credentials"]):
        changed.append("credentials")
    extra = dict(account.get("extra") or {})
    for flag in BOOL_EXTRA:
        extra.setdefault(flag, bool(account.get(flag, False)))
    wanted = dict(final["extra"])
    if _digest(merged_extra(extra, wanted, owned)) != _digest(extra):
        changed.append("extra")
    if _group_ids(account) != [group_id]:
        changed.append("groups")
    if native_calibration._expiry(account.get("expires_at")) != 0:
        changed.append("expires_at")
    if bool(account.get("auto_pause_on_expired")) is not bool(final.get("auto_pause_on_expired")):
        changed.append("auto_pause_on_expired")
    if account.get("proxy_id") not in (None, 0) and final.get("proxy_id") in (None, 0):
        changed.append("proxy")
    return changed


def state_action(account, final):
    """What to do with status/schedulable; runtime holds are never cleared."""
    previous = (account.get("extra") or {}).get("cpa2sub2api_source_disabled") is True
    if final["status"] == "inactive":
        if account.get("status") != "inactive" or account.get("schedulable") is not False:
            return "disable"
        return None
    if account.get("status") == "error":
        return "kept_error"                      # the target disabled it; operator decides
    if account.get("status") == "active" and account.get("schedulable") is True:
        return None
    if previous or native_calibration._expiry(account.get("expires_at")) != 0:
        return "enable"                          # we (or staging) paused it earlier
    return "kept_manual_pause"


def classify(bundle, accounts, config, adopt_unmarked=False):
    """Split the target into update / same / delete / create / foreign."""
    scope = tool._source_scope(config)
    marker_key = bundle["marker_key"]
    wanted = {item["name"]: item for item in bundle["calibration_accounts"]}
    owned_keys = owned_extra_keys(bundle)
    by_identity = {}
    for item in wanted.values():
        final = item["release_dto"]
        by_identity[(final["platform"], final["credentials"].get("base_url", ""),
                     final["credentials"].get("api_key"))] = item["name"]
    result = {"same": [], "update": [], "delete": [], "create": [], "foreign": [], "adopt": []}
    seen = {}
    for account in accounts:
        try:
            owner = tool.account_source_scope(account, config)
        except ValueError:
            raise SyncError("sync_target_ownership_marker_invalid")
        name = account.get("name")
        if owner == scope:
            if name in seen:
                raise SyncError("sync_target_has_duplicate_managed_names")
            if name in wanted:
                seen[name] = account
            else:
                result["delete"].append({"id": account["id"], "name": name})
            continue
        if name in wanted and not adopt_unmarked:
            raise SyncError("sync_unmanaged_account_uses_a_source_name")
        raw = native_calibration._value(account, "credentials") or {}
        target = by_identity.get((account.get("platform"), raw.get("base_url", ""), raw.get("api_key")))
        if adopt_unmarked and owner is None and target and target not in seen and account.get("parent_account_id") is None:
            seen[target] = account
            result["adopt"].append({"id": account["id"], "name": name, "becomes": target})
            continue
        result["foreign"].append({"id": account["id"], "name": name, "platform": account.get("platform"),
                                  "matches_source_credentials": bool(target)})
    for name, item in wanted.items():
        final = _final(item, marker_key)
        account = seen.get(name)
        if account is None:
            result["create"].append({"name": name, "group_ref": item["group_ref"], "final": final})
            continue
        entry = {"id": account["id"], "name": name, "group_ref": item["group_ref"], "final": final,
                 "account": account, "owned_keys": owned_keys.get(final["platform"], set()),
                 "rename": account.get("name") != name, "state": state_action(account, final)}
        if account.get("platform") != final["platform"] or account.get("type") != final["type"]:
            raise SyncError("sync_managed_account_platform_changed")
        result["_pending"] = result.get("_pending", []) + [entry]
    return result


def _retry(call):
    for attempt in range(RATE_LIMIT_RETRIES):
        try:
            return call()
        except tool.ApiError as error:
            if getattr(error, "status", None) != 429 or attempt == RATE_LIMIT_RETRIES - 1:
                raise
            time.sleep(10.0)


def _snapshot(api):
    rows, error = tool._fetch_all_accounts(api, require_total=True, propagate_rate_limit=True)
    if error:
        raise SyncError("sync_target_listing_incomplete")
    if len({row.get("id") for row in rows}) != len(rows):
        raise SyncError("sync_target_listing_inconsistent")
    full = native_calibration._inventory_accounts(api, rows)
    return [full[row["id"]] for row in rows]


def _summary(changes, group_ids):
    return {
        "unchanged": len(changes["same"]), "update": len(changes["update"]),
        "create": len(changes["create"]), "delete": len(changes["delete"]),
        "adopt_unmarked": len(changes["adopt"]), "untouched_foreign": len(changes["foreign"]),
        "missing_groups": sorted(ref for ref, gid in group_ids.items() if gid is None),
        "update_fields": _count(field for entry in changes["update"] for field in entry["fields"]),
        "state_changes": _count(entry["state"] for entry in changes["update"] + changes["same"] if entry["state"]),
    }


def _count(values):
    result = {}
    for value in values:
        result[value] = result.get(value, 0) + 1
    return result


def _resolve(changes, group_ids):
    """Finish classification once group IDs are known."""
    changes["update"], changes["same"] = [], []
    for entry in changes.pop("_pending", []):
        gid = group_ids.get(entry["group_ref"])
        entry["fields"] = differences(entry["account"], entry["final"], gid, entry["owned_keys"])
        if entry["rename"]:
            entry["fields"].append("name")
        actionable = entry["state"] in ("disable", "enable")
        (changes["update"] if entry["fields"] or actionable else changes["same"]).append(entry)
    return changes


def _groups(api, bundle, create):
    desired = bundle["plan"]["groups"]
    if create:
        return dict(tool._replacement_ensure_groups(api, desired))
    by_name = {row.get("name"): row for row in tool._replacement_group_snapshots(api)}
    result = {}
    for ref, payload in desired.items():
        old = by_name.get(tool._group_payload_value(payload, "Name", getattr(api, "s", None)))
        result[ref] = old["id"] if old else None
    return result


def _update_patch(entry, gid):
    final, account = entry["final"], entry["account"]
    current_extra = dict(account.get("extra") or {})
    patch_body = {
        "name": final["name"], "notes": final.get("notes") or "",
        "credentials": copy.deepcopy(final["credentials"]),
        "extra": merged_extra(current_extra, final["extra"], entry["owned_keys"]),
        "priority": final["priority"], "concurrency": final["concurrency"],
        "group_ids": [gid], "expires_at": 0,
        "auto_pause_on_expired": bool(final.get("auto_pause_on_expired")),
        "confirm_mixed_channel_risk": True,
    }
    for flag in BOOL_EXTRA:
        if flag in final:
            patch_body[flag] = final[flag]
    if final.get("proxy_id") in (None, 0) and account.get("proxy_id") not in (None, 0):
        patch_body["proxy_id"] = None
    return patch_body


def _create_payload(final, gid):
    payload = {k: copy.deepcopy(v) for k, v in final.items()
               if k not in ("status", "schedulable", "expires_at", "proxy_id")}
    payload["group_ids"] = [gid]
    payload["confirm_mixed_channel_risk"] = True
    return payload


def sync_supported(api, bundle, scope, source_path, output, *, preview=False,
                   adopt_unmarked=False, delete_ids=()):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    receipt = {"format": "native-supported-sync-receipt/1", "phase": "blocked", "provider_requests": 0,
               "updated_ids": [], "created_names": [], "deleted_ids": [], "errors": [],
               "kept_error_ids": [], "kept_manual_pause_ids": []}
    receipt_path = str(output / "native-supported-sync-receipt.json")
    scope.bind_source_report(bundle["plan"]["config"]["dynamic_contract"])
    with scope.compilation():
        frozen = validate_bundle(bundle)
        config = frozen["plan"]["config"]
        authority = SupportedAuthority(scope, frozen, source_path, api, output)
        authority.check()
        with patch.object(dynamic, "assert_current",
                          side_effect=supported_currency_check(scope, authority)):
            try:
                api.set_source_context(config)
                accounts = _snapshot(api)
                changes = classify(frozen, accounts, config, adopt_unmarked=adopt_unmarked)
                extra_delete = sorted(set(int(aid) for aid in delete_ids))
                foreign_ids = {row["id"] for row in changes["foreign"]}
                if any(aid not in foreign_ids for aid in extra_delete):
                    raise SyncError("sync_delete_id_is_not_an_untouched_account")
                group_ids = _groups(api, frozen, create=False)
                missing = [ref for ref, gid in group_ids.items() if gid is None]
                changes = _resolve(changes, group_ids)
                receipt.update(generation_id=frozen["generation_id"], source_sha256=frozen["source_sha256"],
                               target_accounts=len(accounts), source_accounts=len(frozen["calibration_accounts"]),
                               plan=_summary(changes, group_ids), explicit_delete_ids=extra_delete,
                               foreign=[{k: row[k] for k in ("id", "name", "platform", "matches_source_credentials")}
                                        for row in changes["foreign"]],
                               delete=[dict(row) for row in changes["delete"]],
                               adopt=[dict(row) for row in changes["adopt"]],
                               update=[{"id": e["id"], "name": e["name"], "fields": e["fields"], "state": e["state"]}
                                       for e in changes["update"]],
                               create=[row["name"] for row in changes["create"]])
                if preview:
                    receipt["phase"] = "preview"
                    admin_io.durable_json(receipt_path, receipt)
                    return receipt
                private = admin_io.private_directory(str(output / ".native-sync-private"))
                backup = Path(private) / ("backup-%d.private.json" % int(time.time()))
                admin_io.durable_json(str(backup), {"accounts": accounts})
                receipt.update(backup_path=str(backup),
                               backup_sha256=hashlib.sha256(backup.read_bytes()).hexdigest(), phase="writing")
                admin_io.durable_json(receipt_path, receipt)
                authority.writes_started()

                def write(call):
                    with tool._guarded_admin_write(authority):
                        result = _retry(call)
                    time.sleep(WRITE_PAUSE_SECONDS)
                    return result

                if missing:
                    with tool._guarded_admin_write(authority):
                        group_ids = _groups(api, frozen, create=True)
                for entry in changes["update"]:
                    aid, gid = entry["id"], group_ids[entry["group_ref"]]
                    if entry["fields"]:
                        write(lambda: api.update_account(aid, _update_patch(entry, gid)))
                    if entry["state"] == "disable":
                        write(lambda: api.bulk_update_accounts([aid], {"status": "inactive", "schedulable": False}))
                    elif entry["state"] == "enable":
                        write(lambda: api.bulk_update_accounts([aid], {"status": "active", "schedulable": True}))
                    receipt["updated_ids"].append(aid)
                    admin_io.durable_json(receipt_path, receipt)
                for row in changes["delete"] + [{"id": aid, "name": None} for aid in extra_delete]:
                    write(lambda: api.delete_account(row["id"]))
                    receipt["deleted_ids"].append(row["id"])
                    admin_io.durable_json(receipt_path, receipt)
                for row in changes["create"]:
                    gid = group_ids[row["group_ref"]]
                    write(lambda: api.batch_accounts([_create_payload(row["final"], gid)]))
                    receipt["created_names"].append(row["name"])
                    admin_io.durable_json(receipt_path, receipt)
                # Created accounts start active; apply the source state and verify everything.
                receipt["phase"] = "verifying"
                after = {row["name"]: row for row in _snapshot(api)}
                for row in changes["create"]:
                    account = after.get(row["name"])
                    if account is None:
                        raise SyncError("sync_created_account_missing")
                    if row["final"]["status"] == "inactive":
                        write(lambda: api.bulk_update_accounts([account["id"]],
                                                               {"status": "inactive", "schedulable": False}))
                verified = verify(frozen, _snapshot(api), config, group_ids)
                receipt.update(verify=verified, phase="complete" if verified["ok"] else "verify_failed")
                for entry in changes["update"] + changes["same"]:
                    if entry["state"] == "kept_error":
                        receipt["kept_error_ids"].append(entry["id"])
                    elif entry["state"] == "kept_manual_pause":
                        receipt["kept_manual_pause_ids"].append(entry["id"])
            except Exception as error:
                receipt["errors"].append(str(error) if isinstance(error, (SyncError, ValueError))
                                         else type(error).__name__)
                if receipt["phase"] not in ("blocked",):
                    receipt["phase"] = "interrupted"
                admin_io.durable_json(str(output / "native-supported-sync-failure.private.json"),
                                      {"traceback": traceback.format_exc()})
            admin_io.durable_json(receipt_path, receipt)
            return receipt


def verify(bundle, accounts, config, group_ids):
    """Independent read-back: every source account present and equal."""
    changes = _resolve(classify(bundle, accounts, config), group_ids)
    pending = [{"id": e["id"], "fields": e["fields"], "state": e["state"]} for e in changes["update"]]
    return {"ok": not pending and not changes["create"] and not changes["delete"],
            "unchanged": len(changes["same"]), "still_different": pending,
            "missing": [row["name"] for row in changes["create"]],
            "stale": [row["id"] for row in changes["delete"]],
            "untouched_foreign": len(changes["foreign"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundle", type=Path, required=True, help="本次导出目录里的 native-supported-calibration.diagnostic.json")
    parser.add_argument("--source-cache", type=Path, help="可选的官方在线源码缓存")
    parser.add_argument("--capture-receipt", type=Path, help="高级选项：与 source-cache 配套的采集回执")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config.yaml")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target-url")
    parser.add_argument("--admin-key-file", type=Path)
    parser.add_argument("--preview", action="store_true", help="只读预演：列出将更新/新增/删除/不动的账号")
    parser.add_argument("--yes", action="store_true", help="执行写入（先备份）")
    parser.add_argument("--adopt-unmarked", action="store_true",
                        help="把没有本工具标记、但地址与密钥和 config.yaml 某条完全相同的旧账号原位接管")
    parser.add_argument("--delete-id", action="append", type=int, default=[],
                        help="额外删除预演里列为“不动”的账号（逐个写 ID，可重复）")
    parser.add_argument("--sub2api-ref", help="可省略：默认取校准包自身记录的 Sub2API 发行版")
    args = parser.parse_args(argv)
    if not args.preview and not args.yes:
        parser.error("写入需要 --yes；只看差异请用 --preview")
    bundle = json.loads(args.bundle.read_text(encoding="utf8"))
    settings = tool.load_settings()
    if args.capture_receipt:
        if not args.source_cache:
            parser.error("--capture-receipt requires --source-cache")
        scope = CurrentSchemaScope(args.source_cache, args.capture_receipt)
    else:
        scope, _ = acquire_current_schema_scope(settings, args.source_cache,
            receipt_dir=args.output / "current-source-preparation",
            refs=source_refs(bundle_sub2api_ref(bundle, args.sub2api_ref)))
    settings.update(config_path=str(args.config.resolve()), dynamic_contract=scope.report,
                    dynamic_contract_cache_dir=str(scope.cache))
    if args.target_url:
        settings["sub2api_base_url"] = args.target_url
    if args.admin_key_file:
        settings["sub2api_admin_key"] = args.admin_key_file.read_text(encoding="utf8").strip()
    receipt = sync_supported(tool.Sub2Api(settings), bundle, scope, args.config.resolve(), args.output,
                             preview=args.preview, adopt_unmarked=args.adopt_unmarked, delete_ids=args.delete_id)
    print(json.dumps({k: receipt.get(k) for k in ("phase", "target_accounts", "source_accounts", "plan",
                                                  "errors", "verify", "provider_requests")}, ensure_ascii=False))
    return 0 if receipt.get("phase") in ("complete", "preview") else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        if "--output" in sys.argv:
            try:
                failure_output = Path(sys.argv[sys.argv.index("--output") + 1]).resolve()
                failure_output.mkdir(parents=True, exist_ok=True)
                admin_io.durable_json(str(failure_output / "native-supported-failure.private.json"), {
                    "phase": "blocked", "error_type": type(error).__name__,
                    "reason": str(error), "traceback": traceback.format_exc()})
            except (OSError, IndexError, ValueError):
                pass
        print(json.dumps({"phase": "blocked", "error_type": type(error).__name__}, ensure_ascii=False))
        raise SystemExit(1)
