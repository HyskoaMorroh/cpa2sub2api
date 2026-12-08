# -*- coding: utf-8 -*-
"""一键导入：跳过菜单，按顺序自动完成全部步骤。

本文件只负责流程编排和提示，所有实际逻辑都在 tool.py 里。
以前这里复制了一份导入逻辑，两份代码各自漂移，结果是同一个 bug
在一边修好、另一边还在；现在统一走 tool.do_import。
"""
import io
import json
import os
import sys

# 必须在最开始就设置 UTF-8，防止后面 print 中文时炸。
# 用 reconfigure 而非新建 TextIOWrapper：新建会在被 run.py 调用时叠成两层
# 包装，任一层被回收即关掉底层 buffer，报 "I/O operation on closed file"。
for _name in ("stdout", "stderr"):
    _s = getattr(sys, _name, None)
    if _s is not None and hasattr(_s, "reconfigure"):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tool import (
    TOOL_VERSION, NOTE_SENTINEL, OUT_DIR, PLAN_PATH, CONFIG_YAML,
    load_settings, update_saved_settings, mask, Sub2Api, sync_constants,
    build_plan, write_plan_files, do_import, print_import_summary,
    health_check, purge, backup_accounts, wipe_all, act_open_out,
    act_pricing,
    local_cli,
)

try:
    import yaml  # noqa: F401  仅确认依赖可用，实际解析在 tool.py 里
except ImportError:
    print("缺少 PyYAML，正在安装...")
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "pyyaml"])


def _assume_yes_env():
    """ASSUME_YES 是否被显式开启。"""
    return str(os.environ.get("ASSUME_YES") or "").strip().lower() in (
        "1", "true", "yes", "on")


def ask_yes(prompt):
    """询问确认。非交互环境（管道、计划任务）读到 EOF 时一律当作"否"。

    破坏性操作在拿不到人的确认时必须默认不做，而不是崩掉或默认做。

    **ASSUME_YES 不在这里生效**：这个函数被多处复用，其中包含
    `wipe_all`（删光本工具建的账号、分组、代理）。若在这里统一放行，
    一个环境变量就同时授权了"写入"和"删除"，后者删掉的密钥是拿不回来的。
    所以自动确认只在**导入**那处单独判断，见下方 main() 里的 use_env。
    """
    try:
        return input(prompt).strip().lower() == "y"
    except EOFError:
        print("(非交互环境，按否处理)")
        return False


