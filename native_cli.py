"""Explicit native-file export and update-only post-import calibration."""

import argparse
import copy
import hashlib
import json
import os

import runtime_fidelity


class NativeCliError(ValueError):
    pass


def _prepare_context(config_path, offline, require_native=True):
    import dynamic_source_contract
    import tool

    settings = tool.local_settings(tool.load_settings())
    if config_path:
        settings["config_path"] = os.path.abspath(config_path)
    print("[native-export] 动态来源 refresh 开始", flush=True)
    report = dynamic_source_contract.refresh(settings, offline=offline)
    print("[native-export] 动态来源 refresh 完成", flush=True)
    settings["dynamic_contract"] = report
    print("[native-export] 本机配置 plan 构建开始", flush=True)
    plan, text, source, warnings = tool.build_local_plan(settings)
    print("[native-export] 本机配置 plan 构建完成", flush=True)
    source_path = tool.project_path(settings.get("config_path") or tool.CONFIG_YAML)
    if plan.get("config_incomplete") or not os.path.isfile(source_path):
        raise NativeCliError("源配置不完整或不是本地文件；未生成原生文件，也未校准。")
    settings["config_path"] = os.path.realpath(source_path)
    contract = (dynamic_source_contract.refresh_native_contract(
        settings, dynamic_report=report, offline=offline) if require_native else None)
    if require_native and contract.get("supported") is not True:
        raise NativeCliError("当前目标缺少已核实的原生导入契约；现有一键导入仍可单独使用。")
    return settings, plan, text, contract, warnings


def _prepare_bundle_context(config_path, bundle, offline):
    import native_runtime
    import tool
    settings = tool.local_settings(tool.load_settings())
    if config_path:
        settings["config_path"] = os.path.abspath(config_path)
    context = native_runtime.prepare_bundle_context(settings, bundle, offline=offline)
    return context["settings"], context["plan"], context["text"], context["proof"], []


def _prepare_runtime_context(settings, api, plan, text, expected_bundle=None):
    import native_runtime
    return native_runtime.prepare_runtime_context(settings, api, plan, text, expected_bundle=expected_bundle)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise NativeCliError("校准文件含重复 JSON 字段，已拒绝。")
        result[key] = value
    return result


def _load_bundle(path):
    if os.path.getsize(path) > 64 * 1024 * 1024:
        raise NativeCliError("校准文件超过本机读取限制，已拒绝。")
    with open(path, encoding="utf8") as stream:
        return json.load(stream, object_pairs_hook=_unique_object)


def _run_calibration(api, bundle, output_dir, **kwargs):
    from native_calibration import calibrate_native
    return calibrate_native(api, bundle, output_dir, **kwargs)


def _verify_target(api, identity_plan, contract):
    import tool
    evidence = tool._replacement_target_identity(api, identity_plan)
    expected = (contract.get("source_binding") or {}).get("commit")
    if evidence.get("verified") is not True or not expected or evidence.get("commit") != expected:
        raise NativeCliError("目标部署版本未绑定到本批次原生导入源码；不能确认过期保护，已停止。")
    return evidence


