"""One command for every run: read config.yaml, bring the Sub2API target in line.

    python supported_apply.py --preview      read-only: what would change
    python supported_apply.py --yes          back up, then update / create / delete
    python supported_apply.py --export-only  only write the files (for the web upload)

It runs the export and the synchronisation as two child processes and takes
care of the things that otherwise stop a run half way:

  * the official CPA repository gets new commits many times a day; when one
    lands between the export and the synchronisation, the export is repeated
    against the new commit instead of leaving a stale bundle behind;
  * the target usually runs an official Sub2API release, not the tip of the
    default branch; the release it reports is used for the export, and when
    the synchronisation finds another release it is repeated for that one;
  * an export that is still current (same config.yaml, same CPA commit, same
    Sub2API release) is reused, so "--preview" followed by "--yes" compiles
    the sources once.

Nothing is read from offline source copies: every export takes the current
official sources from GitHub. No model request is sent.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

BUNDLE = "native-supported-calibration.diagnostic.json"
IMPORT_FILE = "native-frontend-import.expired-staging.json"
RUNTIME_ENV = "native-runtime-env.not-applied.txt"
SYNC_RECEIPT = "native-supported-sync-receipt.json"
FAILURE_FILE = "native-supported-failure.private.json"
DRIFT_FILE = "native-supported-target-schema-drift.json"
STATE_FILE = "apply-state.json"
# Soft hint only: where current releases report their version. A target that
# answers differently is handled by the synchronisation itself, which resolves
# the route from the official source and names the release to regenerate for.
VERSION_HINT_PATH = "/api/v1/admin/system/version"
# The bundle no longer matches the official source or config: export again.
REGENERATE = ("native_supported_official_head_changed_regenerate",
              "native_supported_plan_or_source_changed",
              "native_supported_current_byte_receipt_invalid",
              "native_supported_bound_source_facts_changed")
RELEASE_DRIFT = "native_supported_runtime_revision_differs_from_current_schema"
HERE = Path(__file__).resolve().parent


def release_ref(version):
    """The official tag of a plain release version; None for anything else."""
    import native_supported_export
    if not isinstance(version, str) or not version.strip() or "+" in version:
        return None
    tag = "v" + version.strip().removeprefix("v")
    return tag if native_supported_export.RELEASE_REF.fullmatch(tag) else None


def current_capture(cache, export=None):
    """Find the exact receipt for this export, or inspect the current cache."""
    report = Path(cache) / "dynamic-contracts" / "last-report.json" if export is None else export / "delivery-receipt.json"
    if not report.is_file():
        return None
    if export is None:
        digest = hashlib.sha256(report.read_bytes()).hexdigest()
    else:
        try:
            digest = json.loads(report.read_bytes()).get("current_capture_authority_sha256")
        except (OSError, ValueError, AttributeError):
            return None
        if not isinstance(digest, str) or len(digest) != 64:
            return None
    for path in sorted(Path(cache).glob("native-supported-capture-*.json"),
                       key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            receipt = json.loads(path.read_text(encoding="utf8"))
        except (OSError, ValueError):
            continue
        if not isinstance(receipt, dict) or receipt.get("authority_sha256") != digest:
            continue
        if export is not None:
            from native_supported_export import capture_authority_path, digest_file
            try:
                if digest_file(capture_authority_path(Path(cache), receipt)) != digest:
                    continue
            except (OSError, ValueError):
                continue
        return path, receipt
    return None


def failure_reason(output):
    """Why a child stopped, from the private files it leaves behind."""
    output = Path(output)
    for name, pick in ((FAILURE_FILE, lambda data: data.get("reason")),
                       (SYNC_RECEIPT, lambda data: (data.get("errors") or [None])[0])):
        try:
            value = pick(json.loads((output / name).read_text(encoding="utf8")))
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(value, str) and value:
            return value
    return "unknown"


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf8"))
    except (OSError, ValueError):
        return default


def _new_directory(work, prefix):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for suffix in [""] + ["-%d" % index for index in range(2, 100)]:
        candidate = Path(work) / (prefix + "-" + stamp + suffix)
        if not candidate.exists():
            return candidate
    raise RuntimeError("no free directory name under " + str(work))


def _resolve(repo, ref):
    import dynamic_source_contract as dynamic
    return dynamic.resolve_revision({"repo": repo, "ref": ref})["commit"]


def _probe_version(base, key):
    try:
        import tool
        _, raw = tool._http("GET", base.rstrip("/") + VERSION_HINT_PATH, {"x-api-key": key}, timeout=15, retries=1)
        payload = json.loads(raw)
        data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
        return data.get("version") if isinstance(data, dict) else None
    except Exception:              # a hint: any failure simply means "unknown"
        return None


def _child(script, *arguments):
    return [sys.executable, "-X", "utf8", "-B", str(HERE / script), *[str(item) for item in arguments]]


def apply(options, run=subprocess.call, resolve=_resolve, probe=_probe_version, log=print, settings=None):
    import dynamic_source_contract as dynamic
    work = Path(options.work).resolve()
    cache = work / "cache"
    work.mkdir(parents=True, exist_ok=True)
    config = Path(options.config).resolve()
    if not config.is_file():
        return {"phase": "failed", "reason": "config_not_found", "attempts": 0}
    if settings is None:
        import tool
        settings = tool.load_settings()
    base = str(options.target_url or settings.get("sub2api_base_url") or "").strip()
    key = (Path(options.admin_key_file).read_text(encoding="utf8").strip() if options.admin_key_file
           and Path(options.admin_key_file).is_file() else str(settings.get("sub2api_admin_key") or "").strip())
    target = hashlib.sha256(base.rstrip("/").encode("utf8")).hexdigest()[:16]
    state = _read_json(work / STATE_FILE, {}) or {}
    repos = {kind: dynamic.DEFAULT_SOURCES[kind]["repo"] for kind in ("cpa", "sub2api")}

    ref = None
    if options.sub2api_ref:
        ref = release_ref(options.sub2api_ref)
        if ref is None:
            return {"phase": "failed", "reason": "sub2api_ref_must_be_a_release_like_v1.2.3", "attempts": 0}
    elif not options.export_only or base:
        reported = release_ref(probe(base, key)) if base and key else None
        if reported:
            try:
                resolve(repos["sub2api"], reported)
                ref = reported
            except Exception:
                log(" 目标报告的版本 %s 在官方仓库没有对应标签，按默认分支最新源码生成。" % reported)
        if ref is None and state.get("target") == target:
            ref = state.get("sub2api_ref")

    result = {"phase": "failed", "attempts": 0, "export_reused": False, "sub2api_ref": ref}
    force = False
    for attempt in range(1, max(1, int(options.max_attempts)) + 1):
        result["attempts"] = attempt
        try:
            head = resolve(repos["cpa"], "HEAD")
        except Exception:
            return dict(result, reason="official_cpa_repository_unreachable")
        digest = hashlib.sha256(config.read_bytes()).hexdigest()
        export = work / str(state.get("export") or "")
        stale = (force or not state.get("export") or not (export / BUNDLE).is_file()
                 or state.get("config_sha256") != digest or state.get("cpa_commit") != head
                 or state.get("sub2api_ref") != ref)
        if stale:
            export = _new_directory(work, "export")
            log(" [%d] 在线读取官方最新源码并生成（约 5 分钟）…" % attempt)
            arguments = ["--config", config, "--source-cache", cache, "--output", export]
            if ref:
                arguments += ["--sub2api-ref", ref]
            if run(_child("native_supported_export.py", *arguments)) != 0:
                return dict(result, reason="export_failed", export=str(export))
            capture = current_capture(cache, export)
            if capture is None:
                return dict(result, reason="export_capture_receipt_missing", export=str(export))
            sources = capture[1].get("sources") or {}
            state = {"format": 1, "export": export.name, "config_sha256": digest, "target": target,
                     "cpa_commit": (sources.get("cpa") or {}).get("commit"), "sub2api_ref": ref,
                     "sub2api_commit": (sources.get("sub2api") or {}).get("commit"), "created_at": int(time.time())}
            (work / STATE_FILE).write_text(json.dumps(state, indent=1), encoding="utf8")
            force = False
        else:
            result["export_reused"] = True
            log(" [%d] 配置与官方源码未变化，沿用已有导出：%s" % (attempt, export.name))
        result.update(export=str(export), cpa_commit=state.get("cpa_commit"), sub2api_ref=ref)
        if options.export_only:
            return dict(result, phase="export_only")
        capture = current_capture(cache, export)
        if capture is None:
            force = True
            continue
        output = _new_directory(work, "sync")
        arguments = ["--bundle", export / BUNDLE, "--source-cache", cache, "--capture-receipt", capture[0],
                     "--config", config, "--output", output]
        if options.target_url:
            arguments += ["--target-url", options.target_url]
        if options.admin_key_file:
            arguments += ["--admin-key-file", options.admin_key_file]
        if options.adopt_unmarked:
            arguments.append("--adopt-unmarked")
        for account in options.delete_id or ():
            arguments += ["--delete-id", account]
        arguments.append("--yes" if options.yes and not options.preview else "--preview")
        log(" [%d] %s目标（启动约 3 分钟）…" % (attempt, "只读比较" if "--preview" in arguments else "备份并同步"))
        code = run(_child("native_supported_sync.py", *arguments))
        result["sync"] = str(output)
        receipt = _read_json(output / SYNC_RECEIPT, {}) or {}
        if code == 0:
            return dict(result, phase=receipt.get("phase") or "complete", plan=receipt.get("plan"),
                        verify=receipt.get("verify"), kept_error_ids=receipt.get("kept_error_ids"),
                        kept_manual_pause_ids=receipt.get("kept_manual_pause_ids"),
                        untouched=len(receipt.get("foreign") or ()))
        reason = failure_reason(output)
        result["reason"] = reason
        if reason == RELEASE_DRIFT:
            wanted = (_read_json(output / DRIFT_FILE, {}) or {}).get("regenerate_with_sub2api_ref")
            if not wanted or wanted == ref or options.sub2api_ref:
                return result
            log(" 目标运行的是 %s，按该发行版重新生成。" % wanted)
            ref = wanted
        elif reason.split(":")[0] in REGENERATE:
            log(" 官方源码或配置在生成后有更新，重新生成。")
            force = True
        else:
            return result
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=HERE / "config.yaml")
    parser.add_argument("--work", type=Path, default=HERE / "native-supported-work",
                        help="缓存、导出与回执目录（含明文密钥，勿外传）")
    parser.add_argument("--target-url", help="默认取 settings.json 的 sub2api_base_url")
    parser.add_argument("--admin-key-file", type=Path, help="默认取 settings.json 的 sub2api_admin_key")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true", help="只读：列出将更新 / 新增 / 删除 / 不动的账号")
    mode.add_argument("--yes", action="store_true", help="先备份，再按 config.yaml 更新 / 新增 / 删除")
    mode.add_argument("--export-only", action="store_true", help="只生成文件（用于前端上传）")
    parser.add_argument("--adopt-unmarked", action="store_true",
                        help="原位接管没有本工具标记、但地址与密钥和 config.yaml 完全相同的旧账号")
    parser.add_argument("--delete-id", action="append", type=int, default=[],
                        help="额外删除预演里列为“不动”的账号 ID（可重复）")
    parser.add_argument("--sub2api-ref", help="目标运行的 Sub2API 发行版（如 v0.2.23）；默认自动识别")
    parser.add_argument("--max-attempts", type=int, default=3, help="官方源码在运行中更新时最多重新生成几次")
    options = parser.parse_args(argv)
    result = apply(options)
    print(json.dumps(result, ensure_ascii=False))
    if result["phase"] == "failed":
        print(" 未完成：%s。回执目录：%s" % (result.get("reason"), result.get("sync") or result.get("export") or options.work),
              file=sys.stderr)
        return 1
    if result["phase"] == "export_only":
        print(" 已生成（含明文密钥，勿外传）：%s" % result["export"])
        print(" 前端上传文件：%s" % IMPORT_FILE)
        print(" 服务级参数（需写入 Sub2API 环境并重建容器才生效）：%s" % RUNTIME_ENV)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