def step_health(api):
    """体检并按需清理。只有真的查出脏数据才会问一次，干净时一路直通。"""
    print("[4/5] 体检...")
    rep, err = health_check(api)
    if err:
        print("  ✗ %s" % err)
        print("  账号列表取不全时不做清理，也不做去重，本次中止以免建出重复账号。")
        return False

    print("  现有账号 %d 条（本工具导入 %d，其他 %d）"
          % (rep["total"], rep["mine"], rep["others"]))

    # 老版本导入的账号：notes 里有 CPA 字样但没有本版的固定标记。
    # 它们多半是本工具早期版本建的，但"备注含 CPA"这个判据不够精确，
    # 所以单独问一次，并且明确说清楚判据是什么，让用户自己核对。
    if rep["legacy"]:
        print()
        print("  发现 %d 条**老版本**导入的账号：备注里有“源自 CPA”字样，"
              % len(rep["legacy"]))
        print("  但没有本版的 %s 标记。" % NOTE_SENTINEL)
        print("  这些多半是本工具早期版本建的（早期版本有 bug：账号没绑分组、"
              "重复跑会重复建）。")
        print("  但判据不如新标记精确，如果你手工建过备注含“源自 CPA”的账号，"
              "它也会在里面。")
        print("  示例：")
        for a in rep["legacy"][:5]:
            print("     %-34s %s" % (str(a.get("name"))[:34],
                                     str(a.get("notes") or "")[:40]))
        print()
        print("  删除不可撤销，sub2api 不返回 api_key，删掉的密钥拿不回来。")
        print("  跳过的话它们会留在库里，和本次新导入的账号并存。")
        if ask_yes("  输入 y 回车删除这 %d 条老账号，其他键保留：" % len(rep["legacy"])):
            bak = backup_accounts(rep["legacy"], "legacy")
            if bak:
                print("  快照已写到 %s" % os.path.basename(bak))
            aok, _p, fails = purge(api, rep["legacy"], [])
            print("  ✓ 删除 %d/%d 条" % (aok, len(rep["legacy"])))
            for f in fails[:5]:
                print("     ✗ %s" % f)
        else:
            print("  保留。")

    if not rep["accounts_dirty"] and not rep["proxies_dirty"]:
        print("  ✓ 数据干净，无需清理")
        return True

    # 代理重复和账号脏是两回事，分开处置。
    # 以前混在一起判断，结果"只多了一个重复代理"也会提示删掉全部账号。
    if rep["proxies_dirty"] and not rep["accounts_dirty"]:
        print("  发现 %d 个重复代理（同 host:port），账号本身是干净的。"
              % len(rep["dup_proxies"]))
        for p in rep["dup_proxies"][:5]:
            print("     id=%s %s://%s:%s" % (p.get("id"), p.get("protocol"),
                                             p.get("host"), p.get("port")))
        print("  只删多余的代理行，不动任何账号。")
        if ask_yes("  输入 y 回车删除重复代理，其他键跳过："):
            _a, pok, fails = purge(api, [], rep["dup_proxies"])
            print("  ✓ 删除代理 %d 个" % pok)
            for f in fails[:5]:
                print("     ✗ %s" % f)
        return True

    # 账号确实脏了
    n_dup = len(rep["dup_extra"])
    n_unbound = len(rep["unbound"])
    print("  发现需要清理的账号 %d 条：" % len(rep["bad_accounts"]))
    if n_dup:
        print("     重名多出来的副本 %d 条（%d 个名字有重复，每个名字保留最早那条）"
              % (n_dup, rep["dup_names"]))
    if n_unbound:
        print("     没绑分组的 %d 条（列表接口不返回 api_key，无法就地补绑，只能删了重导）"
              % n_unbound)
    if rep["dup_proxies"]:
        print("     另有 %d 个重复代理一并清理" % len(rep["dup_proxies"]))
    print()
    print("  将删除 %d 条账号和 %d 个代理；其余 %d 条账号和全部分组不动。"
          % (len(rep["bad_accounts"]), len(rep["dup_proxies"]),
             rep["total"] - len(rep["bad_accounts"])))
    print("  删除不可撤销，sub2api 不返回 api_key，删掉的密钥拿不回来。")
    print("  （删除前会把待删账号的快照写到 out/，但快照里没有密钥。）")

    if not ask_yes("  输入 y 回车开始清理，其他键跳过清理直接导入："):
        print("  跳过清理。已存在的账号会被跳过，脏数据保持原样。")
        return True

    bak = backup_accounts(rep["bad_accounts"], "purge")
    if bak:
        print("  快照已写到 %s" % os.path.basename(bak))
    print("  清理中...")
    aok, pok, fails = purge(api, rep["bad_accounts"], rep["dup_proxies"])
    print("  ✓ 删除账号 %d/%d、代理 %d/%d"
          % (aok, len(rep["bad_accounts"]), pok, len(rep["dup_proxies"])))
    if fails:
        print("  ! %d 项删除失败：" % len(fails))
        for f in fails[:5]:
            print("     %s" % f)
    return True


def ask_line(prompt):
    """读一行。非交互环境读到 EOF 返回空串，不抛异常。"""
    try:
        return input(prompt).strip()
    except EOFError:
        print("(非交互环境)")
        return ""


def act_wipe(api, s):
    """清空本工具建的账号、分组、代理。"""
    print()
    print("=" * 64)
    print(" 清空：删除本工具建的账号、分组、代理")
    print("=" * 64)
    wipe_all(api, s, ask=ask_yes, confirm=ask_line)


