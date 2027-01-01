#!/usr/bin/env python3
"""CPA config.yaml -> Sub2API：生成前端导入文件，并可把目标实例同步成与 config.yaml 一致。

  生成导入文件（只读 config.yaml，不联系任何上游站点）：
    python build_sub2api_release.py --direct --config config.yaml --output out/generated-release.json

  预演同步（只读目标；逐类列出将 新增 / 更新 / 删除 / 恢复 的账号，每类最多 15 条，
  完整清单写到输出文件同目录的 sync-preview-report.json，不含密钥）：
    python build_sub2api_release.py --direct --config config.yaml --output out/generated-release.json --sync-preview

  执行同步（先备份；原位更新、删除 config.yaml 里已移除的上游、新增缺失的、绑定分组）：
    python build_sub2api_release.py --direct --config config.yaml --output out/generated-release.json --sync --yes

  目标地址与管理密钥的取值顺序：--target-url / --admin-key-file，其次环境变量 SUB2API_BASE_URL /
  SUB2API_ADMIN_KEY，最后 settings.json。同步开始时会打印本次连接的地址和它取自哪里。

正式转换每次读取 GitHub 上 CLIProxyAPI、CPAMP 和 Sub2API 的当前源码并绑定提交。
预演和同步同时核对目标版本。离线、字段发生不兼容变化或访问失败时停止。
"""
from __future__ import annotations

import argparse
from collections import Counter
import contextlib
import copy
import datetime as _dt
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import http.client
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SITE_IMPORT_FORMAT = "cpa2sub2api-site-import"
INACTIVE_STAGING_URL = "https://cpa2sub2api-inactive.invalid"

# ---------------------------------------------------------------------------
# 映射表：CPA 段 -> (Sub2API 平台常量名, 分组短名, OpenAI 上游协议)
# 平台的实际取值不写在这里，由线上 domain/constants.go 解析得到（见 verify_contract）。
# ---------------------------------------------------------------------------
SECTIONS = {
    "claude-api-key": ("PlatformAnthropic", "Claude", None),
    "codex-api-key": ("PlatformOpenAI", "Codex", "force_responses"),
    "gemini-api-key": ("PlatformGemini", "Gemini", None),
    "xai-api-key": ("PlatformGrok", "Grok", None),
    "openai-compatibility": ("PlatformOpenAI", "OpenAI", "force_chat_completions"),
}
GROUP_PREFIX = "CPA"

# 冷却分钟数。Sub2API 对普通 5xx 默认只记日志、不惩罚账号，坏上游会在每次请求时被重新
# 选中；而把 5xx 放进「自定义错误码」又会让一次 503 永久停用账号（截图里的
# "Custom error code 503"）。这里走第三条路：命中即只冷却出错的那个模型几分钟，到点自动恢复。
# 2026-11-22 在 Sub2API 0.2.24 上用假上游逐项实测：401/402/403/5xx/524 均为「账号保持
# active、只冷却该模型、请求自动换到下一个站」。
DIRECT_COOLDOWN_POLICY = {
    "cooldown_minutes": {"404": 3, "500": 3, "502": 3, "503": 5, "504": 3, "524": 3},
    "cooldown_any_body_statuses": ["401", "402", "403", "404", "500", "502", "503", "504", "524"],
}

# 本工具写进账号 extra 的键：同步时只改这些，目标实例自己的运行时键原样保留。
OWNED_EXTRA_KEYS = ("cpa2sub2api_source", "cpa_source_priority", "openai_responses_mode",
                    "openai_apikey_responses_websockets_v2_enabled")
OWNED_EXTRA_PREFIX = "cpa2sub2api_"
# 本工具写进账号 credentials 的键。同步只管这些；管理员在 Sub2API 后台里给账号另外配置的其它键
# 原样保留。Sub2API 的更新接口对非敏感键是整体替换（不带就删），所以保留的办法是把它们原样带回去；
# 敏感键（密钥、令牌）列表接口本来就不返回，服务端在更新时自己保留。
OWNED_CREDENTIAL_KEYS = ("api_key", "base_url", "model_mapping", "header_override_enabled", "header_overrides",
                         "temp_unschedulable_enabled", "temp_unschedulable_rules",
                         "custom_error_codes_enabled", "custom_error_codes")


class ContractError(RuntimeError):
    pass


class SourceMissing(ContractError):
    """线上明确回答「没有这个文件」（HTTP 404）。与取不到（网络不通、限流）是两回事。

    info 与 _fetch 成功时返回的说明同形：这个回答是本次联网得到的、5 分钟内刚得到过的，
    还是上一次联网时记下来的（离线或连不上时）。
    """

    def __init__(self, message: str, info: dict | None = None):
        super().__init__(message)
        self.info = dict(info or {})


class SyncError(RuntimeError):
    pass


class LocalFileError(RuntimeError):
    """使用者给的本机文件读不了或写不了（config.yaml、管理密钥文件、输出文件）。"""


class NativeProjectionError(LocalFileError):
    pass


CONFIG_HINT = (
    "请确认 --config 指向 CLIProxyAPI 的 config.yaml；如果容器内 /app/config.yaml 显示为目录，"
    "通常是宿主机 ./config.yaml 缺失时被 Docker 创建成了同名目录：请删除宿主机该目录并上传真正的文件。"
)
ADMIN_KEY_HINT = "请确认 --admin-key-file 的路径；文件里只放管理密钥本身。"


