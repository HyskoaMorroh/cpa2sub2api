"""Local, same-origin operator interface to the configured Sub2API admin clients."""
import argparse
import hmac
import ipaddress
import json
import os
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import build_sub2api_release as release
import compare_native_exports as native
import site_transfer as transfer


ROOT = Path(__file__).resolve().parent
LIMIT = 64 * 1024 * 1024


class WorkbenchServer(ThreadingHTTPServer):
    allow_reuse_port = False
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def transport(method, url, headers, body):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=45) as response:
            raw = response.read(LIMIT+1)
            if len(raw) > LIMIT:
                raise transfer.TransferError("单次响应超过大小限制。")
            return response.status, raw.decode()
    except urllib.error.HTTPError as exc:
        return exc.code, ""


def origin(base):
    u = urllib.parse.urlsplit(base)
    try:
        local = ipaddress.ip_address(u.hostname or "").is_loopback
    except ValueError:
        local = u.hostname == "localhost"
    if not u.hostname or u.username is not None or u.password is not None or u.query or u.fragment or not (
            u.scheme == "https" or u.scheme == "http" and local):
        raise transfer.TransferError("站点地址必须是 HTTPS 或本机环回 HTTP。")
    host = "[" + u.hostname + "]" if ":" in u.hostname else u.hostname
    port = u.port
    return u.scheme + "://" + host + (":%d" % port if port and port != (443 if u.scheme == "https" else 80) else "")


def configured():
    import tool
    settings = tool.load_settings()
    rows = settings.get("sub2api_targets") or [None]
    targets = {}
    for row in rows:
        args = SimpleNamespace(all_targets=True, target_url=None, admin_key_file=None)
        try:
            entries = release.resolve_target_specs(args, dict(settings, sub2api_targets=[row] if row else []))
        except (release.SyncError, release.LocalFileError):
            # Keep an unconfigured site's origin visible. No placeholder
            # credential is ever assigned to a client capable of sending HTTP.
            if row is None:
                base = settings.get("sub2api_base_url")
            elif row.get("base_url"):
                base = row["base_url"]
            elif row.get("base_url_env"):
                base = os.environ.get(row["base_url_env"])
            else:
                field = row.get("base_url_setting", "")
                variable = ("SUB2API_BASE_URL" if field == "sub2api_base_url" else
                            "SUB2API_" + field.removeprefix("sub2api_").removesuffix("_base_url").upper() + "_BASE_URL")
                base = os.environ.get(variable) or settings.get(field)
            if not base:
                continue
            client = None
        else:
            client = entries[0]["client"]
            client.transport = transport
            base = client.base
        key = origin(base)
        if key in targets:
            raise transfer.TransferError("多个管理地址共用同一网页来源，无法自动选择。")
        targets[key] = client
    return targets


def parse_data(raw):
    return json.loads(raw, object_pairs_hook=native._reject_duplicates, parse_constant=native._invalid_number,
                      parse_float=native._finite_float)