def act_setkey(s):
    """改 sub2api 地址和管理密钥，存回 settings.json。"""
    print()
    print("=" * 64)
    print(" 设置 sub2api 连接")
    print("=" * 64)
    print(" 直接回车 = 保留当前值")
    print()
    changed = {}
    v = ask_line(" sub2api 地址 [%s]：" % s["sub2api_base_url"])
    if v:
        s["sub2api_base_url"] = v.rstrip("/")
        changed["sub2api_base_url"] = s["sub2api_base_url"]
    print(" 当前管理密钥：%s" % mask(s["sub2api_admin_key"]))
    print(" 提示：在 Sub2API 后台的设置里新建一把“权限管理密钥”，权限选“完全访问”，把生成的密钥粘贴到这里。")
    print(" 终端里设了环境变量 SUB2API_BASE_URL / SUB2API_ADMIN_KEY 时，[17] / [18] 以环境变量为准，不用这里保存的值（[16] 只生成、不连目标）。")
    print(" 旧版实例备注：新版 Sub2API 已停止新建旧版管理密钥；旧版实例上 admin- 开头的那一把仍可在 VPS 上这样取：")
    print("   docker exec -i sub2api-postgres psql -U sub2api -d sub2api \\")
    print("     -tAc \"SELECT value FROM settings WHERE key='admin_api_key';\"")
    v = ask_line(" 粘贴管理密钥（回车跳过）：")
    if v:
        s["sub2api_admin_key"] = v
        changed["sub2api_admin_key"] = v
    update_saved_settings(lambda saved: dict(saved, **changed))
    print(" 已保存到 settings.json")


def recommended_config(s, argv=None):
    """菜单头显示的、也是 [16]–[18] 实际读取的 config.yaml：返回 (路径, 来源说明, 文件是否存在)。

    优先级：启动时的 --config；其次 settings.json 的 config_path；都没有时用项目目录的 config.yaml。
    config_path 指向的文件读不到时如实返回「不存在」，不改用项目目录那一份（[18] 按这份文件删除
    目标上的账号）。load_settings 已经把 config_path 换算成绝对路径，没填、或它指的就是项目目录
    那一份时，来源记为「项目目录」。
    --config 后面缺参数时路径为 None。相对路径按项目目录解析（[16]–[18] 的子进程在项目目录下运行）。
    """
    argv = sys.argv if argv is None else argv
    here = os.path.dirname(os.path.abspath(__file__))
    if "--config" in argv:
        index = argv.index("--config")
        if index + 1 >= len(argv):
            return None, "启动参数 --config", False
        path = argv[index + 1]
        return path, "启动参数 --config", os.path.isfile(os.path.join(here, path))
    saved = s.get("config_path") if isinstance(s, dict) else None
    if saved:
        saved = os.path.join(here, str(saved))
        if os.path.normcase(os.path.abspath(saved)) != os.path.normcase(os.path.abspath(CONFIG_YAML)):
            # 指定的文件读不到时不拿项目目录里的另一份顶替：[18] 会按这份文件删除目标上的账号，
            # 换了文件就等于换了删除清单。如实报告找不到，由使用者改设置或用 --config 指定。
            return saved, "settings.json 的 config_path", os.path.isfile(saved)
    return CONFIG_YAML, "项目目录", os.path.isfile(CONFIG_YAML)


def print_missing_config(path, origin):
    """[16]–[18] 找不到 config.yaml 时的说明：照着做就能继续。"""
    print(" 找不到 config.yaml：%s（%s）" % (path, origin))
    print(" 这几项只读本机文件，不会联网取配置。任选一种办法后重新选这一项：")
    print("   1) 把 CLIProxyAPI 的 config.yaml 复制到项目目录：%s" % CONFIG_YAML)
    print("   2) 在 settings.json 里把 config_path 改成那份文件的路径")
    print("   3) 用「一键导入.cmd --config 文件路径」启动")


