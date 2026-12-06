"""Back up and empty old upstream accounts before one native file upload."""
import copy
import hashlib
import json
import os
from pathlib import Path

import admin_io
import native_export
import runtime_fidelity
import tool


def _artifact(path, error):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(error)
            value[key] = item
        return value
    try:
        if not isinstance(path, str) or not path or not Path(path).is_file():
            raise ValueError(error)
        data = Path(path).read_bytes()
        value = json.loads(data.decode("utf8"), object_pairs_hook=unique)
        if not isinstance(value, dict):
            raise ValueError(error)
        return value, hashlib.sha256(data).hexdigest()
    except (OSError, UnicodeError, ValueError):
        raise ValueError(error) from None


def _same_path(first, second):
    return (isinstance(first, str) and isinstance(second, str)
            and os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second)))


def _preparation_evidence(api, frozen, receipt):
    """Bind verified deletion to its exact durable, restorable source backup."""
    backup_path, result_path = receipt.get("backup_path"), receipt.get("receipt_path")
    backup, backup_sha256 = _artifact(backup_path, "native_complete_original_backup_unavailable")
    stored, result_sha256 = _artifact(result_path, "native_replacement_receipt_unavailable")
    if native_export.canonical_json_sha256(stored) != native_export.canonical_json_sha256(receipt):
        raise ValueError("native_replacement_receipt_changed")
    expected = {
        "operation": "prepare-native-upload", "phase": "ready_for_native_upload",
        "created": 0, "preview": False, "empty_verified": True, "failures": [],
        "create_count": len(frozen["calibration_accounts"]),
    }
    if any(type(stored.get(key)) is not type(value) or stored.get(key) != value
           for key, value in expected.items()):
        raise ValueError("native_replacement_not_verified_empty")
    proxy_ids = stored.get("proxy_ids") or {}
    if (not isinstance(proxy_ids, dict) or set(proxy_ids) != set(frozen["plan"].get("proxies") or {})
            or any(type(value) is not int or value <= 0 for value in proxy_ids.values())):
        raise ValueError("native_replacement_proxy_binding_invalid")
    ids = stored.get("deleted")
    count = stored.get("delete_count")
    if (type(count) is not int or count < 0 or not isinstance(ids, list)
            or any(type(aid) is not int or aid <= 0 for aid in ids)
            or len(ids) != count or len(set(ids)) != count or "pending_delete_id" in stored
            or stored.get("created_accounts") not in (None, [])
            or not _same_path(stored.get("backup_path"), backup_path)
            or not _same_path(stored.get("receipt_path"), result_path)):
        raise ValueError("native_replacement_deleted_set_invalid")
    try:
        loaded = tool._load_replacement_backup(backup_path, api)
    except (OSError, ValueError):
        raise ValueError("native_complete_original_backup_invalid") from None
    if (native_export.canonical_json_sha256(loaded) != native_export.canonical_json_sha256(backup)
            or type(backup.get("version")) is not int
            or backup.get("source_sha256") != frozen["source_sha256"]
            or not isinstance(backup.get("source_text"), str)
            or hashlib.sha256(backup["source_text"].encode("utf8")).hexdigest() != frozen["source_sha256"]
            or [row["id"] for row in backup["accounts"]] != ids):
        raise ValueError("native_replacement_backup_binding_invalid")
    return backup_sha256, result_sha256


def prepare_native_upload(api, bundle, current_plan, output_dir, preview=False):
    frozen = native_export.validate_calibration_payload(bundle)
    runtime_fidelity.require_equivalent_plan(frozen["plan"], frozen["cpa_config_snapshot"])
    plan = copy.deepcopy(current_plan)
    if (len(plan.get("accounts_raw") or []) != len(frozen["calibration_accounts"])
            or (plan.get("meta") or {}).get("config_sha256") != frozen["source_sha256"]):
        raise ValueError("native_current_source_or_account_set_changed")
    receipt = tool.replace_all_accounts(api, plan, output_dir, preview=preview, prepare_only=True)
    if not preview and receipt.get("phase") == "ready_for_native_upload":
        backup_sha256, result_sha256 = _preparation_evidence(api, frozen, receipt)
        authorization = {
            "type": "cpa2sub2api-native-empty-target", "version": 1,
            "generation_id": frozen["generation_id"],
            "native_export_sha256": frozen["native_export_sha256"],
            "calibration_sha256": native_export.canonical_json_sha256(frozen),
            "target_hash": tool._replacement_target_hash(api),
            "empty_verified": True, "old_account_count": receipt["delete_count"],
            "old_deleted_ids": receipt["deleted"], "backup_path": receipt["backup_path"],
            "proxy_ids": copy.deepcopy(receipt.get("proxy_ids") or {}),
            "backup_sha256": backup_sha256,
            "replacement_receipt_path": receipt["receipt_path"],
            "replacement_receipt_sha256": result_sha256,
        }
        path = os.path.join(output_dir, "native-empty-target-receipt.json")
        admin_io.durable_json(path, authorization)
        receipt["empty_receipt_path"] = path
    return receipt


def validate_empty_target_receipt(path, api, bundle):
    frozen = native_export.validate_calibration_payload(bundle)
    receipt, _ = _artifact(path, "native_empty_target_receipt_invalid")
    expected = {
        "type": "cpa2sub2api-native-empty-target", "version": 1,
        "generation_id": frozen["generation_id"], "native_export_sha256": frozen["native_export_sha256"],
        "calibration_sha256": native_export.canonical_json_sha256(frozen),
        "target_hash": tool._replacement_target_hash(api), "empty_verified": True,
    }
    if any(type(receipt.get(key)) is not type(value) or receipt.get(key) != value
           for key, value in expected.items()):
        raise ValueError("native_empty_target_receipt_invalid")
    stored, _ = _artifact(receipt.get("replacement_receipt_path"), "native_replacement_receipt_unavailable")
    backup_sha256, result_sha256 = _preparation_evidence(api, frozen, stored)
    if (receipt.get("backup_sha256") != backup_sha256
            or receipt.get("replacement_receipt_sha256") != result_sha256
            or not _same_path(receipt.get("backup_path"), stored.get("backup_path"))
            or type(receipt.get("old_account_count")) is not int
            or receipt["old_account_count"] != stored["delete_count"]
            or (receipt.get("proxy_ids") or {}) != (stored.get("proxy_ids") or {})
            or native_export.canonical_json_sha256(receipt.get("old_deleted_ids"))
               != native_export.canonical_json_sha256(stored["deleted"])):
        raise ValueError("native_empty_target_evidence_changed")
    return receipt


def prepare_native_smart_upload(api, bundle, current_plan, output_dir, preview=False, *, authority_guard=None):
    """Apply only the approved diff and export missing accounts for native create."""
    import smart_sync
    frozen = native_export.validate_calibration_payload(bundle)
    return smart_sync.sync(api, current_plan, output_dir, preview=preview,
                           prepare_only=True, bundle=frozen, authority_guard=authority_guard)


def validate_native_receipt(path, api, bundle):
    """Validate the smart receipt without relaxing the independent empty mode."""
    import smart_sync
    return smart_sync.validate_native_receipt(path, api, bundle)
