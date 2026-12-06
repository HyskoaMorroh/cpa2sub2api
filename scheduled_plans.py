"""Find and remove leftover scheduled account tests in a Sub2API target.

Early versions of this project attached a "scheduled test plan" to every
imported account (default cron ``*/30 * * * *``). Those plans live in the
Sub2API database and are executed by the Sub2API server itself: every run is a
real model request to the upstream, which is how upstream sites end up banning
keys. The current project never creates such plans, but it also never removed
the old ones. This command does.

  python scheduled_plans.py --preview              list plans (read-only)
  python scheduled_plans.py --delete --yes         delete eligible legacy plans
  python scheduled_plans.py --disable --yes        disable eligible legacy plans

Target address and admin key come from settings.json (or --target-url /
--admin-key-file). No model request is sent.
"""
import argparse
import json
from pathlib import Path
import sys
import time
from build_sub2api_release import _marker_identity
import probe_policy

READ_PAUSE = 0.3     # admin keys are limited to 240 reads a minute
WRITE_PAUSE = 1.1    # ... and 60 writes a minute


class Target:
    def __init__(self, base, key, user_agent=None):
        if not base or not key:
            raise SystemExit("缺少 Sub2API 地址或管理密钥：用 --target-url / --admin-key-file 给出，或设置环境变量 SUB2API_BASE_URL / SUB2API_ADMIN_KEY，或先在 settings.json 里填写（菜单 [5]）")
        self.base, self.key, self.user_agent = base.rstrip("/"), key, user_agent

    def call(self, method, path, body=None):
        # The shared transport sends a browser User-Agent: a target behind
        # Cloudflare rejects self-identified automation clients (403 / 1010)
        # before the request reaches Sub2API.
        import tool
        headers = {"x-api-key": self.key}
        if self.user_agent:
            headers["User-Agent"] = self.user_agent
        for attempt in range(8):
            try:
                _, raw = tool._http(method, self.base + path, headers, body)
            except tool.ApiError as error:
                if getattr(error, "status", None) == 429 and attempt < 7:
                    time.sleep(10)
                    continue
                raise SystemExit("请求失败：%s %s -> HTTP %s" % (method, path, getattr(error, "status", "?")))
            time.sleep(READ_PAUSE if method == "GET" else WRITE_PAUSE)
            if method == "GET" and (not raw or not raw.strip()):
                raise SystemExit("管理接口返回了空响应，无法核实数据。")
            parsed = json.loads(raw) if raw and raw.strip() else None
            if isinstance(parsed, dict) and "code" in parsed and parsed["code"] != 0:
                raise SystemExit("管理接口返回错误，无法核实数据。")
            return parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed

    def accounts(self):
        page, rows = 1, []
        seen = set()
        while True:
            data = self.call("GET", "/api/v1/admin/accounts?page=%d&page_size=200" % page)
            items = data.get("items") if isinstance(data, dict) else data
            if not isinstance(items, list):
                raise SystemExit("账号列表响应缺少 items，无法确认计划范围。")
            for row in items:
                aid = row.get("id") if isinstance(row, dict) else None
                if type(aid) is not int or aid <= 0 or aid in seen:
                    raise SystemExit("账号分页包含无效或重复 ID，请重新预演。")
                seen.add(aid)
            rows.extend(items)
            total = data.get("total") if isinstance(data, dict) else None
            if isinstance(total, int) and not items and len(rows) < total:
                raise SystemExit("账号分页提前结束，请重新预演。")
            if not items or (total is not None and len(rows) >= total) or (total is None and len(items) < 200):
                return rows
            page += 1


def _account_plans(target, account):
    account_id = account["id"]
    owner = _marker_identity(account)
    found = target.call("GET", "/api/v1/admin/accounts/%d/scheduled-test-plans" % account_id)
    if found is None:  # Sub2API serializes an empty native plan list as JSON null.
        found = []
    if isinstance(found, dict):
        found = found.get("items", found.get("plans"))
    if not isinstance(found, list):
        raise SystemExit("账号 #%d 的计划列表响应无效，无法确认计划状态。" % account_id)
    for plan in found:
        if not isinstance(plan, dict):
            continue
        cron = plan.get("cron_expression")
        plan_id = plan.get("id")
        plan_owner_id = plan.get("account_id", account_id)
        legacy = (type(plan_id) is int and plan_id > 0 and type(plan_owner_id) is int and plan_owner_id == account_id
                  and isinstance(cron, str) and cron.split() == ["*/30", "*", "*", "*", "*"]
                  and plan.get("enabled") is True)
        credentials = account.get("credentials")
        unknown = (legacy and owner is None and account.get("type") == "apikey"
                   and (not isinstance(credentials, dict) or not credentials.get("base_url")))
        yield {"plan_id": plan_id, "account_id": account_id, "account": account.get("name"),
               "cron": cron, "enabled": plan.get("enabled") is True,
               "auto_recover": bool(plan.get("auto_recover")), "model": plan.get("model_id"),
               "eligible": legacy and owner is not None, "unverified_ownership": unknown, "_owner": owner}