class Workbench:
    def __init__(self, targets, config, output, *, reload_targets=None):
        self.targets, self.config, self.output = targets, Path(config), Path(output)
        self.reload_targets = reload_targets
        self.proposals = {}
        self.lock = threading.Lock()

    def prepare(self, client, doc):
        if isinstance(doc, dict) and doc.get("format") == transfer.FORMAT:
            current = transfer.capture(client)
            _, changes, _, priority_updates, ranks = transfer.prepare_restore(doc, current)
            info = {k: len(v) for k, v in changes.items()}
            if ranks:
                info["account_priority_changes"] = [{"from": old, "to": new} for old, new in ranks.items()]
                info["existing_account_priority_updates"] = len(priority_updates)
            retired = transfer.extra_upstreams(doc, current)
            if retired:
                info["delete"] = [{"id": row["id"], "name": row["name"]} for row in retired]
                count = len(current["accounts"])
                if not doc["accounts"] or (len(retired) > release.MASS_DELETE_FLOOR and 2 * len(retired) > count):
                    info["mass_delete"] = {"deleting": len(retired), "managed": count}
            return "bundle", info, transfer.digest(current), doc
        site_file = isinstance(doc, dict) and doc.get("format") == release.SITE_IMPORT_FORMAT
        if not isinstance(doc, dict) or (not site_file and (native._inspect(doc) or doc.get("skipped_shadows"))):
            raise transfer.TransferError("文件含无法核对的原生字段。")
        target = transfer.version(client)
        contract = release.verify_contract(sub2api_ref=target, current=True)
        if (contract.get("target_ref") or contract["refs"][release.SUB2API_REPO]) != target:
            raise transfer.TransferError("未能核对目标发行版。")
        report, empty = {}, set()
        runtime_bundle = {}
        if site_file:
            source_block = doc.get("source") or {}
            import official_cpa_runtime
            current_doc = release._read_direct_cpa_document(str(self.config))
            if official_cpa_runtime.available(current_doc) and not source_block.get("official_cpa_runtime"):
                raise transfer.TransferError("当前配置使用官方 CPA Runtime；站内导入文件缺少 official_cpa_runtime 执行块，会绕过逐路由绑定。请重新生成。")
            plan = release.read_site_import(doc, contract, report, empty, runtime_bundle=runtime_bundle)
        else:
            import tool
            plan = release.direct_plan(str(self.config), contract, report, max(1, int(tool.load_settings().get("default_concurrency") or 3)), empty_credential_scopes=empty, runtime_bundle=runtime_bundle)
        if runtime_bundle:
            import official_cpa_runtime
            official_cpa_runtime.require_ready(runtime_bundle)
        rows = [p["account"] for p in plan]
        active = [r for r in rows if r["extra"].get("cpa2sub2api_desired_status") != "inactive"]
        def equals(accounts):
            match = native.compare({"accounts": accounts, "proxies": []}, doc)
            return match["native_file_fields_match"]
        if not site_file and not equals(rows) and not equals(active):
            raise transfer.TransferError("文件与本机当前配置生成的 [16] 批次不一致。跨站请用源站导出的迁移包。")
        if runtime_bundle:
            import official_cpa_runtime
            official_cpa_runtime.export_bundle(runtime_bundle)
        rules = {"header_variable_open": contract.get("header_variable_open"),
                 "header_variables_unknown": contract.get("header_variable_known") is False,
                 "name_sync_extra_key": contract.get("name_sync_extra_key"),
                 "name_sync_unknown": contract.get("name_sync_known") is False}
        args = dict(backup_dir=str(self.output), rules=rules, empty_credential_scopes=empty,
                    mirror_upstreams=True, log=lambda *_: None)
        if site_file:
            args["enforce_concurrency"] = doc["source"]["enforce_concurrency"]
        preview = release.sync(client, plan, apply=False, **args)
        summary = preview["plan"]
        if summary.get("group_review_required"):
            raise transfer.TransferError("分组归属、状态或平台尚未核实，未生成同步确认票据。请核对分组预演。")
        warnings = {k: report[k] for k in ("unsupported_platform_headers", "filtered_header_entries",
                    "unrepresented_model_flags", "response_alias_mappings_unverified", "preserved_host_fields") if report.get(k)}
        info = {"accounts": len(rows), "active_file_accounts": len(active), "sync": summary, "conversion_limits": warnings}
        if preview.get("delete"):
            info["delete"] = preview["delete"]
        if preview.get("mass_delete"):
            info["mass_delete"] = preview["mass_delete"]
        args["expected_delete_ids"] = {row["id"] for row in preview.get("delete", [])}
        if runtime_bundle:
            args["_official_cpa_runtime_bundle"] = runtime_bundle
        return "config", info, transfer.digest([rows, preview, target]), (plan, args)

    def run(self, action, site, raw):
        if self.reload_targets:
            self.targets = self.reload_targets()
        if not isinstance(site, str) or not self.targets.get(site):
            raise transfer.TransferError("该站点未在本机配置可用的独立管理密钥。")
        client = self.targets[site]
        with self.lock:
            self.proposals = {k: v for k, v in self.proposals.items() if time.monotonic() - v[0] < 900}
            if action == "export":
                doc = transfer.capture(client)
                if transfer.digest(doc) != transfer.digest(transfer.capture(client)):
                    raise transfer.TransferError("两次读取的源配置有变化，请重新导出。")
                return doc
            if action == "preview":
                if isinstance(raw, str):
                    raw = parse_data(raw.lstrip("\ufeff"))
                mode, info, state, _ = self.prepare(client, raw)
                token = secrets.token_urlsafe(32)
                if len(self.proposals) >= 8:
                    self.proposals.pop(next(iter(self.proposals)))
                self.proposals[token] = (time.monotonic(), site, raw, state)
                return {"ticket": token, "mode": mode, "summary": info}
            confirm_mass_delete = isinstance(raw, dict) and raw.get("confirm_mass_delete") is True
            if confirm_mass_delete:
                raw = raw.get("ticket")
            if action != "apply" or not isinstance(raw, str):
                raise transfer.TransferError("请求无效。")
            proposal = self.proposals.pop(raw, None)
            if not proposal or proposal[1] != site:
                raise transfer.TransferError("请重新预演。")
            mode, info, state, payload = self.prepare(client, proposal[2])
            if not hmac.compare_digest(state, proposal[3]):
                raise transfer.TransferError("预演后的目标或源配置已变化，请重新预演。")
            if info.get("mass_delete") and not confirm_mass_delete:
                raise transfer.TransferError("批量删除上游账号需要单独确认，请重新预演。")
            if mode == "config":
                plan, args = payload
                runtime_bundle = args.pop("_official_cpa_runtime_bundle", None)
                args["allow_mass_delete"] = confirm_mass_delete
                result = release.sync(client, plan, apply=True, **args)
                if result.get("phase") != "complete":
                    raise transfer.TransferError("管理同步未通过写后核对，请检查目标和本机备份。")
                if runtime_bundle:
                    import official_cpa_runtime
                    try:
                        official_cpa_runtime.activate_bundle(runtime_bundle)
                    except official_cpa_runtime.OfficialRuntimeError:
                        raise transfer.TransferError("目标已同步，官方 CPA 暂存批次已变化，请重新预演后完成激活。") from None
                return {"verified": True, "writes": result["writes"], "scope": "menu18"}
            before = transfer.capture(client)
            if transfer.digest(before) != state:
                raise transfer.TransferError("目标在写入前发生变化，请重新预演。")
            return transfer.restore(client, payload, before, self.output)


