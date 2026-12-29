# Codex v46 过滤器停启直连与接入保护（2026-12-30）

本地修复，尚未远程更新。未修改 VPS、账号、镜像或上游配置。当前运行版本为 `FILTER_VERSION=46` / `12.8.0`。

## 结论

这次“Codex 一直在工作、过滤器活跃为 0”不是过滤器偷懒，而是**Codex 进程绕过了过滤器**。根因有三层，必须一起修：

1. **自动停止也会恢复直连。** 过滤器原来的所有停止路径都会把 `~/.codex/config.toml` 的 `base_url` 恢复为 `https://api.chiangma.com/v1`，包括升级、守护进程停启和空闲重启。停启期间存在数秒到数分钟的直接地址窗口。
2. **Codex 不会热重载已经读取的 provider 地址。** 23:38:53 启动的 Codex 进程（PID 18712）在 23:39:41 首次发出模型请求，正好处于过滤器停启窗口，此后一直直连上游；即使 23:41:15 过滤器重新挂回 18181，这个进程也没有切回过滤器，直到它退出。
3. **项目没有任何校验或恢复机制。** 工具箱只在交互启动时比较过 config 和 Codex 启动时间，没有持久化“接入连续性”；观测台只统计进入 18181 的请求，所以直连流量在日志和界面上都不可见。

`sub2api plan not found` 是另一个独立问题（可选计划文件缺失），已在 v44 修复中消除；它不是本次绕过或启动失败的原因。

## 完整日志证据链

### 1. 23:38 升级窗口：Codex 进程在直连窗口首次发请求

| 时间（CST） | 日志/进程证据 |
|---|---|
| 23:38:29 | Codex 最后一次经过 `http://127.0.0.1:18181/v1/responses` 的模型请求 |
| 23:38:53 | 当前 Codex 进程 PID 18712 启动 |
| 23:38:59.616 | `filter.log`：`config-state restored`；随后 `stopping`。这条停止没有 v44 之后才有的 `source` / `ifIdle` 字段，是一次旧版本升级停启 |
| 23:39:29 | 旧过滤器 `stopped`（排空 30 秒） |
| 23:39:41 | Codex 首个模型请求走 `https://api.chiangma.com/v1/responses`，开始直连 |
| 23:41:15 | 新过滤器启动，`config-state filtering`、`config-attached`、`listening` |
| 23:38:59–00:18:49 | `filter.log` 出现 22 次停止、22 次启动；旧 watcher PID 15236 多轮发起启动；过滤器在 00:40 前一直不稳定 |
| 00:40:27–00:40:33 | v45 再次停启；`config-state restored` → `stopping(ifIdle=true)` → `stopped` → 6 秒后 `config-attached` / `listening` |
| 00:37:43 之后 | Codex 直连请求仍在继续；23:39 之后没有新的 18181 请求记录 |

- 过滤器停止窗口共 2 分 16 秒（23:38:59–23:41:15）。Codex 进程正好在这个窗口内启动并首次发请求，因此它直接读取到了直连地址。
- 当前 `filter.log` 中统计到的停启循环不是从 00:08 才开始：**从 23:38:59 到 00:18:49 共 22 次停止、22 次启动**（第一次启动 23:41:15，最后一次停止 00:18:41、随后 00:18:49 启动）。其中 23:43 之后的循环由旧 watcher/工具箱状态误判引起；00:15:23、00:17:08、00:18:49 的启动父 PID 已核对为旧 watcher 15236。
- 这次修复 v44 编码/误重启后，过滤器在 00:28:22 之后稳定；但已经启动的 Codex 进程仍直连。00:40:27 v45 升级再次暴露了同一类配置空档。
- 23:40–00:37 的 Codex 日志中，每 10 分钟有 45–67 条带 `/responses` 的直连请求记录；同段没有 18181 请求。截图 1 的 `Working 56m51s`（00:36:16 倒推至约 23:39）与首次直连时间吻合。
- 23:38:53 启动的旧 Codex 进程在 00:53 复查前已退出；现无 `codex.exe` 运行。本次未擅自结束或在运行中的 Codex 任务；如果它还活着，需要先保存任务再完全退出重开。

### 2. 为什么观测台显示 0

- 截图 2 是过滤器的“最近请求”表，不是 Windows 进程列表。“活跃 0”只表示过滤器内没有正在处理的请求；过滤器服务本身一直在运行。
- 直连请求完全不经过 18181，过滤器无法统计它们，因此截图 2 只能看到 23:38 以前的旧请求和 00:18 的本地探测请求。
- `config.toml` 即使后来回到了 18181，也不会改变已经读取并长期持有旧 provider 的 Codex 进程；需要重启 Codex 进程或让过滤器从启动起就不暴露直连地址。