def show_menu(s):
    """入口菜单。回车 = 直接导入，其余功能按数字选。"""
    print("=" * 64)
    print(" CPA -> sub2api 迁移工具  v%s" % TOOL_VERSION)
    print("=" * 64)
    path, origin, found = recommended_config(s)
    if found:
        print(" 数据源  : %s（%s）" % (path, origin))
    elif path is None:
        print(" 数据源  : 启动参数 --config 后面缺少文件路径")
    else:
        print(" 数据源  : 未找到 %s（%s）；不会联网取配置，先放好这份文件" % (path, origin))
    targets = s.get("sub2api_targets") or []
    if targets:
        print(" 同步目标:")
        for target in targets:
            if not isinstance(target, dict):
                continue
            name = str(target.get("name") or "未命名")
            url = str(target.get("base_url") or s.get(target.get("base_url_setting") or "") or "待配置")
            key = str(s.get(target.get("admin_key_setting") or "") or "")
            if target.get("admin_key_env"):
                key = os.environ.get(str(target["admin_key_env"]), "")
            print("   %s · %s · 管理密钥 %s" % (name, url, mask(key)))
    else:
        print(" 目标地址: %s" % s["sub2api_base_url"])
        print(" 管理密钥: %s" % mask(s["sub2api_admin_key"]))
    print(" 推荐流程: [16] 生成 → [17] 预演 → [18] 同步（上游仓库更新后仍可用）")
    print("-" * 64)
    print("  [回车] 显示推荐操作步骤（16 生成 → 17 预演 → 18 同步）")
    print("    [2]  旧版只读比较（兼容入口；推荐 17）")
    print("    [3]  旧版全量对齐（兼容入口；推荐 18）")
    print("    [4]  打开产出文件夹")
    print("    [5]  修改地址和管理密钥")
    print("    [6]  提交价格清单（给分组写逐模型定价）")
    print("    [7]  价格预演（只算差异，不写入）")
    print("    [8]  生成网页原生导入文件与同批次校准包")
    print("    [9]  网页上传前智能准备，导出仅缺失账号的增量")
    print("   [10]  校准网页已导入的本批次账号（不新增账号）")
    print("   [11]  原生支持范围：生成前端导入文件（只依赖 CPA 与 sub2api 官方仓库）")
    print("   [12]  首次：校准刚在前端上传的这批账号（恢复启用状态与分组）")
    print("   [13]  以后每次：预演二次同步（只读，列出将更新 / 新增 / 删除的账号）")
    print("   [14]  以后每次：执行二次同步（先备份；原位更新、删除已移除的上游、新增）")
    print("   [15]  检查 sub2api 里遗留的定时测试计划（如 */30），可选择全部删除")
    print("  ---- 推荐流程（只依赖 CPA 与 sub2api 两个官方仓库的线上源码，上游更新后自动跟随）----")
    print("   [16]  生成导入文件（不联系任何上游站点；每次改完 config.yaml 都重新生成）")
    print("   [17]  预演全部目标（各站独立清单与报告；需要同版本）")
    print("   [18]  同步全部目标（逐站先备份；先在各自报告确认，再逐站执行）")
    print("    [0]  退出")
    print("-" * 64)
    return ask_line(" 输入数字（推荐 16 → 17 → 18；回车不再执行旧同步）：")