def handler(work, port):
    address = "127.0.0.1:%d" % port
    token = secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, data, mime="application/json", download=False):
            raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            if download:
                self.send_header("Content-Disposition", 'attachment; filename="sub2api-transfer.private.json"')
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.headers.get("Host") != address:
                return self.reply(403, {})
            if self.path == "/session":
                from service_panel import installation_id
                if work.reload_targets:
                    work.targets = work.reload_targets()
                return self.reply(200, {"token": token, "sites": list(work.targets),
                                       "installation": installation_id() if work.reload_targets else None,
                                       "unavailable": [site for site, client in work.targets.items() if not client]})
            assets = {"/transfer": ("html", "text/html; charset=utf-8"), "/transfer.js": ("js", "text/javascript; charset=utf-8"),
                      "/transfer.css": ("css", "text/css; charset=utf-8")}
            if self.path not in assets:
                return self.reply(404, {})
            ext, mime = assets[self.path]
            self.reply(200, (ROOT / "transfer-ui" / ("transfer."+ext)).read_bytes(), mime)

        def do_POST(self):
            if (self.headers.get("Host") != address or self.headers.get("Origin") != "http://"+address
                    or not hmac.compare_digest(self.headers.get("X-Transfer-Token", ""), token)):
                return self.reply(403, {})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > LIMIT or self.headers.get_content_type() != "application/json":
                    return self.reply(400, {})
                data = parse_data(self.rfile.read(length))
                if self.path not in ("/export", "/preview", "/apply") or not isinstance(data, dict):
                    return self.reply(400, {})
                result = work.run(self.path[1:], data.get("site"), data.get("data"))
                self.reply(200, result, download=self.path == "/export")
            except transfer.TransferError as exc:
                self.reply(409, {"error": str(exc)})
            except (ValueError, TypeError, KeyError, OSError, release.SyncError, release.LocalFileError, release.ContractError, RecursionError):
                self.reply(400, {"error": "读取、校验或管理请求失败。请检查文件、网络及目标站权限。"})
    return Handler


def main():
    p = argparse.ArgumentParser(description="Sub2API 本机网页迁移")
    p.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    p.add_argument("--backup-dir", type=Path, default=ROOT / "out" / "site-transfer")
    p.add_argument("--port", type=int, default=17863, help="本机迁移端口（默认 17863）")
    args = p.parse_args()
    if not 1 <= args.port <= 65535:
        p.error("端口必须在 1 到 65535 之间。")
    targets = configured()
    work = Workbench(targets, args.config, args.backup_dir, reload_targets=configured)
    try:
        server = WorkbenchServer(("127.0.0.1", args.port), handler(work, args.port))
    except OSError as exc:
        p.exit(1, f"本机迁移端口 {args.port} 无法监听，可用 --port 指定其他端口。{exc}\n")
    print(f"本机迁移页面 http://127.0.0.1:{args.port}/transfer  可用目标 {sum(map(bool, targets.values()))} 个", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
