"""Version-bound Sub2API account configuration transfer, shared by CLI and local UI."""
import hashlib
import json
import re
from copy import deepcopy
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

import build_sub2api_release as release


class TransferError(ValueError):
    pass


KINDS = ("proxies", "groups", "accounts")
FORMAT = "cpa2sub2api-site-transfer/1"
ACCOUNT_FIELDS = set("name notes platform type credentials extra concurrency priority rate_multiplier load_factor status schedulable expires_at auto_pause_on_expired group_ids proxy_id parent_account_id quota_dimension".split())
PROXY_FIELDS = set("name protocol host port username password status expires_at fallback_mode backup_proxy_id expiry_warn_days".split())
GROUP_FIELDS = set("""name description i18n platform rate_multiplier is_exclusive status subscription_type daily_limit_usd weekly_limit_usd monthly_limit_usd long_context_pricing_enabled model_pricing allow_image_generation allow_batch_image_generation image_count_billing image_rate_independent image_rate_multiplier batch_image_discount_multiplier batch_image_hold_multiplier video_rate_independent video_rate_multiplier peak_rate_enabled peak_start peak_end peak_rate_multiplier profit_control_enabled profit_min_margin profit_safety_buffer image_price_1k image_price_2k image_price_4k video_price_480p video_price_720p video_price_1080p video_model_prices web_search_price_per_call search_price_per_1k audio_realtime_price_per_min audio_tts_price_per_million_chars audio_stt_price_per_hour claude_code_only fallback_group_id fallback_group_id_on_invalid_request model_routing model_routing_enabled mcp_xml_inject supported_model_scopes allow_messages_dispatch allow_live force_openai_fast force_openai_ultrafast free_openai_fast require_oauth_only require_privacy_set default_mapped_model messages_dispatch_model_config model_allowlist codex_models_manifest_config rpm_limit max_reasoning_effort max_reasoning_effort_over_limit reasoning_effort_mappings sort_order""".split())
FIELDS = dict(accounts=ACCOUNT_FIELDS, groups=GROUP_FIELDS, proxies=PROXY_FIELDS)
GROUP_REFS = ("fallback_group_id", "fallback_group_id_on_invalid_request")


def api(client, method, path, body=None):
    try:
        code, data, envelope = client.call(method, "/admin/" + path, body)
    except release.SyncError as exc:
        raise TransferError("管理接口连接或授权失败，请检查服务、管理密钥及运营确认。") from exc
    if code != 200 or isinstance(envelope, dict) and envelope.get("code", 0) != 0:
        raise TransferError("管理接口 %s %s 返回 HTTP %s。" % (method, path.split("?")[0], code))
    return data


def version(client):
    result = api(client, "GET", "system/version")
    tag = str(result.get("version", "")).removeprefix("v") if isinstance(result, dict) else ""
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?", tag):
        raise TransferError("目标未返回可核对的发行版本。")
    return "v" + tag


@lru_cache(maxsize=8)
def contract(tag):
    """Only transfer across handler revisions whose effective JSON fields match."""
    digest = hashlib.sha256()
    for name, entity, fields in (("group", "Group", GROUP_FIELDS), ("account", "Account", ACCOUNT_FIELDS),
                                 ("proxy", "Proxy", PROXY_FIELDS)):
        path = "backend/internal/handler/admin/%s_handler.go" % name
        text, _ = release._fetch("https://raw.githubusercontent.com/%s/%s/%s" % (release.SUB2API_REPO, tag, path))
        block = re.search(r"type Update%sRequest struct\s*\{(.*?)\n\}" % entity, text, re.S)
        if not block:
            raise TransferError("上游管理字段契约未识别。")
        keys = set(re.findall(r'json:"([a-z_0-9]+)(?:,[^"]*)?"', block[1]))
        auxiliary = set("copy_accounts_from_group_ids upstream_billing_probe_enabled upstream_billing_group_sync_enabled upstream_billing_rate_sync_enabled confirm_mixed_channel_risk".split())
        separate = set("platform schedulable sort_order quota_dimension parent_account_id".split())
        if keys - fields - auxiliary or fields - keys - separate:
            raise TransferError("上游管理字段有变化，需要复核迁移映射。")
        digest.update(text.encode())
    for name in ("account_data", "openai_oauth_handler"):
        url = "https://raw.githubusercontent.com/%s/%s/backend/internal/handler/admin/%s.go" % (release.SUB2API_REPO, tag, name)
        text, _ = release._fetch(url)
        digest.update(text.encode())
    return digest.hexdigest()