## 修复内容

### 1. 自动/空闲停止不再恢复直连

修改 [filter.cjs](../tools/agentrouter-codex-filter/filter.cjs)、[proxy.cjs](../tools/agentrouter-codex-filter/proxy.cjs)、[config.cjs](../tools/agentrouter-codex-filter/config.cjs)：

- `stop --if-idle`（工具箱、watcher、待重载、升级脚本使用的受管停启路径）默认**保留** 18181 路由；返回 `restored:false`，并记录 `config-preserved` 与 `stopping(keepConfig=true)`。
- 只有普通 `stop`（菜单 14 / `smart-stop` / 显式命令行停止）恢复直连，返回 `restored:true`。
- 新增 `--keep-config`（非空闲也保留）与 `--restore-config`（空闲停止时显式恢复）；二者互斥。
- `SIGINT` / `SIGTERM` 等非显式退出也保留路由，避免升级器误杀/停启制造直连窗口；需要恢复直连时用普通 `stop` 或 `stop --restore-config`。
- `stop` 即使保留路由也会验证恢复记录所属的配置/端口/版本，不会把其他配置的备份静默留在原处。

### 2. 持久化配置接入连续性

- `routes.json` 新增 `attachedAt`，记录本轮“直连 → 过滤器地址”的接入起始时间；`keepConfig` 重启保留该时间，只有显式恢复/重新接入才重置。
- `filter.cjs status` 与 `/health` 新增 `configAttachedAt`，供工具箱判断 Codex 进程是否在本次接入之前启动。
- 兼容旧 `routes.json`：没有 `attachedAt` 时用备份文件 mtime 作为保守的接入起点；恢复后下一次接入写入新时间。

### 3. 运行中 Codex 绕过检测与可验证恢复

工具箱 [cpa-toolbox.ps1](../tools/launcher/cpa-toolbox.ps1) 新增：

- 菜单 **31：检查 Codex 是否经过过滤器（旧进程绕过检测，只读）**。
- 动作 `-Action codex-route-check`：正常 `0`，需要处理 `2`，便于脚本化验证。
- 检测逻辑：比较正在运行的 `codex.exe` 启动时间与过滤器 `configAttachedAt`；早于接入时间的进程会被标记为可能仍直连。另检查配置是否当前未指向 18181、过滤器是否运行、接入时间是否可读。
- 输出会明确给出 PID、启动时间、风险（防中断/自动压缩/学习/统计不生效）和处理步骤；恢复后再次运行，正常会输出“未发现启动期绕过”，并提示以新请求后的观测台/请求计数作为最终验证。
- 菜单 9、菜单 13 也会在需要时打印同样的警告，避免必须记住菜单 31。

### 4. 后台守护自动恢复

- `Start-SmartFilter` 成功后、开启开机自启后，会确保 watcher 存在；重复实例会在 `CPA-Injector-SmartFilter-Watchdog` 互斥量处立即退出。
- 计划任务 `smart-autostart-check` 在没有常驻 watcher 时完成一次检查并释放互斥量后，会自动重生 watcher；不再需要等到下次登录或手动开启。
- 这解决了 v45 停启后 watcher 消失、无人持续检查的问题。

### 5. 测试与版本

- `FILTER_VERSION` 46，`package.json` / `package-lock.json` 12.8.0。
- 过滤器回归 **323/323** 通过；工具箱 PowerShell 5.1 与 7.6 均通过：
  - 编码检查 9 项
  - 连续性与启动保护 29 项
  - 上下文守卫 PASS
  - Codex 接入检查与 watcher 保护 **20 项**
- 新增/更新的关键测试：
  - `filter.test.cjs`：空闲保留路由、显式恢复、`--keep-config`/`--restore-config` 解析、`attachedAt` 跨重启保留与重新接入重置。
  - `cpa-toolbox-route-check.test.ps1`：旧 Codex 进程检测、正常进程、配置未接入、无接入时间、过滤器和 Codex 状态组合、watcher 自动重生与防重复。

## 本次实际验证（2026-12-30 00:53–00:56 CST）

1. **从 v45 切到 v46**：当时无 Codex 进程运行；`smart-stop` → `smart-start` 完成，新过滤器 PID 16516、`filterVersion=46`，配置接入时间 `16:53:53Z`；watcher 自动恢复。
2. **v46 空闲停止实测**：
   - `node filter.cjs stop --if-idle` 返回 `{running:false, state:"stopped", restored:false}`；
   - 停止期间 `config.toml` 仍指向 `http://127.0.0.1:18181/v1`；
   - `filter.log` 顺序：`config-preserved` → `stopping(ifIdle=true, keepConfig=true)` → `stopped`；
   - `routes.json` 的 `attachedAt` 保持 `16:53:53Z`。