def _main_once():
    os.makedirs(OUT_DIR, exist_ok=True)
    s = load_settings()

    choice = show_menu(s)
    if choice == "":
        print(" 回车不再执行旧版智能同步。请按推荐流程输入 16 → 17 → 18。")
        return 0
    if choice == "0":
        global _EXIT_REQUESTED
        _EXIT_REQUESTED = True
        print(" 再见。")
        return 0
    if choice == "4":
        act_open_out(s)
        return 0
    if choice == "5":
        act_setkey(s)
        return 0
    if choice in ("6", "7"):
        # 价格提交与导入是两件独立的事：价格写的是分组的 model_pricing，
        # 不碰账号；所以单独一个入口，不塞进一键导入的流水线里。
        act_pricing(s, dry_run=(choice == "7"))
        return 0
    if choice in ("16", "17", "18"):
        # 推荐流程：生成 → 预演 → 同步。单独起进程，输出原样显示；
        # 目标地址与管理密钥由被调脚本自己读取：环境变量 SUB2API_BASE_URL / SUB2API_ADMIN_KEY 优先，
        # 其次 settings.json（菜单 [5] 可改）。被调脚本开始同步时会打印实际连接的地址。
        import subprocess
        import build_sub2api_release as generator
        here = os.path.dirname(os.path.abspath(__file__))
        # 与菜单头「数据源」是同一份文件。
        config, origin, found = recommended_config(s)
        if config is None:
            print("缺少 --config 的参数。")
            return 1
        if not found:
            print_missing_config(config, origin)
            return 1
        print(" 使用的 config.yaml：%s（%s）" % (config, origin))
        output = os.path.join(OUT_DIR, "generated-release.json")
        command = [sys.executable, "-X", "utf8", os.path.join(here, "build_sub2api_release.py"),
                   "--direct", "--keep-forced-alias-plain",
                   "--config", config, "--output", output,
                   "--sanitized-output", os.path.join(OUT_DIR, "generated-release.sanitized.json")]
        if "--offline" in sys.argv:
            command.append("--offline")
        if choice == "17":
            command.extend(["--sync-preview", "--all-targets", "--mirror-upstreams"])
        elif choice == "18":
            prompt = " 将先备份目标账号，按当前配置同步全部上游账号，清除配置外的 API Key、OAuth、订阅及影子上游账号。输入 YES 确认："
            if ask_line(prompt).strip() != "YES":
                print(" 已取消。")
                return 0
            command.extend(["--sync", "--yes", "--mirror-upstreams"])
            command.append("--all-targets")
            # 大批量删除的保险默认会拦下；确认确实要删时，用「一键导入.cmd --allow-mass-delete」启动再选 [18]。
            if "--allow-mass-delete" in sys.argv:
                command.append("--allow-mass-delete")
        code = subprocess.call(command, cwd=here)
        if code != 0:
            print(" 失败，退出码 %s。原因见上面的输出：以 [停止] 开头的那一行，或“结果：”下面带 ! 的各行。" % code)
            if choice == "18":
                print(" 如果是大批量删除被拦下：先选 [17] 看完整的删除清单；确认确实要删，"
                      "用「一键导入.cmd --allow-mass-delete」启动后再选 [18]。")
        elif choice == "16":
            print(" 已生成（含明文密钥，勿外传）：%s" % output)
            print(" 使用项目扩展在目标站“更多操作 → 导入”选择同批的 generated-release.site-import.json，可执行与 [18] 相同的完整同步。")
            print(" generated-release.json 用于官方原生账号创建，仅含启用账号。")
            print(" 菜单 [17] → [18]，或用项目扩展上传该 site-import 文件并执行等效同步。")
        elif choice == "17":
            print(" 以上是预演，目标没有任何改动。每一类最多列出 %d 条（触发大批量删除保险时，要删除的账号全部列出）；" % generator.LIST_LIMIT)
            print(" 完整清单的位置见上面“预演的完整清单”那一行（文件名 %s，不含密钥）。确认无误后选 [18] 执行。"
                  % generator.PREVIEW_REPORT_NAME)
        return code
    if choice == "11":
        # The exporter needs its own process: it compiles the current official
        # sources single-threaded and then blocks all network access.
        import subprocess
        import time
        here = os.path.dirname(os.path.abspath(__file__))
        output = os.path.join(here, "native-supported-output-" + time.strftime("%Y%m%d-%H%M%S"))
        command = [sys.executable, "-X", "utf8", os.path.join(here, "native_supported_export.py"), "--output", output]
        if "--config" in sys.argv:
            index = sys.argv.index("--config")
            if index + 1 >= len(sys.argv):
                print("缺少 --config 的参数。")
                return 1
            command.extend(["--config", sys.argv[index + 1]])
        code = subprocess.call(command, cwd=here)
        if code == 0:
            print(" 已生成（含明文密钥，勿外传）：%s" % output)
            print(" 目标里还没有本工具的账号：前端上传 native-frontend-import.expired-staging.json 一次，再选 [12] 校准。")
            print(" 目标里已有上一批账号：不要再上传，直接选 [13] 预演、[14] 执行二次同步。")
        else:
            print(" 生成失败，退出码 %s。" % code)
            print(" 如果上面提示拿不到或认不出官方仓库的当前源码：这个入口要逐项核验两个仓库的完整源码，")
            print(" 上游有未审查的更新时会停止。请改用推荐流程：[16] 生成 → [17] 预演 → [18] 同步。")
        return code
    if choice in ("12", "13", "14", "15"):
        import glob
        import subprocess
        here = os.path.dirname(os.path.abspath(__file__))
        if choice == "15":
            base = [sys.executable, "-X", "utf8", os.path.join(here, "scheduled_plans.py")]
            code = subprocess.call(base + ["--preview"], cwd=here)
            if code == 0 and ask_line(" 输入 DELETE 删除受管账号中仍启用的旧半小时计划（其它任意输入 = 不动）：").strip() == "DELETE":
                code = subprocess.call(base + ["--delete", "--yes"], cwd=here)
            return code
        exports = sorted(path for path in glob.glob(os.path.join(here, "native-supported-output-*"))
                         if os.path.isfile(os.path.join(path, "native-supported-calibration.diagnostic.json")))
        if not exports:
            print(" 还没有导出目录，请先选 [11]。")
            return 1
        latest = exports[-1]
        script = "native_supported_calibration.py" if choice == "12" else "native_supported_sync.py"
        label = "calibration" if choice == "12" else "sync"
        command = [sys.executable, "-X", "utf8", os.path.join(here, script),
                   "--bundle", os.path.join(latest, "native-supported-calibration.diagnostic.json"),
                   "--output", os.path.join(latest, label)]
        if "--config" in sys.argv and sys.argv.index("--config") + 1 < len(sys.argv):
            command.extend(["--config", sys.argv[sys.argv.index("--config") + 1]])
        print(" 使用最新导出：%s" % latest)
        if choice == "13":
            command.append("--preview")
        elif choice == "14":
            if ask_line(" 将按 config.yaml 更新 / 删除 / 新增目标里的本工具账号。输入 YES 确认：").strip() != "YES":
                print(" 已取消。")
                return 0
            command.append("--yes")
        else:
            blocked = os.path.join(latest, label, "native-supported-calibration-receipt.json")
            if os.path.isfile(blocked):
                command.extend(["--ack-paused-receipt", blocked])
            command.append("--yes")
        code = subprocess.call(command, cwd=here)
        if code != 0 and choice == "12":
            print(" 若提示暂存账号被目标自动暂停：核对后再选一次 [12]，会带上这次的回执继续。")
        print(" 回执目录：%s" % os.path.join(latest, label))
        return code
    if choice in ("8", "9", "10"):
        import native_cli
        arguments = []
        for option in ("--config", "--output-dir"):
            if option in sys.argv:
                index = sys.argv.index(option)
                if index + 1 >= len(sys.argv):
                    print("缺少 %s 的参数。" % option)
                    return 1
                arguments.extend([option, sys.argv[index + 1]])
        if "--offline" in sys.argv:
            arguments.append("--offline")
        if choice in ("9", "10"):
            destination = OUT_DIR
            if "--output-dir" in arguments:
                destination = arguments[arguments.index("--output-dir") + 1]
            bundle = ask_line(" 同批次校准 JSON 路径（回车使用本次产出目录）：").strip().strip('"')
            arguments.extend(["--bundle", bundle or os.path.join(destination, "native-import-calibration.json")])
            if choice == "10":
                paused = ask_line(" 经预览核实要恢复的暂停账号 ID（多个用空格分隔，回车保持保护）：").strip()
                for value in paused.split():
                    arguments.extend(["--ack-paused-staging", value])
            if "--preview" in sys.argv:
                arguments.append("--preview")
            if "--yes" in sys.argv:
                arguments.append("--yes")
        actions = {"8": "native-export", "9": "native-prepare", "10": "native-calibrate"}
        return native_cli.main(actions[choice], arguments)
    dry_run = (choice == "2") or ("--dry-run" in sys.argv)
    wipe_mode = (choice == "3")
    if choice not in ("", "2", "3"):
        print(" 没有这个选项。")
        return 1

    if choice in ("", "2", "3"):
        # All actual uploads validate and back up before replacing every account.
        # The legacy group/proxy wipe below is not an upload path.
        arguments = []
        if dry_run or "--preview" in sys.argv:
            arguments.append("--preview")
        if _assume_yes_env() or "--yes" in sys.argv:
            arguments.append("--yes")
        for option in ("--config", "--output-dir"):
            if option in sys.argv:
                index = sys.argv.index(option)
                if index + 1 >= len(sys.argv):
                    print("缺少 %s 的参数。" % option)
                    return 1
                arguments.extend([option, sys.argv[index + 1]])
        code = local_cli("sync", arguments)
        if code not in (0, None):
            print(" 如果上面提示“官方动态源码核验未通过”：这个入口要逐项核验官方仓库的完整源码，")
            print(" 上游有未审查的更新时会停止。请改用推荐流程：[16] 生成 → [17] 预演 → [18] 同步。")
        return code

    # ======== 前置校验：连接信息 ========
    #
    # 必须在**发任何网络请求之前**做。以前没有这一步，地址为空时会一路走到
    # Sub2Api._call -> _http -> urllib.request.Request("/api/...")，
    # 甩出一串 traceback：
    #     ValueError: unknown url type: '/api/v1/admin/groups/all'
    # 那句话既没说是"地址没配"，也没说"该怎么配"。
    #
    # 顺序也不对：清空（菜单 [3]）本来不需要 config.yaml，却先跑
    # [1/5] 测试连接才崩 —— 一个无关的前置检查挡住了正常操作。
    base = str(s.get("sub2api_base_url") or "").strip()
    key = str(s.get("sub2api_admin_key") or "").strip()
    if not base or not key:
        print("=" * 64)
        print(" 还没配置 sub2api 连接信息，无法继续")
        print("=" * 64)
        print("  缺少：")
        if not base:
            print("    目标地址（sub2api_base_url）")
        if not key:
            print("    管理密钥（sub2api_admin_key）")
        print()
        print("  三种填法，任选其一：")
        print("    · 本机：回到菜单选 [5] 修改地址和管理密钥（写入 settings.json）")
        print("    · 本机：直接编辑同目录的 settings.json")
        print("    · 容器：在部署根的 .env 里设（注意用服务名，不要写 127.0.0.1）")
        print("        SUB2API_BASE_URL=http://sub2api:8080")
        print("        SUB2API_ADMIN_KEY=你的管理员密钥")
        print()
        print("  当前读到：")
        print("    目标地址: %s" % (base or "（空）"))
        print("    管理密钥: %s" % mask(key))
        return 1

    print()

    # 常量同步：上游一旦往请求头黑名单加一项，不同步就会整批 400。
    ok, msgs = sync_constants(s, verbose=False)
    for m in msgs:
        print(" [常量同步] %s" % m)
    if msgs:
        print()

    # ======== 1：测试连接 ========
    print("[1/5] 测试 sub2api 连接...")
    api = Sub2Api(s)
    good, msg = api.ping()
    if not good:
        print("  ✗ %s" % msg)
        return 1
    print("  ✓ %s" % msg)
    print()

    # 清空模式：不需要读 config.yaml，直接干活
    if wipe_mode:
        act_wipe(api, s)
        return 0

    # ======== 2+3：读配置并转换 ========
    print("[2/5] 读取 CPA 配置...")
    try:
        plan, text, src, warns = build_plan(s)
    except Exception as ex:
        print("  ✗ %s" % ex)
        return 1
    recs = plan["accounts_raw"]
    cfg = plan["config"]
    print("  来源: %s" % src)
    print("  共 %d 行，CPA 调度策略 %s" % (len(text.splitlines()),
                                        cfg.get("routing_strategy")))
    print()

    print("[3/5] 解析并转换账号...")
    from collections import Counter
    for g, n in sorted(Counter(r["group"] for r in recs).items()):
        print("  %-10s %3d 条" % (g, n))
    print("  合计       %3d 条" % len(recs))
    print()
    md = write_plan_files(plan, text, s)
    print("  需建分组 %d 个：%s" % (len(plan["groups"]),
                                 "、".join(g["name"] for g in plan["groups"].values())))
    print("  需建代理 %d 个：%s" % (len(plan["proxies"]),
                                 "、".join(plan["proxies"]) or "无"))
    if plan["fingerprints"]:
        print("  ! TLS 指纹模板 %d 个无法迁移（sub2api 的指纹仅对 Anthropic OAuth 账号生效）："
              % len(plan["fingerprints"]))
        print("    %s" % "、".join(plan["fingerprints"]))
    if warns:
        print("  解析期提示 %d 条：" % len(warns))
        for w in warns[:5]:
            print("    - %s" % w)
        if len(warns) > 5:
            print("    ... 其余 %d 条" % (len(warns) - 5))
    print("  产出: import-plan.json、对照表.md")
    print()

    # ======== 4：体检并清理 ========
    # 空跑模式完全不碰清理：它的用途是"看看会生成什么"，不该问任何删除问题。
    if dry_run:
        print("[4/5] 体检... [空跑] 跳过")
    elif not step_health(api):
        return 1
    print()

    # ======== 5：导入 ========
    print("[5/5] 执行导入...")
    if dry_run:
        print("  [空跑] 只校验不写入。")
        from tool import to_account, build_proxy_need_map
        gm = {g: -1 for g in plan["groups"]}
        pm = {u: -1 for u in plan["proxies"]}
        # 代理需求映射必须真实算出来，不能传空字典 ——
        # to_account 靠它决定"同域名有代理需求但代理还没建好"时记什么备注。
        # 传空的话空跑校验的就不是真实请求体，预览等于白跑。
        pn = build_proxy_need_map(recs)
        bad = []
        for r in recs:
            a = to_account(r, cfg, gm, pm, pn)
            if "status" in a:
                bad.append((a["name"], "含非法 status 字段"))
            if a.get("concurrency", 0) <= 0:
                bad.append((a["name"], "concurrency<=0 在 sub2api 里等于无并发上限"))
            if not a["credentials"].get("api_key"):
                bad.append((a["name"], "没有 api_key"))
        print("  校验 %d 条，问题 %d 个" % (len(recs), len(bad)))
        for n, w in bad[:10]:
            print("    ✗ %s：%s" % (n, w))
        return 1 if bad else 0

    # 写入生产前必须确认。删除要确认而写入不要，是说不过去的——
    # 一次误触就是几百条账号进生产库。
    print("  将向 %s 写入：" % s["sub2api_base_url"])
    print("    分组 %d 个、代理 %d 个、账号 %d 条"
          % (len(plan["groups"]), len(plan["proxies"]), len(recs)))
    # 无人值守（容器 entrypoint、宿主 cron）走这条：ASSUME_YES=1 时自动继续。
    # 只在这里判断，不放宽 ask_yes 本身 —— 那个函数还被 wipe_all 用着，
    # 统一放行等于让一个环境变量顺带授权了「删光账号」。
    if _assume_yes_env():
        print("  ASSUME_YES 已设置，跳过确认直接导入。")
    elif not ask_yes("  输入 y 回车开始导入，其他键取消："):
        print("  已取消，什么都没写。")
        return 0

    stat = do_import(api, plan, ask=None)
    rc = print_import_summary(stat)

    print()
    print("产出文件在：%s" % OUT_DIR)
    print("  - 对照表.md          逐账号核对表，建议抽查")
    print("  - import-record.json 本次导入结果")
    print("  - import-plan.json   含**明文密钥**")
    print("  - cpa-config-snapshot.yaml  含**明文密钥**")
    print()
    print("注意：后两个文件是明文凭据，用完请删除，不要上传。")
    return rc