def positive(value):
    if type(value) is not int or value < 1:
        raise TransferError("数据含无效或缺失的引用 ID。")
    return value


@lru_cache(maxsize=8)
def account_priority_minimum(tag):
    minimum = 1
    for path, model in release.PRIORITY_FORMS.items():
        url = "https://raw.githubusercontent.com/%s/%s/%s" % (release.SUB2API_REPO, tag, path)
        text, _ = release._fetch(url)
        minimum = max(minimum, release._form_priority_minimum(text, model, path))
    return minimum


def index(rows):
    if not isinstance(rows, list):
        raise TransferError("管理列表结构无效。")
    by_id = {}
    for row in rows:
        if not isinstance(row, dict) or positive(row.get("id")) in by_id:
            raise TransferError("管理列表含重复或无效记录。")
        by_id[row["id"]] = row
    return by_id


def paginated(client, kind):
    rows = []
    total = None
    page = 1
    while True:
        data = api(client, "GET", "%s?page=%d&page_size=100" % (kind, page))
        if not isinstance(data, dict) or type(data.get("total")) is not int or not isinstance(data.get("items"), list):
            raise TransferError("分页列表结构无效：" + kind)
        if total is not None and data["total"] != total:
            raise TransferError("分页期间数量发生变化，请重试。")
        total = data["total"]
        rows.extend(data["items"])
        if len(rows) == total:
            return rows
        if not data["items"] or len(rows) > total:
            raise TransferError("分页列表与总数不一致。")
        page += 1


def capture(client):
    tag = version(client)
    proof = contract(tag)
    result = {kind: [] for kind in KINDS}
    for kind in KINDS:
        rows = (api(client, "GET", "groups/all?include_inactive=true") if kind == "groups"
                else paginated(client, kind))
        for item_id in sorted(index(rows)):
            row = api(client, "GET", "%s/%d" % (kind, item_id))
            if not isinstance(row, dict) or row.get("id") != item_id:
                raise TransferError("管理详情与列表身份不一致。")
            item = {key: row[key] for key in FIELDS[kind] if key in row}
            item["id"] = item_id
            if kind == "proxies":
                item.setdefault("password", "")
                if isinstance(item.get("expires_at"), str):
                    stamp = datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00"))
                    if not stamp.tzinfo or stamp.microsecond:
                        raise TransferError("代理有效期无法按原精度写回。")
                    item["expires_at"] = int(stamp.timestamp())
            elif kind == "groups":
                for name in row.keys() - GROUP_FIELDS - {"id", "created_at", "updated_at", "account_groups", "account_count", "active_account_count", "rate_limited_account_count"}:
                    raise TransferError("分组详情含未经核对的新字段。")
            else:
                item["group_ids"] = row.get("group_ids") or []
                bindings = row.get("account_groups") or []
                if bindings:
                    ordered = sorted(bindings, key=lambda link: link["priority"])
                    if [link["priority"] for link in ordered] != list(range(1, len(bindings)+1)) or set(item["group_ids"]) != {link["group_id"] for link in ordered}:
                        raise TransferError("账号分组权重无法用管理接口的绑定顺序表达。")
                    item["group_ids"] = [link["group_id"] for link in ordered]
                for field in ("error_message", "temp_unschedulable_until", "overload_until", "rate_limit_reset_at",
                              "proxy_fallback_origin_id", "tls_fingerprint_profile_id"):
                    if row.get(field):
                        raise TransferError("账号含无法跨站恢复的状态或外部配置引用：" + field)
                if not item.get("parent_account_id"):
                    native = api(client, "GET", "accounts/data?ids=%d&include_proxies=false" % item_id)
                    data = native.get("accounts") if isinstance(native, dict) else None
                    if not isinstance(data, list) or len(data) != 1 or any(data[0].get(k) != item.get(k) for k in ("name", "type", "platform")):
                        raise TransferError("原生导出缺失或与管理详情不一致。")
                    for k, value in data[0].items():
                        if k in ("credentials", "extra"):
                            item[k] = value
                        elif k == "proxy_key":
                            raise TransferError("原生账号导出返回了请求范围外的代理引用。")
                        elif k not in ACCOUNT_FIELDS or item.get(k) != value:
                            raise TransferError("原生导出与管理详情字段不一致。")
            result[kind].append(item)
    doc = {"format": FORMAT, "release": tag, "contract": proof, **result}
    validate(doc)
    return doc