def _read_text(path: str, what: str, hint: str) -> str:
    """读使用者给的文本文件。读不了时给一句话的原因，不带文件内容，也不甩堆栈。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return handle.read()
    except UnicodeDecodeError:
        reason = "不是 UTF-8 编码的文本，请另存为 UTF-8"
    except OSError as error:
        if os.path.isdir(path):
            reason = "这是一个目录，不是文件"
        elif isinstance(error, FileNotFoundError):
            reason = "文件不存在"
        elif isinstance(error, PermissionError):
            reason = "没有读取权限"
        else:
            reason = type(error).__name__
    raise LocalFileError("%s读不了（%s）：%s。%s" % (what, reason, path, hint))


def _check_output_paths(inputs, outputs):
    protected = [os.path.realpath(path) for path in inputs if path]
    for path in filter(None, outputs):
        resolved = os.path.realpath(path)
        for previous in protected:
            same = os.path.normcase(resolved) == os.path.normcase(previous)
            if not same and os.path.exists(resolved) and os.path.exists(previous):
                try:
                    same = os.path.samefile(resolved, previous)
                except FileNotFoundError:
                    pass
            if same:
                raise LocalFileError("输入、网页导入、完整和脱敏文件以及同步报告必须使用不同路径。")
        protected.append(resolved)


def _install_windows_report(pending: str, destination: str) -> None:
    """Publish without clobbering the DACL of an existing or concurrently created report."""
    import ctypes
    from ctypes import wintypes

    replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    replace.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                        ctypes.c_void_p, ctypes.c_void_p)
    replace.restype = wintypes.BOOL
    if not os.path.exists(destination):
        # Only the empty template inherits the shared directory's DACL during serialization.
        template = os.path.join(os.path.dirname(pending), "initial.tmp")
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(destination), prefix=".cpa2sub2api-",
                                         suffix=".tmp", delete=False) as empty:
            fresh = empty.name
        try:
            os.rename(fresh, template)
        finally:
            if os.path.exists(fresh):
                os.unlink(fresh)
        with open(pending, "rb") as completed, open(template, "wb") as initial:
            shutil.copyfileobj(completed, initial)
            initial.flush()
            os.fsync(initial.fileno())
        try:
            os.rename(template, destination)  # Windows rename refuses to overwrite.
            return
        except FileExistsError:
            pass
    # Preserve the write permission required by the original open("w"), without truncating.
    os.close(os.open(destination, os.O_WRONLY | os.O_BINARY))
    if not replace(destination, pending, None, 0, None, None):
        raise ctypes.WinError(ctypes.get_last_error())


def _install_posix_report(pending: str, destination: str) -> None:
    try:
        os.link(pending, destination)
    except FileExistsError:
        with os.fdopen(os.open(destination, os.O_WRONLY), "wb") as original:
            current = os.fstat(original.fileno())
            staged = os.stat(pending)
            if (staged.st_uid, staged.st_gid) != (current.st_uid, current.st_gid):
                os.chown(pending, current.st_uid, current.st_gid)
            if hasattr(os, "listxattr"):
                acl = "system.posix_acl_access"
                if acl in os.listxattr(original.fileno()):
                    os.setxattr(pending, acl, os.getxattr(original.fileno(), acl))
                elif acl in os.listxattr(pending):
                    os.removexattr(pending, acl)
            os.chmod(pending, stat.S_IMODE(current.st_mode))
            os.replace(pending, destination)
    else:
        os.unlink(pending)


def _write_json(path: str, data, what: str, *, explicit_report: bool = False) -> None:
    """写一个输出文件。写不了时给一句话的原因。"""
    with _atomic_json_file(path, what, explicit_report=explicit_report) as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


@contextlib.contextmanager
def _atomic_json_file(path: str, what: str, *, explicit_report: bool = False):
    pending = private_stage = None
    try:
        destination = os.path.realpath(path)
        directory = os.path.dirname(destination)
        if not explicit_report:
            os.makedirs(directory, exist_ok=True)
        if explicit_report:
            private_stage = tempfile.TemporaryDirectory(prefix=".cpa2sub2api-", dir=directory)
        if explicit_report and os.name != "nt":
            os.chmod(private_stage.name, 0o700)
            # Obtain normal creation permissions in the destination directory while the file is empty.
            fresh = os.path.join(directory, ".cpa2sub2api-" + uuid.uuid4().hex + ".tmp")
            output = open(fresh, "x", encoding="utf-8", newline="\n")
            pending = fresh
            staged = os.path.join(private_stage.name, "report.tmp")
            try:
                os.replace(pending, staged)
            except BaseException:
                output.close()
                raise
            pending = staged
        else:
            if private_stage is not None:
                import admin_io
                directory = admin_io.private_directory(private_stage.name)
            output = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=directory,
                                                 prefix=".cpa2sub2api-", suffix=".tmp", delete=False)
        with output as handle:
            if pending is None:
                pending = handle.name
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        if explicit_report and os.name == "nt":
            _install_windows_report(pending, destination)
        elif explicit_report:
            _install_posix_report(pending, destination)
        else:
            os.replace(pending, destination)
        pending = None
    except OSError as error:
        reason = "没有写入权限" if isinstance(error, PermissionError) else type(error).__name__
        raise LocalFileError("%s写不了（%s）：%s。请确认这个目录存在且当前用户可写；在容器里运行时，"
                             "挂载进来的目录要属于容器内用户（uid 1000）。" % (what, reason, path))
    finally:
        if pending is not None and os.path.exists(pending):
            os.unlink(pending)
        if private_stage is not None:
            private_stage.cleanup()


_SECRET_FIELD_NAMES = {"api_key", "access_token", "refresh_token", "id_token", "session_token", "password", "secret",
                       "authorization", "x-api-key", "cookie", "proxy-authorization"}
_SECRET_TOKEN = re.compile(r"sk-[A-Za-z0-9_\-]{8,}|AIza[0-9A-Za-z_\-]{20,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}(?:\.[A-Za-z0-9_\-]+)?")
_URL_WITH_PARTS = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*://)([^/?#]*)([^?#]*)(\?[^#]*)?(#.*)?$")


def _redact_text(value: str) -> str:
    """字符串里的密钥：整串或夹在别的文字里（如 Bearer sk-…）都替换；网址去掉用户名口令和查询参数。"""
    found = _URL_WITH_PARTS.match(value.strip())
    if found:
        scheme, authority, path, query, _fragment = found.groups()
        if "@" in authority:
            authority = "<redacted>@" + authority.rsplit("@", 1)[1]
        value = scheme + authority + path + ("?<redacted>" if query else "")
    return _SECRET_TOKEN.sub("<redacted>", value)


_TOKEN_LIKE = re.compile(r"(?i)\bbearer\s+\S+|[A-Za-z0-9_\-+/=.]{20,}")
_URL_IN_TEXT = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s\"'<>]+")


def _redact_urls_in(value) -> str:
    """一段文字里夹着的网址：逐个去掉用户名口令和查询参数（错误原文里常带着完整的请求地址）。"""
    return _URL_IN_TEXT.sub(lambda found: _redact_text(found.group(0)), str(value or ""))


def _scrub_upstream_text(value) -> str:
    """上游返回的错误原文，进终端和同步报告之前先清洗。

    里面可能带着各种形态的令牌，不只是 sk- / AIza / eyJ 开头的那几种。这段文字只用来让人看出
    大致原因，所以从严：Bearer 后面的内容、任何 20 个字符以上的连续字母数字串一律抹掉。
    """
    return _TOKEN_LIKE.sub("<redacted>", _SECRET_TOKEN.sub("<redacted>", str(value or "")))


def _redact(value, _inside_headers: bool = False):
    """脱敏副本用：只留下核对结构需要的内容。

    请求头覆写的值一律不留（头名保留）：自定义的头名看不出里面是不是密钥。
    """
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            name = str(key).lower()
            if _inside_headers or name in _SECRET_FIELD_NAMES:
                out[key] = "<redacted>"
            else:
                out[key] = _redact(item, name in ("header_overrides", "headers"))
        return out
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


# ---------------------------------------------------------------------------
# 线上契约：字段名、平台取值、请求头规则都从 GitHub 上的源码读
# ---------------------------------------------------------------------------
SUB2API_REPO = os.environ.get("SUB2API_REPO", "").strip() or "Wei-Shaw/sub2api"
CPA_REPO = os.environ.get("CPA_REPO", "").strip() or "router-for-me/CLIProxyAPI"
CPAMP_REPO = os.environ.get("CPAMP_REPO", "").strip() or "cpamp-hq/cpamp"
CPAMP_REF = os.environ.get("CPAMP_REF", "") or "latest"
PRIORITY_FORMS = {
    "frontend/src/components/account/CreateAccountModal.vue": "form.priority",
    "frontend/src/components/account/EditAccountModal.vue": "form.priority",
    "frontend/src/components/account/BulkEditAccountModal.vue": "priority",
}
CACHE_DIR = os.path.join(HERE, ".upstream_cache", "direct")
FRESH_SECONDS = 300

# (仓库, 路径) -> 该文件里必须能找到的字面量。找不到 = 上游改名或删除了本工具依赖的字段。
REQUIRED_TOKENS = {
    (SUB2API_REPO, "backend/internal/handler/admin/account_data.go"): [
        '"sub2api-data"', 'json:"accounts"', 'json:"proxies"', 'json:"name"', 'json:"notes,omitempty"',
        'json:"platform"', 'json:"type"', 'json:"credentials"', 'json:"extra,omitempty"',
        'json:"concurrency"', 'json:"priority"', 'json:"auto_pause_on_expired,omitempty"',
        'json:"skip_default_group_bind"'],
    (SUB2API_REPO, "backend/internal/service/account.go"): [
        '"model_mapping"', '"base_url"', '"api_key"', '"temp_unschedulable_enabled"',
        '"temp_unschedulable_rules"', '"custom_error_codes_enabled"', '"custom_error_codes"',
        'json:"error_code"', 'json:"keywords"', 'json:"duration_minutes"', 'json:"description"',
        'json:"scope,omitempty"', 'TempUnschedScopeModel   = "model"',
        '"openai_apikey_responses_websockets_v2_enabled"'],
    (SUB2API_REPO, "backend/internal/service/account_header_override.go"): [
        '"header_override_enabled"', '"header_overrides"', "headerOverrideBlockedNames",
        "func (a *Account) IsHeaderOverrideEligible()"],
    (SUB2API_REPO, "backend/internal/pkg/openai_compat/upstream_capability.go"): [
        '"openai_responses_mode"', '"force_responses"', '"force_chat_completions"'],
    (SUB2API_REPO, "backend/internal/domain/constants.go"): [
        "PlatformAnthropic", "PlatformOpenAI", "PlatformGemini", "PlatformGrok", 'AccountTypeAPIKey'],
    (SUB2API_REPO, "backend/internal/handler/admin/account_handler.go"): [
        'json:"group_ids"', 'json:"confirm_mixed_channel_risk"', 'json:"account_ids"',
        'json:"schedulable"', 'json:"expires_at"'],
    (SUB2API_REPO, "backend/internal/server/routes/admin.go"): [
        'accounts.GET("", ', 'accounts.POST("", ', 'accounts.PUT("/:id", ', 'accounts.DELETE("/:id", ',
        'accounts.POST("/batch", ', 'accounts.POST("/bulk-update", ', 'accounts.POST("/batch-clear-error", ',
        'accounts.GET("/data", ', 'groups.GET("/all", ', 'groups.POST("", '],
    # CPA 的 yaml 标签常带 ",omitempty"，所以只核对到键名为止（不含结尾引号）。
    (CPA_REPO, "internal/config/config_types.go"): [
        'yaml:"api-key"', 'yaml:"base-url', 'yaml:"priority', 'yaml:"models', 'yaml:"alias',
        'yaml:"headers', 'yaml:"excluded-models', 'yaml:"request-scoped-errors', 'yaml:"websockets',
        'yaml:"api-key-entries', 'yaml:"status', 'yaml:"match', 'yaml:"action'],
    (CPA_REPO, "internal/config/config.go"): [
        'yaml:"claude-api-key"', 'yaml:"codex-api-key"', 'yaml:"gemini-api-key"',
        'yaml:"openai-compatibility"'],
}
# 可缺：只影响可选能力，缺了给提示不阻断。
OPTIONAL_TOKENS = {
    (CPA_REPO, "internal/config/config_types.go"): ['yaml:"disabled'],
    (CPA_REPO, "internal/config/config.go"): ['yaml:"xai-api-key"'],
}
# CPA 新布局（api-keys.<provider>[].keys[]）与旧段名的对应关系，从这个文件里解析，不写死。
CPA_LAYOUT_FILE = "internal/config/config_v8.go"
# Sub2API 0.2.25 起，请求头覆写值里的 {{名字}} 是「变量」：保存时校验语法，转发时替换成网关内部
# 身份。变量的起始记号从这个文件里解析；目标版本没有这个文件 = 该版本没有变量功能。
SUB2API_HEADER_VARS_FILE = "backend/internal/service/account_header_override_vars.go"
SUB2API_ACCOUNT_HANDLER_FILE = "backend/internal/handler/admin/account_handler.go"


def _write_cache(path: str, text: str) -> bool:
    """原子地写一个缓存文件。写不了（目录只读、磁盘满）返回 False，不影响本次运行。"""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", delete=False,
                                         dir=os.path.dirname(os.path.abspath(path)), suffix=".tmp") as handle:
            temporary = handle.name
            handle.write(text)
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                if attempt == 3 or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(0.01 * (attempt + 1))
        return True
    except OSError:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        return False


def _fetch(url: str, *, offline: bool = False, timeout: int = 30, final_url: bool = False):
    """取一个公开 URL。在线成功就刷新缓存；失败时用上一次成功的缓存并说明日期。

    没有内置快照：既取不到线上、也没有缓存时直接报错，绝不拿一份写死的旧数据顶替。
    线上明确回答没有这个文件时抛 SourceMissing，并把这个回答记下来（见函数里的说明）。
    缓存只是断网时的后备：缓存目录建不了、写不进（例如程序目录只读）都不影响在线取到的结果，
    这时返回的说明里带 "cache_saved": False。
    返回 (text, {"source": "online"|"cache", "fetched_at": iso})。5 分钟内刚核对过、本次没有
    重新下载的，来源仍记为 "online"，另带 "reused": True。
    """
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
    except OSError:
        pass
    slot = os.path.join(CACHE_DIR, hashlib.sha256(url.encode()).hexdigest()[:24])
    meta_path, body_path = slot + ".json", slot + ".txt"
    # 元数据和正文要成对读到才算有缓存；任何一个读不了都当作没有。
    meta, cached = {}, None
    try:
        with open(meta_path, encoding="utf-8") as handle:
            loaded = json.load(handle)
        with open(body_path, encoding="utf-8", newline="") as handle:
            body = handle.read()
        if (isinstance(loaded, dict) and loaded.get("missing") is not True
                and ("body_sha256" not in loaded or loaded["body_sha256"] == hashlib.sha256(body.encode()).hexdigest())):
            meta, cached = loaded, body
    except (OSError, ValueError):
        meta, cached = {}, None
    # 上一次联网时线上明确回答「没有这个文件」的记录（只有元数据、没有正文）。记下它，离线或连不上时
    # 才能得出和上次联网一样的结论（例如「目标版本没有发行版标签」「这个版本还没有变量功能」），
    # 而不是把「没有」误当成「取不到」。
    absent = {}
    if cached is None:
        try:
            with open(meta_path, encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict) and loaded.get("missing") is True:
                absent = loaded
        except (OSError, ValueError):
            absent = {}
    try:
        checked = float((meta or absent).get("checked") or 0)
    except (TypeError, ValueError):
        checked = 0.0
    error = "offline"
    missing_message = "线上没有 %s（HTTP 404）。" % url
    # 5 分钟内刚核对过的文件直接用（GitHub raw 自身的缓存期也是 5 分钟），避免一次操作里
    # 预演、执行、读回各取一遍而被限流；超过 5 分钟一定重新联网核对。
    if not offline and cached is not None and 0 <= time.time() - checked < FRESH_SECONDS:
        return cached, {"source": "online", "fetched_at": meta.get("fetched_at"), "reused": True}
    if not offline and absent and 0 <= time.time() - checked < FRESH_SECONDS:
        raise SourceMissing(missing_message, {"source": "online", "fetched_at": absent.get("fetched_at"), "reused": True})
    if not offline:
        request = urllib.request.Request(url, headers={"User-Agent": "curl/8", "Accept": "*/*"})
        if cached is not None and isinstance(meta.get("etag"), str) and meta["etag"] and not final_url:
            request.add_header("If-None-Match", meta["etag"])
        text = fresh = None
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                text = response.geturl() if final_url else raw.decode("utf-8", "replace")
                fresh = {"url": url, "etag": response.headers.get("ETag") or "", "checked": time.time(),
                         "fetched_at": _dt.datetime.now(_dt.timezone.utc).isoformat()}
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 304 and cached is not None:
                meta["checked"] = time.time()
                meta["body_sha256"] = hashlib.sha256(cached.encode()).hexdigest()
                info = {"source": "online", "fetched_at": meta.get("fetched_at")}
                if not _write_cache(meta_path, json.dumps(meta)):
                    info["cache_saved"] = False
                return cached, info
            error = "HTTP %s" % exc.code
        except (urllib.error.URLError, OSError, TimeoutError, ValueError, http.client.HTTPException) as exc:
            # http.client.HTTPException 包括响应读到一半连接断开（IncompleteRead）：同样回落到缓存。
            error = type(exc).__name__ + ": " + str(getattr(exc, "reason", exc))[:120]
        if text is not None:
            # 更新旧缓存前先绑定原正文，防止写到一半留下可以误用的旧 ETag。
            if cached is not None and "body_sha256" not in meta:
                meta["body_sha256"] = hashlib.sha256(cached.encode()).hexdigest()
                if not _write_cache(meta_path, json.dumps(meta)):
                    return text, {"source": "online", "fetched_at": fresh["fetched_at"], "cache_saved": False}
            fresh["body_sha256"] = hashlib.sha256(text.encode()).hexdigest()
            saved = _write_cache(body_path, text) and _write_cache(meta_path, json.dumps(fresh))
            info = {"source": "online", "fetched_at": fresh["fetched_at"]}
            if not saved:
                info["cache_saved"] = False
            return text, info
    if error == "HTTP 404":
        stamp = _dt.datetime.now(_dt.timezone.utc).isoformat()
        saved = _write_cache(meta_path, json.dumps({"url": url, "missing": True, "checked": time.time(), "fetched_at": stamp}))
        info = {"source": "online", "fetched_at": stamp}
        if not saved:
            info["cache_saved"] = False
        raise SourceMissing(missing_message, info)
    if cached is not None:
        return cached, {"source": "cache", "fetched_at": meta.get("fetched_at"), "error": error}
    if absent:
        # 离线，或这次连不上：沿用上一次联网时线上的回答，并带上那是什么时候的回答。
        raise SourceMissing(missing_message, {"source": "cache", "fetched_at": absent.get("fetched_at"), "error": error})
    if offline:
        raise ContractError("--offline 只使用上一次联网时取到的内容，而本机没有 %s 的缓存。请先联网运行一次。" % url)
    raise ContractError("取不到 %s（%s），本机也没有上一次成功的缓存。请检查到 GitHub 的网络后重试。" % (url, error))


def _latest_release_tag(repo: str, offline: bool, *, require_online: bool = False):
    """最新 release 的 tag。走 releases/latest 的跳转，不占 GitHub API 配额。"""
    fetch = _current_github_text if require_online else _fetch
    final, info = fetch("https://github.com/%s/releases/latest" % repo, offline=offline, final_url=True)
    if require_online and not final.lower().startswith(("https://github.com/%s/releases/tag/" % repo).lower()):
        raise ContractError("GitHub release resolved outside the requested repository")
    match = re.search(r"/releases/tag/([^/?#]+)$", final.strip())
    if not match:
        raise ContractError("无法从 %s 的 releases/latest 解析出最新版本号" % repo)
    return match.group(1), info


def _go_string_consts(text: str) -> dict:
    return dict(re.findall(r'^\s*(\w+)\s*(?:[\w.]+\s*)?=\s*"([^"]*)"', text, flags=re.M))


def _request_scope_template(source):
    constants = _go_string_consts(source)
    accepted = re.search(r"\bheaderOverrideVariableNames\s*=\s*map\[string\]struct\{\}\s*\{(.*?)\n\}", source, re.S)
    opening = constants.get("headerOverrideVarOpen")
    closing = constants.get("headerOverrideVarClose")
    if not (opening and closing and accepted):
        return None
    names = []
    for key in ("HeaderOverrideVarUserID", "HeaderOverrideVarAPIKeyID", "HeaderOverrideVarRequestID"):
        if not (constants.get(key) and re.search(r"\b" + key + r"\s*:", accepted[1]) and re.search(r"\bcase\s+" + key + r"\s*:", source)):
            return None
        names.append(constants[key])
    return "/".join(opening + name + closing for name in names)


def _function_body(text: str, signature: str) -> str:
    """signature 所在函数的源码（到下一个顶层 func 为止）。只认带 `{` 的定义行，不认注释里的提及。"""
    start = 0
    while True:
        start = text.find(signature, start)
        if start < 0:
            return ""
        end = text.find("\nfunc ", start + len(signature))
        body = text[start:end if end > 0 else len(text)]
        if "{" in body.split("\n", 1)[0]:
            return body
        start += len(signature)


def _form_priority_minimum(body: str, model: str, path: str) -> int:
    inputs = [tag for tag in re.findall(r"<input\b[^>]*>", body, re.S)
              if re.search(r'\bv-model\.number\s*=\s*"' + re.escape(model) + r'"', tag)]
    floors = [re.search(r'\smin\s*=\s*"(\d+)"', tag) for tag in inputs]
    if not floors or not all(floors):
        raise ContractError("%s 无法核对账号 priority 输入框的整数下限。" % path)
    return max(1, *(int(match.group(1)) for match in floors))


def _current_github_text(url, *, offline=False, final_url=False):
    if offline:
        raise ContractError("正式转换需要在线读取 GitHub 源码。")
    request = urllib.request.Request(url, headers={"User-Agent": "cpa2sub2api-source-contract"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.geturl() if final_url else response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 404:
            raise SourceMissing("GitHub 源文件不存在：" + url, {"source": "online"}) from None
        raise ContractError("读取 GitHub 源码失败：HTTP %s %s" % (exc.code, url)) from None
    except (OSError, UnicodeError, http.client.HTTPException) as exc:
        # Distinguish TLS validation errors from ordinary transport failures.
        kind = type(getattr(exc, "reason", exc)).__name__
        if kind in ("SSLCertVerificationError", "SSLError"):
            raise ContractError("读取 GitHub 源码失败：SSLerror %s" % url) from None
        raise ContractError("读取 GitHub 源码失败：%s %s" % (type(exc).__name__, url)) from None
    return text, {"source": "online", "fetched_at": _dt.datetime.now(_dt.timezone.utc).isoformat()}


def _pinned_source_ref(kind):
    """Return an explicitly pinned upstream commit when the operator opted in.

    The config-sync image carries an image-build commit in its environment so
    that it can describe itself.  That value must not silently pin normal
    generation; only the runtime-binary fallback (which sets the explicit allow
    switch together with the live runtime's commit) may do that.
    """
    name = kind.upper() + "_SOURCE_REF"
    ref = os.environ.get(name, "").strip()
    if not ref:
        return None
    allowed = os.environ.get("CPA2SUB2API_ALLOW_SOURCE_PIN", "").strip().lower()
    if allowed not in {"1", "true", "yes"}:
        return None
    if not re.fullmatch(r"[0-9a-f]{40}", ref):
        raise ContractError("%s 固定源码 ref 必须是 40 位小写 commit" % name)
    return ref


def _current_revisions(sub2api_ref, cpa_ref=None, cpamp_ref=None):
    import dynamic_source_contract as dynamic
    refs = {}
    try:
        for repo in (CPA_REPO, CPAMP_REPO, SUB2API_REPO):
            if repo == CPA_REPO:
                ref = cpa_ref or _pinned_source_ref("cpa") or "HEAD"
            elif repo == CPAMP_REPO:
                ref = cpamp_ref or _pinned_source_ref("cpamp") or CPAMP_REF
            else:
                ref = "HEAD"
            refs[repo] = dynamic.resolve_revision({"repo": repo, "ref": ref})["commit"]
        target = dynamic.resolve_revision({"repo": SUB2API_REPO, "ref": sub2api_ref})["commit"] if sub2api_ref else refs[SUB2API_REPO]
    except dynamic.ContractError as exc:
        raise ContractError("无法核对 GitHub 提交：" + str(exc)) from None
    return refs, target


def verify_contract(*, sub2api_ref: str | None = None, offline: bool = False, current: bool = False,
                    cpa_ref: str | None = None, cpamp_ref: str | None = None) -> dict:
    if not current:
        return _read_contract(sub2api_ref, offline)
    if offline:
        if os.environ.get("CPA2SUB2API_ALLOW_CACHED_CONTRACTS") == "1":
            return _read_contract(sub2api_ref, True)
        raise ContractError("正式转换需要在线读取 GitHub 源码，离线缓存仅供诊断。")
    heads, target = _current_revisions(sub2api_ref, cpa_ref=cpa_ref, cpamp_ref=cpamp_ref)
    current_contract = _read_contract(None, False, heads, heads[SUB2API_REPO])
    if target == heads[SUB2API_REPO]:
        current_contract["target_ref"] = sub2api_ref
        return current_contract
    return _read_contract(sub2api_ref, False, heads, target)


# Source paths are relative to the exact commit resolved for this build, never
# to an independently selected branch or to a sibling checkout.
_ROUTE_HEADER_PATHS = (
    "backend/internal/util/responseheaders/responseheaders.go",
    "backend/internal/config/config.go",
    "backend/internal/service/response_header_filter.go",
    "backend/internal/service/openai_gateway_service.go",
    "backend/internal/service/openai_gateway_passthrough.go",
    "backend/internal/service/openai_gateway_response_handling.go",
)


def _route_header_contract(texts):
    """Describe source defaults only. Deployments can override them independently."""
    def invalid():
        raise ContractError("无法从本次 Sub2API 源码确认响应头白名单，需复核渠道学习范围。")

    name = "x-cpa-route-id"
    code = {key: re.sub(r'//[^\n]*|/\*.*?\*/', '', val, flags=re.S) for key, val in texts.items()}
    short = {key: re.sub(r'\s+', '', val) for key, val in code.items()}
    for file, markers in {
        'responseheaders.go': ('ifcfg.Enabled{', 'rangecfg.AdditionalAllowed{', 'rangecfg.ForceRemove{',
                               'filter.forceRemove[lower]', 'filter.allowed[lower]'),
        'response_header_filter.go': ('responseheaders.CompileHeaderFilter(cfg.Security.ResponseHeaders)',),
        'openai_gateway_service.go': ('responseHeaderFilter:compileResponseHeaderFilter(cfg)',),
        'openai_gateway_passthrough.go': ('writeOpenAIPassthroughResponseHeaders(', 's.responseHeaderFilter)',
                                          'responseheaders.WriteFilteredHeaders(dst,src,filter)'),
        'openai_gateway_response_handling.go': ('responseheaders.WriteFilteredHeaders(', 's.responseHeaderFilter)'),
    }.items():
        if any(marker not in short.get(file, '') for marker in markers):
            invalid()
    match = re.search(r'(?ms)^\s*var\s+defaultAllowed\s*=\s*map\[string\]struct\s*\{\s*\}\s*\{(.*?)^\s*\}',
                      code.get('responseheaders.go', ''))
    if not match:
        invalid()
    body = match.group(1)
    entries = re.findall(r'"([a-zA-Z0-9-]+)"\s*:\s*\{\s*\}\s*,', body)
    if not entries or re.sub(r'"[a-zA-Z0-9-]+"\s*:\s*\{\s*\}\s*,', '', body).strip():
        invalid()
    defaults = short.get('config.go', '')

    def field(key, pattern):
        values = re.findall(r'viper\.SetDefault\("security\.response_headers\.' + key + r'",(' + pattern + r')\)', defaults)
        if len(values) != 1:
            invalid()
        return values[0]

    enabled = field('enabled', r'true|false') == 'true'
    def listed(key, header):
        value = field(key, r'\[\]string\{(?:"[a-zA-Z0-9-]+"(?:,|(?=\})))*\}')
        return header in [v.lower() for v in re.findall(r'"([^"]+)"', value)]

    def permitted(header):
        extra = listed('additional_allowed', header)
        removed = listed('force_remove', header)
        return (header in entries or (enabled and extra)) and not (enabled and removed)

    retry_header = 'x-cpa-image-retried'
    return {"header": name, "default_allowed": permitted(name), "enabled_by_default": enabled,
            "image_retry_header": retry_header, "image_retry_default_allowed": permitted(retry_header),
            "configurable": True, "source_only": True}


def _stream_keepalive_contract(source):
    """Read gateway configuration from the same revision as the response filter."""
    def invalid():
        raise ContractError("无法核验 Sub2API 保活字段、环境映射或取值范围，请复核本次上游源码。")

    code = re.sub(r'//[^\n]*|/\*.*?\*/', '', source, flags=re.S)
    compact = re.sub(r'\s+', '', code)
    if ('viper.AutomaticEnv()' not in compact or 'viper.AllowEmptyEnv(true)' in compact or
            'viper.SetEnvKeyReplacer(strings.NewReplacer(".","_"))' not in compact):
        invalid()
    settings = {}
    for name in ('stream_keepalive_interval', 'image_stream_keepalive_interval',
                 'image_nonstream_keepalive_interval'):
        fields = re.findall(r'(?m)^\s*(\w+)\s+int\s+\x60mapstructure:"' + name + r'"\x60', code)
        defaults = re.findall(r'viper\.SetDefault\("gateway\.' + name + r'",(\d+)\)', compact)
        if len(fields) != 1 or len(defaults) != 1:
            invalid()
        field = re.escape('c.Gateway.' + fields[0])
        bounds = re.findall('if' + field + r'!=0&&\(' + field + r'<(\d+)\|\|' + field + r'>(\d+)\)\{return', compact)
        if len(bounds) != 1 or not re.search('if' + field + r'<0\{return', compact):
            invalid()
        lower, upper = map(int, bounds[0])
        default = int(defaults[0])
        if not 0 < lower <= upper or (default and not lower <= default <= upper):
            invalid()
        settings['GATEWAY_' + name.upper()] = {'default': default, 'min': lower, 'max': upper, 'allow_zero': True}
    return settings


def _read_route_header_contract(commit, fetch, sources):
    from concurrent.futures import ThreadPoolExecutor
    def load(path):
        url = "https://raw.githubusercontent.com/%s/%s/%s" % (SUB2API_REPO, commit, path)
        text, info = fetch(url, offline=False)
        return path, text, dict(info, what="%s@%s:%s" % (SUB2API_REPO, commit, path))

    with ThreadPoolExecutor(max_workers=3) as workers:
        rows = list(workers.map(load, _ROUTE_HEADER_PATHS))
    result = _route_header_contract({path.rsplit('/', 1)[-1]: text for path, text, _ in rows})
    result['keepalive'] = _stream_keepalive_contract(next(text for path, text, _ in rows if path.endswith('/config/config.go')))
    sources.extend(info for _, _, info in rows)
    return dict(result, commit=commit)


def _read_contract(sub2api_ref, offline, current_heads=None, target_commit=None):
    """到线上核对本工具用到的全部字段名，并解析出平台取值与请求头规则。

    sub2api_ref 为空 = 用最新 release（VPS 上 :latest 镜像实际运行的版本）；同步时传入
    目标实例上报的版本，核对的就是目标正在运行的那一版源码。
    """
    notes, sources = [], []
    refs = {}
    current = bool(current_heads)
    fetch = _current_github_text if current else _fetch
    fetched_early = {}      # 探测时已经取到的内容：后面核对同一个文件时直接用，不再取第二遍
    cpa_session_placeholder = None
    route_header = None
    if current:
        refs = dict(current_heads)
        refs[SUB2API_REPO] = target_commit
        route_header = _read_route_header_contract(target_commit, fetch, sources)
        if not route_header["default_allowed"]:
            notes.append("Sub2API 源码默认不透传 x-cpa-route-id。缺少可信渠道标识时，过滤器仅按会话窗口学习。")
        if not route_header["image_retry_default_allowed"]:
            notes.append("Sub2API 源码默认不透传 x-cpa-image-retried。双层图片回退前需验证实际链路或指定唯一回退层。")
        path = "internal/util/header_helpers.go"
        helper, info = fetch("https://raw.githubusercontent.com/%s/%s/%s" % (CPA_REPO, refs[CPA_REPO], path))
        token = re.search(r'\btarget\s*:=\s*"(\$[^"\\]+)"', _function_body(helper, "func replaceCPASessionID("))
        if not token or "replaceCPASessionID(val, sessionID)" not in _function_body(helper, "func extractCustomHeaders("):
            raise ContractError("无法从 CPA 当前源码确认请求头内嵌会话变量，已停止转换。")
        cpa_session_placeholder = token.group(1)
        sources.append(dict(info, what=CPA_REPO + ":" + path))
        path = "apps/web/src/entities/config/sections.ts"
        section_text, info = fetch("https://raw.githubusercontent.com/%s/%s/%s" % (CPAMP_REPO, refs[CPAMP_REPO], path))
        import cpamp_contract
        cpamp = cpamp_contract._Sources({path: section_text})
        section_hint = cpamp_contract._section_hint(cpamp, [{"legacy": [section]} for section in SECTIONS])
        if not section_hint or not set(SECTIONS).issubset(section_hint[1]):
            raise ContractError("CPAMP 当前源码无法核对正式转换使用的提供方配置段。")
        sources.append(dict(info, what=CPAMP_REPO + ":" + path))
    elif sub2api_ref:
        refs[SUB2API_REPO] = sub2api_ref
        if sub2api_ref != "main":
            # 目标自行编译、版本号在 GitHub 上没有对应标签时，改用最新发行版核对。只有线上明确回答
            # 「没有这个标签」才这样做；网络不通不算，那种情况照常报错，不拿别的版本顶替。
            # 在取其它文件之前就定下来，避免一半文件来自目标版本、一半来自最新版。
            probe = next(path for (repo, path) in REQUIRED_TOKENS if repo == SUB2API_REPO)
            probe_url = "https://raw.githubusercontent.com/%s/%s/%s" % (SUB2API_REPO, sub2api_ref, probe)
            try:
                fetched_early[probe_url] = _fetch(probe_url, offline=offline)
            except SourceMissing as absent:
                sources.append(dict(absent.info, what="%s@%s（没有这个标签）" % (SUB2API_REPO, sub2api_ref)))
                refs[SUB2API_REPO], info = _latest_release_tag(SUB2API_REPO, offline)
                sources.append(dict(info, what="sub2api latest release"))
                notes.append("目标版本 %s 在 GitHub 上没有对应的发行版标签（例如自行编译的版本），改用最新发行版 %s 核对"
                             % (sub2api_ref, refs[SUB2API_REPO]))
    else:
        refs[SUB2API_REPO], info = _latest_release_tag(SUB2API_REPO, offline)
        sources.append(dict(info, what="sub2api latest release"))
    cpa_release_known = layout_known = True
    try:
        if current:
            sources.extend({"source": "online", "what": repo + " HEAD"} for repo in current_heads)
        else:
            refs[CPA_REPO], info = _latest_release_tag(CPA_REPO, offline)
            sources.append(dict(info, what="CLIProxyAPI latest release"))
    except ContractError as exc:
        if current:
            raise
        refs[CPA_REPO] = "main"
        cpa_release_known = False       # 回执里的 online 据此为 false：这次核对用的不是最新发行版
        notes.append("没能确定 CLIProxyAPI 的最新发行版（%s），改按主干 main 的源码核对" % str(exc)[:60])
    priority_minimum = 1
    for path, model in PRIORITY_FORMS.items():
        url = "https://raw.githubusercontent.com/%s/%s/%s" % (SUB2API_REPO, refs[SUB2API_REPO], path)
        try:
            body, info = fetch(url, offline=offline)
        except ContractError:
            if not offline:
                raise
            notes.append("离线快照缺少 %s，使用已核实的账号优先级下限 1。" % path)
            continue
        sources.append(dict(info, what="%s@%s:%s" % (SUB2API_REPO, refs[SUB2API_REPO], path)))
        priority_minimum = max(priority_minimum, _form_priority_minimum(body, model, path))
    texts, missing = {}, []
    for (repo, path), tokens in REQUIRED_TOKENS.items():
        url = "https://raw.githubusercontent.com/%s/%s/%s" % (repo, refs[repo], path)
        text, info = fetched_early.pop(url, None) or fetch(url, offline=offline)
        sources.append(dict(info, what="%s@%s:%s" % (repo, refs[repo], path)))
        texts[(repo, path)] = text
        for token in tokens:
            if token not in text:
                missing.append("%s@%s %s 中找不到 %s" % (repo, refs[repo], path, token))
        for token in OPTIONAL_TOKENS.get((repo, path), ()):
            if token not in text:
                notes.append("%s %s 中已没有 %s（不影响本次生成）" % (repo, path, token))
    if missing:
        raise ContractError(
            "线上源码与本工具依赖的字段不再一致，已停止，未生成任何文件：\n  - " + "\n  - ".join(missing)
            + "\n这表示上游改名或删除了字段。请更新 cpa2sub2api 后再生成。")

    constants = _go_string_consts(texts[(SUB2API_REPO, "backend/internal/domain/constants.go")])
    platforms = {name: constants[name] for name, _g, _m in SECTIONS.values() if name in constants}
    unparsed = sorted({name for name, _g, _m in SECTIONS.values()} - set(platforms))
    if unparsed:
        # 常量名还在、取值却读不出来（写法变了）：必须停。漏掉一个平台，对应类型的上游整段不生成，
        # 同步时还会被当成「config.yaml 里已删除」而把目标上的账号删掉。
        raise ContractError("线上 constants.go 里这些平台常量的取值读不出来：%s。写法变了，已停止，未生成任何文件。"
                            "请更新 cpa2sub2api 后再生成。" % "、".join(unparsed))
    header_text = texts[(SUB2API_REPO, "backend/internal/service/account_header_override.go")]
    blocked_block = re.search(r"headerOverrideBlockedNames\s*=\s*map\[string\]struct\{\}\{(.*?)\n\}", header_text, flags=re.S)
    blocked = set(re.findall(r'"([^"]+)"\s*:\s*\{\}', blocked_block.group(1))) if blocked_block else set()
    if not blocked:
        raise ContractError("无法从线上 account_header_override.go 解析请求头黑名单，已停止。")
    eligible_body = _function_body(header_text, "func (a *Account) IsHeaderOverrideEligible()")
    eligible = {constants[name] for name in re.findall(r"a\.Platform == (Platform\w+)", eligible_body) if name in constants}
    if not eligible:
        # 解析不出来就停：宁可不生成，也不能悄悄把所有上游的客户端身份头都丢掉。
        raise ContractError("无法从线上 account_header_override.go 解析出哪些平台可以覆写请求头，已停止。")
    limits = {name: int(value) for name, value in re.findall(r"(maxHeaderOverride\w+)\s*=\s*(\d+)", header_text)}
    if current and not {"maxHeaderOverrideEntries", "maxHeaderOverrideNameLength", "maxHeaderOverrideValueLength"}.issubset(limits):
        raise ContractError("Sub2API 当前源码无法核对请求头限制。")
    # CPA 新布局：provider 名 -> 旧段名（形如 {"codex-api-key", "codex"}）。解析不到只影响新布局的读取。
    v8_providers, v8_all = {}, set()
    layout_text = None
    try:
        layout_text, info = fetch("https://raw.githubusercontent.com/%s/%s/%s" % (CPA_REPO, refs[CPA_REPO], CPA_LAYOUT_FILE),
                                   offline=offline)
        sources.append(dict(info, what="%s@%s:%s" % (CPA_REPO, refs[CPA_REPO], CPA_LAYOUT_FILE)))
        import dynamic_source_contract as dynamic
        try:
            families = dynamic._pairs(layout_text, "v8KeyFamilies")
        except dynamic.ContractError:
            families = {}
        if '"keys"' in layout_text:
            v8_all = set(families.values())
            v8_providers = {provider: legacy for legacy, provider in families.items() if legacy in SECTIONS}
        layout_known = bool(v8_providers)
    except SourceMissing as absent:
        sources.append(dict(absent.info, what="%s@%s:%s（没有这个文件）" % (CPA_REPO, refs[CPA_REPO], CPA_LAYOUT_FILE)))
    except ContractError:
        if current:
            raise
        layout_known = False            # 没取到、也没有缓存：不算「线上内容都取到了」
    if not v8_providers:
        notes.append("没能从线上 %s 解析出新布局的段名对应关系；config.yaml 若使用 api-keys 分组布局，生成会停止" % CPA_LAYOUT_FILE)
    # 请求头变量（Sub2API 0.2.25 起）。CPA 的请求头值都是原样发送的字面量；值里出现变量起始记号时，
    # Sub2API 要么在保存时拒绝整个账号（未知变量名），要么把它替换成网关内部的用户编号发给上游。
    # 两种都不是 CPA 的行为，所以这类请求头不转换（见 _header_overrides）。
    # 探测结果有三种：支持（读到了记号）、不支持（这个版本没有该文件）、不清楚（取数失败或写法变了）。
    # 「不清楚」不能当成「不支持」：同步时那样做会把管理员在后台里加的变量请求头删掉。
    variable_open, variable_known = None, True
    scope_template = None
    try:
        vars_text, info = fetch("https://raw.githubusercontent.com/%s/%s/%s" % (
            SUB2API_REPO, refs[SUB2API_REPO], SUB2API_HEADER_VARS_FILE), offline=offline)
        sources.append(dict(info, what="%s@%s:%s" % (SUB2API_REPO, refs[SUB2API_REPO], SUB2API_HEADER_VARS_FILE)))
        found = re.search(r'\bheaderOverrideVarOpen\s*=\s*"([^"\\]+)"', vars_text)
        if found:
            variable_open = found.group(1)
            scope_template = _request_scope_template(vars_text)
        else:
            variable_known = False
            notes.append("线上 %s 的写法变了，没能解析出请求头变量的起始记号；同步时后台里另加的请求头本次全部保留"
                         % SUB2API_HEADER_VARS_FILE)
    except SourceMissing as absent:
        # 这个版本还没有变量功能。这个回答同样计入来源：它可能是上一次联网时记下的。
        sources.append(dict(absent.info, what="%s@%s:%s（没有这个文件）" % (
            SUB2API_REPO, refs[SUB2API_REPO], SUB2API_HEADER_VARS_FILE)))
    except ContractError as exc:
        if current:
            raise
        variable_known = False
        notes.append("没能读取线上 %s（%s），不清楚目标是否支持请求头变量；同步时后台里另加的请求头本次全部保留"
                     % (SUB2API_HEADER_VARS_FILE, str(exc)[:80]))
    # 「按上游分组同步账号名称与备注」（Sub2API 0.2.25 起，后台里逐个账号开启）。开启后名称和备注归
    # Sub2API 管，本工具同步时不再改它们（见 _differences）。开关在账号 extra 里的键名取自线上源码。
    handler_text = texts.get((SUB2API_REPO, SUB2API_ACCOUNT_HANDLER_FILE), "")
    found = re.search(r'\bGroupSyncEnabled\s+\*bool\s+`json:"([a-z0-9_]+)', handler_text)
    name_sync_key = found.group(1) if found else None
    name_sync_known = bool(found) or not re.search(r"group_?sync", handler_text, flags=re.I)
    if not name_sync_known:
        notes.append("线上 %s 里有按上游分组同步名称的功能，但写法变了、没能读出它的开关名；"
                     "同步时凡是带分组同步开关的账号，名称和备注本次都不改" % SUB2API_ACCOUNT_HANDLER_FILE)
    stale = [s for s in sources if s.get("source") == "cache"]
    oldest_cached_at = min((s["fetched_at"] for s in stale), default=None) if all(
        isinstance(s.get("fetched_at"), str) and s["fetched_at"] for s in stale) else None
    if stale and not offline:
        notes.append("有 %d 个线上文件本次没取到（%s），用的是 %s 的缓存" % (
            len(stale), stale[0].get("error") or "网络错误", min(s.get("fetched_at") or "?" for s in stale)[:19]))
    if offline and stale:
        notes.append("离线模式：没有联网核对，用的是 %s 取到的缓存，内容可能已经过时"
                     % min(s.get("fetched_at") or "?" for s in stale)[:19])
    if any(s.get("cache_saved") is False for s in sources):
        notes.append("线上契约的缓存目录不可写（%s），本次没有保存缓存；不影响本次生成，"
                     "但以后连不上 GitHub 时将没有缓存可用" % CACHE_DIR)
    if current and not (layout_known and variable_known and name_sync_known and v8_providers):
        raise ContractError("GitHub 当前源码的 V8 布局或目标变量无法确认，正式转换已停止。")
    return {"refs": refs, "current_heads": current_heads or {}, "target_ref": sub2api_ref, "platforms": platforms, "header_blocked": blocked, "header_platforms": eligible,
            "_source_texts": dict(texts) | ({(CPA_REPO, CPA_LAYOUT_FILE): layout_text} if layout_text else {}),
            "priority_minimum": priority_minimum,
            "header_limits": {"entries": limits.get("maxHeaderOverrideEntries", 64),
                              "name": limits.get("maxHeaderOverrideNameLength", 200),
                              "value": limits.get("maxHeaderOverrideValueLength", 8192)},
            "header_variable_open": variable_open, "header_variable_known": variable_known,
            "request_scope_template": scope_template, "cpa_session_placeholder": cpa_session_placeholder,
            "response_route_header": route_header,
            "name_sync_extra_key": name_sync_key, "name_sync_known": name_sync_known,
            "v8_providers": v8_providers, "v8_all_providers": sorted(v8_all), "notes": notes, "offline": offline,
            # 可选功能没探测清楚也不算「全部在线取得」。
            "all_online": (not stale and not offline and variable_known and name_sync_known
                           and cpa_release_known and layout_known),
            # 本次核对用到的线上内容一共多少条（两个仓库的最新版本号 + 各源码文件），其中多少条是
            # 5 分钟内刚取过、本次没有重新下载的。两者相等 = 这次运行没有向 GitHub 发请求。
            # 线上明确回答「没有」的项（目标版本没有标签、这个版本没有某个可选文件）同样计入。
            "sources": len(sources), "reused_recent": sum(1 for s in sources if s.get("reused")),
            "cached_sources": len(stale), "oldest_cached_at": oldest_cached_at}


# ---------------------------------------------------------------------------
# 读取 CPA 配置（旧式平铺段与 v8 分组布局都认）
# ---------------------------------------------------------------------------
def _inherit(key_value, group_value):
    return group_value if key_value is None else key_value


def _direct_source_text(contract, repo, path):
    texts = contract.setdefault("_source_texts", {})
    if (repo, path) not in texts:
        fetch = _current_github_text if contract.get("current_heads") else _fetch
        body, info = fetch("https://raw.githubusercontent.com/%s/%s/%s" % (repo, contract["refs"][repo], path),
                            offline=contract.get("offline", False))
        texts[(repo, path)] = body
        contract["sources"] = contract.get("sources", 0) + 1
        contract["reused_recent"] = contract.get("reused_recent", 0) + bool(info.get("reused"))
        if info.get("source") != "online":
            contract["all_online"] = False
            contract["cached_sources"] = contract.get("cached_sources", 0) + 1
            stamp = info.get("fetched_at")
            previous = contract.get("oldest_cached_at")
            if stamp and (not previous or stamp < previous):
                contract["oldest_cached_at"] = stamp
    return texts[(repo, path)]


def _direct_cpa_layout(contract, *, include_registry=False):
    if "cpa_layout" not in contract or include_registry:
        import dynamic_source_contract as dynamic
        paths = ("internal/config/config.go", "internal/config/config_types.go", "internal/config/sdk_config.go",
                 "internal/config/vertex_compat.go", CPA_LAYOUT_FILE)
        if include_registry:
            paths += ("internal/registry/model_registry.go",)
        texts = {path: _direct_source_text(contract, CPA_REPO, path) for path in paths}
        try:
            contract["cpa_layout"] = dynamic.derive_cpa_layout(texts)
        except dynamic.ContractError as exc:
            raise ContractError("V8 配置字段契约无法从本次 CPA 源码完整解析，已停止。" + str(exc)) from None
    return contract["cpa_layout"]


def _direct_prefix_contract(contract):
    if "model_prefix" not in contract:
        import dynamic_source_contract as dynamic
        layout = _direct_cpa_layout(contract)
        path = "sdk/cliproxy/service_models.go"
        try:
            contract["model_prefix"] = dynamic.derive_model_prefix(
                {path: _direct_source_text(contract, CPA_REPO, path)}, layout["structs"],
                layout["canonical_field_aliases"], layout["canonical_aliases"])
        except dynamic.ContractError as exc:
            raise ContractError("V8 模型前缀语义无法核验，已停止。" + str(exc)) from None
    return contract["model_prefix"]


def _direct_model_metadata(contract):
    if "model_metadata" not in contract:
        import dynamic_source_contract as dynamic
        paths = ("backend/internal/service/upstream_models.go", "backend/internal/service/openai_codex_model_metadata.go",
                 "backend/internal/domain/platforms.go", "backend/internal/domain/constants.go",
                 "backend/internal/service/composite_platform.go", "backend/internal/service/openai_codex_models_service.go")
        try:
            contract["model_metadata"] = dynamic.derive_model_metadata(
                {path: _direct_source_text(contract, SUB2API_REPO, path) for path in paths})
        except dynamic.ContractError as exc:
            raise ContractError("目标模型上下文元数据语义无法核验，已停止。" + str(exc)) from None
    return contract["model_metadata"]


def _direct_weight_contract(contract):
    if "credential_weight" not in contract:
        path = "internal/credentialweight/weight.go"
        body = _direct_source_text(contract, CPA_REPO, path)
        maximum = re.search(r"\bMax\s+int64\s*=\s*([0-9_]+)", body)
        normalize = re.sub(r"\s+", "", _function_body(body, "func Normalize("))
        validation = _direct_source_text(contract, CPA_REPO, "internal/config/weight.go")
        if (not maximum or "ifweight<=0{return0,nil}" not in normalize
                or "ifweight>Max{" not in normalize or "returnweight,nil" not in normalize
                or "credentialweight.Normalize(int64(*weight))" not in validation):
            raise ContractError("CPA weight 范围和非正值语义无法从源码核验，已停止。")
        contract["credential_weight"] = {"maximum": int(maximum.group(1).replace("_", ""))}
    return contract["credential_weight"]


def read_cpa_entries(document: dict, v8_providers: dict | None = None) -> list:
    """把 config.yaml 摊平成「一把 Key 一条」的列表，字段与布局无关。

    v8_providers: {provider 名: 旧段名}，来自线上 config_v8.go；为空则只读旧式平铺段。
    """
    entries = []

    requests = document.get("requests")
    global_proxy = (requests.get("proxy-url", document.get("proxy-url"))
                    if isinstance(requests, dict) else document.get("proxy-url"))

    def add(section, entry, key, overrides=None, *, proxy=None):
        overrides = overrides if isinstance(overrides, dict) else {}
        # Empty per-credential proxy settings use CPA's global transport.
        if proxy is None or isinstance(proxy, str) and not proxy.strip():
            proxy = global_proxy
        item = {
            "section": section, "api_key": str(key or "").strip(),
            "proxy_configured": proxy is not None and (not isinstance(proxy, str) or bool(proxy.strip())),
            "base_url": str(_inherit(overrides.get("base-url"), entry.get("base-url")) or "").strip(),
            "priority": _inherit(overrides.get("priority"), entry.get("priority")),
            "models": _inherit(overrides.get("models"), entry.get("models")) or [],
            "headers": _inherit(overrides.get("headers"), entry.get("headers")) or {},
            "excluded": _inherit(overrides.get("excluded-models"), entry.get("excluded-models")) or [],
            "rules": _inherit(overrides.get("request-scoped-errors"), entry.get("request-scoped-errors")) or [],
            "websockets": _inherit(overrides.get("websockets"), entry.get("websockets")) is True,
            "disabled": entry.get("disabled") is True or overrides.get("disabled") is True,
        }
        for field in ("prefix", "weight"):
            value = _inherit(overrides.get(field), entry.get(field))
            if value is not None:
                item[field] = copy.deepcopy(value)
        entries.append(item)

    for section in SECTIONS:
        for entry in document.get(section) or []:
            if not isinstance(entry, dict):
                continue
            if section == "openai-compatibility":
                for item in entry.get("api-key-entries") or []:
                    if isinstance(item, dict):
                        add(section, entry, item.get("api-key"), {"weight": item.get("weight")}, proxy=item.get("proxy-url"))
                    else:
                        add(section, entry, item)
            else:
                add(section, entry, entry.get("api-key"), proxy=entry.get("proxy-url"))
    providers = document.get("api-keys")
    if isinstance(providers, dict):          # v8：api-keys.<provider>[].keys[]
        unknown = set(providers) - set(v8_providers or {})
        if unknown:
            raise ContractError("api-keys 含无直通协议映射的分组，已停止。")
        for provider, section in (v8_providers or {}).items():
            groups = providers.get(provider, [])
            if not isinstance(groups, list):
                raise LocalFileError("api-keys.%s 必须为分组列表。" % provider)
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get("keys"), list):
                    raise LocalFileError("api-keys.%s[].keys 必须为列表。" % provider)
                # Compatibility providers define proxy-url on their key entries only.
                shared_proxy = None if section == "openai-compatibility" else group.get("proxy-url")
                for item in group.get("keys") or []:
                    if isinstance(item, dict):
                        add(section, group, item.get("api-key"), item,
                            proxy=_inherit(item.get("proxy-url"), shared_proxy))
                    else:
                        raise LocalFileError("api-keys.%s[].keys[] 必须为字段对象。" % provider)
    return entries


def _source_priority(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _excluded(name: str, patterns) -> bool:
    return any(isinstance(pattern, str) and fnmatch.fnmatchcase(name.lower(), pattern.strip().lower())
               for pattern in patterns or [])


def _model_mapping(models, excluded, keep_forced_alias_plain: bool = False, report: dict | None = None,
                    suppress_bare_names=(), alias_suffixes=(), *, configuration_updates=None) -> dict:
    """models[].name/alias -> model_mapping（请求名 -> 上游名），扣除 excluded-models。

    CPA may register both the upstream name and a force-mapping alias. Keep
    the declared alias isolated on this account, including when the source
    spells the bare name as an alias of itself.
    """
    allowed_suffixes = tuple(str(s).lower() for s in (alias_suffixes or ()))
    suppress = {str(n).strip() for n in (suppress_bare_names or ()) if str(n).strip()}

    def exportable(public):
        return not _excluded(public, excluded)

    from model_fidelity import ModelFidelityError, target_alias_rows
    source = [m for m in (models or []) if isinstance(m, dict) and m.get("name")]
    projected = target_alias_rows(source, excluded, keep_forced_alias_plain)
    if report is not None:
        remaining = {id(row) for row in projected}
        count = sum(id(row) not in remaining and exportable(row["name"]) for row in source)
        if count:
            report["isolated_plain_names"] = report.get("isolated_plain_names", 0) + count
    rows = []
    for model in projected:
        if not isinstance(model, dict) or not model.get("name"):
            continue
        rows.append((str(model["name"]).strip(), str(model.get("alias") or "").strip(),
                     model.get("force-mapping") is True, model.get("support-configuration-update") is True))
    # Only the two site suffixes that are deliberately isolated in CPA are
    # alias-only in Sub2API.  Other force-mapping suffixes (for example -zcod)
    # keep both the plain name and the alias as two callable request names.
    isolated = set() if keep_forced_alias_plain else suppress
    mapping = {}
    for name, alias, _forced, supports_updates in rows:
        if name in isolated and (not alias or alias == name):
            if report is not None and exportable(name):
                report["isolated_plain_names"] = report.get("isolated_plain_names", 0) + 1
            continue
        if alias:
            if allowed_suffixes and not any(alias.lower().endswith(s) for s in allowed_suffixes):
                if report is not None and exportable(alias):
                    report["disallowed_alias_names"] = report.get("disallowed_alias_names", 0) + 1
                continue
            public = alias
        else:
            public = name
        if not exportable(public):
            continue
        selected = mapping.setdefault(public, name)
        if configuration_updates is not None and supports_updates and selected == name:
            configuration_updates.add((public, name))
    # A public alias must point at the upstream model name.  Mapping the alias
    # to itself is the failure mode that leaves Sub2API with no model mapping.
    for name, alias, forced, _ in rows:
        if forced and alias and alias != name and alias in mapping and mapping[alias] == alias:
            raise ModelFidelityError(
                "模型映射把别名映射到了自身：" + alias + "；请检查是否丢失了上游 name")
    return mapping


_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9a-z]+$")


def _header_overrides(headers, platform: str, contract: dict, report: dict | None = None) -> dict:
    """CPA headers -> header_overrides。规则（黑名单、适用平台、长度上限、变量记号）取自线上源码。"""
    if not isinstance(headers, dict):
        return {}
    if platform not in contract["header_platforms"]:
        if report is not None and headers:
            report["unsupported_platform_headers"] = report.get("unsupported_platform_headers", 0) + len(headers)
        return {}
    limits = contract["header_limits"]
    variable_open = contract.get("header_variable_open")
    cpa_session = contract.get("cpa_session_placeholder")
    kept = {}
    for index, (name, value) in enumerate(headers.items(), start=1):
        lower, text = str(name).strip().lower(), str(value).strip()
        # Some Codex upstreams use Cloudflare and require
        # the Codex identity headers. These are not credential-bearing and
        # Sub2API explicitly permits overriding them.
        codex_identity = platform == "openai" and lower in {
            "user-agent", "originator", "version", "accept"}
        if (not lower or (lower in contract["header_blocked"] and not codex_identity) or not _HEADER_NAME.match(lower)
                or len(lower.encode()) > limits["name"] or not text or len(text.encode()) > limits["value"]
                or text.startswith("$")          # CPA 的动态头（$Name），Sub2API 只能存静态值
                or (cpa_session and cpa_session.casefold() in text.casefold())
                or any((ord(ch) < 32 and ch != "\t") or ord(ch) == 127 for ch in text)):
            if report is not None:
                report["filtered_header_entries"] = report.get("filtered_header_entries", 0) + 1
            continue
        if variable_open and variable_open in text:
            # 目标版本会把这个值当成变量模板：保存时可能整个账号被拒绝，或者被替换成别的内容。
            # CPA 是原样发送，Sub2API 做不到，所以不带这一条，并在生成结果里计数。
            if report is not None:
                report["dropped_variable_headers"] = report.get("dropped_variable_headers", 0) + 1
            continue
        if report is not None and lower in kept:
            report["replaced_case_variant_headers"] = report.get("replaced_case_variant_headers", 0) + 1
        kept[lower] = text
        if len(kept) >= limits["entries"]:
            if report is not None and index < len(headers):
                report["headers_beyond_entry_limit"] = report.get("headers_beyond_entry_limit", 0) + len(headers) - index
            break
    return kept


def _model_not_found_rule(rules):
    """Ensure an upstream 404 model_not_found is model-scoped and retryable.

    Sub2API otherwise treats a 404 as a client error: no cooldown, no account
    switch, so a single upstream can turn a valid model into a repeated 503.
    """
    result = list(rules or [])
    for rule in result:
        if not isinstance(rule, dict):
            continue
        if rule.get("status") == 404 and any(
                "model_not_found" in str(word).lower() or "not available for this group" in str(word).lower()
                for word in (rule.get("match") or ())):
            return result
    result.append({
        "status": 404,
        "match": ["model_not_found", "model is not available", "not available for this group"],
        "action": "continue-and-cooldown",
    })
    return result


def _cooldown_fields(rules, settings) -> dict:
    import converter
    built, _omitted = converter.build_cooldown(rules, settings)
    if not built:
        return {}
    return {"temp_unschedulable_enabled": True, "temp_unschedulable_rules": built,
            # 明确关闭：旧版导入写过 custom_error_codes=[503]，一次 503 就永久停用账号。
            "custom_error_codes_enabled": False, "custom_error_codes": []}


def _endpoint_key(base_url: str) -> str:
    # Base paths historically accept a trailing slash. Credentials, path case
    # and query values belong to the endpoint and may be case-sensitive.
    parts = re.fullmatch(r"([a-z][a-z0-9+.-]*://)([^/?#]+)([^?#]*)(.*)", base_url, re.I)
    if not parts:
        return base_url
    scheme, authority, path, suffix = parts.groups()
    userinfo, at, host = authority.rpartition("@")
    return scheme.lower() + userinfo + at + host.lower() + path.rstrip("/") + suffix


def _identity(section: str, base_url: str, key_sha256: str) -> tuple:
    return (section, _endpoint_key(base_url), key_sha256)


def _direct_global_fields(document, layout):
    aliases = {old: current for old, current in
               {**layout.get("canonical_field_aliases", {}), **layout.get("canonical_aliases", {})}.items()
               if "[]" not in old and old != current}
    aliases = sorted(aliases.items(), key=lambda item: len(item[0]), reverse=True)
    absent = object()

    def lookup(path):
        value = document
        for part in path.split("."):
            if not isinstance(value, dict) or part not in value:
                return absent
            value = value[part]
        return value

    pending = [(str(field), value) for field, value in document.items()
               if field not in {"api-keys", "config-version"} and field not in SECTIONS]
    unsupported, preserved = [], []
    represented = {"routing.strategy", "routing.force-model-prefix",
                   "routing.cooldown.transient-error-cooldown-seconds", "requests.proxy-url"}
    while pending:
        path, value = pending.pop()
        if isinstance(value, dict) and value:
            pending.extend((path + "." + str(field), child) for field, child in value.items())
            continue
        matching = [(old, current) for old, current in aliases if path == old or path.startswith(old + ".")]
        if any(lookup(current) is not absent for _old, current in matching):
            continue
        canonical = path
        if matching:
            old, current = matching[0]
            canonical = current + path[len(old):]
        for old, current in aliases:
            if canonical == old or canonical.startswith(old + "."):
                canonical = current + canonical[len(old):]
                break
        if canonical.split(".", 1)[0] in {"server", "management", "observability", "access"}:
            preserved.append(path)
        elif canonical not in represented:
            unsupported.append(path)
    return sorted(set(unsupported)), sorted(set(preserved))


def _direct_v8_origins(document, section, family, grouped):
    if family not in grouped:
        for index in range(len(document.get(section) or [])):
            yield "%s[%d]" % (section, index), {}
        return
    for index, group in enumerate(grouped[family]):
        path = "api-keys.%s[%d]" % (family, index)
        if section == "openai-compatibility":
            yield path, {}
        else:
            for key_index, key in enumerate(group["keys"]):
                key_path = path + ".keys[%d]" % key_index
                yield path, {field: key_path for field, value in key.items() if value is not None}


def _direct_document_entries(document, contract, report, *, official_execution=False):
    explicit_v8 = "config-version" in document
    if explicit_v8 and (type(document["config-version"]) is not int or document["config-version"] != 8):
        raise LocalFileError("config-version 必须为整数 8，已停止生成和同步。")
    grouped = document.get("api-keys")
    if grouped is not None and not isinstance(grouped, (dict, list)):
        raise LocalFileError("config.yaml 的 api-keys 必须为分组对象或旧式客户端密钥列表，已停止。")
    is_v8 = explicit_v8 or isinstance(grouped, dict) and bool(grouped)
    report["skipped_other_groups"] = 0
    if is_v8 or official_execution:
        if is_v8 and "api-keys" in document and not isinstance(grouped, dict):
            raise LocalFileError("V8 api-keys 必须为分组对象，已停止生成和同步。")
        grouped = grouped if isinstance(grouped, dict) else {}
        for field in ("routing", "requests"):
            if field in document and not isinstance(document[field], dict):
                raise LocalFileError("V8 %s 必须为字段对象，已停止。" % field)
        if "cooldown" in document.get("routing", {}) and not isinstance(document["routing"]["cooldown"], dict):
            raise LocalFileError("V8 routing.cooldown 必须为字段对象，已停止。")
        mapping = contract.get("v8_providers") or {}
        if grouped and not mapping:
            raise ContractError("config.yaml 使用了 api-keys 分组布局，但本次没有已核验的分组对应关系，已停止。")
        known = set(contract.get("v8_all_providers") or mapping)
        unknown = sorted(str(name) for name in grouped if name not in known)
        if unknown:
            raise ContractError("api-keys 中有源码找不到的分组：%s。已停止。" % "、".join(unknown[:8]))
        unsupported = sorted("api-keys." + name for name in grouped if name not in mapping and grouped[name])
        if unsupported:
            report["unrepresented_v8_fields"] = unsupported
            raise ContractError("这些 V8 分组没有已核验的目标协议映射，已停止生成和同步：" + "、".join(unsupported))
        import dynamic_source_contract as dynamic
        layout = _direct_cpa_layout(contract)
        source_document = {field: value for field, value in document.items() if field != "config-version"}
        try:
            try:
                normalized = dynamic.normalize_document(source_document, {"contracts": {"cpa": {"derived": layout}}})
            except dynamic.ContractError as exc:
                if (".thinking: named source type is unresolved" not in str(exc)
                        or "registry.ThinkingSupport" in layout["structs"]):
                    raise
                layout = _direct_cpa_layout(contract, include_registry=True)
                normalized = dynamic.normalize_document(source_document, {"contracts": {"cpa": {"derived": layout}}})
        except dynamic.ContractError as exc:
            raise LocalFileError("V8 配置结构无效，已停止。" + str(exc)) from None
        defaults = []
        origins = {}
        for section in SECTIONS:
            family = layout["key_families"].get(section)
            origins[section] = list(_direct_v8_origins(document, section, family, grouped))
            values = normalized.get(section) or []
            if len(values) != len(origins[section]):
                raise LocalFileError("V8 配置段的来源与归一化条目数量不一致：" + section)
            for item, (path, owners) in zip(values, origins[section]):
                if section == "openai-compatibility" and not item.get("api-key-entries"):
                    continue
                if not str(item.get("base-url") or "").strip():
                    defaults.append(owners.get("base-url", path) + ".base-url")
                if not any(model.get("name", "").strip() for model in item.get("models") or []):
                    defaults.append(owners.get("models", path) + ".models")
        if defaults:
            report["unrepresented_v8_fields"] = sorted(set(defaults))
            raise LocalFileError("V8 默认上游地址或默认模型目录尚无等价目标映射，请显式填写后重新生成，已停止生成和同步："
                                 + "、".join(report["unrepresented_v8_fields"]))
    else:
        normalized = document
    routing = normalized.get("routing") if isinstance(normalized.get("routing"), dict) else {}
    seconds = normalized.get("transient-error-cooldown-seconds", routing.get("transient-error-cooldown-seconds"))
    seconds = seconds if type(seconds) is int and seconds > 0 else 300
    entries = read_cpa_entries(normalized, contract.get("v8_providers"))
    force = normalized.get("force-model-prefix", False)
    strategy = routing.get("strategy", "round-robin")
    for entry in entries:
        if not is_v8 and not official_execution:
            entry.pop("prefix", None)
            entry.pop("weight", None)
            continue
        if entry.get("prefix"):
            entry["force_model_prefix"] = force
        if "weight" in entry:
            entry["routing_strategy"] = strategy
            maximum = _direct_weight_contract(contract)["maximum"]
            if type(entry["weight"]) is not int or not -(1 << 63) <= entry["weight"] <= maximum:
                raise LocalFileError("weight 超出 CPA 源码允许的整数范围，已停止。")
    if is_v8:
        represented = {"api-key", "api-key-entries", "name", "base-url", "priority", "models", "headers",
                       "excluded-models", "request-scoped-errors", "websockets", "disabled", "prefix", "weight", "proxy-url"}
        unsupported, report["preserved_host_fields"] = _direct_global_fields(document, layout)
        if type(force) is not bool:
            path = ("routing.force-model-prefix" if "force-model-prefix" in document.get("routing", {})
                    else "force-model-prefix")
            report["unrepresented_v8_fields"] = sorted(set(unsupported + [path]))
            raise LocalFileError("V8 %s expected boolean，已停止生成和同步。" % path)
        if not isinstance(strategy, str) or strategy not in {"round-robin", "weighted-round-robin"}:
            unsupported.append("routing.strategy")
        raw_entries = []
        for section in SECTIONS:
            family = layout["key_families"].get(section)
            for item, (path, owners) in zip(normalized.get(section) or [], origins[section]):
                for field, value in item.items():
                    if field not in represented and value is not None:
                        unsupported.append(owners.get(field, path) + "." + field)
                models_path = owners.get("models", path) + ".models"
                for model_index, model in enumerate(item.get("models") or []):
                    for field, value in model.items():
                        if field not in {"name", "alias", "force-mapping", "max-context-length"} and value is not None:
                            unsupported.append(models_path + "[%d]." % model_index + field)
                if section != "openai-compatibility" or item.get("api-key-entries"):
                    rule_path = owners.get("request-scoped-errors", path) + ".request-scoped-errors"
                    unsupported.extend(rule_path + "[%d].action" % rule_index
                                       for rule_index in range(len(item.get("request-scoped-errors") or [])))
                if item.get("websockets") is True and section != "codex-api-key":
                    unsupported.append(owners.get("websockets", path) + ".websockets")
                if section == "openai-compatibility":
                    key_list = "keys" if family in grouped else "api-key-entries"
                    for key_index, key in enumerate(item.get("api-key-entries") or []):
                        raw_entries.append({**{k: v for k, v in item.items() if k != "api-key-entries"}, **key})
                        unsupported.extend(path + ".%s[%d]." % (key_list, key_index) + field for field, value in key.items()
                                           if field not in represented and value is not None)
                else:
                    raw_entries.append(item)
        for entry, raw in zip(entries, raw_entries):
            entry["v8_fields"] = {key: copy.deepcopy(value) for key, value in raw.items() if key != "api-key"}
            entry["routing_strategy"] = strategy
        explicit_cooldown = "transient-error-cooldown-seconds" in normalized
        if explicit_cooldown and (type(normalized["transient-error-cooldown-seconds"]) is not int
                                 or normalized["transient-error-cooldown-seconds"] <= 0 or seconds % 60):
            unsupported.append("routing.cooldown.transient-error-cooldown-seconds")
        if strategy == "weighted-round-robin" and any(type(entry.get("weight")) is not int or entry["weight"] > 0 for entry in entries):
            unsupported.append("routing.strategy(weighted-round-robin)")
        if unsupported:
            report["unrepresented_v8_fields"] = sorted(set(unsupported))
            if not official_execution:
                raise NativeProjectionError("V8 字段无法在目标中等价表达，已停止生成和同步：" + "、".join(report["unrepresented_v8_fields"]))
    return entries, seconds


def _read_direct_cpa_document(config_path: str, *, source_text=None) -> dict:
    import yaml

    loader = None
    try:
        loader = yaml.SafeLoader(source_text if source_text is not None else _read_text(config_path, "config.yaml ", CONFIG_HINT))
        root = loader.get_single_node()
        if root is None:
            return {}
        # Check the source mapping before construction expands YAML merges.
        # Otherwise a repeated field can silently replace an entire credential list.
        pending, visited = [root], set()
        while pending:
            node = pending.pop()
            if id(node) in visited:
                continue
            visited.add(id(node))
            if isinstance(node, yaml.MappingNode):
                fields = set()
                for key, value in node.value:
                    if isinstance(key, yaml.ScalarNode):
                        identity = (key.tag, key.value) if key.tag == "tag:yaml.org,2002:merge" else loader.construct_object(key)
                        if identity in fields:
                            mark = key.start_mark
                            raise LocalFileError("config.yaml 第 %d 行第 %d 列存在重复字段（含 YAML 解析后相同的键），已停止生成和同步。"
                                                 % (mark.line + 1, mark.column + 1))
                        fields.add(identity)
                    pending.extend((key, value))
            elif isinstance(node, yaml.SequenceNode):
                pending.extend(node.value)
        document = loader.construct_document(root)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        location = "第 %d 行第 %d 列，" % (mark.line + 1, mark.column + 1) if mark else ""
        raise LocalFileError("config.yaml 不是合法的 YAML，%s已停止生成和同步。" % location) from None
    finally:
        if loader is not None:
            loader.dispose()
    if not isinstance(document, dict):
        raise LocalFileError("config.yaml 的顶层不是“配置项: 值”的结构：%s。%s" % (config_path, CONFIG_HINT))
    return document


def direct_plan(config_path: str, contract: dict, report: dict | None = None, concurrency: int = 3,
                keep_forced_alias_plain: bool = False, *, empty_credential_scopes: set | None = None,
                site_import: dict | None = None, runtime_bundle: dict | None = None) -> list:
    """config.yaml -> [{account(导入 DTO), group(分组短名), identity, section}]。

    keep_forced_alias_plain：带 force-mapping 别名的模型是否连真实模型名一起导出（见 _model_mapping）。
    """
    document = _read_direct_cpa_document(config_path)
    report = report if report is not None else {}
    # 分组布局（api-keys.<分组>[].keys[]）必须读得全。读漏的上游不只是「没生成」：同步时它们会被
    # 当成「config.yaml 里已删除」，目标上对应的账号会被删掉。所以读不全就停。
    import official_cpa_runtime
    official_execution = official_cpa_runtime.available(document)
    entries, seconds = _direct_document_entries(document, contract, report, official_execution=official_execution)
    execution_fields = []
    if official_execution:
        execution_fields, _preserved = _direct_global_fields(document, _direct_cpa_layout(contract))
        execution_fields.extend(report.get("unrepresented_v8_fields", []))
        for entry in entries:
            if entry["rules"] or entry["proxy_configured"]:
                execution_fields.append(entry["section"])
    if any("v8_fields" in entry and any(isinstance(model, dict) and "max-context-length" in model for model in entry["models"]) for entry in entries):
        metadata = {"source": "config-sha256:" + hashlib.sha256(json.dumps(document, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                    "synced_at": _dt.datetime.fromtimestamp(os.path.getmtime(config_path), _dt.timezone.utc).isoformat()}
        for entry in entries:
            if "v8_fields" in entry:
                entry["model_metadata_source"] = metadata
    if site_import is not None:
        site_import.update(entries=entries, cooldown_seconds=seconds, concurrency=concurrency,
                           keep_forced_alias_plain=keep_forced_alias_plain)
        if document.get("config-version") == 8 or isinstance(document.get("api-keys"), dict) and document["api-keys"]:
            site_import["v8_document"] = copy.deepcopy(document)
    if execution_fields or os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME", "").lower() == "official":
        plan = None
    else:
        try:
            plan = _plan_entries(entries, seconds, contract, report, concurrency, keep_forced_alias_plain, empty_credential_scopes)
        except NativeProjectionError:
            if not official_execution:
                raise
            plan = None
        if official_execution and (report.get("unrepresented_model_flags") or report.get("response_alias_mappings_unverified")
                                   or report.get("filtered_header_entries") or report.get("dropped_variable_headers")
                                   or report.get("unsupported_platform_headers") or report.get("headers_beyond_entry_limit")
                                   or report.get("replaced_case_variant_headers")):
            plan = None
    if plan is None:
        try:
            plan, bundle = official_cpa_runtime.build_plan(document, entries, seconds, contract, report, concurrency,
                keep_forced_alias_plain, empty_credential_scopes,
                source_yaml=Path(config_path).read_bytes().decode("utf-8"))
        except official_cpa_runtime.OfficialRuntimeError as exc:
            raise LocalFileError(str(exc)) from None
        report["official_cpa_runtime_fields"] = sorted(set(execution_fields))
        report.pop("unrepresented_v8_fields", None)
        if runtime_bundle is not None:
            runtime_bundle.update(bundle)
        if site_import is not None:
            site_import["official_cpa_runtime"] = {"document": copy.deepcopy(document), "binding": bundle["binding"],
                                                   "source_yaml": bundle["source_yaml"]}
    return plan


def _plan_entries(entries, cooldown_seconds, contract, report, concurrency, keep_forced_alias_plain, empty_credential_scopes):
    report.update(skipped_disabled=0, skipped_no_models=0, merged_duplicates=0, skipped_unsupported=0,
                  dropped_variable_headers=0, isolated_plain_names=0, disabled_accounts=0, skipped_empty_credentials=0)
    settings = {"conversion_policy": DIRECT_COOLDOWN_POLICY, "source_cooldown_seconds": cooldown_seconds}
    if any("v8_fields" in entry for entry in entries):
        settings["conversion_policy"] = dict(DIRECT_COOLDOWN_POLICY,
            cooldown_minutes={code: cooldown_seconds // 60 for code in DIRECT_COOLDOWN_POLICY["cooldown_minutes"]})
    items: dict = {}
    source_headers = {}
    configuration_updates_by_account = {}
    proxy_accounts = set()
    priority_by_site = {}
    report.pop("unrepresented_model_flags", None)
    for entry in entries:
        section = entry["section"]
        platform_const, group, responses_mode = SECTIONS[section]
        platform = contract["platforms"].get(platform_const)
        if not entry["api_key"]:
            report["skipped_empty_credentials"] += 1
            if empty_credential_scopes is not None:
                empty_credential_scopes.add((section, platform, _endpoint_key(entry["base_url"])))
            continue
        if not entry["base_url"]:
            continue
        if not platform:
            report["skipped_unsupported"] += 1
            continue
        configuration_updates = set() if section in ("codex-api-key", "xai-api-key") else None
        source_priority = _source_priority(entry["priority"])
        hostname = urllib.parse.urlsplit(entry["base_url"]).hostname or entry["base_url"]
        site = (section, hostname)
        if priority_by_site.setdefault(site, source_priority) != source_priority:
            raise LocalFileError("同类型同主机的 CPA priority 不一致，已停止：%s / %s" % site)
        mapping = _model_mapping(entry["models"], entry["excluded"], keep_forced_alias_plain, report,
                                 configuration_updates=configuration_updates)
        base_mapping = mapping
        if entry.get("prefix"):
            from converter import _compile_prefix_mapping, _prefix_parameters, ConversionPolicyError
            prefix_contract = _direct_prefix_contract(contract)
            try:
                prefix_parameters = _prefix_parameters({"source_force_model_prefix": entry.get("force_model_prefix", False),
                                                        "source_model_prefix_contract": prefix_contract})
                mapping = _compile_prefix_mapping(mapping, entry["prefix"], *prefix_parameters)
            except ConversionPolicyError as exc:
                raise LocalFileError("模型前缀无法完整转换，已停止。" + str(exc)) from None
        # Keep disabled / model-less credentials in the plan. Sub2API's import
        # DTO has no status field, but its update API supports inactive; sync
        # applies that after create/update. Skipping them here makes the target
        # sync delete previously imported disabled accounts.
        disabled = (bool(entry["disabled"]) or not bool(mapping)
                    or entry.get("routing_strategy") == "weighted-round-robin"
                    and type(entry.get("weight")) is int and entry["weight"] <= 0)
        if disabled:
            report["disabled_accounts"] += 1
        digest = hashlib.sha256(entry["api_key"].encode()).hexdigest()
        identity = _identity(section, entry["base_url"], digest)
        if entry["proxy_configured"]:
            proxy_accounts.add(identity)
        if configuration_updates:
            configuration_updates_by_account.setdefault(identity, set()).update(configuration_updates)
        existing = items.get(identity)
        if existing is not None:
            if source_headers[identity] != entry["headers"]:
                raise NativeProjectionError("同一协议、地址和凭据的请求头不同，Sub2API 单账号无法分别覆写。")
            if "v8_fields" in entry and existing["account"]["extra"].get("cpa2sub2api_v8_source") != entry["v8_fields"]:
                raise NativeProjectionError("V8 同一协议、地址和凭据出现不同字段，目标单账号不能等价合并，已停止。")
            # 同一段里同一地址、同一把 Key 写了两遍：合成一个账号。
            # （codex 段与 openai-compatibility 段的同一把 Key 不合并：两者走不同的上游协议。）
            report["merged_duplicates"] += 1
            for public, upstream in mapping.items():
                existing["account"]["credentials"]["model_mapping"].setdefault(public, upstream)
            if disabled:
                existing["account"]["extra"]["cpa2sub2api_desired_status"] = "inactive"
            continue
        # 账号名和备注里只放主机名：地址里若带用户名口令（user:pass@host）或查询参数，不能跟着进名字，
        # 名字会出现在同步报告和终端输出里。
        host = re.split(r"[/?#]", entry["base_url"].split("//", 1)[-1], maxsplit=1)[0].rsplit("@", 1)[-1]
        source_headers[identity] = entry["headers"]
        headers = _header_overrides(entry["headers"], platform, contract, report)
        if "v8_fields" in entry and (len(headers) != len(entry["headers"])
                or any(headers.get(name.strip().lower()) != value for name, value in entry["headers"].items())):
            raise NativeProjectionError("V8 headers 含目标不能原样转发的请求头，已停止生成和同步。")
        credentials = {"api_key": entry["api_key"], "base_url": entry["base_url"], "model_mapping": mapping,
                       "header_override_enabled": bool(headers), "header_overrides": headers}
        if "v8_fields" in entry and entry["rules"]:
            from converter import build_cooldown
            _built, omitted = build_cooldown(entry["rules"], settings)
            if omitted:
                raise NativeProjectionError("V8 request-scoped-errors 含目标无法表达的条件，已停止生成和同步。")
        credentials.update(_cooldown_fields(_model_not_found_rule(entry.get("rules")), settings))
        extra = {"cpa2sub2api_source": {"format": 2, "section": section, "base_url": entry["base_url"],
                                        "key_sha256": digest},
                 "cpa2sub2api_desired_status": "inactive" if disabled else "active"}
        if "v8_fields" in entry:
            extra["cpa2sub2api_v8_source"] = copy.deepcopy(entry["v8_fields"])
        if "model_metadata_source" in entry and any(isinstance(model, dict) and "max-context-length" in model for model in entry["models"]):
            from converter import compile_model_context, ConversionPolicyError
            source = entry.get("model_metadata_source", {})
            try:
                context = compile_model_context({"models_raw": entry["models"], "platform": platform},
                    _direct_model_metadata(contract), source.get("source"), source.get("synced_at"), base_mapping)
            except ConversionPolicyError as exc:
                raise NativeProjectionError("模型上下文无法完整转换，已停止。" + str(exc)) from None
            if context:
                extra[context["extra_field"]] = context["snapshot"]
                extra["cpa2sub2api_model_metadata_field"] = context["extra_field"]
            elif any(isinstance(model, dict) and type(model.get("max-context-length")) is int and model["max-context-length"] > 0
                     and base_mapping.get(model.get("alias") or model.get("name")) == model.get("name") for model in entry["models"]):
                raise NativeProjectionError("目标平台没有已核验的模型上下文元数据消费者，已停止。")
        if responses_mode:
            # 明确写死上游协议：codex 走 /v1/responses，openai-compatibility 走 /v1/chat/completions。
            # 不写的话 (1) 兼容上游会被发到它没有的 /v1/responses；(2) Sub2API 在账号被接口创建
            # 或修改时会自己向上游发一次带工具调用的探测请求 —— 对禁探活的站同样会发。
            extra["openai_responses_mode"] = responses_mode
        if section == "codex-api-key" and entry["websockets"]:
            extra["openai_apikey_responses_websockets_v2_enabled"] = True
        items[identity] = {
            "section": section, "group": group, "identity": identity,
            "_cpa_priority": source_priority,
            "account": {"name": "%s-%s-%s" % (section.split("-", 1)[0].upper(), host, digest[:8]),
                        "notes": "cpa2sub2api: %s @ %s" % (section, host),
                        "platform": platform, "type": "apikey", "credentials": credentials,
                        "concurrency": concurrency, "auto_pause_on_expired": False, "extra": extra}}
    if proxy_accounts:
        raise NativeProjectionError(
            "%d 个账号设置了生效的 proxy-url；[16]–[18] 无法保留代理绑定或强制直连语义。"
            "已停止本次生成和同步。代理地址可走 [8] 生成、[9] 准备、网页上传增量、[10] 校准，"
            "并核对目标代理绑定；direct/none 需另行核对目标部署的直连行为。" % len(proxy_accounts))
    # 重复凭据先合并，再按最终启用账号及胜出的型号映射统计；导入 DTO 不携带诊断字段。
    for identity, pairs in configuration_updates_by_account.items():
        item = items[identity]
        account = item["account"]
        if account["extra"]["cpa2sub2api_desired_status"] != "active":
            continue
        mapping = account["credentials"]["model_mapping"]
        count = sum(mapping.get(public) == name for public, name in pairs)
        if count:
            field = item["section"] + "[].models[].support-configuration-update"
            counts = report.setdefault("unrepresented_model_flags", {})
            counts[field] = counts.get(field, 0) + count
    plan = list(items.values())
    alias_count = sum(
        public != upstream
        for item in plan if item["account"]["extra"]["cpa2sub2api_desired_status"] == "active"
        for public, upstream in item["account"]["credentials"]["model_mapping"].items()
    )
    if alias_count:
        report["response_alias_mappings_unverified"] = alias_count
    else:
        report.pop("response_alias_mappings_unverified", None)
    # CPA priority 越大越优先；Sub2API 越小越优先。按「类型」（CPA 的段）各自保序倒置：同一类型里
    # 各上游的先后顺序与 CPA 完全一致，同档仍同档；不同类型互不影响（它们在 Sub2API 里分属不同分组）。
    # CPA and Sub2API have opposite numeric priority directions:
    # CPA higher wins, Sub2API lower wins. Group by type + host, preserve the
    # CPA order, then project the ranks to both numeric systems.
    import priority_policy
    by_site: dict = {}
    for item in plan:
        host = urllib.parse.urlsplit(item["identity"][1]).hostname or item["identity"][1]
        site = (item["section"], host)
        item["_priority_site"] = site
        by_site.setdefault(site, []).append(item)
    by_section = {}
    for site, items in by_site.items():
        by_section.setdefault(site[0], []).append((site, items[0]["_cpa_priority"]))
    total_sites = 0
    for section, rows in by_section.items():
        rows.sort(key=lambda pair: (-pair[1], pair[0][1]))
        total_sites += len(rows)
        for rank, (site, source_priority) in enumerate(rows):
            for item in by_site[site]:
                item["account"]["priority"] = priority_policy.sub2api_priority(rank)
                item["account"]["extra"]["cpa_source_priority"] = source_priority
    report["priority_policy"] = {"minimum": priority_policy.MINIMUM,
                                 "step": priority_policy.STEP,
                                 "sites": total_sites}
    for item in plan:
        item.pop("_priority_site", None)
        item.pop("_cpa_priority", None)
    return plan


def _site_plan_digest(plan, empty, source):
    encoded = json.dumps([plan, sorted(empty), source], ensure_ascii=True, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def read_site_import(doc, contract, report, empty, *, runtime_bundle=None):
    if (set(doc) != {"format", "version", "source", "sha256"} or doc["format"] != SITE_IMPORT_FORMAT
            or type(doc["version"]) is not int or doc["version"] != 1
            or not isinstance(doc["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", doc["sha256"])):
        raise LocalFileError("站内导入文件版本或摘要无效。")
    source = doc["source"]
    source_required = {"entries", "cooldown_seconds", "concurrency", "keep_forced_alias_plain", "enforce_concurrency"}
    if (not isinstance(source, dict) or not source_required <= set(source)
            or set(source) - source_required - {"v8_document", "official_cpa_runtime"}
            or type(source["cooldown_seconds"]) is not int or source["cooldown_seconds"] < 1
            or type(source["concurrency"]) is not int or source["concurrency"] < 1
            or type(source["enforce_concurrency"]) is not bool or type(source["keep_forced_alias_plain"]) is not bool
            or not isinstance(source["entries"], list)):
        raise LocalFileError("站内导入文件缺少完整的转换参数。")
    required = {"section", "api_key", "proxy_configured", "base_url", "priority", "models", "headers",
                "excluded", "rules", "websockets", "disabled"}
    optional = {"prefix", "weight", "force_model_prefix", "routing_strategy", "v8_fields", "model_metadata_source"}
    for entry in source["entries"]:
        if (not isinstance(entry, dict) or not required <= set(entry) or set(entry) - required - optional
                or not isinstance(entry["section"], str) or entry["section"] not in SECTIONS
                or not isinstance(entry["api_key"], str) or not isinstance(entry["base_url"], str)
                or any(type(entry[k]) is not bool for k in ("disabled", "websockets", "proxy_configured"))
                or "prefix" in entry and not isinstance(entry["prefix"], str)
                or "weight" in entry and type(entry["weight"]) is not int
                or "force_model_prefix" in entry and type(entry["force_model_prefix"]) is not bool
                or "routing_strategy" in entry and not isinstance(entry["routing_strategy"], str)
                or "v8_fields" in entry and not isinstance(entry["v8_fields"], dict)
                or "model_metadata_source" in entry and not isinstance(entry["model_metadata_source"], dict)):
            raise LocalFileError("站内导入文件包含无效的上游条目。")
    execution = source.get("official_cpa_runtime")
    if execution is not None:
        if (not isinstance(execution, dict) or not {"document", "binding"} <= set(execution)
                or set(execution) - {"document", "binding", "source_yaml"}
                or not isinstance(execution["document"], dict) or not isinstance(execution["binding"], dict)
                or "v8_document" in source and source["v8_document"] != execution["document"]):
            raise LocalFileError("站内导入文件的官方 CPA 执行配置无效。")
        checked, seconds = _direct_document_entries(execution["document"], contract, report, official_execution=True)
        signed = [{key: value for key, value in entry.items() if key != "model_metadata_source"} for entry in source["entries"]]
        if checked != signed or seconds != source["cooldown_seconds"]:
            raise LocalFileError("站内导入文件的官方 CPA 字段与当前源码归一化结果不一致。")
        import official_cpa_runtime
        try:
            plan, bundle = official_cpa_runtime.build_plan(execution["document"], source["entries"], seconds, contract,
                report, source["concurrency"], source["keep_forced_alias_plain"], empty, execution["binding"],
                source_yaml=execution.get("source_yaml"))
        except official_cpa_runtime.OfficialRuntimeError as exc:
            raise LocalFileError(str(exc)) from None
        report.pop("unrepresented_v8_fields", None)
    elif "v8_document" in source:
        if (not isinstance(source["v8_document"], dict) or
                not (source["v8_document"].get("config-version") == 8 or isinstance(source["v8_document"].get("api-keys"), dict))):
            raise LocalFileError("站内导入文件的 V8 原始配置无效。")
        checked, seconds = _direct_document_entries(source["v8_document"], contract, report)
        signed = [{key: value for key, value in entry.items() if key != "model_metadata_source"} for entry in source["entries"]]
        if checked != signed or seconds != source["cooldown_seconds"]:
            raise LocalFileError("站内导入文件的 V8 字段与当前源码归一化结果不一致，请重新生成。")
    elif any("v8_fields" in entry for entry in source["entries"]):
        raise LocalFileError("站内导入文件缺少用于重新核验 V8 字段的原始配置。")
    if execution is None:
        plan = _plan_entries(source["entries"], source["cooldown_seconds"], contract, report, source["concurrency"],
                             source["keep_forced_alias_plain"], empty)
    if _site_plan_digest(plan, empty, source) != doc["sha256"]:
        # Older v1 files signed the same accounts with ranks starting at zero.
        old_plan = [dict(item, account=dict(item["account"], priority=item["account"]["priority"] -
                                            contract.get("priority_minimum", 1))) for item in plan]
        if _site_plan_digest(old_plan, empty, source) != doc["sha256"]:
            raise LocalFileError("本文件或目标契约重算出的计划与生成时不符，请重新生成并核对目标版本。")
    if execution is not None and runtime_bundle is not None:
        runtime_bundle.update(bundle)
    return plan


def _direct_records(config_path: str, report: dict | None = None, contract: dict | None = None,
                    concurrency: int = 3, keep_forced_alias_plain: bool = False) -> list:
    return [item["account"] for item in direct_plan(config_path, contract or verify_contract(current=True), report, concurrency,
                                                    keep_forced_alias_plain)]


def build(config_path: str, offline: bool) -> tuple[dict, dict]:
    """原有的完整规划路径（依赖 tool.py 的校验链）。"""
    import tool
    if offline:
        raise ContractError("正式转换需要在线读取 GitHub 源码，离线缓存仅供诊断。")
    settings = tool.latest_official_source_settings(tool.local_settings(tool.load_settings()))
    settings["config_path"] = os.path.abspath(config_path)
    import dynamic_source_contract
    settings["dynamic_contract"] = dynamic_source_contract.refresh(settings, offline=offline)
    plan, _text, _source, warnings = tool.build_local_plan(settings)
    payload = tool.local_payload_for_plan(plan)
    accounts = []
    for record in payload.get("accounts") or []:
        account = {key: copy.deepcopy(value) for key, value in record.items()
                   if key in {"name", "platform", "type", "credentials", "priority", "concurrency",
                              "auto_pause_on_expired", "extra", "notes", "expires_at", "proxy_id"}}
        account["auto_pause_on_expired"] = False
        account["expires_at"] = None
        accounts.append(account)
    data = {"type": "sub2api-data", "version": 1,
            "exported_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "proxies": copy.deepcopy(payload.get("proxies") or []), "accounts": accounts}
    return data, {"accounts": len(accounts), "warnings": len(warnings or []),
                  "config_incomplete": bool(plan.get("config_incomplete"))}


# ---------------------------------------------------------------------------
# 同步：让目标 Sub2API 与 config.yaml 一致（原位更新 / 新增 / 删除 / 恢复）
# ---------------------------------------------------------------------------
READ_PAUSE, WRITE_PAUSE = 0.27, 1.05      # 管理密钥限速：每分钟 240 次读、60 次写
# 换号上限的建议值。Sub2API 自己读的变量是 GATEWAY_MAX_ACCOUNT_SWITCHES；教程里 compose 的写法是
# GATEWAY_MAX_ACCOUNT_SWITCHES=${SUB2API_MAX_ACCOUNT_SWITCHES:-24}，24 就是那里的默认值。
# 本工具不读部署里的 compose / .env，也不问目标实例，只拿这个建议值做比较（见 _switch_limit_note）。
RECOMMENDED_ACCOUNT_SWITCHES = 24
# 目标实例前面常有 Cloudflare：自报为脚本的客户端会在到达 Sub2API 之前被 403 / 1010 拦下。
BROWSER_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _admin_http(method: str, url: str, headers: dict, body, timeout: int = 90):
    """只访问目标 Sub2API 的管理接口。返回 (状态码, 响应文本)；连接失败时状态码为 0。

    GET / PUT / DELETE 天然可重放，连接层失败时重试两次；POST 不自动重试（下次同步会对账）。
    """
    data = json.dumps(body).encode("utf-8") if body is not None else None
    attempts = 1 if method == "POST" else 3
    last = "connection failed"
    for attempt in range(attempts):
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        for name, value in headers.items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as error:
            # http.client.HTTPException 包括响应读到一半连接断开（IncompleteRead）。
            last = type(error).__name__ + ": " + str(getattr(error, "reason", error))[:160]
            time.sleep(2 * (attempt + 1))
    return 0, last


class AdminClient:
    """Sub2API 管理接口。只访问目标实例本身，不向任何上游站点发请求。"""

    def __init__(self, base: str, key: str, user_agent: str | None = None, transport=None):
        if not base or not key:
            raise SyncError("缺少 Sub2API 地址或管理密钥：用 --target-url / --admin-key-file 给出，或设置环境变量 "
                            "SUB2API_BASE_URL / SUB2API_ADMIN_KEY，或先在 settings.json 里填写（菜单 [5]）")
        if not base.lower().startswith(("http://", "https://")):
            raise SyncError("Sub2API 地址要带协议头，例如 https://your-sub2api.example.com")
        if "@" in base.split("://", 1)[1].split("/", 1)[0]:
            # 这种写法本来就连不上（标准库把口令当成端口号），而且地址会出现在提示和报告里。
            # 报错里不回显地址。
            raise SyncError("Sub2API 地址里不要带用户名和口令（https://用户:口令@主机 这种写法）。"
                            "只写 https://主机，管理密钥用 --admin-key-file 或 settings.json 给出。")
        self.base, self.key = base.rstrip("/"), key
        self.user_agent = user_agent or BROWSER_USER_AGENT
        self.transport = transport
        self.writes = 0

    def _send(self, method, url, headers, body):
        if self.transport is not None:
            return self.transport(method, url, headers, body)
        return _admin_http(method, url, headers, body)

    def call(self, method: str, path: str, body=None):
        headers = {"x-api-key": self.key, "User-Agent": self.user_agent}
        if method != "GET":
            headers["Idempotency-Key"] = uuid.uuid4().hex
        for attempt in range(8):
            status, raw = self._send(method, self.base + "/api/v1" + path, headers, body)
            if status == 429 and attempt < 7:
                time.sleep(10)
                continue
            break
        if self.transport is None:
            time.sleep(READ_PAUSE if method == "GET" else WRITE_PAUSE)
        if method != "GET":
            self.writes += 1
        if status == 0:
            raise SyncError("连不上目标 Sub2API（%s）：%s" % (_redact_text(self.base), _redact_urls_in(raw)))
        try:
            parsed = json.loads(raw) if isinstance(raw, str) and raw.strip() else None
        except ValueError:
            parsed = raw
        if status == 423:
            raise SyncError("目标 Sub2API 要求管理员先确认合规声明（HTTP 423）。请用管理员账号登录网页后台，"
                            "按提示完成一次确认，再重新运行。")
        if status in (401, 403) and method == "GET" and path.startswith("/admin/groups"):
            raise SyncError("管理密钥无效或权限不足（HTTP %s）。新版 Sub2API 已停止新建旧版密钥，请在后台"
                            "「设置 → 管理密钥」新建一把勾选「完全访问」的密钥。" % status)
        data = parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed
        return status, data, parsed

    def _paged_rows(self, path: str, label: str, filters: str = "") -> list:
        rows, seen, page, expected_total = [], set(), 1, None
        while True:
            status, data, _ = self.call("GET", "%s?page=%d&page_size=200%s" % (path, page, filters))
            if status != 200 or not isinstance(data, dict):
                raise SyncError("读取%s分页失败（HTTP %s），无法核实完整清单。" % (label, status))
            items, total = data.get("items"), data.get("total")
            if (type(total) is not int or total < 0 or not isinstance(items, list)
                    or any(not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0
                           for row in items)):
                raise SyncError("目标%s分页格式不完整，请重新预演。" % label)
            if ((expected_total is not None and total != expected_total)
                    or ("page" in data and (type(data["page"]) is not int or data["page"] != page))):
                raise SyncError("目标%s分页期间页码或总数已变化，请重新预演。" % label)
            ids = {row["id"] for row in items}
            if seen.intersection(ids) or len(ids) != len(items):
                raise SyncError("目标%s分页出现重复 ID，请重新预演。" % label)
            seen.update(ids)
            rows.extend(items)
            if len(rows) > total or (not items and len(rows) != total):
                raise SyncError("目标%s分页数量与实际读回不一致，请重新预演。" % label)
            if len(rows) == total:
                return rows
            expected_total = total
            page += 1

    def accounts(self) -> list:
        return self._paged_rows("/admin/accounts", "账号")

    def groups(self) -> list:
        # The default /all view hides inactive groups, even when accounts still reference them.
        return self._paged_rows("/admin/groups", "分组")

    def ungrouped_ids(self) -> set:
        rows = self._paged_rows("/admin/accounts", "未分组账号", "&group=ungrouped&lite=1")
        if any(not _empty_membership(row) for row in rows):
            raise SyncError("未分组查询返回了存在绑定或归属矛盾的账号，无法确认筛选器有效。")
        return {row["id"] for row in rows}


def _empty_membership(row: dict) -> bool:
    return all(field not in row or row[field] == [] for field in ("group_ids", "groups", "account_groups"))


def _membership_problem(row: dict, known_ids=None) -> str | None:
    ids = row.get("group_ids")
    if "group_ids" not in row:
        return "missing" if _empty_membership(row) else "conflicting_nested"
    if not isinstance(ids, list) or any(type(gid) is not int or gid <= 0 for gid in ids):
        return "invalid"
    if len(set(ids)) != len(ids):
        return "duplicate"
    if known_ids is not None and any(gid not in known_ids for gid in ids):
        return "unknown_group"
    for field, key in (("groups", "id"), ("account_groups", "group_id")):
        if field not in row:
            continue
        nested = row[field]
        if not isinstance(nested, list):
            return "conflicting_nested"
        related = [entry.get(key) if isinstance(entry, dict) else None for entry in nested]
        if (any(type(gid) is not int for gid in related) or len(related) != len(set(related))
                or set(related) != set(ids)):
            return "conflicting_nested"
        if field == "account_groups":
            for entry in nested:
                if "account_id" in entry and (type(entry["account_id"]) is not int or entry["account_id"] != row.get("id")):
                    return "conflicting_nested"
                if "group" in entry and (not isinstance(entry["group"], dict)
                        or type(entry["group"].get("id")) is not int or entry["group"]["id"] != entry[key]):
                    return "conflicting_nested"
    return None


def _account_group_ids(row: dict, known_ids=None) -> list | None:
    return row["group_ids"] if _membership_problem(row, known_ids) is None else None


def _resolve_account_groups(rows: list, groups: list, first: set, last: set) -> tuple[list, dict]:
    """Treat omitted group_ids as empty only with consistent independent readback."""
    known = {row["id"] for row in groups}
    stable = first == last and first <= {row["id"] for row in rows}
    resolved, issues, confirmed = [], {}, 0
    for row in rows:
        account, account_id = row.copy(), row["id"]
        problem = _membership_problem(account, known)
        if problem == "missing" and stable and account_id in first:
            account["group_ids"] = []
            confirmed += 1
            problem = None
        if problem is None and ((account["group_ids"] and account_id in first | last)
                                or (not account["group_ids"] and account_id not in first & last)):
            problem = "ungrouped_conflict"
        if problem:
            issues[problem] = issues.get(problem, 0) + 1
            account["group_ids"] = None
        resolved.append(account)
    return resolved, {"ungrouped_query_stable": stable, "confirmed_omissions": confirmed,
                      "unknown": sum(issues.values()), "issues": issues}


def _group_snapshot(client: AdminClient) -> tuple[list, list, dict]:
    first = client.ungrouped_ids()
    accounts = client.accounts()
    groups = client.groups()
    accounts, evidence = _resolve_account_groups(accounts, groups, first, client.ungrouped_ids())
    return accounts, groups, evidence


def _marker_identity(account: dict):
    """账号上本工具留下的标记 -> identity；没有标记、或标记不成形，都返回 None（当作不是本工具的账号）。"""
    extra = account.get("extra")
    marker = extra.get("cpa2sub2api_source") if isinstance(extra, dict) else None
    if not isinstance(marker, dict):
        return None
    sections = marker.get("sections")
    section = marker.get("section") or marker.get("source_section") or (
        sections[0] if isinstance(sections, list) and sections else None)
    base, digest = marker.get("base_url"), marker.get("key_sha256")
    if (isinstance(section, str) and section in SECTIONS and isinstance(base, str) and base
            and isinstance(digest, str) and re.fullmatch(r"[a-fA-F0-9]{64}", digest)):
        return _identity(section, base, digest.lower())
    return None


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


_RECOVERY_CREDENTIAL_FIELDS = {
    "access_key", "access_key_id", "access_token", "api_key", "client_secret", "id_token",
    "password", "private_key", "refresh_token", "secret", "secret_access_key", "service_account_json",
    "setup_token", "token",
}


def _has_recovery_credentials(value):
    if isinstance(value, dict):
        return any((str(key).lower() in _RECOVERY_CREDENTIAL_FIELDS
                    and isinstance(item, str) and item.strip()
                    and not any(marker in item.strip().lower() for marker in
                                 ("***", "<redacted>", "[redacted", "…", "...", "*")))
                   or _has_recovery_credentials(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_has_recovery_credentials(item) for item in value)
    return False


def _verify_mirror_backup(accounts, data):
    exported = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(exported, list):
        raise SyncError("Sub2API 没有返回可恢复的账号备份；配置外上游未删除。")
    expected = Counter(
        (row["name"], row["platform"], row["type"])
        for row in accounts if not row.get("parent_account_id")
    )
    actual = Counter()
    for row in exported:
        if not isinstance(row, dict):
            raise SyncError("Sub2API 完整账号备份含无效记录；配置外上游未删除。")
        identity = (row.get("name"), row.get("platform"), row.get("type"))
        credentials = row.get("credentials")
        if (not all(isinstance(value, str) and value for value in identity)
                or not isinstance(credentials, dict) or not _has_recovery_credentials(credentials)):
            raise SyncError("Sub2API 完整账号备份缺少可恢复凭据；配置外上游未删除。")
        actual[identity] += 1
    if actual != expected:
        raise SyncError("Sub2API 账号备份与目标非影子账号不一致；配置外上游未删除。")


def _merged_extra(current: dict, wanted: dict) -> dict:
    result = {k: copy.deepcopy(v) for k, v in (current or {}).items()
              if k not in OWNED_EXTRA_KEYS and not k.startswith(OWNED_EXTRA_PREFIX)
              and k != (current or {}).get("cpa2sub2api_model_metadata_field")}
    result.update(copy.deepcopy(wanted))
    return result


def _manages_whole_account(account: dict, adopted: bool = False) -> bool:
    """这个账号的 credentials 是否要整份按 config.yaml 重写一次。

    刚接管的无标记旧账号、带旧版标记的账号：是 —— 旧工具留下的键要清干净。
    已经由本流程同步过的账号（标记 format 2）：否 —— 只管本工具负责的那些键。
    """
    marker = (account.get("extra") or {}).get("cpa2sub2api_source")
    return adopted or not isinstance(marker, dict) or marker.get("format") != 2


def _preserved(account: dict, wanted: dict, *, adopted: bool = False, rules: dict | None = None) -> dict:
    """目标账号上不归本工具管、同步时要原样留下的内容。

    rules 来自线上契约（目标版本没有对应功能时为空）：
      header_variable_open  请求头变量的起始记号。管理员在后台里加的「身份上报」请求头
                            （值里带变量）config.yaml 表达不了，同步时不能把它删掉；
      name_sync_extra_key   「按上游分组同步名称与备注」开关在账号 extra 里的键名。开着的时候
                            名称和备注归 Sub2API 管，本工具再改回去只会两边来回覆盖。
    """
    rules = rules or {}
    extra = account.get("extra") if isinstance(account.get("extra"), dict) else {}
    name_key = rules.get("name_sync_extra_key")
    if rules.get("name_sync_unknown"):
        # 没读出开关的名字：凡是带「分组同步」字样且为 true 的开关都按已开启处理，宁可少改。
        name_owned = any(value is True and re.search(r"group_?sync", str(key), flags=re.I) for key, value in extra.items())
    else:
        name_owned = bool(name_key) and extra.get(name_key) is True
    kept = {"credential_keys": [], "variable_headers": [], "name": name_owned}
    if _manages_whole_account(account, adopted):
        return kept
    current = account.get("credentials") if isinstance(account.get("credentials"), dict) else {}
    kept["credential_keys"] = sorted(key for key in current if key not in OWNED_CREDENTIAL_KEYS)
    variable_open = rules.get("header_variable_open")
    existing = current.get("header_overrides")
    if isinstance(existing, dict) and (variable_open or rules.get("header_variables_unknown")):
        ours = {str(name).lower() for name in (wanted["credentials"].get("header_overrides") or {})}
        # 不清楚目标是否支持变量时（探测失败），分不出哪些是变量请求头：后台里另加的全部留下。
        kept["variable_headers"] = sorted(
            name for name, value in existing.items()
            if isinstance(value, str) and str(name).lower() not in ours      # 同名时以 config.yaml 为准
            and (rules.get("header_variables_unknown") or variable_open in value))
    return kept


def _target_credentials(account: dict, wanted: dict, kept: dict) -> dict:
    """这次要写进目标账号的 credentials：config.yaml 决定的键 + 目标上要保留的内容。"""
    result = copy.deepcopy(wanted["credentials"])
    current = account.get("credentials") or {}
    for key in kept["credential_keys"]:
        result[key] = copy.deepcopy(current[key])
    if kept["variable_headers"]:
        headers = dict(result.get("header_overrides") or {})
        for name in kept["variable_headers"]:
            headers[name] = current["header_overrides"][name]
        result["header_overrides"] = headers
        result["header_override_enabled"] = (bool(result.get("header_override_enabled"))
                                             or current.get("header_override_enabled") is True)
    return result


def _differences(account: dict, wanted: dict, group_id, enforce_concurrency: bool = False, *,
                 kept: dict | None = None, remove_group_ids=()) -> list:
    kept = kept if kept is not None else _preserved(account, wanted)
    changed = []
    # 并发上限不来自 config.yaml：默认只在新建时写入，已有账号上手工调过的值不覆盖；
    # 显式给了 --concurrency 才统一改成该值。
    for field in ("name", "priority") + (("concurrency",) if enforce_concurrency else ()):
        if field == "name" and kept["name"]:
            continue
        if account.get(field) != wanted.get(field):
            changed.append(field)
    if not kept["name"] and (account.get("notes") or "") != (wanted.get("notes") or ""):
        changed.append("notes")
    current = {k: v for k, v in (account.get("credentials") or {}).items() if k != "api_key"}
    target = {k: v for k, v in _target_credentials(account, wanted, kept).items() if k != "api_key"}
    if _canonical(current) != _canonical(target):
        changed.append("credentials")
    extra = account.get("extra") or {}
    if _canonical(_merged_extra(extra, wanted["extra"])) != _canonical(extra):
        changed.append("extra")
    memberships = _account_group_ids(account)
    targets = tuple(group_id) if isinstance(group_id, (list, tuple, set)) else (group_id,)
    if memberships is not None and (
            any(target is None or target not in memberships for target in targets)
            or bool(set(remove_group_ids) & set(memberships))):
        changed.append("groups")
    desired_status = str((wanted.get("extra") or {}).get("cpa2sub2api_desired_status") or "active")
    # Never force active here: --keep-state must preserve an operator's pause.
    # Active recovery is handled separately by the explicit recover path.
    if desired_status == "inactive" and (account.get("status") != "inactive" or account.get("schedulable") is not False):
        changed.append("status")
    if account.get("auto_pause_on_expired") is True:
        changed.append("auto_pause_on_expired")
    if account.get("expires_at"):
        changed.append("expires_at")
    return changed


def _needs_recovery(account: dict, wanted: dict | None = None) -> bool:
    desired_status = str(((wanted or {}).get("extra") or {}).get("cpa2sub2api_desired_status") or "active")
    if desired_status == "inactive":
        return False
    return (account.get("status") != "active" or account.get("schedulable") is not True
            or bool(account.get("error_message")))


def _could_be_empty_slot(endpoint, endpoints, *, legacy_marker=False):
    if not endpoints:
        return False
    if not endpoint or "" in endpoints or endpoint in endpoints:
        return True
    # Older markers lowercased the path and query. A blank slot has no key digest to disambiguate them.
    return legacy_marker and endpoint == endpoint.lower() and any(value.lower() == endpoint for value in endpoints)


def classify(plan: list, accounts: list, group_ids: dict, *, adopt: dict | None = None,
             enforce_concurrency: bool = False, rules: dict | None = None, empty_credential_scopes=(),
             mirror_upstreams: bool = False, scope_groups: bool = False,
             managed_scope_ids: dict[str, set[int]] | None = None) -> dict:
    """把目标里的账号分成 same / update / create / delete / foreign。

    adopt: {账号 id: identity}，由调用方对「没有本工具标记」的账号核对过真实密钥后给出。
    rules: 目标版本的可选功能（见 _preserved），决定哪些目标侧内容要原样留下。
    """
    wanted = {item["identity"]: item for item in plan}
    old_spellings = {}
    for identity in wanted:
        section, endpoint, digest = identity
        old_spellings.setdefault((section, endpoint.lower(), digest), set()).add(identity)
    apikey_platforms = {item["account"]["platform"] for item in plan}
    source_sites = {(item["account"]["platform"], item["identity"][1]) for item in plan}
    blank_by_section, blank_by_platform = {}, {}
    for section, platform, endpoint in empty_credential_scopes:
        blank_by_section.setdefault(section, set()).add(endpoint)
        if platform:
            blank_by_platform.setdefault(platform, set()).add(endpoint)
    matched, result = {}, {"same": [], "update": [], "create": [], "delete": [], "foreign": [], "recover": [],
                           "protected_empty_credential_ids": [], "protected_managed": 0,
                           "group_membership_unknown": [],
                           "kept": {"credential_keys": 0, "variable_headers": 0, "name": 0}}
    taken_over = set()         # 本次接管的无标记旧账号的 id
    for account in sorted(accounts, key=lambda row: row.get("id") or 0):
        if mirror_upstreams and (not account.get("type") or not account.get("platform")):
            raise SyncError("账号 #%s 的平台或认证类型不可见，无法核对上游，请重新预演。" % account["id"])
        # 目标返回的 extra / credentials 不是对象时（null、列表）按空对象处理，不让一条畸形数据中断整次同步。
        if not isinstance(account.get("extra"), dict) or not isinstance(account.get("credentials"), dict):
            account = dict(account, extra=account.get("extra") if isinstance(account.get("extra"), dict) else {},
                           credentials=account.get("credentials") if isinstance(account.get("credentials"), dict) else {})
        identity = _marker_identity(account)
        if mirror_upstreams and (account.get("type") != "apikey" or account.get("parent_account_id")):
            # The CPA API-key plan describes independent upstreams, never a target-side shadow or OAuth grant.
            result["delete"].append({"id": account["id"], "name": account.get("name"), "foreign": True,
                                     "reason": "源配置未列出的独立认证或影子上游账号"})
            continue
        if identity is not None and identity not in wanted:
            section, endpoint, digest = identity
            near = old_spellings.get((section, endpoint.lower(), digest))
            if near:
                actual = _identity(section, str(account["credentials"].get("base_url") or ""), digest)
                actual_key = account["credentials"].get("api_key")
                if (actual not in near or not isinstance(actual_key, str)
                        or hashlib.sha256(actual_key.encode()).hexdigest() != digest):
                    raise SyncError("账号 #%s 的旧地址标记与源配置只有大小写差异，当前凭据不能确认端点；"
                                    "已停止同步，请核对地址后重试。" % account["id"])
                identity = actual
        adopted = False
        if identity is None and adopt and account.get("id") in adopt:
            identity, adopted = adopt[account["id"]], True
        if adopted and identity in matched:
            # 没有标记、地址和密钥却与一个已受管账号相同：这是别人另建的账号（可能绑在别的分组、
            # 有自己的设置），不是本工具的重复数据。不接管也不删除，留给 --prune-foreign 决定。
            base = _endpoint_key(str(account["credentials"].get("base_url") or ""))
            result["foreign"].append({"id": account["id"], "name": account.get("name"), "platform": account.get("platform"),
                                      "same_site": (account.get("platform"), base) in source_sites,
                                      "same_key_as": matched[identity]["id"]})
            continue
        if identity is None:
            if account.get("type") == "apikey" and _could_be_empty_slot(
                    _endpoint_key(str(account["credentials"].get("base_url") or "")),
                    blank_by_platform.get(account.get("platform"))):
                result["protected_empty_credential_ids"].append(account["id"])
                continue
            if mirror_upstreams or (account.get("type") == "apikey" and account.get("platform") in apikey_platforms):
                base = _endpoint_key(str((account.get("credentials") or {}).get("base_url") or ""))
                result["foreign"].append({"id": account["id"], "name": account.get("name"),
                                          "platform": account.get("platform"),
                                          "same_site": (account.get("platform"), base) in source_sites})
            continue
        if identity not in wanted:
            if _could_be_empty_slot(identity[1], blank_by_section.get(identity[0]), legacy_marker=True):
                result["protected_empty_credential_ids"].append(account["id"])
                result["protected_managed"] += 1
                continue
            result["delete"].append({"id": account["id"], "name": account.get("name"), "reason": "config.yaml 里已没有这条上游"})
        elif identity in matched:
            reason = "与 #%s 重复" % matched[identity]["id"]
            if matched[identity]["id"] in taken_over:
                # 同一条上游有两个账号时保留 ID 小的。先建的是无标记旧账号时，被删的是这个带标记的：写明白。
                reason += "：#%s 是更早建的无标记账号，本次接管并保留它" % matched[identity]["id"]
            result["delete"].append({"id": account["id"], "name": account.get("name"), "reason": reason})
        else:
            matched[identity] = account
            if adopted:
                taken_over.add(account["id"])
            item = wanted[identity]
            kept = _preserved(account, item["account"], adopted=adopted, rules=rules)
            for name in result["kept"]:
                result["kept"][name] += 1 if kept[name] else 0
            removable = _removable_scope_ids(item, group_ids, scope_groups, managed_scope_ids)
            fields = _differences(
                account, item["account"], _target_group_ids(item, group_ids, scope_groups),
                enforce_concurrency, kept=kept, remove_group_ids=removable)
            if adopted and "extra" not in fields:
                fields.append("extra")
            entry = {"id": account["id"], "name": item["account"]["name"], "fields": fields, "item": item,
                     "account": account, "adopted": adopted, "kept": kept}
            if _account_group_ids(account) is None:
                result["group_membership_unknown"].append(account["id"])
                continue
            (result["update"] if fields else result["same"]).append(entry)
            if _needs_recovery(account, item["account"]):
                # 错误原文来自上游，可能带着密钥样式的字符串；它会进终端和同步报告，先抹掉再截断。
                result["recover"].append({"id": account["id"], "name": account.get("name"),
                                          "status": account.get("status"), "schedulable": account.get("schedulable"),
                                          "error": _scrub_upstream_text(account.get("error_message"))[:80]})
    for identity, item in wanted.items():
        if identity not in matched:
            result["create"].append({"name": item["account"]["name"], "item": item})
    return result


def _group_name(short: str) -> str:
    return "%s-%s" % (GROUP_PREFIX, short)


SCOPE_GROUP_PREFIX = "Scope-"
SCOPE_GROUP_DESCRIPTION_PREFIX = "cpa2sub2api-scope:v1:"


def _scope_group(item: dict) -> tuple[str | None, str | None]:
    """Return the additive view group for one account's exact model scope.

    Sub2API merges model_mapping from every schedulable account in a group.
    The section groups remain the compatibility groups used by existing API
    keys.  An additional exclusive scope group exposes each distinct mapping
    separately without moving the account out of its original section group.
    """
    account = item["account"]
    mapping = (account.get("credentials") or {}).get("model_mapping")
    desired = str((account.get("extra") or {}).get("cpa2sub2api_desired_status") or "active")
    if not isinstance(mapping, dict) or not mapping or desired == "inactive":
        return None, None
    canonical = json.dumps(mapping, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    identity = "\0".join((str(item["section"]), str(account.get("platform") or ""), canonical))
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
    return (SCOPE_GROUP_PREFIX + str(item["group"]) + "-" + digest,
            SCOPE_GROUP_DESCRIPTION_PREFIX + str(item["section"]))


def _scope_group_descriptions(plan: list) -> dict[str, str]:
    descriptions = {}
    identities = {}
    for item in plan:
        short, description = _scope_group(item)
        if short is None:
            continue
        previous = descriptions.setdefault(short, description)
        if previous != description:
            raise SyncError("同一权限范围分组的来源段不一致：" + short)
        account = item["account"]
        signature = "\0".join((
            str(item["section"]), str(account.get("platform") or ""),
            json.dumps((account.get("credentials") or {}).get("model_mapping"),
                       sort_keys=True, ensure_ascii=False, separators=(",", ":")),
        ))
        previous_signature = identities.setdefault(short, signature)
        if previous_signature != signature:
            raise SyncError("权限范围分组哈希冲突，拒绝合并不同模型范围：" + short)
    return descriptions


def _target_group_ids(item: dict, group_ids: dict, scope_groups: bool = True) -> tuple:
    targets = [group_ids.get(item["group"])]
    if scope_groups:
        short, _description = _scope_group(item)
        if short is not None:
            targets.append(group_ids.get(short))
    return tuple(targets)


def _managed_scope_groups(groups: list) -> dict[str, set[int]]:
    """Managed exclusive view groups, identified by description marker."""
    result: dict[str, set[int]] = {}
    for row in groups:
        name = row.get("name")
        description = row.get("description")
        if (not isinstance(name, str) or not name.startswith(GROUP_PREFIX + "-" + SCOPE_GROUP_PREFIX)
                or not isinstance(description, str)
                or not description.startswith(SCOPE_GROUP_DESCRIPTION_PREFIX)
                or row.get("is_exclusive") is not True):
            continue
        section = description[len(SCOPE_GROUP_DESCRIPTION_PREFIX):]
        if section:
            result.setdefault(section, set()).add(row["id"])
    return result


def _removable_scope_ids(item: dict, group_ids: dict, scope_groups: bool,
                         managed_scope_ids: dict[str, set[int]] | None) -> set[int]:
    if not scope_groups or not managed_scope_ids:
        return set()
    short, _description = _scope_group(item)
    target = group_ids.get(short) if short is not None else None
    return set(managed_scope_ids.get(str(item["section"]), set())) - ({target} if target is not None else set())


def _load_groups(client: AdminClient, plan: list, *, scope_groups: bool = False) -> tuple[dict, list, list]:
    data = client.groups()
    group_ids, missing, unavailable = _plan_groups(data, plan, scope_groups=scope_groups)
    if unavailable:
        raise SyncError("计划组已停用或平台不匹配，不能使用或重复新建。")
    return group_ids, missing, data


def _plan_groups(data: list, plan: list, *, scope_groups: bool = False) -> tuple[dict, list, dict]:
    by_name, needed = {}, {}
    descriptions = _scope_group_descriptions(plan) if scope_groups else {}
    for row in data:
        name = row.get("name")
        if not isinstance(name, str) or not name.strip() or name in by_name:
            raise SyncError("目标分组名称缺失或重复，请重新预演。")
        by_name[name] = row
    for item in plan:
        short, platform = item["group"], item["account"]["platform"]
        if not platform or needed.setdefault(short, platform) != platform:
            raise SyncError("同一计划组的平台缺失或不一致。")
        if scope_groups:
            scope_short, _description = _scope_group(item)
            if scope_short is not None and (not platform or needed.setdefault(scope_short, platform) != platform):
                raise SyncError("同一权限范围分组的平台缺失或不一致。")
    group_ids, missing, unavailable = {}, [], {}
    for short, platform in needed.items():
        name = _group_name(short)
        group = by_name.get(name)
        group_ids[short] = group["id"] if group else None
        if group is None:
            missing.append((short, platform))
        elif group.get("status") != "active":
            unavailable[name] = "not_active"
        elif group.get("platform") != platform:
            unavailable[name] = "platform_mismatch"
        elif (scope_groups and short.startswith(SCOPE_GROUP_PREFIX)
              and (group.get("is_exclusive") is not True
                   or group.get("description") != descriptions.get(short))):
            unavailable[name] = "scope_group_mismatch"
    return group_ids, missing, unavailable


def _binding_problems(before: list, after: list, changes: dict, group_ids: dict,
                      scope_groups: bool = True,
                      managed_scope_ids: dict[str, set[int]] | None = None) -> int:
    """An acknowledged write must not hide loss of operator-assigned groups."""
    original = {row["id"]: row.get("group_ids") for row in before}
    current = {row["id"]: row.get("group_ids") for row in after}
    problems = 0
    for entry in changes["same"] + changes["update"]:
        aid = entry["id"]
        item = entry["item"]
        removable = _removable_scope_ids(item, group_ids, scope_groups, managed_scope_ids)
        expected = (set(original[aid]) - removable) | set(_target_group_ids(item, group_ids, scope_groups))
        if not expected.issubset(current.get(aid) or []):
            problems += 1
    return problems


def _adopt_foreign(client: AdminClient, plan: list, accounts: list, log, *, verified=None, mirror_upstreams=False) -> dict:
    """给没有标记的旧账号核对真实密钥：与 config.yaml 某条完全相同就原位接管。"""
    wanted = {item["identity"] for item in plan}
    by_platform: dict = {}
    for item in plan:
        by_platform.setdefault(item["account"]["platform"], set()).add(item["section"])
    candidates = [a for a in accounts if _marker_identity(a) is None and a.get("type") == "apikey"
                  and a.get("platform") in by_platform and not (mirror_upstreams and a.get("parent_account_id"))]
    source_sites = {(item["account"]["platform"], item["identity"][1]) for item in plan}
    adopt, taken = {}, set()
    for index, account in enumerate(candidates, 1):
        status, data, _ = client.call("GET", "/admin/accounts/data?ids=%d&include_proxies=false" % account["id"])
        if status in (401, 403) and not mirror_upstreams:
            log("  （管理密钥没有导出权限，跳过对 %d 个无标记旧账号的接管核对）" % len(candidates))
            return adopt
        exported = (data or {}).get("accounts") if isinstance(data, dict) else None
        credentials = (exported[0].get("credentials") or {}) if (
            status == 200 and isinstance(exported, list) and len(exported) == 1 and isinstance(exported[0], dict)
            and all(exported[0].get(field, account.get(field)) == account.get(field) for field in ("name", "type", "platform"))
        ) else {}
        if not isinstance(credentials, dict):
            credentials = {}
        key, base = str(credentials.get("api_key") or ""), str(credentials.get("base_url") or "")
        if not key or not base or (mirror_upstreams and ("***" in key or key == "<redacted>")):
            listed = account.get("credentials")
            listed_base = listed.get("base_url") if isinstance(listed, dict) else None
            if mirror_upstreams and (not listed_base or (account["platform"], _endpoint_key(str(listed_base))) in source_sites):
                raise SyncError("账号 #%s 的完整凭据不可核对，可能与配置中的上游相同。请检查管理导出权限后重新预演。" % account["id"])
            continue
        if verified is not None:
            verified.add(account["id"])
        digest = hashlib.sha256(key.encode()).hexdigest()
        mode = (account.get("extra") or {}).get("openai_responses_mode")
        sections = sorted(by_platform[account["platform"]],
                          key=lambda s: 0 if SECTIONS[s][2] == mode else 1)
        twin_of = None
        for section in sections:
            identity = _identity(section, base, digest)
            if identity in wanted and identity not in taken:
                adopt[account["id"]] = identity
                taken.add(identity)
                break
            if identity in wanted and twin_of is None:
                twin_of = identity
        else:
            # 这条上游已经被另一个无标记账号接管了：它同样是「地址和密钥都核对过、与受管账号相同」的账号。
            # 照记下来，分类时归到「另建的同一把密钥」那一类；否则会被说成「密钥不同或无法核对」。
            if twin_of is not None:
                adopt[account["id"]] = twin_of
        if index % 25 == 0:
            log("  已核对 %d / %d 个无标记旧账号" % (index, len(candidates)))
    return adopt


def _update_body(entry: dict, group_id, enforce_concurrency: bool = False, remove_group_ids=()) -> dict:
    wanted, account = entry["item"]["account"], entry["account"]
    kept = entry.get("kept") or _preserved(account, wanted, adopted=bool(entry.get("adopted")))
    groups = _account_group_ids(account)
    if groups is None:
        raise SyncError("账号分组归属无法核实，未生成更新请求。")
    targets = [value for value in (tuple(group_id) if isinstance(group_id, (list, tuple, set)) else (group_id,))
               if value is not None]
    if any(value is None for value in (tuple(group_id) if isinstance(group_id, (list, tuple, set)) else (group_id,))):
        raise SyncError("目标分组尚未建立或无法核实，未生成更新请求。")
    if any(type(value) is not int or value <= 0 for value in targets):
        raise SyncError("目标分组 ID 无效，未生成更新请求。")
    merged_groups = [value for value in groups if value not in set(remove_group_ids)]
    for value in targets:
        if value not in merged_groups:
            merged_groups.append(value)
    groups_changed = merged_groups != groups
    if set(entry.get("fields", ())) == {"groups"}:
        if not groups_changed:
            raise SyncError("分组变更与当前绑定不符，请重新预演。")
        return {"group_ids": merged_groups, "confirm_mixed_channel_risk": True}
    desired_status = str((wanted.get("extra") or {}).get("cpa2sub2api_desired_status") or "active")
    body = {"name": wanted["name"], "notes": wanted.get("notes") or "",
            "credentials": _target_credentials(account, wanted, kept),
            "extra": _merged_extra(account.get("extra") or {}, wanted["extra"]),
            "priority": wanted["priority"],
            "auto_pause_on_expired": False, "confirm_mixed_channel_risk": True}
    if groups_changed:
        body["group_ids"] = merged_groups
    if desired_status == "inactive":
        body["status"] = "inactive"
    if kept["name"]:
        # 名称和备注由 Sub2API 按上游分组同步：把现有的原样带回去，不改。
        body["name"], body["notes"] = account.get("name") or wanted["name"], account.get("notes") or ""
    if enforce_concurrency:
        body["concurrency"] = wanted["concurrency"]
    if account.get("expires_at"):
        body["expires_at"] = 0
    return body


def _create_payload(item, group_ids, scope_groups: bool = True):
    body = dict(copy.deepcopy(item["account"]),
                group_ids=[gid for gid in _target_group_ids(item, group_ids, scope_groups)
                           if gid is not None],
                confirm_mixed_channel_risk=True)
    if len(body["group_ids"]) != (2 if scope_groups and _scope_group(item)[0] is not None else 1):
        raise SyncError("新账号的目标分组尚未建立或无法核实。")
    if body["extra"].get("cpa2sub2api_desired_status") == "inactive":
        # Batch creation defaults to active. Withhold the real URL, headers and key until disabled.
        body["credentials"] = {"api_key": "inactive-staging", "base_url": INACTIVE_STAGING_URL}
    return body


def _apply_created_inactive(client: AdminClient, changes: dict, log) -> int:
    """Restore credentials only after the target confirms the newly created account is stopped."""
    wanted = {row["item"]["identity"]: row["item"]["account"] for row in changes.get("create") or []
              if row["item"]["account"]["extra"].get("cpa2sub2api_desired_status") == "inactive"}
    if not wanted:
        return 0
    rows = client.accounts()
    staged = {int(row["id"]): _marker_identity(row) for row in rows if _marker_identity(row) in wanted
              and (row.get("credentials") or {}).get("base_url") == INACTIVE_STAGING_URL}
    ids = list(staged)
    for start in range(0, len(ids), 100):
        chunk = ids[start:start + 100]
        status, _data, parsed = client.call("POST", "/admin/accounts/bulk-update",
                                            {"account_ids": chunk, "status": "inactive", "schedulable": False})
        if status != 200:
            raise SyncError("新建停用账号设置 inactive 失败：HTTP %s %s" % (status, str(parsed)[:160]))
    if ids:
        stopped = {row["id"]: row for row in client.accounts() if row["id"] in staged}
        for aid, identity in staged.items():
            row = stopped.get(aid) or {}
            if (_marker_identity(row) != identity or row.get("status") != "inactive" or row.get("schedulable") is not False
                    or (row.get("credentials") or {}).get("base_url") != INACTIVE_STAGING_URL):
                raise SyncError("未能读回确认新建账号已停用，未写入其真实凭据。")
            status, _, _ = client.call("PUT", "/admin/accounts/%d" % aid,
                                       {"credentials": wanted[identity]["credentials"], "status": "inactive"})
            if status != 200:
                raise SyncError("写入已停用账号的凭据失败：HTTP %s。" % status)
        log("  [停用] 新建账号已设为 inactive: %d" % len(ids))
    return len(ids)


def _summary(changes: dict, missing_groups: list) -> dict:
    fields: dict = {}
    for entry in changes["update"]:
        for field in entry["fields"]:
            fields[field] = fields.get(field, 0) + 1
    return {"unchanged": len(changes["same"]), "update": len(changes["update"]), "create": len(changes["create"]),
            "delete": len(changes["delete"]), "recover": len(changes["recover"]),
            "untouched_foreign": len(changes["foreign"]), "adopted": sum(1 for e in changes["update"] if e["adopted"]),
            "unknown_group_membership": len(changes.get("group_membership_unknown", [])),
            "update_fields": fields, "missing_groups": [_group_name(short) for short, _p in missing_groups],
            # 目标账号上不归本工具管、原样留下的内容（各有多少个账号）。
            "kept_on_target": dict(changes.get("kept") or {})}


def _report(changes: dict, summary: dict, extra: dict) -> dict:
    def updated(entry):
        row = {"id": entry["id"], "name": entry["name"], "fields": entry["fields"], "adopted": entry["adopted"]}
        current = entry["account"].get("name")
        if current and current != entry["name"]:
            row["current_name"] = current          # 目标上现在的名字（接管或改过名时与新名字不同）
        return row

    return dict(extra, plan=summary,
                update=[updated(e) for e in changes["update"]],
                create=[row["name"] for row in changes["create"]],
                delete=[dict(row) for row in changes["delete"]],
                recover=[dict(row) for row in changes["recover"]],
                foreign=[dict(row) for row in changes["foreign"]])


MASS_DELETE_FLOOR = 5      # 一次删除不超过这么多个受管账号时不追问
LIST_LIMIT = 15            # 终端里每一类（新增 / 更新 / 删除 / 恢复）最多列这么多条，完整清单在同步报告里
# 没给 --sync-report 时，同步报告写到输出文件所在目录的固定文件名（不含密钥）。
PREVIEW_REPORT_NAME = "sync-preview-report.json"
SYNC_REPORT_NAME = "sync-report.json"


def _pruned(row: dict) -> dict:
    """--prune-foreign 要删除的非本工具账号：写明删除原因。"""
    if row.get("same_key_as"):
        # 它的地址和密钥在 config.yaml 里是有的（已核对与受管账号是同一把），不能说成「不在 config.yaml 里」。
        reason = ("没有本工具的标记，地址和密钥与受管账号 #%s 相同（config.yaml 里有这条上游，仍由 #%s 提供）；"
                  "按 --prune-foreign 删除" % (row["same_key_as"], row["same_key_as"]))
    else:
        reason = "不在 config.yaml 里的 API Key 账号（--prune-foreign）"
    return dict(row, reason=reason, foreign=True)


def sync(client: AdminClient, plan: list, *, apply: bool, backup_dir: str, prune_foreign: bool = False, mirror_upstreams: bool = False,
         keep_state: bool = False, adopt: bool = True, overload_minutes: int | None = None,
         enforce_concurrency: bool = False, rules: dict | None = None, allow_mass_delete: bool = False,
         log=print, empty_credential_scopes=(), expected_delete_ids=None,
         scope_groups: bool = True) -> dict:
    writes_before = client.writes
    if mirror_upstreams and not adopt:
        raise SyncError("全量上游同步需要核对已有账号的凭据，请去掉 --no-adopt。")
    accounts, previous_groups, group_evidence = _group_snapshot(client)
    group_ids, missing_groups, unavailable_groups = _plan_groups(
        previous_groups, plan, scope_groups=scope_groups)
    managed_scope_ids = _managed_scope_groups(previous_groups) if scope_groups else {}
    verified_accounts = set()
    prune_foreign = prune_foreign or mirror_upstreams
    adopted = _adopt_foreign(client, plan, accounts, log, verified=verified_accounts, mirror_upstreams=mirror_upstreams) if adopt else {}
    changes = classify(plan, accounts, group_ids, adopt=adopted, enforce_concurrency=enforce_concurrency,
                       rules=rules, empty_credential_scopes=empty_credential_scopes,
                       mirror_upstreams=mirror_upstreams, scope_groups=scope_groups,
                       managed_scope_ids=managed_scope_ids)
    creating = {row["item"]["account"]["platform"] for row in changes["create"]}
    for account in accounts:
        if (account.get("type") != "apikey" or (mirror_upstreams and account.get("parent_account_id")) or account.get("id") in verified_accounts
                or _marker_identity(account) is not None
                or (not prune_foreign and account.get("platform") not in creating)):
            continue
        credentials = account.get("credentials")
        if not isinstance(credentials, dict) or not credentials.get("base_url"):
            raise SyncError("账号 #%s 的来源标记或端点不可见，无法排除重复创建或误删；"
                            "请使用能核对账号来源的管理凭据重新预演。本次未写入目标。" % account.get("id"))
    # 大批量删除的保险：config.yaml 读漏了、拿错了文件、契约没核对清楚时，表现都是「目标上一大批受管账号
    # 在 config.yaml 里找不到」。这时不直接删，要求使用者明确确认。
    removed = sum(1 for row in changes["delete"] if row.get("reason", "").startswith("config.yaml"))
    if mirror_upstreams:
        removed = len(changes["delete"]) + len(changes["foreign"])
    managed = len(changes["same"]) + len(changes["update"]) + removed + changes["protected_managed"]
    mass = bool(removed) and (not plan or (removed > MASS_DELETE_FLOOR and removed * 2 > managed))
    if prune_foreign:
        changes["delete"] += [_pruned(row) for row in changes["foreign"]]
        changes["foreign"] = []
    if mirror_upstreams:
        shadow_ids = {a["id"] for a in accounts if a.get("parent_account_id")}
        changes["delete"].sort(key=lambda row: row["id"] not in shadow_ids)
    if expected_delete_ids is not None and {row["id"] for row in changes["delete"]} != expected_delete_ids:
        raise SyncError("待删除上游账号已变化，请重新预演。")
    if keep_state:
        changes["recover"] = []
    unknown_ids = {row["id"] for row in accounts if _account_group_ids(row) is None}
    unknown_deletes = {row["id"] for row in changes["delete"]} & unknown_ids
    summary = _summary(changes, missing_groups)
    summary["unknown_delete_membership"] = len(unknown_deletes)
    summary["unavailable_plan_groups"] = unavailable_groups
    summary["group_readback_stable"] = group_evidence["ungrouped_query_stable"]
    summary["group_review_required"] = bool(changes["group_membership_unknown"] or unknown_deletes or
                                            unavailable_groups or not summary["group_readback_stable"])
    # 地址里若带用户名口令，不进终端输出和同步报告。
    receipt = _report(changes, summary, {"target": _redact_text(client.base), "target_accounts": len(accounts),
                                         "source_accounts": len(plan), "phase": "preview", "upstream_requests": 0})
    receipt["group_membership_readback"] = group_evidence
    protected = changes["protected_empty_credential_ids"]
    if empty_credential_scopes:
        summary["protected_empty_credentials"] = len(protected)
        receipt["protected_empty_credential_ids"] = protected
    if not plan and changes["protected_managed"] and not mass:
        receipt["empty_plan_guard"] = True
        if apply and not allow_mass_delete:
            raise SyncError("config.yaml 里一个有效上游都没有读到，空密钥可能对应的目标账号已保留。"
                            "本次未修改目标。请补全配置；确认空计划后可用 --allow-mass-delete 执行，其保护仍然有效。")
    if mass:
        receipt["mass_delete"] = {"deleting": removed, "managed": managed}
    if not apply:
        return receipt
    if summary["group_review_required"]:
        raise SyncError("分组状态、平台或账号归属未核实，未修改目标。请查看同步预演中的分组核对结果。")
    if mass and not allow_mass_delete:
        raise SyncError("本次会删除 %d 个受管账号，目标上一共 %d 个%s。这通常说明 config.yaml 没读全或拿错了文件，"
                        "已停止，未做任何改动。先用 --sync-preview 看完整的删除清单（这种情况下预演会把要删除的账号"
                        "全部列出，并写进同步报告）；确认确实要删，加 --allow-mass-delete 再执行。"
                        % (removed, managed, "，而 config.yaml 里一个上游都没有读到" if not plan else ""))

    status, data, _ = client.call("GET", "/admin/accounts/data")
    exported = status == 200 and isinstance(data, dict)
    foreign_deletes = sum(1 for row in changes["delete"] if row.get("foreign"))
    if mirror_upstreams and changes["delete"]:
        _verify_mirror_backup(accounts, data if exported else {})
    if not exported and foreign_deletes:
        raise SyncError("管理密钥没有导出权限，备份里不会有任何账号的密钥；--prune-foreign 要删除的 %d 个非本工具账号"
                        "删掉以后无法从备份恢复。已停止，未做任何改动。请换一把有导出权限的管理密钥，或去掉 --prune-foreign。"
                        % foreign_deletes)
    os.makedirs(backup_dir, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=backup_dir,
                                         prefix="sync-backup-%s-" % stamp, suffix=".private.json",
                                         delete=False) as handle:
            backup_path = handle.name
            # Web exports omit account state and group bindings, including shadow accounts.
            backup = {"kind": "sub2api-export" if exported else "account-list",
                      "accounts": accounts, "groups": previous_groups}
            if exported:
                backup["data"] = data
            json.dump(backup, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
    except (OSError, TypeError, ValueError) as error:
        if backup_path is not None:
            os.unlink(backup_path)
        raise LocalFileError("同步前备份写入失败（%s），目标未修改。" % type(error).__name__) from error
    receipt.update(phase="writing", backup=backup_path, backup_kind="sub2api-export" if exported else "account-list")
    if exported:
        log("  已备份目标现状 -> %s" % backup_path)
    else:
        log("  已备份目标现状（只有账号列表，不含密钥：管理密钥没有导出权限）-> %s" % backup_path)

    errors = []
    scope_descriptions = _scope_group_descriptions(plan) if scope_groups else {}
    for short, platform in missing_groups:
        if short.startswith(SCOPE_GROUP_PREFIX) and short not in scope_descriptions:
            errors.append("权限范围分组缺少来源标记，不能新建：%s" % short)
            continue
        payload = {
            "name": _group_name(short), "platform": platform, "rate_multiplier": 1.0,
            "description": "从 CPA %s 段同步的上游" % short, "long_context_pricing_enabled": True}
        if short in scope_descriptions:
            payload.update(is_exclusive=True, description=scope_descriptions[short])
        status, data, parsed = client.call("POST", "/admin/groups", payload)
        if (status == 200 and isinstance(data, dict) and type(data.get("id")) is int and data["id"] > 0
                and data["id"] not in group_ids.values() and data["id"] not in {row["id"] for row in previous_groups}):
            group_ids[short] = data["id"]
            log("  新建分组 %s (id=%s)" % (_group_name(short), data["id"]))
        else:
            errors.append("新建分组 %s 失败：HTTP %s %s" % (_group_name(short), status, str(parsed)[:160]))
    # Recheck before replacing bindings. The backup call and group creation can take time.
    if not errors and (missing_groups or any("groups" in row["fields"] for row in changes["update"])):
        try:
            current_accounts, current_groups, check = _group_snapshot(client)
            current_ids, missing, bad = _plan_groups(
                current_groups, plan, scope_groups=scope_groups)
            fresh = {row["id"]: row for row in current_accounts}
            if current_ids != group_ids or missing or bad or not check["ungrouped_query_stable"]:
                raise SyncError("计划组状态已变化。")
            for entry in changes["update"]:
                if "groups" not in entry["fields"]:
                    continue
                row = fresh.get(entry["id"], {})
                if (_account_group_ids(row) != _account_group_ids(entry["account"])
                        or _marker_identity(row) != _marker_identity(entry["account"])):
                    raise SyncError("账号绑定已变化。")
        except SyncError:
            errors.append("绑定前读回未通过，未执行账号变更，请核对备份后重新预演。")
    if errors:
        receipt.update(phase="failed", errors=errors, writes=client.writes - writes_before)
        return receipt

    done = {"updated": 0, "created": 0, "deleted": 0, "recovered": 0}
    # 两类最常见的批量变化走批量接口，一次写入搞定一批（管理密钥每分钟只允许 60 次写）：
    #   · 刚从网页导入、还没有任何分组的账号 -> 按分组一次绑定；
    #   · 只有优先级变了（config.yaml 插入或移走一个站，后面的档位整体平移）-> 按新档位一次改。
    individually, bind, shift = [], {}, {}
    for entry in changes["update"]:
        fields = set(entry["fields"])
        target_ids = _target_group_ids(entry["item"], group_ids, scope_groups)
        removable = _removable_scope_ids(
            entry["item"], group_ids, scope_groups, managed_scope_ids)
        if ("status" in fields and entry["item"]["account"]["extra"].get("cpa2sub2api_desired_status") == "inactive"):
            status, _, _ = client.call("POST", "/admin/accounts/bulk-update",
                                       {"account_ids": [entry["id"]], "status": "inactive", "schedulable": False})
            if status != 200:
                errors.append("无法停用账号 #%d，未修改该账号的凭据。" % entry["id"])
                continue
            if (entry["account"].get("credentials") or {}).get("base_url") == INACTIVE_STAGING_URL:
                actual = next((row for row in client.accounts() if row["id"] == entry["id"]), {})
                if (_marker_identity(actual) != entry["item"]["identity"] or actual.get("status") != "inactive"
                        or actual.get("schedulable") is not False):
                    errors.append("未能读回确认账号 #%d 已停用，未修改该账号的凭据。" % entry["id"])
                    continue
        if (fields == {"groups"} and entry["account"].get("group_ids") == []
                and all(gid is not None for gid in target_ids) and not removable):
            bind.setdefault(target_ids, []).append(entry)
        elif fields == {"priority"}:
            shift.setdefault(entry["item"]["account"]["priority"], []).append(entry)
        else:
            individually.append(entry)
    for label, batches, make in (("绑定分组", bind, lambda ids: {"group_ids": list(ids), "confirm_mixed_channel_risk": True}),
                                 ("调整优先级", shift, lambda value: {"priority": value})):
        for value, entries in batches.items():
            for start in range(0, len(entries), 100):
                chunk = entries[start:start + 100]
                status, _data, parsed = client.call("POST", "/admin/accounts/bulk-update",
                                                    dict(make(value), account_ids=[e["id"] for e in chunk]))
                if status == 200:
                    done["updated"] += len(chunk)
                else:
                    errors.append("批量%s失败：HTTP %s %s" % (label, status, str(parsed)[:160]))
    for index, entry in enumerate(individually, 1):
        status, _data, parsed = client.call("PUT", "/admin/accounts/%d" % entry["id"],
                                            _update_body(
                                                entry, _target_group_ids(entry["item"], group_ids, scope_groups),
                                                enforce_concurrency,
                                                remove_group_ids=_removable_scope_ids(
                                                    entry["item"], group_ids, scope_groups, managed_scope_ids)))
        if status == 200:
            done["updated"] += 1
        else:
            errors.append("更新 #%s %s 失败：HTTP %s %s" % (entry["id"], entry["name"], status, str(parsed)[:160]))
        if index % 25 == 0:
            log("  已逐个更新 %d / %d" % (index, len(individually)))
    for start in range(0, len(changes["create"]), 20):
        chunk = changes["create"][start:start + 20]
        payload = [_create_payload(row["item"], group_ids, scope_groups) for row in chunk]
        status, data, parsed = client.call("POST", "/admin/accounts/batch", {"accounts": payload})
        results = (data or {}).get("results") if isinstance(data, dict) else None
        if status != 200 or not isinstance(results, list):
            errors.append("新增一批账号失败：HTTP %s，未取得逐项结果。" % status)
            continue
        if len(results) != len(chunk):
            errors.append("批量新增回执不完整：提交 %d 项，返回 %d 项。" % (len(chunk), len(results)))
        for result in results:
            if not isinstance(result, dict) or not isinstance(result.get("success"), bool):
                errors.append("批量新增回执缺少有效的逐项成功标记。")
            elif result.get("success"):
                done["created"] += 1
            else:
                errors.append("新增 %s 失败：%s" % (_scrub_upstream_text(result.get("name")),
                                             _scrub_upstream_text(result.get("error"))[:160]))
    created_inactive = _apply_created_inactive(client, changes, log)
    if created_inactive:
        done["created_inactive"] = done.get("created_inactive", 0) + created_inactive
    recover_ids = [row["id"] for row in changes["recover"]]
    for start in range(0, len(recover_ids), 50):
        chunk = recover_ids[start:start + 50]
        client.call("POST", "/admin/accounts/batch-clear-error", {"account_ids": chunk})
        status, _data, parsed = client.call("POST", "/admin/accounts/bulk-update",
                                            {"account_ids": chunk, "status": "active", "schedulable": True})
        if status == 200:
            done["recovered"] += len(chunk)
        else:
            errors.append("恢复启用失败：HTTP %s %s" % (status, str(parsed)[:160]))
    if overload_minutes:
        status, _data, parsed = client.call("PUT", "/admin/settings/overload-cooldown",
                                            {"enabled": True, "cooldown_minutes": int(overload_minutes)})
        if status != 200:
            errors.append("调整 529 过载冷却失败：HTTP %s %s" % (status, str(parsed)[:160]))

    # 密钥轮换分两次写入。先在目标读回接替账号及其设置，再撤下旧账号。
    if changes["delete"] and not errors:
        try:
            latest_accounts, latest_groups, latest_readback = _group_snapshot(client)
            latest_ids, missing, bad = _plan_groups(
                latest_groups, plan, scope_groups=scope_groups)
            if (latest_ids != group_ids or missing or bad or not latest_readback["ungrouped_query_stable"]
                    or _binding_problems(accounts, latest_accounts, changes, group_ids,
                                         scope_groups, managed_scope_ids)):
                raise SyncError("删除前分组核对未通过。")
            original = {row["id"]: row for row in accounts}
            latest = {row["id"]: row for row in latest_accounts}
            for doomed in changes["delete"]:
                aid = doomed["id"]
                if (aid not in latest or _account_group_ids(latest[aid]) != _account_group_ids(original[aid])
                        or _marker_identity(latest[aid]) != _marker_identity(original[aid])):
                    raise SyncError("删除前账号或绑定已变化。")
            latest_adopt = _adopt_foreign(client, plan, latest_accounts, log, mirror_upstreams=True) if mirror_upstreams and adopt else {}
            before_delete = classify(plan, latest_accounts, group_ids, adopt=latest_adopt, enforce_concurrency=enforce_concurrency,
                                     rules=rules, empty_credential_scopes=empty_credential_scopes,
                                     mirror_upstreams=mirror_upstreams, scope_groups=scope_groups,
                                     managed_scope_ids=managed_scope_ids)
        except SyncError:
            receipt.update(phase="verify_failed", done=done, writes=client.writes - writes_before,
                           deferred_delete_ids=[row["id"] for row in changes["delete"]],
                           errors=["删除前无法读回并核对目标账号，本次删除已暂缓。请检查管理端后重新预演。"])
            return receipt
        removable_ids = {row["id"] for row in before_delete["delete"]}
        if prune_foreign:
            removable_ids.update(row["id"] for row in before_delete["foreign"])
        if (before_delete["create"] or before_delete["update"] or before_delete["group_membership_unknown"]
                or (not keep_state and before_delete["recover"])):
            errors.append("删除前读回仍有应新增、更新或恢复的账号。")
        elif protected != before_delete["protected_empty_credential_ids"]:
            errors.append("删除前读回的空密钥保护清单已变化。")
        elif ((mirror_upstreams and removable_ids != {row["id"] for row in changes["delete"]})
              or any(row["id"] not in removable_ids for row in changes["delete"])):
            errors.append("删除前读回的待删除账号已变化。")
    acknowledged_deletes = set()
    if changes["delete"] and errors:
        receipt["deferred_delete_ids"] = [row["id"] for row in changes["delete"]]
        errors.append("本次暂缓删除 %d 个账号。请核对目标和同步报告后重新预演。" % len(changes["delete"]))
    else:
        for row in changes["delete"]:
            if mirror_upstreams and any(a.get("parent_account_id") == row["id"] for a in latest_accounts):
                try:
                    children = [a for a in client.accounts() if a.get("parent_account_id") == row["id"]]
                except SyncError:
                    children = None
                if children is None or children:
                    receipt.setdefault("deferred_delete_ids", []).append(row["id"])
                    errors.append("暂缓删除父账号 #%s，仍有影子账号或无法核对其状态。" % row["id"])
                    continue
            status, _data, parsed = client.call("DELETE", "/admin/accounts/%d" % row["id"])
            if status == 200:
                acknowledged_deletes.add(row["id"])
            else:
                errors.append("删除 #%s 失败：HTTP %s %s" % (row["id"], status, str(parsed)[:160]))

    try:
        final_accounts, final_groups, final_group_evidence = _group_snapshot(client)
        final_group_ids, final_missing, final_unavailable = _plan_groups(
            final_groups, plan, scope_groups=scope_groups)
        after = classify(plan, final_accounts, final_group_ids, enforce_concurrency=enforce_concurrency,
                         rules=rules, empty_credential_scopes=empty_credential_scopes,
                         mirror_upstreams=mirror_upstreams, scope_groups=scope_groups,
                         managed_scope_ids=managed_scope_ids)
    except SyncError:
        receipt.update(phase="verify_failed", done=done, writes=client.writes - writes_before,
                       errors=[*errors, "写入后无法核实分组和账号，请先查看备份及现状再重试。"])
        return receipt
    remaining_ids = {account["id"] for account in final_accounts}
    done["deleted"] = len(acknowledged_deletes - remaining_ids)
    still_present = sorted(acknowledged_deletes & remaining_ids)
    if still_present:
        errors.append("目标已应答删除，但读回仍有 %d 个对应账号；请核对报告中的 still_present_delete_ids。" % len(still_present))
    binding_problems = _binding_problems(
        accounts, final_accounts, changes, group_ids, scope_groups, managed_scope_ids)
    if (final_group_ids != group_ids or final_missing or final_unavailable or binding_problems
            or not final_group_evidence["ungrouped_query_stable"] or after["group_membership_unknown"]):
        errors.append("写入后账号归属、原有绑定或计划组状态未通过读回核验。")
    receipt["group_membership_verify"] = dict(final_group_evidence, missing_bindings=binding_problems)
    leftover = _summary(after, [])
    ok = not errors and not after["update"] and not after["create"] and not after["delete"] and (keep_state or not after["recover"])
    if prune_foreign and after["foreign"]:
        ok = False
    if empty_credential_scopes:
        ok = ok and protected == after["protected_empty_credential_ids"]
    receipt.update(phase="complete" if ok else "verify_failed", done=done, errors=errors, writes=client.writes - writes_before,
                   verify={k: leftover[k] for k in ("unchanged", "update", "create", "delete", "recover", "untouched_foreign", "unknown_group_membership")},
                   still_different=[{"id": e["id"], "name": e["name"], "fields": e["fields"]} for e in after["update"]][:20])
    if still_present:
        receipt["verify"]["still_present_delete_ids"] = still_present
    if empty_credential_scopes:
        receipt["verify"]["protected_empty_credential_ids"] = after["protected_empty_credential_ids"]
    return receipt


def _print_sync(receipt: dict, log=print) -> None:
    plan = receipt["plan"]
    log("目标 %s：现有 %d 个账号；config.yaml 应有 %d 个" % (receipt["target"], receipt["target_accounts"], receipt["source_accounts"]))
    log("  不变 %d · 更新 %d%s · 新增 %d · 删除 %d · 恢复启用 %d · 不动的其他账号 %d" % (
        plan["unchanged"], plan["update"], ("（其中接管无标记旧账号 %d）" % plan["adopted"]) if plan["adopted"] else "",
        plan["create"], plan["delete"], plan["recover"], plan["untouched_foreign"]))
    if plan["update_fields"]:
        log("  更新涉及：" + "、".join("%s×%d" % kv for kv in sorted(plan["update_fields"].items())))
    protected = receipt.get("protected_empty_credential_ids", [])
    if protected:
        log("  空密钥可能对应 %d 个目标账号，已保留；完整账号 ID 见同步报告。" % len(protected))
    if receipt.get("empty_plan_guard") and receipt.get("phase") == "preview":
        log("  未读到有效上游，执行空计划需 --allow-mass-delete 确认。空密钥可能对应的账号仍保留。")
    if plan.get("group_review_required"):
        log("  分组核对未通过，无法执行。计划内归属未知 %d，待删除归属未知 %d，停用或平台不匹配 %d，未分组复核稳定 %s。" % (
            plan.get("unknown_group_membership", 0), plan.get("unknown_delete_membership", 0),
            len(plan.get("unavailable_plan_groups", {})), plan.get("group_readback_stable")))
    if plan["missing_groups"]:
        log("  将新建分组：" + "、".join(plan["missing_groups"]))
    kept = plan.get("kept_on_target") or {}
    notes = [text % kept[name] for name, text in (
        ("credential_keys", "%d 个账号在后台里另外配置的参数"),
        ("variable_headers", "%d 个账号的身份上报请求头（值里带变量）"),
        ("name", "%d 个账号的名称与备注（已开启按上游分组同步）")) if kept.get(name)]
    if notes:
        log("  原样保留目标上的设置：" + "；".join(notes))

    def render_update(row):
        details = []
        if row.get("current_name"):
            details.append("现名 %s" % row["current_name"])
        details.append("改动：" + "、".join(row["fields"]))
        if row.get("adopted"):
            details.append("接管无标记旧账号")
        return "  ~ 更新 #%s %s（%s）" % (row["id"], row["name"], "；".join(details))

    # 每一类逐条列出，最多 LIST_LIMIT 条；超出的写明条数，完整清单在同步报告里。
    # 触发大批量删除保险时，删除清单不截断：使用者要靠它判断是不是读漏了配置。
    for label, rows, render, show_all in (
            ("新增", receipt["create"], lambda name: "  + 新增 %s" % name, False),
            ("更新", receipt["update"], render_update, False),
            ("删除", receipt["delete"], lambda row: "  - 删除 #%s %s（%s）" % (row["id"], row["name"], row["reason"]),
             bool(receipt.get("mass_delete"))),
            ("恢复", receipt["recover"], lambda row: "  + 恢复 #%s %s（status=%s schedulable=%s %s）" % (
                row["id"], row["name"], row["status"], row["schedulable"], row["error"]), False)):
        shown = rows if show_all else rows[:LIST_LIMIT]
        for row in shown:
            log(render(row))
        if len(rows) > len(shown):
            log("    %s只列出前 %d 条，其余 %d 条见同步报告" % (label, len(shown), len(rows) - len(shown)))
    if receipt["foreign"]:
        log("  有 %d 个不是本工具建的 API Key 账号未处理；需要一并清掉时加 --prune-foreign。" % len(receipt["foreign"]))
        # 一个账号只落在一条提示里：密钥已核对为相同的归第二条，其余同站的归第一条。
        twins = [row for row in receipt["foreign"] if row.get("same_key_as")]
        same = [row for row in receipt["foreign"] if row.get("same_site") and not row.get("same_key_as")]
        if same:
            log("  ! 其中 %d 个的上游地址与 config.yaml 里的站点相同（如 #%s %s），但密钥不同或无法核对。"
                "它们会与本工具的账号并存、继续被调度；确认是旧账号就加 --prune-foreign 清掉。"
                % (len(same), same[0]["id"], same[0]["name"]))
        if twins:
            log("  ! 其中 %d 个的地址和密钥与某个受管账号完全相同（如 #%s %s 与 #%s），是另建的账号：默认不接管也不删除；"
                "加 --prune-foreign 会把它一并删除（这条上游仍由受管账号提供，但它自己绑定的分组和单独做的设置会一起消失）。"
                % (len(twins), twins[0]["id"], twins[0]["name"], twins[0]["same_key_as"]))
    if receipt.get("mass_delete") and receipt.get("phase") == "preview":
        log("  ! 本次会删除 %(deleting)d 个受管账号，目标上一共 %(managed)d 个。要删除的账号已在上面全部列出；"
            "执行时需要加 --allow-mass-delete 确认。" % receipt["mass_delete"])
    elif receipt.get("mass_delete"):
        log("  已按 --allow-mass-delete 的确认执行大批量删除：计划删除 %(deleting)d 个受管账号（目标上原有 %(managed)d 个）。"
            % receipt["mass_delete"])
    if receipt.get("phase") in ("complete", "verify_failed", "failed"):
        log("结果：%s  %s" % (receipt["phase"], json.dumps(receipt.get("done") or {}, ensure_ascii=False)))
        for error in (receipt.get("errors") or [])[:10]:
            log("  ! " + error)
        if receipt.get("verify"):
            log("  读回核对：" + json.dumps(receipt["verify"], ensure_ascii=False))


def _resolve_target(args):
    """本次同步连接的目标：返回 (AdminClient, 地址取自哪里, 管理密钥取自哪里)。

    取值顺序（与 tool.load_settings 一致）：命令行参数，其次环境变量 SUB2API_BASE_URL /
    SUB2API_ADMIN_KEY，最后 settings.json。两个命令行参数都给了时不读环境变量和 settings.json。
    """
    settings = {}
    if not (args.target_url and args.admin_key_file):
        import tool
        settings = tool.load_settings()

    def origin(flag, argument, variable, field):
        if argument:
            return "命令行参数 " + flag
        # tool.load_settings 里非空的环境变量覆盖 settings.json 的同名项。
        return ("环境变量 " + variable) if os.environ.get(variable) else ("settings.json 的 " + field)

    base = args.target_url or settings.get("sub2api_base_url")
    if args.admin_key_file:
        key = _read_text(args.admin_key_file, "管理密钥文件", ADMIN_KEY_HINT).strip()
        if not key:
            raise LocalFileError("管理密钥文件是空的：%s。%s" % (args.admin_key_file, ADMIN_KEY_HINT))
    else:
        key = settings.get("sub2api_admin_key")
    client = AdminClient(str(base or "").strip(), str(key or "").strip(),
                         str(settings.get("user_agent") or "").strip() or None)
    return (client, origin("--target-url", args.target_url, "SUB2API_BASE_URL", "sub2api_base_url"),
            origin("--admin-key-file", args.admin_key_file, "SUB2API_ADMIN_KEY", "sub2api_admin_key"))


def _target_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    if not slug:
        raise SyncError("Sub2API 目标名称必须包含英文字母或数字")
    return slug


def _validate_shared_runtime_origin(target_count: int) -> None:
    """Require a shared HTTPS runtime origin when syncing more than one target.

    The runtime default is intentionally usable for a single Docker network, but
    it is unreachable from a second VPS.  Refuse that implicit default before
    any target write so a dual-site plan cannot publish ARM1-only addresses.
    """
    if target_count < 2:
        return
    raw = os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL", "").strip()
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
        raise SyncError(
            "双站同步必须显式设置 CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL 为两站均可访问的 HTTPS 根地址；"
            "拒绝使用 official-cpa-runtime 内网默认地址"
        )
    if parsed.query or parsed.fragment or parsed.path.rstrip("/") not in ("",):
        raise SyncError("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL 只能填写 HTTPS 根地址，不能包含路径、查询或片段")


def resolve_target_specs(args, settings=None) -> list[dict]:
    """Resolve one legacy target or an explicit list of URL/key pairs."""
    if settings is None:
        import tool
        settings = tool.load_settings()

    if not getattr(args, "all_targets", False):
        client, base_source, key_source = _resolve_target(args)
        name = urllib.parse.urlsplit(client.base).netloc or "sub2api"
        return [{"name": name, "slug": "target", "base_url": client.base,
                 "admin_key": client.key, "admin_key_source": key_source,
                 "base_url_source": base_source, "client": client}]

    if args.target_url or args.admin_key_file:
        raise SyncError("--all-targets 不能与单目标命令行覆盖同时使用；请在 settings.json 中为每站绑定地址和密钥来源。")

    configured = settings.get("sub2api_targets")
    expected = os.environ.get("CPA2SUB2API_EXPECTED_TARGETS", "").strip()
    if expected and (not isinstance(configured, list) or not configured or expected != str(len(configured))):
        raise SyncError("目标数量与 CPA2SUB2API_EXPECTED_TARGETS 不一致，未连接站点")
    if not configured:
        if os.environ.get("CPA2SUB2API_AUTO_SYNC") == "1":
            raise SyncError("自动同步需要明确的目标清单，拒绝回退单站")
        client, base_source, key_source = _resolve_target(args)
        name = urllib.parse.urlsplit(client.base).netloc or "sub2api"
        return [{"name": name, "slug": "target", "base_url": client.base,
                 "admin_key": client.key, "admin_key_source": key_source,
                 "base_url_source": base_source, "client": client}]
    if not isinstance(configured, list):
        raise SyncError("settings.json 的 sub2api_targets 必须是列表")

    targets = []
    names = set()
    bases = set()
    setting_env = {
        "sub2api_admin_key": "SUB2API_ADMIN_KEY",
        "sub2api_secondary_admin_key": "SUB2API_SECONDARY_ADMIN_KEY",
    }
    setting_url_env = {"sub2api_base_url": "SUB2API_BASE_URL"}
    user_agent = str(settings.get("user_agent") or "").strip() or None
    for index, item in enumerate(configured):
        if not isinstance(item, dict):
            raise SyncError("settings.json 的 sub2api_targets[%d] 必须是对象" % index)
        name = str(item.get("name") or "").strip()
        base_sources = [key for key in ("base_url", "base_url_env", "base_url_setting") if item.get(key)]
        if not name or len(base_sources) != 1:
            raise SyncError("settings.json 的 sub2api_targets[%d] 缺少 name 或必须且只能配置一种地址来源" % index)
        base_kind = base_sources[0]
        base_value = str(item[base_kind]).strip()
        if base_kind == "base_url":
            base = base_value
            base_source = "settings.json 的 sub2api_targets[%d].base_url" % index
        elif base_kind == "base_url_env":
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", base_value):
                raise SyncError("目标 %s 的 base_url_env 格式无效" % name)
            base = os.environ.get(base_value, "").strip()
            base_source = "环境变量 " + base_value
        else:
            if not base_value.endswith(("_url", "_base_url")):
                raise SyncError("目标 %s 的 base_url_setting 必须指向地址字段" % name)
            variable = setting_url_env.get(base_value)
            if not variable:
                candidate = "SUB2API_" + base_value.removeprefix("sub2api_").removesuffix("_base_url").upper() + "_BASE_URL"
                variable = candidate if re.fullmatch(r"SUB2API_[A-Z0-9_]+_BASE_URL", candidate) else None
            env_value = os.environ.get(variable, "").strip() if variable else ""
            base = env_value or str(settings.get(base_value) or "").strip()
            base_source = "环境变量 " + variable if env_value else "settings.json 的 " + base_value
        if not base:
            raise SyncError("目标 %s 的 Sub2API 地址未配置（%s）" % (name, base_source))

        key_sources = [key for key in ("admin_key_env", "admin_key_setting", "admin_key_file") if item.get(key)]
        if len(key_sources) != 1:
            raise SyncError("目标 %s 必须且只能配置一种管理密钥来源" % name)
        source_kind = key_sources[0]
        source_value = str(item[source_kind]).strip()
        if source_kind == "admin_key_env":
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", source_value):
                raise SyncError("目标 %s 的 admin_key_env 格式无效" % name)
            key = os.environ.get(source_value, "").strip()
            key_source = "环境变量 " + source_value
        elif source_kind == "admin_key_setting":
            if not source_value.endswith("_admin_key"):
                raise SyncError("目标 %s 的 admin_key_setting 必须指向密钥字段" % name)
            variable = setting_env.get(source_value)
            if not variable and source_value != "sub2api_admin_key":
                candidate = "SUB2API_" + source_value.removeprefix("sub2api_").upper()
                variable = candidate if re.fullmatch(r"SUB2API_[A-Z0-9_]+", candidate) else None
            env_value = os.environ.get(variable, "").strip() if variable else ""
            key = env_value or str(settings.get(source_value) or "").strip()
            key_source = "环境变量 " + variable if env_value else "settings.json 的 " + source_value
        else:
            key_path = Path(source_value).expanduser()
            if not key_path.is_absolute():
                try:
                    import tool
                    settings_directory = Path(tool.SETTINGS_PATH).resolve().parent
                except (AttributeError, OSError):
                    settings_directory = Path(__file__).resolve().parent
                key_path = settings_directory / key_path
            key = _read_text(str(key_path), "目标 %s 管理密钥文件" % name, ADMIN_KEY_HINT).strip()
            key_source = "密钥文件 " + key_path.name
        if not key:
            raise SyncError("目标 %s 的管理密钥未配置（%s）" % (name, key_source))

        try:
            client = AdminClient(base, key, user_agent)
        except (ContractError, SyncError, ValueError):
            raise SyncError("目标 %s 的 base_url 无效" % name) from None
        normalized_base = client.base.rstrip("/")
        name_key = name.casefold()
        base_key = normalized_base.casefold()
        if name_key in names:
            raise SyncError("Sub2API 目标名称重复：%s" % name)
        if base_key in bases:
            raise SyncError("Sub2API 目标地址重复：%s" % _redact_text(normalized_base))
        names.add(name_key)
        bases.add(base_key)
        targets.append({
            "name": name,
            "slug": _target_slug(name),
            "base_url": normalized_base,
            "admin_key": key,
            "admin_key_source": key_source,
            "base_url_source": base_source,
            "client": client,
        })
    if not targets:
        raise SyncError("settings.json 的 sub2api_targets 没有可同步的目标")
    slugs = [target["slug"] for target in targets]
    if len(set(slugs)) != len(slugs):
        raise SyncError("Sub2API 目标名称转换为报告文件名后发生重复")
    _validate_shared_runtime_origin(len(targets))
    return targets


def preflight_target_versions(targets: list[dict]) -> str:
    """Verify every target is reachable and runs the same Sub2API release."""
    versions = []
    for target in targets:
        status, body, _parsed = target["client"].call("GET", "/admin/system/version")
        version = body.get("version") if isinstance(body, dict) else None
        if status != 200 or not isinstance(version, str) or not version.strip():
            raise SyncError("目标 %s 无法确认 Sub2API 版本，尚未修改任何目标" % target["name"])
        version = version.strip().removeprefix("v")
        versions.append((target["name"], version))
    distinct = {version for _name, version in versions}
    if len(distinct) != 1:
        detail = ", ".join("%s=%s" % item for item in versions)
        raise SyncError("多目标实例必须运行相同 Sub2API 版本才能保证转换一致（%s）" % detail)
    return "v" + versions[0][1]


def _one_shot_targets(args):
    """Resolve exactly the two deployment bindings, never workstation settings."""
    if os.environ.get("CPA2SUB2API_EXPECTED_TARGETS", "").strip() != "2":
        raise SyncError("一次性同步须明确要求两个目标，未连接站点")
    settings = {"sub2api_targets": [
        {"name": "chiangma", "base_url_env": "SUB2API_BASE_URL", "admin_key_env": "SUB2API_ADMIN_KEY"},
        {"name": "siffcity", "base_url_env": "SUB2API_SIFFCITY_BASE_URL", "admin_key_env": "SUB2API_SIFFCITY_ADMIN_KEY"},
    ]}
    targets = resolve_target_specs(args, settings=settings)
    if len(targets) != 2 or len({target["admin_key"] for target in targets}) != 2:
        raise SyncError("一次性同步须分别配置两站管理凭据，未连接站点")
    origins = set()
    for target in targets:
        try:
            u = urllib.parse.urlsplit(target["base_url"])
            if (not u.hostname or u.scheme not in ("http", "https") or u.username is not None
                    or u.query or u.fragment or u.path.rstrip("/") or u.port == 0):
                raise ValueError
            origins.add((u.scheme, u.hostname.lower().rstrip("."), u.port or (443 if u.scheme == "https" else 80)))
        except ValueError:
            raise SyncError("一次性同步的管理地址必须是有效的站点根地址，未连接站点") from None
    if len(origins) != 2:
        raise SyncError("两站管理入口重复，未连接站点")
    return targets


def _one_shot_consumer(bundle=None, *, config_path=None):
    """Read only the running consumer. Never stage, activate or retry a sync."""
    import official_cpa_runtime as runtime
    origin = os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN", "").strip()
    # /health may promote STAGED or start a consumer. Never fall back to it,
    # including by redirect, when inspecting an already running generation.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    try:
        endpoint = runtime._origin(origin) + "/health/current"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(endpoint, timeout=15) as response:
            if response.status != 200 or response.geturl() != endpoint:
                raise ValueError
            payload = response.read(65537)
            if len(payload) > 65536:
                raise ValueError
            health = json.loads(payload)
    except (OSError, ValueError, runtime.OfficialRuntimeError):
        raise SyncError("一次性同步无法核对 Runtime 内部健康状态，停止且不激活") from None
    if (not isinstance(health, dict) or health.get("status") != "ready" or health.get("stale")
            or health.get("official_cpa") is not True or health.get("external_consumer") is not False
            or not isinstance(health.get("consumer"), dict)):
        raise SyncError("一次性同步要求现有官方 Runtime 已就绪，停止且不激活")
    consumer = health["consumer"]
    commit = consumer.get("commit")
    if (not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit)
            or health.get("expected_commit") != commit or health.get("binary_commit") != commit
            or type(consumer.get("pin_protocol")) is not int or consumer["pin_protocol"] != 1
            or type(consumer.get("bound_routes")) is not int or consumer["bound_routes"] <= 0
            or not all(isinstance(health.get(field), str) and re.fullmatch("[0-9a-f]{64}", health[field])
                       for field in ("generation", "source_sha256"))
            or consumer.get("source_sha256") != health["source_sha256"]):
        raise SyncError("Runtime 二进制提交、源摘要、路由绑定或协议未通过核验，停止且不激活")
    if bundle is not None:
        if not bundle or not bundle.get("routes"):
            raise SyncError("一次性同步没有可核对的 Runtime 路由，停止且不激活")
        runtime.validate_bundle(bundle)
        active = sum(not route["disabled"] for route in bundle["routes"].values())
        if (runtime._bundle_cpa_ref(bundle) != commit or bundle["sha256"] != health["generation"]
                or bundle["source_sha256"] != health["source_sha256"] or active != consumer["bound_routes"]
                or not config_path or Path(config_path).read_bytes() != bundle["source_yaml"].encode("utf-8")):
            raise SyncError("一次性同步的配置、提交、代次或有效路由数与现有 Runtime 不符，停止且不激活")
    return commit


def sync_targets(targets: list[dict], plan: list, args, contract: dict,
                 empty_credential_scopes, output_dir: str, *, before_target=None) -> int:
    """Apply one reviewed plan to isolated targets, stopping on the first failure."""
    for target in targets:
        if before_target is not None:
            before_target()
        target_directory = os.path.join(output_dir, "targets", target["slug"])
        try:
            os.makedirs(target_directory, exist_ok=True)
        except OSError as error:
            raise LocalFileError("无法建立目标 %s 的隔离备份目录（%s）" %
                                 (target["name"], type(error).__name__)) from None
        report_path = os.path.join(
            target_directory, SYNC_REPORT_NAME if args.sync else PREVIEW_REPORT_NAME,
        )
        try:
            os.unlink(report_path)
        except OSError:
            pass

        print("开始处理目标 %s：%s" % (target["name"], _redact_text(target["client"].base)))
        try:
            result = sync(
                target["client"], plan, apply=args.sync,
                backup_dir=target_directory,
                empty_credential_scopes=empty_credential_scopes,
                prune_foreign=args.prune_foreign,
                mirror_upstreams=getattr(args, "mirror_upstreams", False),
                keep_state=args.keep_state,
                adopt=not args.no_adopt,
                overload_minutes=args.overload_cooldown_minutes or None,
                enforce_concurrency=args.concurrency > 0,
                allow_mass_delete=args.allow_mass_delete,
                rules={"header_variable_open": contract.get("header_variable_open"),
                       "header_variables_unknown": contract.get("header_variable_known") is False,
                       "name_sync_extra_key": contract.get("name_sync_extra_key"),
                       "name_sync_unknown": contract.get("name_sync_known") is False},
            )
        except (ContractError, SyncError, LocalFileError) as error:
            raise SyncError("目标 %s 处理失败。此前已完成目标的独立报告与备份保留。原因：%s" %
                            (target["name"], error)) from None

        _print_sync(result)
        try:
            with _atomic_json_file(report_path, "同步报告", explicit_report=True) as handle:
                json.dump(result, handle, ensure_ascii=False, indent=1)
        except LocalFileError as error:
            raise LocalFileError("目标 %s 的同步报告写入失败（%s）" %
                                 (target["name"], error)) from None
        print("目标 %s 的%s（不含密钥）：%s" % (
            target["name"], "同步完整明细" if args.sync else "预演完整清单", report_path))
        if result.get("phase") != ("complete" if args.sync else "preview"):
            raise SyncError("目标 %s 未完成，后续目标没有执行" % target["name"])
    return 0


def _configured_switch_limit(name):
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _switch_limit_note(largest_group_keys: int, gemini_group_keys: int = 0):
    """提示换号上限不足的分组；不需要提示时返回 None。

    Sub2API 的 GATEWAY_MAX_ACCOUNT_SWITCHES 是单次请求内的账号切换总数，候选范围是
    一个分组里的启用账号，不是同一上游主机上的账号。先按分组统计启用账号，再按 1 个
    目标账号 + 每个失败账号一次切换预留 2 次余量。部署环境把当前值传进来时不再重复提示。
    """
    notes = []
    generic_limit = _configured_switch_limit("SUB2API_MAX_ACCOUNT_SWITCHES")
    needed = largest_group_keys + 2
    if needed > RECOMMENDED_ACCOUNT_SWITCHES and (
            generic_limit is None or generic_limit < needed):
        current = ("当前环境变量值 %d 仍不足" % generic_limit) if generic_limit is not None else (
            "未读到 SUB2API_MAX_ACCOUNT_SWITCHES，按默认建议值 %d 判断" % RECOMMENDED_ACCOUNT_SWITCHES)
        notes.append(
            "[提示] 同一个分组最多有 %d 个启用账号，加 2 是 %d；%s。"
            "Sub2API 一次请求内最多换 GATEWAY_MAX_ACCOUNT_SWITCHES 个账号，请调到 %d 以上，"
            "否则该分组整体故障时第一个请求换不到后面的账号。"
            "compose 写法为 GATEWAY_MAX_ACCOUNT_SWITCHES=${SUB2API_MAX_ACCOUNT_SWITCHES:-%d} 时，"
            "改 .env 的 SUB2API_MAX_ACCOUNT_SWITCHES 并重建 Sub2API。"
            % (largest_group_keys, needed, current, needed, RECOMMENDED_ACCOUNT_SWITCHES))
    gemini_limit = _configured_switch_limit("SUB2API_MAX_ACCOUNT_SWITCHES_GEMINI")
    gemini_needed = gemini_group_keys + 2
    if gemini_needed > 8 and (gemini_limit is None or gemini_limit < gemini_needed):
        current = ("当前环境变量值 %d 仍不足" % gemini_limit) if gemini_limit is not None else (
            "未读到 SUB2API_MAX_ACCOUNT_SWITCHES_GEMINI，按 compose 默认值 8 判断")
        notes.append(
            "[提示] Gemini 分组最多有 %d 个启用账号，加 2 是 %d；%s。"
            "请把 .env 的 SUB2API_MAX_ACCOUNT_SWITCHES_GEMINI 调到 %d 以上并重建 Sub2API。"
            % (gemini_group_keys, gemini_needed, current, gemini_needed))
    return "\n".join(notes) if notes else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True, help="CLIProxyAPI 的 config.yaml 路径（只读）")
    parser.add_argument("--output",
                        help="生成的导入文件（含明文密钥）。同步时的备份和同步报告也写在它所在的目录")
    parser.add_argument("--offline", action="store_true",
                        help="正式转换要求在线核对源码。查看离线历史记录请使用 tool.py upstream inspect")
    parser.add_argument("--direct", action="store_true",
                        help="直通转换：按 config.yaml 生成目标支持的账号配置，并报告已识别的模型能力差异（推荐）")
    parser.add_argument("--one-shot", action="store_true",
                        help="一次性服务，默认仅生成。显式双站同步只允许使用已就绪的同一代次，永不激活")
    parser.add_argument("--show-models", action="store_true", help="只列出 [16] 每个账号的请求名、上游模型名和启停状态")
    parser.add_argument("--sanitized-output", default="")
    parser.add_argument("--full-output", default="",
                        help="独立完整副本（含 active/inactive）；未指定且有停用账号时写 generated-release.full.json")
    parser.add_argument("--concurrency", type=int, default=0,
                        help="每个账号的并发上限。不给：新建账号用 settings.json 的 default_concurrency（没有则 3），"
                             "已有账号保持原值；给了：同步时把全部账号统一改成这个值")
    parser.add_argument("--sync-preview", action="store_true",
                        help="只读预演：逐类列出将新增 / 更新 / 删除 / 恢复的账号（名称与 ID，更新的带上改了哪些字段）。"
                             "每类最多列 %d 条，超出的写明条数；触发大批量删除保险时删除清单全部列出。"
                             "完整清单写进同步报告（见 --sync-report）" % LIST_LIMIT)
    parser.add_argument("--sync", action="store_true", help="把目标同步成与 config.yaml 一致（需同时加 --yes）")
    parser.add_argument("--yes", action="store_true", help="确认执行 --sync 的写入")
    parser.add_argument("--target-url",
                        help="目标 Sub2API 地址。取值顺序：本参数，其次环境变量 SUB2API_BASE_URL，"
                             "最后 settings.json 的 sub2api_base_url。同步开始时会打印实际连接的地址和它取自哪里")
    parser.add_argument("--admin-key-file",
                        help="存放管理密钥的文件（文件里只放密钥本身）。取值顺序：本参数，其次环境变量 SUB2API_ADMIN_KEY，"
                             "最后 settings.json 的 sub2api_admin_key")
    parser.add_argument("--all-targets", action="store_true",
                        help="逐个预演或同步 settings.json 中的 Sub2API 目标列表，每站使用独立密钥、报告和备份")
    parser.add_argument("--prune-foreign", action="store_true",
                        help="同时删除不是本工具建的 API Key 账号：不在 config.yaml 里的，以及没有本工具标记、"
                             "地址和密钥却与某个受管账号相同的另建账号")
    parser.add_argument("--mirror-upstreams", action="store_true",
                        help="按源配置同步全部上游账号，删除目标多余的账号（含独立认证、订阅、影子和其他平台）。")
    parser.add_argument("--allow-mass-delete", action="store_true",
                        help="确认执行大批量删除：config.yaml 里一个上游都没读到，或要删除的受管账号多于 %d 个且超过一半时，"
                             "不加这个参数会停止（防止读漏配置或拿错文件时把目标清空）" % MASS_DELETE_FLOOR)
    parser.add_argument("--keep-state", action="store_true", help="不恢复被停用 / 处于错误状态的账号")
    parser.add_argument("--keep-forced-alias-plain", action="store_true",
                        help="对 -agt / -any 的 force-mapping 别名，把真实模型名也导出成可请求的名字。默认只导出这两个后缀的别名；-zcod 及其他后缀始终保留双名："
                             "这类别名是用来把一个上游单独隔开的，真实模型名一起导出就等于没隔开。"
                             "本次有多少个真实模型名因此没有导出，生成结果里会写明")
    parser.add_argument("--no-adopt", action="store_true", help="不核对无标记旧账号的密钥（它们会被当作“其他账号”原样留着）")
    parser.add_argument("--overload-cooldown-minutes", type=int, default=0,
                        help="顺带把目标的 529 过载冷却（全局设置，默认 10 分钟）改成这个值，例如 3")
    parser.add_argument("--sync-report", default="",
                        help="把同步明细写到这个 JSON 文件（不含密钥）。不给时写到输出文件所在的目录：预演是 %s，"
                             "执行是 %s" % (PREVIEW_REPORT_NAME, SYNC_REPORT_NAME))
    args = parser.parse_args(argv)
    if args.one_shot:
        if (not args.direct or args.offline or args.show_models or args.sync_preview
                or args.target_url or args.admin_key_file or args.sync_report
                or args.prune_foreign or args.mirror_upstreams or args.allow_mass_delete
                or args.overload_cooldown_minutes or args.all_targets != args.sync or args.yes != args.sync):
            parser.error("一次性服务只允许 --direct 生成，或明确 --sync --yes --all-targets 双站同步")
        if os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME") != "official":
            raise SyncError("一次性服务须明确使用官方 Runtime")
    if args.offline and os.environ.get("CPA2SUB2API_ALLOW_CACHED_CONTRACTS") != "1":
        raise ContractError("正式转换需要在线读取 GitHub 源码，离线缓存仅供诊断；"
                            "如已人工核对缓存，可设置 CPA2SUB2API_ALLOW_CACHED_CONTRACTS=1。")
    if args.show_models:
        if not args.direct or any((args.sync, args.sync_preview, args.all_targets, args.yes, args.output,
                                   args.full_output, args.sanitized_output, args.sync_report)):
            parser.error("--show-models 仅用于 --direct 只读查看，与写文件或同步参数不能同时使用")
        contract = verify_contract(offline=args.offline, current=True)
        report = {}
        plan = direct_plan(args.config, contract, report, keep_forced_alias_plain=args.keep_forced_alias_plain)
        for index, item in enumerate(plan, 1):
            account = item["account"]
            print(json.dumps({"account": index, "section": item["section"],
                              "status": account["extra"]["cpa2sub2api_desired_status"],
                              "request_mapping": account["credentials"]["model_mapping"]}, ensure_ascii=False))
        print("账号 %d 个，请求映射 %d 条。其中启用账号有 %d 条别名映射的响应行为未证明等价。"
              % (len(plan), sum(len(item["account"]["credentials"]["model_mapping"]) for item in plan),
                 report.get("response_alias_mappings_unverified", 0)))
        return 0
    if not args.output:
        parser.error("生成或同步需要 --output")
    if args.sync and not args.yes:
        parser.error("--sync 会改动目标实例，需要同时加 --yes；只想看差异请用 --sync-preview")
    if (args.sync or args.sync_preview) and not args.direct:
        parser.error("同步只支持 --direct")
    if args.all_targets and (args.target_url or args.admin_key_file or args.sync_report):
        parser.error("--all-targets 使用 settings.json 中成对配置的地址和密钥，不接受单目标覆盖或共享报告路径")

    output_dir = os.path.dirname(os.path.abspath(args.output))
    report_path = ""
    inputs = (args.config, args.admin_key_file)
    if (args.sync or args.sync_preview) and not args.all_targets:
        report_path = args.sync_report or os.path.join(
            output_dir, SYNC_REPORT_NAME if args.sync else PREVIEW_REPORT_NAME)
        _check_output_paths(inputs, (args.output, args.sanitized_output, args.full_output, report_path))
        if not args.sync_report:
            # 默认位置上一次运行留下的报告先拿掉。放在最前面：这次无论停在哪一步（config.yaml 或
            # 管理密钥文件读不了、缺地址、连不上目标、线上核对没过），目录里都不会留着旧报告被当成这次的结果。
            try:
                os.unlink(report_path)
            except OSError:
                pass
    # 本机文件先看一眼：config.yaml 读不了时立刻说明，不用等线上核对跑完。
    _read_text(args.config, "config.yaml ", CONFIG_HINT)
    if not args.direct:
        data, receipt = build(args.config, args.offline)
        plan, contract, client = None, None, None
    else:
        client, target_ref = None, None
        targets = []
        if args.sync or args.sync_preview:
            if args.all_targets:
                targets = _one_shot_targets(args) if args.one_shot else resolve_target_specs(args)
                target_ref = preflight_target_versions(targets)
                target_directory = os.path.join(output_dir, "targets")
                for target in targets:
                    target_path = os.path.join(target_directory, target["slug"])
                    try:
                        os.makedirs(target_path, exist_ok=True)
                    except OSError as error:
                        raise LocalFileError("无法建立目标 %s 的报告目录（%s）" %
                                             (target["name"], type(error).__name__)) from None
                    target_report = os.path.join(
                        target_path, SYNC_REPORT_NAME if args.sync else PREVIEW_REPORT_NAME,
                    )
                    try:
                        os.unlink(target_report)
                    except OSError:
                        pass
                    print("同步目标：%s（名称 %s；地址取自 %s；管理密钥取自 %s）" % (
                        _redact_text(target["client"].base), target["name"],
                        target["base_url_source"], target["admin_key_source"]))
                client = targets[0]["client"]
            else:
                client, base_from, key_from = _resolve_target(args)
                # 只打印地址和来源，不打印密钥。环境变量把目标指到别处时，从这一行就能看出来。
                print("同步目标：%s（地址取自 %s；管理密钥取自 %s）" % (_redact_text(client.base), base_from, key_from))
                report_path = args.sync_report or os.path.join(
                    output_dir, SYNC_REPORT_NAME if args.sync else PREVIEW_REPORT_NAME)
                if not args.sync_report:
                    # 默认位置上一次运行留下的报告先拿掉：这次中途停下时，不让旧报告被当成这次的结果。
                    try:
                        os.unlink(report_path)
                    except OSError:
                        pass
                status, version, _ = client.call("GET", "/admin/system/version")
                if status == 200 and isinstance(version, dict) and version.get("version"):
                    target_ref = "v" + str(version["version"]).lstrip("v")
                else:
                    raise ContractError("无法核对目标 Sub2API 的版本，已停止预演或同步。")
        pin = _one_shot_consumer() if args.one_shot and args.sync else None
        contract = verify_contract(sub2api_ref=target_ref, offline=args.offline, current=True,
                                   **({"cpa_ref": pin} if pin else {}))
        concurrency = args.concurrency
        if concurrency <= 0:
            try:
                import tool
                concurrency = int(tool.load_settings().get("default_concurrency") or 3)
            except Exception:
                concurrency = 3
        report: dict = {}
        if args.one_shot and args.sync:
            # Apply the same effective plan to existing accounts at both sites.
            args.concurrency = max(1, concurrency)
        empty_credential_scopes = set()
        site_source = {"enforce_concurrency": args.concurrency > 0}
        runtime_bundle = {}
        plan = direct_plan(args.config, contract, report, max(1, concurrency),
                           keep_forced_alias_plain=args.keep_forced_alias_plain, empty_credential_scopes=empty_credential_scopes,
                           site_import=site_source, runtime_bundle=runtime_bundle)
        # The browser import DTO has no status field and creates every row as
        # active.  Do not put inactive/disabled credentials into this file:
        # upload them only through sync, which creates then patches status.
        import_accounts = [item["account"] for item in plan
                           if str((item["account"].get("extra") or {}).get("cpa2sub2api_desired_status") or "active") != "inactive"]
        data = {"type": "sub2api-data", "version": 1,
                "exported_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                "proxies": [], "accounts": import_accounts}
        full_data = {"type": "sub2api-data", "version": 1,
                     "exported_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                     "proxies": [], "accounts": [item["account"] for item in plan]}
        full_output = args.full_output
        if not full_output and len(plan) != len(import_accounts):
            full_output = os.path.join(output_dir, "generated-release.full.json")
        largest: dict = {}
        for item in plan:
            host = item["account"]["credentials"]["base_url"].split("//", 1)[-1].split("/", 1)[0]
            largest[(item["section"], host)] = largest.get((item["section"], host), 0) + 1
        active_groups: dict = {}
        for item in plan:
            if item["account"]["extra"].get("cpa2sub2api_desired_status") == "inactive":
                continue
            group = item["group"]
            active_groups[group] = active_groups.get(group, 0) + 1
        largest_group = max((count for group, count in active_groups.items() if group != "Gemini"),
                            default=0)
        largest_gemini_group = active_groups.get("Gemini", 0)
        receipt = {"accounts": len(import_accounts), "source_accounts": len(plan),
                   "full_accounts": len(plan), "full_output": full_output or args.output, "mode": "direct", **report,
                   # online：核对用的线上内容都取到了（本次下载，或 5 分钟内刚下载过）。
                   # reused_recent / sources：其中本次没有重新下载、直接复用的条数 / 总条数；
                   # 两者相等表示这次运行没有向 GitHub 发请求（线上回答「没有」的项同样计入）。
                   "contract": {"sub2api": contract["refs"][SUB2API_REPO], "cpa": contract["refs"][CPA_REPO],
                                **({"current_heads": contract["current_heads"], "target_ref": target_ref}
                                   if contract.get("current_heads") else {}),
                                "online": contract["all_online"], "sources": contract.get("sources", 0),
                                "response_route_header": contract.get("response_route_header"),
                                "reused_recent": contract.get("reused_recent", 0),
                                "cached_sources": contract.get("cached_sources", 0),
                                "oldest_cached_at": contract.get("oldest_cached_at")},
                   "largest_site_keys": max(largest.values()) if largest else 0}
        receipt["largest_group_keys"] = largest_group
        receipt["largest_gemini_group_keys"] = largest_gemini_group
        for note in contract["notes"]:
            print("[提示] " + note)
        if report["skipped_empty_credentials"]:
            print("[提示] 已跳过 %d 个未填写 API 密钥的凭据条目。" % report["skipped_empty_credentials"])
        if report.get("preserved_host_fields"):
            print("[提示] 以下宿主运行字段保存在站内导入文件的原始配置中，未应用于目标账号："
                  + "、".join(report["preserved_host_fields"]))
        for field, count in sorted(report.get("unrepresented_model_flags", {}).items()):
            print("[提示] %s 在 %d 个有效账号型号映射中启用；已导出型号映射，目标尚无经验证的等价配置。" % (field, count))
        if report.get("response_alias_mappings_unverified"):
            print("[提示] %d 条启用的请求别名已导出。普通和流式响应中的型号字段能否逐项保留源行为，"
                  "须按目标网关版本核对。" % report["response_alias_mappings_unverified"])
        if report.get("unsupported_platform_headers"):
            print("[提示] 目标平台不支持自定义请求头，已省略 %d 项。" % report["unsupported_platform_headers"])
        if report.get("filtered_header_entries"):
            print("[提示] %d 项请求头因禁用头名、格式、长度或动态值限制被省略。" % report["filtered_header_entries"])
        if report.get("replaced_case_variant_headers"):
            print("[提示] %d 项请求头被后续同名、大小写不同的条目覆盖。" % report["replaced_case_variant_headers"])
        if report.get("headers_beyond_entry_limit"):
            print("[提示] 达到目标请求头数量上限，剩余 %d 项未写入。" % report["headers_beyond_entry_limit"])
        if report.get("dropped_variable_headers"):
            print("[提示] 有 %d 个请求头的值里带 %s，没有写进导入文件：目标版本的 Sub2API 会把它当成变量"
                  "（保存时可能拒绝整个账号，或替换成网关内部的用户编号），而 CPA 是原样发送，两边做不到一致。"
                  % (report["dropped_variable_headers"], contract.get("header_variable_open")))
        if report.get("isolated_plain_names"):
            print("[提示] 有 %d 处真实模型名没有导出成可请求的名字：这些模型在 config.yaml 里带 force-mapping 的别名，"
                  "只按别名对外提供（把这个上游和别的上游隔开）。要连真实模型名一起导出，加 --keep-forced-alias-plain。"
                  % report["isolated_plain_names"])
        inactive_omitted = len(plan) - len(import_accounts)
        if inactive_omitted:
            print("[提示] 完整转换结果（%d 个账号）写入 %s；网页导入文件只含 %d 个 active 账号。"
                  "Sub2API 的 DataAccount 没有 status 字段，上传停用账号会强制 active；"
                  "停用账号用 [18] 同步创建，工具会在创建后调用 update 设为 inactive。"
                  % (len(plan), full_output, len(import_accounts)))
        switch_note = _switch_limit_note(receipt["largest_group_keys"],
                                         receipt["largest_gemini_group_keys"])
        if switch_note:
            print(switch_note)

    full_path = full_output if "full_data" in locals() else None
    redacted_full_path = (os.path.splitext(args.sanitized_output)[0] + ".full.json"
                          if full_path and args.sanitized_output else None)
    site_path = os.path.splitext(args.output)[0] + ".site-import.json" if args.direct else None
    runtime_receipt_path = os.path.splitext(args.output)[0] + ".receipt.json" if runtime_bundle else None
    _check_output_paths(inputs, (args.output, full_path, args.sanitized_output, redacted_full_path, report_path,
                                 site_path, runtime_receipt_path))
    _write_json(args.output, data, "输出文件")
    if full_path:
        _write_json(full_path, full_data, "完整转换文件")
    if redacted_full_path:
        _write_json(redacted_full_path, _redact(full_data), "完整转换脱敏副本")
    if args.sanitized_output:
        _write_json(args.sanitized_output, _redact(data), "脱敏副本")
    if site_path:
        _write_json(site_path, {"format": SITE_IMPORT_FORMAT, "version": 1, "source": site_source,
                                "sha256": _site_plan_digest(plan, empty_credential_scopes, site_source)}, "站内导入文件")
        receipt["site_import_output"] = site_path
        if runtime_bundle and runtime_bundle.get("routes"):
            import official_cpa_runtime
            if args.one_shot:
                official_cpa_runtime.validate_bundle(runtime_bundle)
                receipt["runtime_staged"] = False
            else:
                receipt["official_cpa_runtime_export"] = official_cpa_runtime.export_bundle(runtime_bundle)
            routes = runtime_bundle["routes"]
            _write_json(runtime_receipt_path, {
                "format": "cpa2sub2api-official-release-receipt",
                "version": 1,
                "release_sha256": hashlib.sha256(Path(args.output).read_bytes()).hexdigest(),
                "source_file_sha256": hashlib.sha256(runtime_bundle["source_yaml"].encode("utf-8")).hexdigest(),
                "source_sha256": runtime_bundle["source_sha256"],
                "generation": runtime_bundle["sha256"],
                "import_accounts": len(import_accounts),
                "routes": len(routes),
                "active_routes": sum(not route["disabled"] for route in routes.values()),
                "routes_with_signed_binding": sum("pin" in route for route in routes.values()),
            }, "官方 Runtime 生成回执")
        receipt["official_cpa_runtime_receipt"] = runtime_receipt_path
    print(json.dumps(receipt, ensure_ascii=False))

    if args.one_shot:
        if not args.sync:
            return 0
        if client is None or len(targets) != 2 or not runtime_bundle or not plan:
            raise SyncError("一次性同步缺少双站目标、账号计划或 Runtime 代次，停止且不激活")

        def verify_running_generation():
            _one_shot_consumer(runtime_bundle, config_path=args.config)

        # A failure on the second target must not restart the first. The two
        # per-target reports/backups remain in this run's own output directory.
        return sync_targets(targets, plan, args, contract, empty_credential_scopes,
                            output_dir, before_target=verify_running_generation)

    if args.sync and runtime_bundle and client is not None:
        try:
            official_cpa_runtime.require_ready(runtime_bundle)
        except official_cpa_runtime.OfficialRuntimeError:
            # A fresh state volume has no CURRENT generation; activating the
            # bundle just built is the only way out.  Retry until the runtime
            # has replaced its consumer and reports this exact generation.
            official_cpa_runtime.activate_bundle(runtime_bundle)
            deadline = time.monotonic() + 90
            last_error = None
            while time.monotonic() < deadline:
                try:
                    official_cpa_runtime.require_ready(runtime_bundle)
                    break
                except official_cpa_runtime.OfficialRuntimeError as exc:
                    last_error = exc
                    time.sleep(2)
            else:
                raise SyncError(str(last_error) if last_error else "official runtime not ready") from None

    if args.all_targets and client is not None:
        completed = sync_targets(targets, plan, args, contract, empty_credential_scopes, output_dir)
        # Do not activate again after the targets were synced.  The batch was
        # already activated by the readiness check above.  If config.yaml changed
        # while the targets were being synced, STAGED now belongs to the next
        # generation; failing here used to report a false sync failure and
        # forced the watcher to regenerate the same batch.
        return completed

    if client is not None:
        result = sync(client, plan, apply=args.sync, backup_dir=output_dir,
                      empty_credential_scopes=empty_credential_scopes,
                      prune_foreign=args.prune_foreign, mirror_upstreams=args.mirror_upstreams,
                      keep_state=args.keep_state, adopt=not args.no_adopt,
                      overload_minutes=args.overload_cooldown_minutes or None,
                      enforce_concurrency=args.concurrency > 0, allow_mass_delete=args.allow_mass_delete,
                      rules={"header_variable_open": contract.get("header_variable_open"),
                             "header_variables_unknown": contract.get("header_variable_known") is False,
                             "name_sync_extra_key": contract.get("name_sync_extra_key"),
                             "name_sync_unknown": contract.get("name_sync_known") is False})
        _print_sync(result)
        report_written = True
        try:
            with _atomic_json_file(report_path, "同步报告", explicit_report=bool(args.sync_report)) as handle:
                json.dump(result, handle, ensure_ascii=False, indent=1)
        except LocalFileError as error:
            report_written = False
            print("[提示] %s 上面的结果不受影响。" % error, file=sys.stderr)
        if report_written:
            print("%s（不含密钥）：%s" % ("本次同步的完整明细" if args.sync else "预演的完整清单", report_path))
        if result["phase"] not in ("preview", "complete"):
            return 1
        if args.sync_report and not report_written:
            return 1          # 明确要了报告却没写出来：让调用方能从退出码看出来
        # See the --all-targets branch: activation belongs before Sub2API sync.
    return 0


def run(argv=None) -> int:
    """命令行入口：能说清原因的错误给一句话和退出码 2，不甩堆栈。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Older compose files invoked this as `build_sub2api_release.py release ...`.
    # `release` was only a label, not a subcommand; accept it for compatibility.
    if arguments[:1] == ["release"]:
        arguments = arguments[1:]
    try:
        return main(arguments)
    except (ContractError, SyncError, LocalFileError) as error:
        print("[停止] %s" % error, file=sys.stderr)
        return 2
    except Exception as error:      # noqa: BLE001
        # config.yaml 本身的问题（不是合法 YAML、错误处理规则写错）：给一句话，不甩堆栈。
        # YAML 的报错原文可能带出出错那一行的内容，所以只报位置。
        if type(error).__module__.startswith("yaml"):
            mark = getattr(error, "problem_mark", None)
            where = "第 %d 行" % (mark.line + 1) if mark is not None else "位置不明"
            print("[停止] config.yaml 不是合法的 YAML（%s，%s）。" % (where, type(error).__name__), file=sys.stderr)
            return 2
        if type(error).__name__ == "OfficialRuntimeError":
            print("[停止] 官方 CPA 执行批次未完成：%s" % str(error), file=sys.stderr)
            return 2
        if type(error).__name__ == "ConversionPolicyError":
            print("[停止] config.yaml 里的错误处理规则无法转换：%s" % str(error)[:300], file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(run())