3. **v46 工具箱重启**：`smart-start` 用时约 9.3 秒，新 PID 12136，`filterVersion=46`、`state=filtering`；`configAttachedAt` 仍为 `16:53:53Z`，没有重置；`config.toml` 全程未回到直连。
4. **watcher 恢复**：测试停用时 watcher 停靠；重启后 `autostart-watch.pid` 更新为新 PID；`-Action codex-route-check` 能正常读取运行状态与接入时间。当前 watcher PID 5984。
5. **当前运行状态**：PID 12136，v46，`state=filtering`；00:56 复查时 `codex.exe` 尚未重新打开。01:00:17 的新 Codex 进程（PID 21328）启动后，01:04 菜单 31 已验证其启动晚于 00:53:53 接入时间；01:04 过滤器 `active=3`、`requests=34`，01:07:57 截图确认 `active=7`、最近请求 #68–#61 已进入过滤器。详见下文“后续实测”。
6. **未改动**：VPS、账号、镜像、上游配置；未发起收费模型响应探测。

## 后续实测：Codex 已重新接入过滤器（2026-12-30 01:00–01:08）

- 01:00:17 重新打开 Codex，新进程 PID 21328；晚于当前配置接入时间 00:53:53。
- 01:04 执行 `-Action codex-route-check`：过滤器运行中，检测到 Codex 进程启动于接入之后，未发现启动期绕过；随后 01:04 实测 `active=3`、`requests=34`。
- 01:07:57 观测台截图：版本 v46、活跃 7，最近请求 #68–#61 为进行中/成功，由过滤器处理。模型下方的“直连”是过滤器将非 AgentRouter 模型转发至 CPA 的路由，不是绕过过滤器。
- 本次新 Codex 流量已实际经过 18181；不再只是本地状态推断。截图与命令已并入 [故障自救手册 §13](故障自救手册-20261228.html#v42-v46-history) 与 [VPS 图文教程第五部分](VPS全链路部署与故障排查-20261209.html#part-5)。

## 现在怎么恢复与验证

- 当前没有 `codex.exe` 在运行，**直接重新打开 Codex** 即可；当前配置已挂回 `http://127.0.0.1:18181/v1`，新的 Codex 进程会读到过滤地址。
- 打开后运行菜单 31（或 `-Action codex-route-check`）：
  - 正常结果应显示过滤器运行中、接入时间 `2026-12-30 00:53:53`（或之后的连续接入时间）、Codex 进程启动于接入之后、未发现启动期绕过；
  - 发一次真实请求，确认菜单 9 / 观测台“最近请求”中出现新的 `gpt-6.3-astra` 行，生成期间“活跃”大于 0。
- 如果未来你看到一个早于接入时间启动的 Codex 进程（例如先菜单 14 停止再菜单 13 启动时 Codex 仍在运行）：
  1. 保存当前任务；
  2. **完全退出 Codex 桌面端（含托盘/后台的 `codex.exe`）**；
  3. 重新打开；
  4. 再次运行菜单 31 验证。
- 不要用“在同一个 Codex 进程里继续发消息”来期待它切回过滤器；它不会重新读取 provider 地址。
- 升级/维护过滤器时：使用工具箱受管停启或 `node filter.cjs stop --if-idle`（现在保留 18181）后再启动。不要用普通 `stop` 作为升级步骤；普通 `stop`/菜单 14 的语义仍是“停止并恢复直连”。如果必须在 Codex 运行时升级，优先等空闲；不要用强制结束进程制造配置空档。

## 可复核文件

- 过滤器核心：[filter.cjs](../tools/agentrouter-codex-filter/filter.cjs)、[config.cjs](../tools/agentrouter-codex-filter/config.cjs)、[proxy.cjs](../tools/agentrouter-codex-filter/proxy.cjs)
- 工具箱：[cpa-toolbox.ps1](../tools/launcher/cpa-toolbox.ps1)
- 测试：[filter.test.cjs](../tools/agentrouter-codex-filter/filter.test.cjs)、[cpa-toolbox-route-check.test.ps1](../tools/launcher/cpa-toolbox-route-check.test.ps1)
- 运行证据：`tools/agentrouter-codex-filter/.runtime/filter.log`、`routes.json`、`service.json`、`metrics.json`、`autostart-watch.pid`
- 本次改动前备份：`_work-backups\v46-route-continuity-20261230-0050`
- 相关历史报告：[v44 接入失败与中文乱码修复](Codex-v44-接入失败与中文乱码修复-20261230.md)