def ordered_ids(rows, fields):
    remaining = set(rows)
    done = []
    while remaining:
        ready = [i for i in sorted(remaining) if all(not rows[i].get(k) or rows[i][k] in done for k in fields)]
        if not ready:
            raise TransferError("关联对象缺失或存在循环绑定。")
        done.extend(ready)
        remaining.difference_update(ready)
    return done


def validate(doc):
    if not isinstance(doc, dict) or set(doc) != {"format", "release", "contract", *KINDS} or doc["format"] != FORMAT:
        raise TransferError("请选择本项目生成的跨站迁移包。")
    if (not isinstance(doc["release"], str) or not re.fullmatch(r"v\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?", doc["release"])
            or not isinstance(doc["contract"], str) or not re.fullmatch(r"[a-f0-9]{64}", doc["contract"])):
        raise TransferError("迁移包缺少有效的发行版本或契约指纹。")
    tables = {kind: index(doc[kind]) for kind in KINDS}
    for kind, rows in tables.items():
        seen = set()
        for row in rows.values():
            name = row.get("name")
            if not isinstance(name, str) or not name.strip() or name in seen or row.keys() - FIELDS[kind] - {"id"}:
                raise TransferError("记录名称有歧义或含未知字段：" + kind)
            seen.add(name)
    ordered_ids(tables["groups"], GROUP_REFS)
    ordered_ids(tables["proxies"], ("backup_proxy_id",))
    ordered_ids(tables["accounts"], ("parent_account_id",))
    for row in tables["groups"].values():
        for ids in (row.get("model_routing") or {}).values():
            if not isinstance(ids, list) or any(positive(i) not in tables["accounts"] for i in ids):
                raise TransferError("分组模型路由引用了缺失的账号。")
    for row in tables["accounts"].values():
        if type(row.get("priority")) is not int:
            raise TransferError("账号优先级必须是整数。")
        if row.get("status") not in ("active", "inactive") or type(row.get("schedulable")) is not bool:
            raise TransferError("账号状态或调度字段不能恢复。")
        if not isinstance(row.get("extra", {}), dict) or not isinstance(row.get("credentials"), dict):
            raise TransferError("账号配置结构无效。")
        if row.get("parent_account_id"):
            parent = tables["accounts"][row["parent_account_id"]]
            if (row.get("quota_dimension") != "spark" or row.get("platform") != "openai"
                    or parent.get("type") != "oauth" or parent.get("platform") != "openai"
                    or parent.get("parent_account_id") or set(row["credentials"]) != {"model_mapping"}
                    or not isinstance(row["credentials"]["model_mapping"], dict)):
                raise TransferError("影子账号关系不能恢复。")
        elif not row["credentials"] or row.get("quota_dimension") not in ("", None, "global"):
            raise TransferError("缺少原生导出的凭据或配额维度无法恢复。")
        if row.get("proxy_id") and positive(row["proxy_id"]) not in tables["proxies"]:
            raise TransferError("账号代理绑定缺失。")
        groups = row.get("group_ids")
        if (not isinstance(groups, list) or any(positive(i) not in tables["groups"] for i in groups)
                or len(groups) != len(set(groups))):
            raise TransferError("账号分组绑定缺失。")
    return tables