_EXIT_REQUESTED = False


def main():
    """Keep the interactive menu open after each action.

    Previously every menu action returned/exited the Python process, so users
    had to close and reopen the .cmd window for 16 -> 17 -> 18. The outer loop
    keeps the same process and terminal alive between steps.
    """
    global _EXIT_REQUESTED
    while True:
        _EXIT_REQUESTED = False
        try:
            code = _main_once()
        except KeyboardInterrupt:
            print("\n用户中断")
            return 130
        if _EXIT_REQUESTED or sys.stdin is None or not sys.stdin.isatty():
            return code
        print()
        try:
            input("按回车返回主菜单（Ctrl+C 退出）：")
        except EOFError:
            return code
        print()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n用户中断")
        sys.exit(130)
    except Exception as ex:
        # 网络类故障单独给人话提示：Traceback 对使用者没有价值，
        # 而「重试三次仍失败」这件事本身才是需要知道的信息。
        txt = str(ex)
        netish = any(k in txt for k in (
            "连接失败", "Remote end closed", "timed out", "TimeoutError",
            "Connection", "URLError", "RemoteDisconnected"))
        if netish:
            print("\n[网络错误] %s" % txt)
            print("  已自动重试 3 次仍未成功。常见原因：")
            print("   · 服务端或中间的 Cloudflare/nginx 偶发断连——稍后重跑即可")
            print("   · 目标地址不对：当前是 %s" % load_settings()["sub2api_base_url"])
            print("   · 本机网络/代理不通")
            print("  没有任何数据被修改。")
            sys.exit(1)
        print("\n[致命错误] %s" % ex)
        import traceback
        traceback.print_exc()
        sys.exit(1)