def collect(target, progress=None):
    plans = []
    accounts = target.accounts()
    for index, account in enumerate(accounts, 1):
        plans.extend(_account_plans(target, account))
        if progress and index % 25 == 0:
            progress(index, len(accounts))
    return len(accounts), plans


def summary(plans):
    groups = {}
    for plan in plans:
        key = (plan["cron"], plan["enabled"])
        groups[key] = groups.get(key, 0) + 1
    return [{"cron": cron, "enabled": enabled, "count": count}
            for (cron, enabled), count in sorted(groups.items(), key=lambda item: -item[1])]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target-url")
    parser.add_argument("--admin-key-file", type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--preview", action="store_true", help="只列出，不改动（默认）")
    actions.add_argument("--delete", action="store_true", help="删除受管账号中仍启用的旧半小时计划")
    actions.add_argument("--disable", action="store_true", help="关闭受管账号中仍启用的旧半小时计划")
    actions.add_argument("--weekly", action="store_true", help="已允许检测的受管站点：把启用的旧半小时计划改为每周")
    parser.add_argument("--yes", action="store_true", help="确认执行 --delete、--disable 或 --weekly")
    parser.add_argument("--report", type=Path, help="把明细写到这个 JSON 文件")
    args = parser.parse_args(argv)
    change = args.delete or args.disable or args.weekly
    if change and not args.yes:
        parser.error("改动需要加 --yes；只查看请用 --preview")
    import tool
    settings = tool.load_settings()
    base = args.target_url or settings.get("sub2api_base_url")
    key = (args.admin_key_file.read_text(encoding="utf8").strip() if args.admin_key_file
           else settings.get("sub2api_admin_key"))
    target = Target(str(base or "").strip(), str(key or "").strip(),
                    str(settings.get("user_agent") or "").strip() or None)
    count, plans = collect(target, lambda done, total: print("  已检查 %d / %d 个账号" % (done, total), file=sys.stderr))
    result = {"accounts_checked": count, "plans_found": len(plans),
              "enabled_plans": sum(plan["enabled"] for plan in plans), "by_schedule": summary(plans),
              "action": "delete" if args.delete else "disable" if args.disable else "weekly" if args.weekly else "preview",
              "changed": 0}
    candidates = [plan for plan in plans if plan["eligible"]]
    result["eligible_plans"] = len(candidates)
    result["unverified_ownership"] = sum(plan["unverified_ownership"] for plan in plans)
    expected = {}
    can_apply = change and not result["unverified_ownership"]
    for plan in candidates if can_apply else ():
        account_id = plan["account_id"]
        current = target.call("GET", "/api/v1/admin/accounts/%d" % account_id)
        if (not isinstance(current, dict) or type(current.get("id")) is not int
                or current["id"] != account_id or _marker_identity(current) != plan["_owner"]):
            continue
        if not any(row == plan for row in _account_plans(target, current)):
            continue
        path = "/api/v1/admin/scheduled-test-plans/%d" % plan["plan_id"]
        expected_cron = plan["cron"]
        if args.delete:
            target.call("DELETE", path)
        elif args.weekly:
            if not probe_policy.probe_allowed(plan["_owner"][1], settings):
                continue
            expected_cron = probe_policy.weekly_cron(settings.get("auto_recover_cron"))
            target.call("PUT", path, {"cron_expression": expected_cron})
        elif plan["enabled"] or plan["auto_recover"]:
            target.call("PUT", path, {"enabled": False, "auto_recover": False})
        else:
            continue
        expected[(account_id, plan["plan_id"])] = expected_cron
    if can_apply:
        remaining = collect(target)[1]
        result["plans_left_enabled"] = sum(plan["enabled"] for plan in remaining)
        result["eligible_left_enabled"] = sum(plan["eligible"] for plan in remaining)
        current_plans = {(row["account_id"], row["plan_id"]): row for row in remaining}
        unverified = []
        for key, cron in expected.items():
            row = current_plans.get(key)
            if args.delete:
                verified = row is None
            elif args.weekly:
                verified = row is not None and row["enabled"] and row["cron"] == cron
            else:
                verified = row is not None and not row["enabled"] and not row["auto_recover"]
            if not verified:
                unverified.append(key[1])
        result["changed"] = len(expected) - len(unverified)
        result["unverified_plan_ids"] = unverified
    if args.report:
        public = [{k: v for k, v in plan.items() if k != "_owner"} for plan in plans]
        args.report.write_text(json.dumps(dict(result, plans=public), ensure_ascii=False, indent=1), encoding="utf8")
    print(json.dumps(result, ensure_ascii=False))
    return int(bool(result.get("unverified_plan_ids") or (change and result["unverified_ownership"])))


if __name__ == "__main__":
    raise SystemExit(main())