def normalized(kind, row, tables):
    item = {k: deepcopy(v) for k, v in row.items() if k != "id"}
    def label(other, i):
        return tables[other][i]["name"] if i else None
    if kind == "groups":
        for k in GROUP_REFS:
            item[k] = label("groups", row.get(k))
        item["model_routing"] = {k: [label("accounts", i) for i in ids] for k, ids in (row.get("model_routing") or {}).items()}
    if kind == "accounts":
        item["group_ids"] = [label("groups", i) for i in row["group_ids"]]
        item["proxy_id"] = label("proxies", row.get("proxy_id"))
        item["parent_account_id"] = label("accounts", row.get("parent_account_id"))
    if kind == "proxies":
        item["backup_proxy_id"] = label("proxies", row.get("backup_proxy_id"))
    return item


def differences(source, target):
    left, right = validate(source), validate(target)
    if source["contract"] != target["contract"]:
        raise TransferError("源站与目标站的官方管理契约不同。")
    create = {k: [] for k in KINDS}
    matched = {k: {} for k in KINDS}
    for kind in KINDS:
        names = {r["name"]: r for r in right[kind].values()}
        for i, row in left[kind].items():
            other = names.get(row["name"])
            if other is None:
                create[kind].append(i)
            elif release._canonical(normalized(kind, row, left)) == release._canonical(normalized(kind, other, right)):
                matched[kind][i] = other["id"]
            else:
                raise TransferError("目标有同名且配置不同的对象，已阻止覆盖：" + kind +
                                    "。若此前写入中断，请对照迁移前备份和目标详情处理冲突，再重新预演。")
    return create, matched


def digest(doc):
    return hashlib.sha256(release._canonical(doc).encode()).hexdigest()


def extra_upstreams(source, target):
    names = {row["name"] for row in source["accounts"]}
    return sorted((row for row in target["accounts"] if row["name"] not in names),
                  key=lambda row: (not row.get("parent_account_id"), row["id"]))


def prepare_restore(source, target):
    tables = validate(source)
    validate(target)
    previous, ranks = account_priority_minimum(target["release"]) - 1, {}
    for priority in sorted({row["priority"] for row in tables["accounts"].values()}):
        previous = max(previous + 1, priority)
        if priority != previous:
            ranks[priority] = previous
    if not ranks:
        create, matched = differences(source, target)
        return source, create, matched, {}, ranks

    # Preserve ties and ordering. Only shift positive priorities that would collide.
    effective_rows = [dict(row, priority=ranks.get(row["priority"], row["priority"]))
                      for row in source["accounts"]]
    effective = dict(source, accounts=effective_rows)
    originals = {row["name"]: row["priority"] for row in source["accounts"]}
    projected, updates = [], {}
    for row in target["accounts"]:
        old = originals.get(row["name"])
        if old in ranks and row["priority"] == old:
            updates[row["id"]] = ranks[old]
            row = dict(row, priority=ranks[old])
        projected.append(row)
    # Existing accounts must still match every other portable field.
    create, matched = differences(effective, dict(target, accounts=projected))
    return effective, create, matched, updates, ranks


