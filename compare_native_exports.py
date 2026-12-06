"""Compare two Sub2API account transfer files locally, without logging account data."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
import math
from pathlib import Path

from build_sub2api_release import _canonical, _marker_identity


def _reject_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 含重复字段")
        result[key] = value
    return result


def _read(path):
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream, object_pairs_hook=_reject_duplicates, parse_constant=_invalid_number,
                         parse_float=_finite_float)


# Known native DataAccount / DataProxy fields. A new field requires review before
# these files can attest to a lossless transfer on a clean destination.
ACCOUNT_TYPES = {
    "name": str, "notes": str, "platform": str, "type": str, "credentials": dict, "extra": dict,
    "proxy_key": str, "concurrency": int, "priority": int, "rate_multiplier": (int, float),
    "expires_at": int, "auto_pause_on_expired": bool,
}
PROXY_TYPES = {
    "proxy_key": str, "name": str, "protocol": str, "host": str, "port": int, "username": str,
    "password": str, "status": str, "expires_at": int, "fallback_mode": str, "backup_proxy_name": str,
    "expiry_warn_days": int,
}
HEADER_FIELDS = {"accounts", "proxies", "exported_at", "type", "version", "skipped_shadows"}


def _check_types(row, schema, nullable):
    if not isinstance(row, dict):
        raise ValueError("无效记录")
    for key in row.keys() & schema.keys():
        value = row[key]
        expected = schema[key]
        if value is None and key in nullable:
            continue
        if type(value) not in (expected if isinstance(expected, tuple) else (expected,)):
            raise ValueError("字段类型无效")
        if expected is int and not -(1 << 63) <= value < (1 << 63):
            raise ValueError("整数超出范围")


def _proxy_key(row):
    return row.get("proxy_key") or "|".join((row["protocol"], row["host"].strip(), str(row["port"]),
                                             row.get("username", "").strip(), row.get("password", "").strip()))


def _inspect(data):
    if not isinstance(data, dict) or data.get("type", "") not in ("", "sub2api-data", "sub2api-bundle"):
        raise ValueError("文件不是 Sub2API 账号传输格式")
    if type(data.get("version", 0)) is not int or data.get("version", 0) not in (0, 1):
        raise ValueError("账号传输格式版本未知")
    if not isinstance(data.get("exported_at", ""), str):
        raise ValueError("导出时间格式无效")
    for kind in ("accounts", "proxies"):
        if not isinstance(data.get(kind), list):
            raise ValueError("账号或代理列表无效")
    count = data.get("skipped_shadows", 0)
    if type(count) is not int or not 0 <= count < (1 << 63):
        raise ValueError("影子账号计数无效")
    unknown = len(data.keys() - HEADER_FIELDS)
    keys = set()
    names = Counter()
    backup_names = set()
    for row in data["proxies"]:
        _check_types(row, PROXY_TYPES, {"expires_at"})
        status = row.get("status", "")
        if (row.get("protocol") not in ("http", "https", "socks5", "socks5h")
                or not row.get("host", "").strip() or not 1 <= row.get("port", 0) <= 65535
                or (status and status.strip().lower() not in ("active", "inactive", "disabled", "expired"))
                or row.get("expiry_warn_days", 0) < 0):
            raise ValueError("代理参数无效")
        if row.get("expires_at") is not None and not -62167219200 <= row["expires_at"] <= 253402300799:
            raise ValueError("代理有效期超出范围")
        backup = row.get("backup_proxy_name", "")
        mode = row.get("fallback_mode", "")
        if mode not in ("", "none", "direct", "proxy") or (mode == "proxy" and not backup):
            raise ValueError("代理回退配置无效")
        # An empty target resolves backup names as it creates proxies in order.
        if backup:
            if names[backup] != 1:
                raise ValueError("备用代理未就绪或名称重复")
            backup_names.add(backup)
        key = _proxy_key(row)
        if key in keys:
            raise ValueError("代理键重复")
        keys.add(key)
        name = row.get("name", "")
        names[name if name.strip() else "imported-proxy"] += 1
        unknown += len(row.keys() - PROXY_TYPES.keys())
    if any(names[name] != 1 for name in backup_names):
        raise ValueError("备用代理名称存在歧义")
    for row in data["accounts"]:
        _check_types(row, ACCOUNT_TYPES, {"notes", "extra", "proxy_key", "rate_multiplier", "expires_at", "auto_pause_on_expired"})
        if (not row.get("name", "").strip() or not row.get("platform", "").strip()
                or row.get("type") not in ("oauth", "setup-token", "apikey", "upstream")
                or not row.get("credentials") or row.get("concurrency", 0) < 0 or row.get("priority", 0) < 0):
            raise ValueError("账号参数无效")
        rate = row.get("rate_multiplier")
        if rate is not None and (rate < 0 or not math.isfinite(rate)):
            raise ValueError("账号费率无效")
        if row.get("proxy_key") and row["proxy_key"] not in keys:
            raise ValueError("账号引用了文件中未包含的代理")
        unknown += len(row.keys() - ACCOUNT_TYPES.keys())
    return unknown


def _invalid_number(_):
    raise ValueError("JSON 含非有限数值")


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        _invalid_number(text)
    if Decimal(text) != Decimal(str(value)):
        raise ValueError("数值超出可精确比对的范围")
    return value


def _index(rows, kind):
    grouped = defaultdict(list)
    for row in rows:
        identity = _marker_identity(row) if kind == "accounts" else (_proxy_key(row),)
        grouped[identity or (row["name"],)].append(row)
    return grouped


def _compare_rows(before, after, kind):
    left, right = _index(before, kind), _index(after, kind)
    fields = Counter()
    missing = added = ambiguous = 0
    # These labels can appear in the public report. Custom keys, model names,
    # credential values and proxy keys stay inside the comparison.
    public = {"name", "notes", "platform", "type", "credentials", "extra", "proxy_key",
              "concurrency", "priority", "rate_multiplier", "expires_at", "auto_pause_on_expired",
              "protocol", "host", "port", "username", "password", "status", "fallback_mode",
              "backup_proxy_name", "expiry_warn_days"}
    credential_keys = {"api_key", "base_url", "model_mapping", "header_overrides"}
    for identity in left.keys() | right.keys():
        original, exported = left.get(identity, []), right.get(identity, [])
        missing += max(0, len(original) - len(exported))
        added += max(0, len(exported) - len(original))
        if max(len(original), len(exported)) > 1:
            ambiguous += 1
        if len(original) != 1 or len(exported) != 1:
            continue
        a, b = original[0], exported[0]
        for key in a.keys() | b.keys():
            if key in a and key in b and _canonical(a[key]) == _canonical(b[key]):
                continue
            fields[key if key in public else "other_field"] += 1
            if key == "credentials" and isinstance(a.get(key), dict) and isinstance(b.get(key), dict):
                for field in credential_keys & (a[key].keys() | b[key].keys()):
                    if field not in a[key] or field not in b[key] or _canonical(a[key][field]) != _canonical(b[key][field]):
                        fields["credentials." + field] += 1
    return {"source": len(before), "exported": len(after), "missing": missing, "added": added,
            "ambiguous_identities": ambiguous, "different_fields": dict(sorted(fields.items()))}


def compare(before, after):
    unrecognized = [_inspect(before), _inspect(after)]
    result = {kind: _compare_rows(before[kind], after[kind], kind) for kind in ("accounts", "proxies")}
    other = (before.keys() | after.keys()) - HEADER_FIELDS
    result["unrecognized_fields"] = unrecognized
    result["other_top_level_differences"] = sum(
        key not in before or key not in after or _canonical(before[key]) != _canonical(after[key]) for key in other)
    result["skipped_shadows"] = [before.get("skipped_shadows", 0), after.get("skipped_shadows", 0)]
    result["native_file_fields_match"] = not (
        any(unrecognized) or result["other_top_level_differences"] or any(result["skipped_shadows"]) or any(
            result[k][flag] for k in ("accounts", "proxies")
            for flag in ("missing", "added", "ambiguous_identities", "different_fields")))
    result["full_site_equivalence_verified"] = False
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="本机逐字段核对两份原生账号 JSON。输出仅含计数和固定字段名。")
    parser.add_argument("source", type=Path, help="本批完整账号 JSON 或原站网页导出")
    parser.add_argument("exported", type=Path, help="目标站网页重新导出的 JSON")
    args = parser.parse_args(argv)
    try:
        result = compare(_read(args.source), _read(args.exported))
    except (ValueError, OSError, RecursionError, TypeError, IndexError, OverflowError):
        parser.exit(2, "无法核对，请检查文件可读、JSON 格式、版本及账号或代理结构。\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["native_file_fields_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