def main(action, arguments):
    import native_export
    import tool

    parser = argparse.ArgumentParser(prog="tool.py " + action)
    parser.add_argument("--config", help="本机 CPA 源文件；默认使用现有转换设置")
    parser.add_argument("--output-dir", default=tool.OUT_DIR, help="私有转换文件和校准回执目录")
    parser.add_argument("--offline", action="store_true", help="旧参数；原生操作必须在线核实最新官方源码，缓存诊断请使用 upstream inspect")
    if action in ("native-calibrate", "native-check", "native-prepare"):
        parser.add_argument("--bundle", required=True, help="与已上传原生文件同批次的完整校准 JSON")
    if action in ("native-calibrate", "native-prepare"):
        parser.add_argument("--preview", action="store_true", help="只读核对本批次，不写目标")
        parser.add_argument("--yes", action="store_true", help="确认仅校准已导入的本批次账号")
    if action == "native-calibrate":
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--empty-receipt", help="完整替换模式的同批次空集回执")
        mode.add_argument("--smart-receipt", help="智能差集模式的同批次保留与新增回执")
        parser.add_argument("--ack-paused-staging", type=int, action="append", default=[], metavar="ID",
                            help="预览后逐 ID 确认恢复暂停的暂存账号；其他错误/人工停用继续保护")
    elif action not in ("native-export", "native-check", "native-prepare"):
        raise NativeCliError("未知原生操作。")
    if action == "native-prepare":
        parser.add_argument("--replace-all", action="store_true", help="显式使用完整备份清空模式；默认保留一致账号并只处理差集")
    args = parser.parse_args(arguments)
    if args.offline:
        print("原生操作必须在线核实官方 GitHub 最新源码；离线缓存诊断请使用 upstream inspect。")
        return 1
    try:
        if action == "native-calibrate" and any(value <= 0 for value in args.ack_paused_staging):
            raise NativeCliError("暂停确认必须指定正数账号 ID。")
        bundle = None
        if action == "native-export":
            print("[native-export] 刷新动态来源并解析本机配置...", flush=True)
            settings, plan, text, contract, warnings = _prepare_context(
                args.config, args.offline, require_native=args.offline)
            print("[native-export] 本机配置解析完成，开始运行时等价校验...", flush=True)
        else:
            bundle = native_export.validate_calibration_payload(_load_bundle(args.bundle))
            settings, plan, text, contract, warnings = _prepare_bundle_context(args.config, bundle, args.offline)
        if action == "native-export":
            runtime_fidelity.require_equivalent_plan(plan, text)
            if not args.offline:
                context = _prepare_runtime_context(settings, tool.Sub2Api(settings), plan, text)
                settings, plan, text, contract = (context["settings"], context["plan"],
                                                 context["text"], context["proof"])
            tool.write_local_files(plan, text, args.output_dir, native_contract=contract)
            print("已生成网页原生 JSON 和同批次完整校准包；没有写入目标或检测上游。")
            print("网页上传：%s" % os.path.abspath(os.path.join(args.output_dir, "sub2api-native-web-import.json")))
            print("上传后校准：%s" % os.path.abspath(os.path.join(args.output_dir, "native-import-calibration.json")))
            print("原生导入账号先保持过期保护；必须用同批次校准包恢复完整分组、容量与源状态。")
            if args.offline:
                print("离线文件尚未核实目标部署版本；网页上传前须运行 native-check --bundle 同批次校准文件。")
            return 0

        source_path = os.path.realpath(args.config or settings.get("config_path") or tool.CONFIG_YAML)
        with open(source_path, encoding="utf-8-sig") as stream:
            current_text = stream.read()
        if hashlib.sha256(current_text.encode("utf8")).hexdigest() != bundle["plan"]["meta"]["config_sha256"]:
            raise NativeCliError("源文件已变化；请使用与网页导入文件同批次的源和校准包。")
        if native_export.native_contract_sha256(contract) != bundle["marker"]["native_contract_sha256"]:
            raise NativeCliError("目标原生导入契约已变化；已停止本批次校准。")
        if action in ("native-calibrate", "native-prepare") and not args.preview and not args.yes:
            prompt = ("输入 yes 完整备份后清空全部旧上游（保留分组、用户和计费）：" if action == "native-prepare" and args.replace_all
                      else "输入 yes 备份差集并更新或删除源已变更账号，一致账号保持原 ID：" if action == "native-prepare"
                      else "输入 yes 仅校准本批次新增账号，一致账号保持原 ID：")
            if input(prompt).strip().lower() != "yes":
                return 1
        api = tool.Sub2Api(settings)
        # Keep the sealed generation unchanged; deployment checks need the
        # freshly verified authority rather than its offline export report.
        identity_plan = copy.deepcopy(plan)
        evidence = _verify_target(api, identity_plan, contract)

        def authority_guard():
            import dynamic_source_contract
            report = settings["dynamic_contract"]
            dynamic_source_contract.assert_current(report)
            latest = dynamic_source_contract.refresh_native_contract(
                settings, dynamic_report=report, offline=True)
            if latest.get("supported") is not True or native_export.native_contract_sha256(latest) != bundle["marker"]["native_contract_sha256"]:
                raise NativeCliError("原生导入来源证明失效；已停止本批次操作。")
            _verify_target(api, identity_plan, contract)
        if action == "native-check":
            import admin_io
            path = os.path.join(args.output_dir, "native-deployment-check-receipt.json")
            admin_io.durable_json(path, {"phase": "ready", "native_contract_sha256":
                bundle["marker"]["native_contract_sha256"], "target_identity": evidence,
                "management_writes": 0, "provider_requests": 0})
            print("已只读核对目标部署版本与原生来源；上传前仍须运行 native-prepare 核对并处理本批次差集。")
            return 0
        if action == "native-prepare":
            import native_prepare
            if not args.replace_all:
                receipt = native_prepare.prepare_native_smart_upload(api, bundle, plan, args.output_dir,
                                                                    preview=args.preview, authority_guard=authority_guard)
                print("智能原生上传准备：%s；仅新增 %s 条，一致账号保持原 ID。" %
                      (receipt.get("phase"), receipt.get("create_count", len(receipt.get("delta_names") or []))))
                if receipt.get("delta_file_path"):
                    print("本次网页只上传：%s" % receipt["delta_file_path"])
                if receipt.get("smart_receipt_path"):
                    print("本批次智能校准回执：%s" % receipt["smart_receipt_path"])
                if receipt.get("phase") == "no_upload_needed":
                    print("本次没有新增账号，无需网页上传。")
                return 0 if receipt.get("phase") in ("preview", "ready_for_native_upload", "no_upload_needed") else 1
            receipt = native_prepare.prepare_native_upload(api, bundle, plan, args.output_dir, preview=args.preview)
            print("原生上传前备份清空：%s；原上游 %s 条。" % (receipt.get("phase"), receipt.get("delete_count")))
            if receipt.get("empty_receipt_path"):
                print("本批次空集回执：%s" % receipt["empty_receipt_path"])
            if receipt.get("recovery_command"):
                print("私有备份恢复命令：%s" % receipt["recovery_command"])
            return 0 if receipt.get("phase") in ("preview", "ready_for_native_upload") else 1

        import native_prepare
        options = {}
        smart_path = args.smart_receipt
        if not smart_path and not args.empty_receipt:
            adjacent = os.path.join(os.path.dirname(os.path.abspath(args.bundle)), "native-smart-target-receipt.json")
            if os.path.lexists(adjacent):
                smart_path = adjacent
        if smart_path:
            native_prepare.validate_native_receipt(smart_path, api, bundle)
            options["smart_receipt_path"] = smart_path
        else:
            empty_path = args.empty_receipt or os.path.join(os.path.dirname(os.path.abspath(args.bundle)), "native-empty-target-receipt.json")
            native_prepare.validate_empty_target_receipt(empty_path, api, bundle)
            options["empty_receipt_path"] = empty_path
            current, list_error = tool._fetch_all_accounts(api, require_total=True)
            expected_names = {row["name"] for row in bundle["calibration_accounts"]}
            if (list_error or len(current) != len(expected_names)
                    or {row.get("name") for row in current} != expected_names):
                raise NativeCliError("当前目标未完整对应本批次原生文件，可能有旧上游、重复或遗漏；校准已停止。")

        receipt = _run_calibration(
            api, bundle, args.output_dir, preview=args.preview,
            acknowledge_paused_ids=set(args.ack_paused_staging), source_path=source_path,
            authority_guard=authority_guard, **options)
        phase = receipt.get("phase", "stopped")
        print("本批次原生校准：%s。" % phase)
        if receipt.get("receipt_path"):
            print("私有回执：%s" % receipt["receipt_path"])
        paused = receipt.get("paused_staging_ids") or []
        if paused:
            print("暂停原因无法自动区分，请先核对以下本批次账号 ID：%s" % ", ".join(str(value) for value in paused))
            print("仅恢复已核实的账号时，逐项添加 --ack-paused-staging ID；其他账号继续保护。")
        return 0 if phase in ("complete", "preview") else 1
    except NativeCliError as error:
        print(str(error))
        return 1
    except runtime_fidelity.RuntimeFidelityError as error:
        print("请求行为未证明完全等价；未生成可上传产物或执行原生目标操作。")
        print("运行保真阻断：" + str(error))
        return 1
    except Exception as error:
        print("原生操作已停止（%s）：%s；未确认完成，请查看私有校准回执和来源证明。"
              % (type(error).__name__, error))
        return 1