def restore(client, source, before, directory):
    source, create, matched, updates, _ = prepare_restore(source, before)
    retired = extra_upstreams(source, before)
    if not any(create.values()) and not retired and not updates:
        return {"created": 0, "verified": True}
    tables = validate(source)
    path = Path(directory) / ("before-" + uuid4().hex + ".private.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    release._write_json(str(path), before, "迁移前备份")
    try:
        for account_id, priority in updates.items():
            api(client, "PUT", "accounts/%d" % account_id, {"priority": priority})
        result = (_restore_objects(client, source, tables, create, matched)
                  if any(create.values()) else {"created": 0, "verified": True})
        if updates:
            missing, _ = differences(source, capture(client))
            if any(missing.values()):
                raise TransferError("优先级调整后回读缺少账号或关联对象。")
            result["updated_priorities"] = len(updates)
        if retired:
            current = capture(client)
            missing, _ = differences(source, current)
            if any(missing.values()) or retired != extra_upstreams(source, current):
                raise TransferError("删除前目标上游已变化，请重新预演。")
            parent_ids = {row.get("parent_account_id") for row in current["accounts"]}
            for row in retired:
                if row["id"] in parent_ids and any(a.get("parent_account_id") == row["id"] for a in paginated(client, "accounts")):
                    raise TransferError("父账号仍有关联的影子账号，请重新预演。")
                api(client, "DELETE", "accounts/%d" % row["id"])
            final = capture(client)
            missing, _ = differences(source, final)
            if any(missing.values()) or extra_upstreams(source, final):
                raise TransferError("写入后的上游账号与迁移包不一致。")
            result["deleted"] = len(retired)
        return result
    except (TransferError, ValueError, KeyError, TypeError, OSError, release.SyncError) as exc:
        raise TransferError("迁移中断。已提交的操作可能保留在目标站。请对照迁移前备份 %s 核对已写对象，"
                            "重新预演后再执行。%s" % (path.name, str(exc) if isinstance(exc, TransferError)
                                                   else "管理请求或回读失败。")) from exc


def _restore_objects(client, source, tables, create, matched):
    for kind, refs in (("proxies", ("backup_proxy_id",)), ("groups", GROUP_REFS), ("accounts", ("parent_account_id",))):
        for i in ordered_ids(tables[kind], refs):
            if i in matched[kind]:
                continue
            row = tables[kind][i]
            body = {k: deepcopy(v) for k, v in row.items() if k != "id"}
            status = body.pop("status", None)
            order = body.pop("sort_order", None)
            for k in refs:
                if body.get(k):
                    body[k] = matched[kind][body[k]]
            path = kind
            if kind == "groups":
                body.pop("model_routing", None)
                body.pop("model_routing_enabled", None)
            if kind == "accounts":
                groups = [matched["groups"][n] for n in body["group_ids"]]
                body["group_ids"] = groups
                if body.get("proxy_id"):
                    body["proxy_id"] = matched["proxies"][body["proxy_id"]]
                parent = body.pop("parent_account_id", None)
                body.pop("quota_dimension", None)
                body.pop("schedulable")
                if parent:
                    path = "accounts/%d/shadow" % parent
                    body = {k: body[k] for k in ("name", "priority", "concurrency", "group_ids")}
                else:
                    body["expires_at"] = 1
                    body["auto_pause_on_expired"] = True
            made = api(client, "POST", path, body)
            new_id = positive(made["id"])
            matched[kind][i] = new_id
            endpoint = "%s/%d" % (kind, new_id)
            if kind == "accounts":
                api(client, "POST", endpoint + "/schedulable", {"schedulable": False})
                update = {k: row[k] for k in ("name", "notes", "priority", "concurrency", "load_factor", "rate_multiplier", "extra", "auto_pause_on_expired") if k in row}
                update.update(group_ids=groups, status=status, expires_at=row.get("expires_at") or 0)
                if parent:
                    update["credentials"] = row["credentials"]
                elif row.get("proxy_id"):
                    update["proxy_id"] = matched["proxies"][row["proxy_id"]]
                api(client, "PUT", endpoint, update)
            elif status != "active":
                api(client, "PUT", endpoint, {"status": status})
            if order is not None:
                api(client, "PUT", "groups/sort-order", {"updates": [{"id": new_id, "sort_order": order}]})
    for i in create["groups"]:
        row = tables["groups"][i]
        if row.get("model_routing") or row.get("model_routing_enabled"):
            routing = {k: [matched["accounts"][n] for n in ids] for k, ids in (row.get("model_routing") or {}).items()}
            api(client, "PUT", "groups/%d" % matched["groups"][i], {"model_routing": routing, "model_routing_enabled": row.get("model_routing_enabled", False)})
    # Verify all credentials, bindings and routing with new accounts still held.
    held = deepcopy(source)
    for row in held["accounts"]:
        if row["id"] in create["accounts"]:
            row["schedulable"] = False
    missing, _ = differences(held, capture(client))
    if any(missing.values()):
        raise TransferError("暂存阶段目标回读缺少对象。")
    for i in create["accounts"]:
        if tables["accounts"][i]["schedulable"]:
            api(client, "POST", "accounts/%d/schedulable" % matched["accounts"][i], {"schedulable": True})
    missing, _ = differences(source, capture(client))
    if any(missing.values()):
        raise TransferError("写入后目标回读缺少对象。")
    return {"created": sum(map(len, create.values())), "verified": True}
