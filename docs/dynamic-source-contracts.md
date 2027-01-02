# Dynamic source contracts

> 2026-12-28 更新 · 本地改动，尚未远程更新。原图直连，明确单图超限且无输出才允许回退。跨层去重需透传 x-cpa-image-retried，渠道识别需可信 x-cpa-route-id。运行版本按工具箱 9 核对。 [连续性、验收与回退](Codex连续性与图片按需回退-20261228.md)

Source-contract data is reviewed separately from deployment configuration. This release tree contains no production host names, credentials, or account files.

The CPA embedded-model catalogue parser follows channel getters only when each getter resolves to one field in staticModelsJSON. This supports getter-backed selectors such as GetGoogleUltraModels() while keeping unknown or ambiguous source shapes fail-closed. Parsed catalogue evidence describes the embedded models.json. Runtime-added defaults and account-specific model access are tracked separately.


## CI source revision agreement (2026-12-21)

The release resolver emits one CPA release commit, one Sub2API head commit, and one CPAMP head commit. The contract-check step now passes those exact commits to `verify_contract(current=True)` and fails if its report does not bind all three resolved revisions. This keeps the checked source set aligned with the CPA runtime binary and the CPAMP source pin embedded into the config-sync image. Normal release resolution remains dynamic and does not hardcode upstream tags.

Root `tutorial.html` is ignored by push and pull-request path filters with the other documentation-only files. A code change in the same push still runs the workflow. Tag pushes and scheduled/manual runs retain their existing triggers.

Regression tests cover the three-ref checker, stale-ref rejection, workflow wiring, and documentation-only path filtering. No remote workflow run, image publication, VPS update, or live-provider request was performed. Local changes have not been pushed or deployed.

## Live online contract check (2026-12-27)

The local `scripts/check_upstream_contract.py` completed an online check against the resolved CLIProxyAPI commit `41c5a700726273757b3b754fea054f6ebc31e68d`, Sub2API commit `efc24fdc0bc22376cb0c5652960c4637269155b9`, and CPAMP commit `f911170fc74c24216ad8bb68178b5e06ee551b17`. The report bound all three sources and verified 19 source records. These SHAs are a dated verification receipt only. The build resolver still selects the current CLIProxyAPI release and current Sub2API/CPAMP branch heads, then passes those resolved commits to the source-contract check. No GitHub Actions run, image publication, push, VPS change, or model request was performed.

## Online contract refresh (2026-12-27 19:40 UTC)

A later read-only GitHub check supersedes the 2026-12-27 snapshot above. CLIProxyAPI latest release resolved to v8.1.39 at 3fd0027da3ff6dd85e2f8d9e5d07a7c0e0908789. Sub2API main resolved to efc24fdc0bc22376cb0c5652960c4637269155b9. CPAMP main resolved to f911170fc74c24216ad8bb68178b5e06ee551b17. The repository's release resolver remains moving-reference based and passes the resolved commit IDs to contract validation. These hashes are evidence for this check only. No push, image build, deployment, or live-provider call was performed.

## 2026-12-28 补充验证（v36，本地尚未部署）

工具箱第 27 项可以单独配置普通 Responses 主动折叠窗口。输入 2 至 500 启用，输入 0 关闭但保留上次窗口值。该操作仅改 turnWindow，不改上下文守卫、模型、阈值或其他字段；严重 JSON 错误时拒绝写入，替换前检测文件是否并发变化，保留上一份配置。具体行为以工具箱脚本测试为准。

过滤器流失败诊断只记录 SSE 帧数、reasoning/text/tool/item 是否出现、是否已经转发、图片/工具是否存在、是否做过本地压缩以及是否原生 compact。字段为有限布尔值、计数或枚举，不记录正文、图像、模型别名、调用参数或账号信息。此信号用于区分图片重试风险和错误上下文，不能消除上游确定性业务拒绝。

Sub2API 在线源码解析器现在分别判定 x-cpa-route-id 与 x-cpa-image-retried。当前解析提交两者默认都不允许透传，Compose 检查器只读给出本地 Compose 环境显式项，不能推导 VPS 的最终配置。部署文件不要盲目添加全局 allowlist。若要跨层保证只重试一次，必须先在隔离部署验证可信标记能贯穿响应路径。Go 回环覆盖 SSE 与 413 的过滤行为。

本次构建 219/219、cpa2sub2api 128/128（含本机 CLIProxyAPI 回环及网关头检查）、PowerShell 5.1/7 工具箱测试 4/4、Go 响应头回环通过；Chrome 桌面和 Edge 移动模拟无 JS/横向溢出。它们不代表 VPS 已部署，也不证明真实供应商错误已解决。

## 2026-12-31 在线来源与待激活批次

本次在线核对记录为 router-for-me/CLIProxyAPI ca3da71e2d62、cpamp-hq/cpamp e4a1e061d536、Wei-Shaw/sub2api 0cc9f5da4aad。这些提交仅作此次核验凭据。下一次构建重新解析版本，契约检查和镜像构建共用解析结果。

### 仅修改配置时也要核对提交

在镜像内直接重建时，运行时从实际 CLIProxyAPI 二进制读取完整提交，只为此次生成指定同一来源。收到候选批次后还要核对配置绑定和来源，防止并发写入替换候选。自动接纳已生成批次时，用进程已核实的二进制身份核对提交或兼容的旧版本标签。缺失、冲突或不匹配时不替换当前批次。此时先查构建来源、config-sync 和运行时镜像，避免反复重启。

更新器当前以 `buildx imagetools inspect` 解析候选 digest，再用 `docker pull repo@digest` 拉取，**不移动官方 `latest` 标签**。预检使用隔离的 preflight 标签和状态目录；只有在排空、写入晋级事务后才把候选 ID 打到官方标签，失败或崩溃恢复时恢复旧镜像标签。切换时使用 `--pull never`。不要在等待核验期间另行执行全栈 `docker compose up -d`，否则可能绕过预检。配置继续引用 `latest`，回退依据是切换前保存的镜像 ID 和已核对的摘要。

详见[原会话断流、图片与镜像核验](原会话断流、图片与镜像核验-20261231.md)。

## 2027-01-01 在线源码解析与契约复核

本轮按发布工作流在线解析 CLIProxyAPI 最新 release `v8.1.44`，以及 CPAMP、Sub2API 的 `HEAD`。解析提交分别为 `7579374b5a6bc70ab6c6c7999efeb835c3417f41`、`bf2cc8ac2b4f37e705227e6bdf4dd3c106b75e44`、`73c6954c498473e98a166d2143d5653dae8458d3`。提交号仅用于本次核验追溯，不作为固定运行依赖。

使用同一组提交进行在线契约校验，报告绑定三项提交并核对 25 条源码记录。工作流先选 CLIProxyAPI 最新 release 和另外两个仓库的主分支，再把解析结果传入契约检查。

2026-12-31 的一次核验在 ref=latest 解析阶段遇到 GitHub API HTTP 403，当时构建失败关闭。2027-01-01 已补充官方 release 页面回退：只在 API 返回 403、429 或网络失败时读取 https://github.com/{owner}/{repo}/releases/latest，要求唯一 og:url 指向精确的 GitHub 仓库和有效 tag，再解析该 tag 的官方 commit。页面无效、歧义、跨仓库或 API 返回未覆盖的错误仍失败关闭；不从离线文件取代在线源码，也不猜测标签。没有发布 release 的原有 HEAD 路径保持不变。

修复后，tests.test_dynamic_source_contract 的 7 项通过。对 CPAMP ref=latest 的单独在线验证实际观察到：release API 403、官方 latest release 页面 200、commit API 403、Git smart refs 200；最终解析 v2.0.3 到 bf2cc8ac2b4f37e705227e6bdf4dd3c106b75e44。verify_contract(current=True) 在线解析并验证 25 条来源记录，绑定 CLIProxyAPI 96d7d7bb7bbfbd0501eb384e91cca9237ca26ac6、CPAMP bf2cc8ac2b4f37e705227e6bdf4dd3c106b75e44、Sub2API 73c6954c498473e98a166d2143d5653dae8458d3。这些提交号是本次验证回执，不是后续构建的固定依赖。相关修复已随提交 97f89e5 推送，CI run 53106302199 的测试矩阵（3.9/3.12/3.13）、build、filter、config-sync 全部成功；部署记录见下文。

## 2027-01-01 最新上游变更与 API 兼容

本轮重新读取 GitHub 远端 refs 后，上一节的 v8.1.44 记录已被 CLIProxyAPI v8.2.0 取代。当前核验的 CLIProxyAPI main/v8.2.0 为 96d7d7bb7bbfbd0501eb384e91cca9237ca26ac6，CPAMP main 为 bf2cc8ac2b4f37e705227e6bdf4dd3c106b75e44，Sub2API main 为 73c6954c498473e98a166d2143d5653dae8458d3。这些是本次追溯值。构建仍在线解析并验证最新 release/branch，不把它们固定为后续依赖。

CLIProxyAPI v8.2.0 的发布说明退役 core 内置 /v0/management 路由。同版管理 API 文档给出保留原始 YAML 的 /v8/management/config.yaml?raw=true。tool.py 的远程配置读取已改用该版本化路由。本地 config.yaml 仍优先，认证头、超时和返回内容处理不变。回归测试只模拟 HTTP 调用，没有访问真实服务器。

Sub2API v0.2.34 把渠道模型限制的错误响应从 503 改为 404 model_not_found。该 404 只能说明当前 Key/渠道/模型路由未通过，不能推断整个模型代际全局不存在。本项目现有生成规则按单模型短暂冷却并继续选择，未启用一次错误永久停用账号的 custom_error_codes。model_probe 结果同样按探测单元记录，不作为全局模型删除证据。

## 2027-01-01 发布、自动晋级与远端验收

本轮最终推送与部署（时间均为 UTC）：

| 项目 | 提交 | CI / 构建 | 远端结果 |
|---|---|---|---|
| cpa-injector | `ca3f618`（v61 兼容）、`e3c50f2`（异步日志测试同步） | core CI `53106082781` 成功 | ARM1/ARM2 filter 自动升级到 `filterVersion=61`、injector `e3c50f2…` |
| cpa2sub2api | `97f89e5`（v8.2 管理 API、发布就绪屏障、准入竞态修复、release 页回退） | run `53106302199` 的 Python 3.9/3.12/3.13 测试矩阵、build、filter、config-sync 全部成功 | ARM1 runtime/config-sync/updater 晋级到 `97f89e5`；filter 镜像与 cpa-injector 同步发布 |

### 镜像与源码绑定

- `swhesong/cpa2sub2api-filter:latest`：digest `sha256:a5cec2046bd7a9fc3027ee625fcdb1167a7ebae8541ecded54fbd94844f77812`（07:26:17 UTC 更新）；ARM1/ARM2 本地 managed image ID `sha256:c021094ea9f96eeeda93775331c3e23bc1e2227d68060f4a6f1dd8ba432f8556`。filter health 的 injector 为 `e3c50f2…`；三个 magpie 来源为 `ac6b028…`、`8e89f988…`、`efebc410…`；参考来源为 CLIProxyAPI `96d7d7bb…`、CPAMP `bf2cc8ac…`、Sub2API `73c6954c…`、headroom `2d0fb057…`、cc-haha `6ee5047d…`、agentrouter `bb256cc5…`，全部 `ok=true`。
- `swhesong/cpa2sub2api:latest`：digest `sha256:9b0f19ee45cea5f2fd729ccae76bd1c7c88d402d24e1a58dee4c6b44aedbc8a2`（07:33:23 UTC）；运行镜像 ID `sha256:ab76acc2…`，revision `97f89e5`。
- `swhesong/cpa2sub2api-config-sync:latest`：digest `sha256:6f7945f0bb1302647ee6818aac2128fde909456fe6e34d9bb9e38488dc1b3d26`（07:35:14 UTC）；运行镜像 ID `sha256:8bb2194a…`，revision `97f89e5`。
- `swhesong/cpa2sub2api-updater:latest`：digest `sha256:8dea569df6aaa972f5e59cc7e27d012fce13f03076db7abf4fe5128f51129357`（07:35:36 UTC）；运行镜像 ID `sha256:41bc90c0…`，revision `97f89e5`。

### ARM1 官方 runtime 自动晋级时间线

1. 07:35:18，updater 的小时检查发现 runtime/config-sync 候选均为 `97f89e5`，拉取并完成 config-sync 发布预检（296 个源账号中 193 个 active）。
2. 07:35:56，Watchtower 将 updater 容器更新为 revision `97f89e5`（新容器 07:36:06 启动）。旧 updater 的晋级尝试被中断。
3. 新 updater 07:36:07 起继续检测，但 07:36:43、07:39:57、07:45:48 均在晋级前置检查处安全中止并 120 秒重试。检查发现官方 `swhesong/cpa2sub2api:latest` 标签已指向新候选运行镜像（`ab76acc2…`），而运行中的 runtime 容器仍是旧镜像（`0b8c012f…`），因此 `current_pair_unchanged` 判定不成立。config.yaml 哈希始终为 `55689ed8…`，config-sync 标签仍指向旧运行镜像。旧 updater 容器日志已随 Watchtower 替换删除，缺少可直接证明标签移动者的记录；时间线与 Watchtower 07:35:56 的替换重叠。
4. 07:47:52，运维将官方 `latest` 标签恢复为运行中的旧 runtime 镜像 `0b8c012f…`（只改标签，不重启容器、不修改配置）。
5. 07:47:49 开始的下一轮 updater 自动检测在 07:48:14 排空活动请求，07:49:23 记录 `preflight passed; promoting candidate images`，07:49:35 新 runtime/config-sync 容器启动。
6. 07:49:58 config-sync 为 `waiting`，07:50:57 为 `syncing`，07:52:42 记录 `promoted latest successfully; release ready for 55689ed8…`。
7. 最终 runtime `/health`：`status=ready`、`binary_commit=expected_commit=consumer.commit=96d7d7bb…`、`consumer.version=v8.2.0`、`bound_routes=193`、`active_requests` 有线上流量。config-sync：`status=ready`、`targets_synced=true`、`auto_sync=true`、`sha=55689ed8…`、audit `total=296 / active=193 / inactive=103`。三个官方容器 revision 均 `97f89e5`、健康或运行、无待处理事务；`last-known-good` 记录新 runtime/config-sync 镜像与 candidate commit。

### 双臂 filter 自动升级

- 07:30:00/07:30:01，ARM1/ARM2 filter timer 检测到新镜像 `sha256:c021094e…`（injector `e3c50f2…`）。
- ARM1：07:30:10 Nginx 切到 8072，07:31:39 旧实例排空停止，07:31:44 恢复 8071，07:32:26 完成并清理旧镜像。
- ARM2：07:30:10 Nginx 切到 18085，07:30:20 旧实例停止，07:30:25 恢复 18084，07:30:35 完成。
- 最终两端健康、`filterVersion=61`、injector `e3c50f2…`、同 managed image；ARM1 Nginx `/etc/nginx/nginx.conf` 哈希 `68f152ea…`、ARM2 `/etc/nginx/conf/nginx.conf` 哈希 `828fb6fd…`，均与升级前一致；无候选容器残留；filter timer active/enabled。

### CPAMP 控制面

ARM1 的 CPAMP v2 容器在 07:55 UTC 的 `/health` 显示 `running_version=v2.0.3`、`active_slot=v2.0.3`、`base_image_version=v2.0.2`。这是 CPAMP 自身签名槽位更新后的状态，不是 cpa2sub2api updater 或镜像替换；cpa2sub2api 只负责自身 runtime/config-sync，构建时对 CPAMP 源码执行契约校验。CPAMP 的升级边界见[专题记录](CPAMP官方更新流程对照与就绪验收修复-20261231.md)。

## 2027-01-01 过滤器 v62/v63 容量错误重试与会话轮换

Codex 桌面端在 `6.3 Astra Persistent` 下报 `This model isn't available`，根因不是模型缺失：Sub2API 上游账号 4303 在 HTTP 200 SSE 内返回 `Request body buffering capacity is exhausted; retry later`，但错误码是 `model_not_found`；Sub2API 已写出错误，无法在该请求内换号，cpa-injector v61 又把 `model_not_found` 判为 `modelUnavailable` 终态。上游 PR Wei-Shaw/sub2api#9265 仍为 open，目标语义是 503 + `Retry-After: 1` + `service_unavailable_error` / `server_is_overloaded`。

本仓库的独立 filter 镜像继续动态解析 cpa-injector 最新 `main`，不固定 injector 提交。本次构建实际绑定：

| 对象 | 2027-01-01 最终回执 |
|---|---|
| cpa-injector 提交 | v62 `7326e57`（容量错误分类与 503 规范化，包 12.22.0）；v63 `1b0f04a`（容量重试前主动轮换会话键，包 12.23.0） |
| 测试 | 本地 `npm run check` 退出 0；定向 5/5；完整 451/451；在线隔离构建 manifest `updatedAt=2027-01-01T08:54:36.303Z` |
| core CI | v62 run `53114531387` 成功；v63 run `53115857149` 成功 |
| 本仓库 dispatch | `53116033843`：首次 attempt 仅 Python 3.9 的 `test_updater_recovery` 时间窗断言失败（3.12/3.13 通过），失败 job 官方重跑后通过，filter job 成功推送镜像，整体 run 在 attempt 2 成功 |
| filter 镜像 | `swhesong/cpa2sub2api-filter:latest` digest `sha256:31344e2b51d31c4ac281cd1fe35f166bde92ef407f6f042b48cb991eb821bd46`（Docker Hub `2027-01-01T09:04:08Z`） |
| 双臂自动升级 | ARM2 `2027-01-01T09:05:35Z`；ARM1 于 `09:05:14Z` 切换候选并在旧 v62 的长期请求 6840 完成后于 `09:12:21Z` 完成；两端 managed image ID `sha256:079244bc563c941c5227999e267bbd6736061aa62251032c460cb4ec7eed2520`、`filterVersion=63`、injector `1b0f04a9a8c55496cc321df41f459c7ed3af530b`、healthy |
| 双侧边界 | Nginx 哈希保持 ARM1 `68f152ead1fd9a092be6c4b3f5aaf40339ce67e3451e938bdb5628c8e599dd4c`、ARM2 `828fb6fd07802c7d9be6ca454b3a49b44b06a4da2f6f90146111163bd2896b1b`；filter timer active/enabled；无候选容器残留 |

v63 的变化属于响应层可用性恢复：仅在未交付、无输出、非绑定请求上，把旧/新容量错误形状归为可重试 `availability` 并清理隐藏且不可移植的加密历史后轮换上游会话键，让重试重新进入 Sub2API 多账号池；不修改 Sub2API 二进制、账号或调度，不修改 runtime/config-sync/CPAMP，不重建或重发布这些镜像。真正模型不存在、配额/账单、无效凭证仍为终态；过滤层不直接选号，若整个池不可用，预算耗尽后返回规范化 503。部署后未发起新的计费模型请求。

本次没有改变构建对 CLIProxyAPI、CPAMP、Sub2API 的在线解析和 25 条源码契约校验：v62/v63 两次构建均成功解析并校验当前来源；两个固定运行链路镜像仍为 2027-01-01 已部署的 revision `97f89e5`、CLIProxyAPI `v8.2.0` `96d7d7bb…`、CPAMP `v2.0.3` `bf2cc8ac…`、Sub2API `v0.2.34` `73c6954c…`，本次只重新发布 filter 镜像。完整主题记录见[Sub2API 缓冲容量耗尽误报模型不可用与 v63 会话轮换](Sub2API缓冲容量耗尽误报模型不可用与v63会话轮换-20270101.md)。

## 2027-01-01 自动更新故障、Pirten 1.17 与 v64

本轮在线核对的上游最新提交为：CLIProxyAPI release `v8.2.0`/main `96d7d7bb7bbfbd0501eb384e91cca9237ca26ac6`，CPAMP main `0af1e8f45c37ca6df780cf48c66f984f4052799f`（release `v2.0.4`），Sub2API main `73c6954c498473e98a166d2143d5653dae8458d3`（`v0.2.34`），以及 `magpie-pirten-turn-guard` `b5c3c67eef2533c437f95f45f35f70cfc64bb118`（`1.17.0`）。这些提交仅作 2027-01-01 的核验回执；构建仍在线解析最新 release/branch，并把它传给契约检查，不写死为运行依赖。

CLIProxyAPI v8.2.0 的 `config-version: 8` 嵌套 `api-keys.<provider>[].keys[]` 已是现行布局；旧布局仍兼容，凭证 priority 越大越优先。本仓库 `_plan_entries` 同时读取旧段名和 v8 分组，并继续要求同一 `(section, hostname)` 的 source priority 一致：Sub2API priority 越小越优先，而生成器按 section+host 站点排名投影，所以不同 priority 不能无损压成一个站点名次。该 fail-closed 由 2026-12-07 的 `22e335c` 引入，v63 未修改。当前 VPS 配置 `496c02dc…` 的 `api-keys.codex` 中 `sub.omniai.cc` 全为 960、`apixu.online` 全为 595，同段同主机冲突为 0；`openai-compatibility` 属于另一 section。config-sync 已 `ready`、`targets_synced=true`（319 total / 216 active），runtime 为 CLIProxyAPI `v8.2.0`、binary/expected/consumer 均为 `96d7d7bb…`、216 路由。

Pirten `1.17.0` 将 `contextLimitError` 从字面量改为由 `contextLimit.source + handoffAdvice.source` 构造的 `RegExp`，并提供 `250K`/`1M` 阈值与新的交接建议。该上游变化导致定时 run `53127356806`（head `32d6d78`，resolve 已绑定上面四个提交）的 injector job 连续四次报 `missing Pirten signal contextLimitError`，filter job 被跳过。cpa-injector `41ac9f36…`（v64）改为只静态提取阈值的解析（不执行下载正则），验证 250K/1M、1M 的 `1 M` 写法、输入上下文前缀和交接建议变体，并拒绝不支持的 2M；cpa-injector 全量 **452/452**，core CI `53147321727` 成功。cpa2sub2api dispatch `53147550107` 的 Python 3.9/3.12/3.13、injector、filter 全部成功，filter 标签摘要更新为 `sha256:461d9859687bdf4e39efa4cd8b3d1d4945d2e8d95a711eccd7751708bd45e8df`；filter `/health` 的来源引用显示 CLIProxyAPI `96d7d7bb…`、CPAMP `0af1e8f4…`、Sub2API `73c6954c…`、Pirten `b5c3c67…` 全部 `ok=true`。ARM2 于 14:00:36Z 完成 v64 切换与清理；ARM1 于 14:00:19Z 把新流量切到候选，旧 v63 容器仍等待长流由定时器清理。CPAMP 自身的签名槽位已运行 `v2.0.4`（`active_slot=v2.0.4`，base image `v2.0.2`），修复 CPA 8.2.0 的仪表盘/凭证下载 404。

自动更新链需区分“构建失败”和“runtime 晋级”。12:57Z updater preflight 因当时中间配置的 `codex-api-key / apixu.online` priority 不一致而拒绝候选，保留旧容器；当前 496c 已通过 preflight（13:57:39，216/319）。但 runtime/config-sync 的 `97f89e5→32d6d78` 晋级在 13:57:41–14:02:41、14:05:04–14:10:04 两次 300 秒排空超时，14:12:33 又进入第三次；drain 期间 runtime 按协议拒绝新请求并返回 503，ARM1 Nginx 按分钟统计在窗口内达到 35–38 次/分钟。为避免持续影响线上，14:13:31Z 手动停止 image-updater（exit 137），锁释放，runtime/config-sync 保持 healthy，运行中请求未被强断。候选 `32d6d78` 相对 `97f89e5` 经 `git diff --name-status` 只有 AGENTS/README/docs 差异；自动更新因此有意暂停，不能在未知长流状态直接重启。详细的 503 证据、时间线和后续蓝绿/空闲预检边界见[自动更新故障复盘、priority 准入、Pirten 1.17 与 filter v64](自动更新故障复盘与Pirten1.17-v64-20270101.md)。本轮未发起新的计费探针，未修改 Sub2API/CPAMP/Nginx 账号或路由。

## 2027-01-01 自动更新恢复与空闲窗口准入（c1a76b4）

上一节保留的是当时为阻断 503 风暴而临时停止 updater 的历史回执；该停止已于 15:02:16Z 解除，不能作为后续运行默认状态。cpa2sub2api 提交 `c1a76b4b62c3d919a606aa1ddc3ba6b2bff727db` 修改 `scripts/auto_update_official_cpa.sh` 与 updater 测试：正常晋级先调用 `wait_for_runtime_idle`，在不占用 `release-admission.lock` / `release-drain.lock` 的情况下观察 runtime `active_requests==0`；再用 `take_release_admission nowait` 做非阻塞原子准入。若活跃请求或并发操作已经先取得共享锁，updater 立即记录 deferral 并自动重试，不宣布 drain、不把新请求挡在 300 秒排空等待后。回滚仍调用缺省 `take_release_admission`，保留原来的有界排空；runtime 的共享锁协议、`official_cpa_runtime.py`、`config-sync/entrypoint.sh`、函数和注释本次均未改动。`CPA_CUTOVER_IDLE_WAIT` 可配置观察窗口，缺省沿用 `CUTOVER_DRAIN_TIMEOUT`（300 秒）。

本次没有把任何上游仓库固定为某个 commit/version：CI run `53154596715` 的 resolve job 在 2027-01-01T14:52:32Z 在线解析到 CLIProxyAPI `96d7d7bb…`（v8.2.0）、CPAMP `0af1e8f4…`（v2.0.4）、Sub2API `73c6954c…`（v0.2.34）、injector `cfeae510…`，并将结果传入构建与契约校验；这些是回执而非后续构建固定依赖。updater 继续按 `latest` 的不可变 digest 拉取；生产代码中未发现上游固定提交号。本次 CI 的 Python 3.9/3.12/3.13、injector、filter、build、config-sync 全部成功；本地定向 updater **42** 项、全量 **283** 项通过、**9** 项环境跳过。新镜像：runtime `sha256:591b454a…`、config-sync `sha256:72f793ec…`、updater `sha256:04614dc2…`、filter `sha256:07a8af4b…`。

15:02:16Z 使用修复后的 `swhesong/cpa2sub2api-updater:latest` 仅重建 updater（image ID `sha256:c173b220…`、revision `c1a76b4…`）；runtime/config-sync 容器未重建。updater 15:02:17Z 自动检查，15:02:24Z 发现候选 `97f89e5→c1a76b4`，15:02:40Z 预检通过（216/319），15:02:48Z 因 `active_requests>0` 进入 **不占锁**空闲观察；15:07:49Z 因 300 秒内始终有活跃请求而 deferral；15:09:49Z 再次自动检查，15:10:21Z 再观察，15:15:28Z 再次 deferral；15:17:29Z 第三次自动检查，15:17:56Z 再观察，15:23:01Z 第三次 deferral；15:25:01Z 第四次自动检查，15:25:42Z 再观察，15:30:45Z 第四次 deferral；15:33:12Z 进入第五次观察，15:33:51Z 观察到空闲但 `nowait` 准入遇到并发占用，记录 `release admission is busy; deferring promotion without announcing drain`，没有 announce drain；15:35:51Z 再检查，15:36:25Z 观察，15:41:28Z deferral。到 15:41:28Z runtime/config-sync 仍为 `97f89e5` 且 healthy，updater running；期间没有出现上一轮每 35–38 次/分钟的 503 连发（Nginx 按分钟仅有 1–2 个孤立 503，updater 日志无 drain/promote，不能归因于发布锁）。runtime 候选的真实晋级仍在等待空闲窗口，不能写成已晋级；updater 也没有再次停止。

同一轮构建后，host 级 filter blue-green updater 再次自动跟随：新 filter 摘要 `07a8af4b…` 在 14:57:09Z 发布，ARM1 15:00:14Z 切换 Nginx 到候选 `c66de712…`（injector `cfeae510…`），ARM2 15:00:37Z 完成切换与清理；新容器均 `filterVersion=64`、healthy。这证明 cpa-injector 推送 → CI → latest 镜像 → 双臂自动升级的链路仍在工作；runtime 的 idle-first 竞争行为不影响 filter 链路。实际容器切换仍存在最短持锁窗口内的原可重试 503；本次没有声称实现多实例蓝绿 runtime，完整边界见[自动更新恢复与空闲窗口晋级](自动更新恢复与空闲窗口晋级-20270101.md)。

## 2027-01-01 自动更新原子空闲准入（ff5cbd7）

上一节保留 `c1a76b4` 的首次恢复与随后观察到的竞态回执，作为历史证据。后续 `4dada21` 移除了抢锁前多余的 `config_sync_busy` Docker exec 探测；但现场多次出现健康读到空闲后在 `nowait` 抢锁时仍被并发请求/配置写入者抢先，因此最终提交 `ff5cbd7c48afb99c52e407624f9e10a3157e3558` 把正常晋级改为原子排他锁轮询：`take_release_admission()` 新增内部 `probe` 模式，锁定失败时返回专用状态 3，既不占锁、不写 drain、不调用身份检查也不输出 busy 日志；`wait_for_idle_admission()` 每 50ms 用 `probe` 尝试一次，取得排他锁后在锁内执行 `runtime_check idle`，不一致则关闭 fd 8、重置 `ADMISSION_HELD` 并重试；成功时排他锁保持到 `promote_candidate()` 完成原有复核、事务、tag、compose 与 readiness/回滚。`CUTOVER_IDLE_WAIT` 仍由 `CPA_CUTOVER_IDLE_WAIT` 配置，缺省 300 秒。

原始 `wait_for_runtime_idle()`、`nowait` 模式、缺省 `drain` 的有界排空、晋级锁内 `current_pair_unchanged`/`runtime_check idle`/`config_sync_busy`/SHA/事务/自动回滚与所有已有注释均保留；runtime/config-sync Python 与共享锁协议未改。本地定向 updater **44** 项、全量 **285** 项（**9** 项按环境跳过）通过，`bash -n` 与 `git diff --check` 通过；CI run `53165443950`（head `ff5cbd7`）所有 job 成功，16:30:17Z 完成。镜像回执：runtime `sha256:3764ce95…`、config-sync `sha256:64d01185…`、updater `sha256:19d6cda2…`、filter `sha256:5d124620…`（均为 16:28–16:30Z 发布的 Docker Hub latest digest）。该 run 的 resolve 于 16:23:45Z 在线解析到 CLIProxyAPI `96d7d7bb…`（v8.2.0）、CPAMP `0af1e8f4…`、Sub2API `3fee6b9a…`、injector `f4dd784…`；这些 hash 仅是回执，下一次构建仍动态解析最新 release/HEAD，生产代码没有固定上游版本。

最终 updater 于 16:31:44Z 以 revision `ff5cbd7…` 运行（image ID `sha256:c248834c…`），16:32:01Z 自动发现 `97f89e5→ff5cbd7`，16:32:20Z 预检 216/319 通过；16:32:21–16:37:21Z 和 16:39:49–16:44:49Z 两轮 300 秒原子空闲准入轮询均未获锁并延期，16:47:16Z 开始第三轮。截至 16:49:57Z runtime/config-sync 仍为 `97f89e5` running/healthy；updater 日志没有 `draining active work` 或 promote，未制造上一版长时排空 503 风暴。当前容量/负载下没有同时满足 runtime 与 config-sync 共享许可清空的空闲窗口，实际 rollout 仍未完成，不能把预检通过写成已晋级。同期 host filter 自动更新到 revision `ff5cbd7…`（ARM1，16:32:20Z，health healthy），证明动态构建→镜像→自动升级链路仍在工作。完整过程与边界见 [自动更新恢复与空闲窗口晋级](自动更新恢复与空闲窗口晋级-20270101.md)，以及唯一图文教程第 73 节。

## 2027-01-01 自动更新晋级门 tag 漂移修复（168f9c5）

上一节记录 `ff5cbd7` 的原子空闲准入。随后 `03b1237` 将默认无锁观察窗口延长至 1800 秒（仍可由 `CPA_CUTOVER_IDLE_WAIT` 覆盖）、轮询缩至 10ms 并记录探测计数诊断；`427b095`/`168f9c5` 修复晋级门前的官方 tag 漂移。现场证据：2027-01-01T17:11:12Z 与 17:19:59Z 旧版 updater 已取得空闲排他锁并通过准入前锁内 idle 检查，但随即因 `current_pair_unchanged` 失败记录 `current release, activity or configuration changed before promotion`。核对确认运行中 runtime 镜像是 `sha256:ab76acc2…`（digest `9b0f19ee…`），而本地 `swhesong/cpa2sub2api:latest` 指向候选镜像 `sha256:8feaf31e…`（digest `3764ce95…`），故运行容器未变时该检查也永不可能通过。这不是“runtime 一直不空闲”；旧版在获得空闲锁时短暂持锁触发每分钟约 4 个 503，没有长时 drain 风暴。

最终 `168f9c5` 新增 `restore_running_tag_drift()`：在已持空闲排他锁后先核对容器 ID、运行镜像 ID、配置 SHA 等于准入前快照；若官方 tag 已指向运行镜像则无操作，否则将运行镜像 ID 重新 tag 到两个官方引用并验证，任一状态变化或验证失败即返回 1；成功后才执行原有 `current_pair_unchanged`、`runtime_check idle`、`config_sync_busy`、事务、tag、compose、readiness 与回滚。修复不重建容器、不跳过检查，旧 `wait_for_runtime_idle`/`nowait`/默认有界排空及 `restore_refs` 原逻辑保留，runtime/config-sync 运行代码与锁协议未改。定向 updater **46** 项、全量 **287** 项（9 环境跳过）通过；CI run `53173940487`（head `168f9c5`）全部成功，17:40:11Z 完成；镜像 latest 回执：runtime `sha256:e9a3a884…`、config-sync `sha256:3be93ee0…`、updater `sha256:fbd8d7f8…`、filter `sha256:c049a70b…`。该 run 的 resolve 于 17:33:34Z 在线解析回执：CLIProxyAPI `96d7d7bb…`（v8.2.0）、CPAMP `0af1e8f4…`、Sub2API `3fee6b9a…`、injector `8c0c886…`；契约校验通过，仍为动态构建而非固定依赖。

最终 updater 于 17:40:40Z 重建运行（revision `168f9c5…`、image ID `sha256:9aa33233…`），17:40:46Z 发现候选 `97f89e5→168f9c5`，17:41:02Z 进入 `waiting up to 1800s for an idle release admission window without announcing drain`。第一轮 1800 秒窗口（17:41:02–18:11:02Z）以 94,723 次非阻塞探测全部 busy、0 次 released 超时结束，第二轮于 18:13:25Z 开始；截至 18:15:44Z 尚无 acquire。runtime/config-sync 仍为 `97f89e5` running/healthy；首轮观察时本地 runtime tag 指向候选 `sha256:ef6f740a…`，将于下一次成功取得空闲锁时由新修复修回。不能把 updater 恢复、tag 门禁根因修复或候选预检写成 runtime 已晋级；实际晋级仍需下一次真实空闲窗口。完整证据链与边界见 [自动更新恢复与空闲窗口晋级](自动更新恢复与空闲窗口晋级-20270101.md) 和唯一图文教程第 73 节。

## 2027-01-02 tag 命名空间、固定 SHA 与 source fidelity（dac9e9b）

2027-01-02 的未提交增量整合补强了发布来源解析：

- `latest` 解析出的 release tag 固定到 `refs/tags/<tag>`，避免同名 branch 被当成发布标签；Git smart 协议读取 annotated tag 时使用 peel 结果。
- 显式 40 位 SHA 必须与解析结果精确相等；零对象、`HEAD` 零对象或由 API 403/429 触发的固定 SHA 核验都通过精确 commit/tree 验证，不退回移动的 HEAD。
- `scripts/resolve_upstreams.py` 对 CPA latest release 使用 `refs/tags/<release_tag>`；CI run `53189771691`（head `dac9e9b`）解析与三版本 Python 测试、injector、build、filter、config-sync 全部成功（19:52:04Z）。
- cpa2sub2api 的正式 `--direct`/config-sync 路径是 source fidelity 投影，不调用旧 `model_selection.py`；它精确复制 cpa-injector 的 `models[]`，只执行 alias、source `excluded-models` 与 Sub2API `model_mapping` 转换。历史上的旧 `highest` 模式仍保留在显式兼容入口，不能当作第 10 节模型执行层。
- CI 当次上游回执：CLIProxyAPI `96d7d7bb…`（v8.2.0）、CPAMP `0af1e8f4…`（v2.0.4）、Sub2API `3fee6b9a…`（v0.2.34 之后的 main）、injector `2f2a99a…`；Docker Hub 主镜像 `sha256:9b202302…`、config-sync `sha256:1d4b7538…`、updater `sha256:79d0f84c…`、filter `sha256:f11921c3…`。这些是当次回执，生产解析仍随 GitHub HEAD/release 动态变化。
- 证据：[未提交正向增量整合与模型矩阵直通](未提交正向增量整合与模型矩阵直通-20270102.md) · [教程第 74 节](VPS全链路部署与故障排查-20261209.html#positive-delta-matrix-20270102)。

## 2027-01-02 权限范围分组 additive 闭环

- `build_sub2api_release.py` 的 `sync(..., scope_groups=True)` 默认保留 section 基础组，并为每个非 inactive、非空 `model_mapping` 建 additive exclusive 范围组：短名 `Scope-<基础短名>-<sha256(section+platform+canonical mapping)[:12]>`，完整组名加 `CPA-` 前缀，描述 `cpa2sub2api-scope:v1:<section>`。
- 有效账号目标绑定为基础组并集当前 scope 组；新账号一次提交两组。自动 scope 组由名称前缀、描述 marker、`is_exclusive=true` 识别；mapping 变化时只移除该账号同 section 的旧自动 scope 成员，保留基础组与 operator 分组，且不删除旧 scope 组对象。
- 同名目标组若状态非 active、平台不符、非 exclusive 或描述 marker 不符，预演给出 `scope_group_mismatch`/`not_active`/`platform_mismatch` 并阻止写入；建组后、绑定前重新分页读回，写入后与删除前继续做分组终检。
- 现有 API Key 不自动迁移：只读核对期间为 29 把 Key、28 把绑定基础组。新 scope 组可由管理员按需绑定；已有基础组访问不被拆走。单元覆盖见 `tests/test_group_readback.py::ScopedGroups`；全量 **323 项通过、9 项环境跳过**。
- 证据：[权限范围分组与跨项目闭环](权限范围分组与跨项目闭环-20270102.md) · [教程第 75 节](VPS全链路部署与故障排查-20261209.html#scope-groups-closure-20270102)。

## 2027-01-02 旧工作区修复与最新上游契约（60fd576）

- 旧 `feat/drain-intent` 工作区中确未进入 release 的 runtime 行为已合并：严格单图上限（Decimal、严格不等式减 1 字节）、支付/权限等 provider 拒绝优先、合计/按时间等范围歧义不重放、重复 key/NaN/空 error 对象的完成证据不被误学。旧 Ops 专用拒绝码加载器与 Ops 字段不进入 runtime，因为其没有生产链且不是 CLIProxyAPI 回应字段。
- CPA 最新源码：`staticModelsJSON` 泛型嵌入 `CodexPlans` 时同时读取 `sdk/cliproxy/modelcatalog/codex.go`，按 JSON 标签构建目录；前缀函数迁移到 `sdk/cliproxy/modelcatalog/publication/routes.go` 的 `ApplyModelPrefixes`；流式强制响应映射支持新增的 `time.Time{}` 参数包装后核对 rewriter/chunk/finish；V8 provider group fields 从 `IsAllowedV8GroupField` 动态导出并在验证/归一化中继承（key false/0 覆盖、null 继承上游语义）。
- Sub2API 最新非流式响应已经改为 options wrapper；解析器只接受单 return 转发、源内 helper/options 声明完整、options 字面量字段已声明、替换调用位于唯一 `originalModel != mappedModel` 条件且参数顺序正确；options 不得门控替换或提前返回。旧直接调用仍兼容。
- CPAMP 最新 YAML 写入经 `runV8WithFallback`/`v8FirstPut` 包装；传输契约核对两个分支端点、内容、`application/yaml` 及唯一读写对。编辑器支持最新“解析→错误检查→`doc.toString()`→返回变量”形状并兼容旧返回原文形状，未返回序列化结果时失败关闭。
- CPAMP 最新 `providers.ts` 改由参数对象 helper 和 `saveOpenAIProviders` 方法写 provider。解析器动态发现低层写函数，核对 section/family/serialize 解构、v0/v8 写调用链、唯一 section/serializer 绑定、包装 serializer 的纯删除、源内已知 helper 返回本地 payload；并修复注释撇号导致字符串屏蔽错位的问题。CPAMP 完整源过滤为配置相关源码闭包（143 个文件，约 3.4MB）；闭包无法证明时回退完整生产集。`openAIKeyEntries.ts` 为新增可选来源。
- CPAMP 管理回退：只读 `X-CPA-Version`，缺失/不可解析/<8.2 且 404/405 才回退 v0；显式 8.2+ 不回退；`X-Server-Version` 不算 CPA 版本；错误响应头有界保留、URL 凭据脱敏；基址只剥离精确 `/v8/management` 或 `/v0/management` 后缀。
- 完整 Git archive 实证三个 `derive` 均成功：Sub2API `native_openai_response_mapping.verified=True`；CPA `model_prefix.verified=True` 含动态 provider group fields；CPAMP YAML transport 为 `/config.yaml` + `application/yaml`，识别 7 个实际写 provider section、OpenAI 嵌套 key writer 和各 provider 的 model writers。`meta-api-key` 在当前上游只有读取，不虚构 save writer。
- CPAMP `validate_against_cpa` 仍返回 56 条 `possible_writer_issues` 警告：12 条布局别名差异、43 条 CPAMP 新版模型/嵌套 writer 字段不在 CPA legacy 派生路径、1 条 `test-model`；这些属于可选 UI 写入能力差异，沿用原设计的警告语义，不放宽 `validate_document`，也不影响三系统 `derive` 通过。旧 bundled CPAMP 契约对同一最新 CPA 本来即有 47 条同类警告，本轮的源码闭包/解析修复没有把警告伪装成已消失。
- 完整 cpa2 回归 **370 项通过、9 项环境跳过、0 失败**（189.275 秒）；代码提交 `60fd57665ee5dbedb8c16ba3746e347818bf9942`。
- 证据：[旧工作区修复与最新上游动态契约](旧工作区修复与最新上游动态契约-20270102.md) · [教程第 76 节](VPS全链路部署与故障排查-20261209.html#legacy-repair-contracts-20270102)。
- 最终发布回执（2027-01-02T06:03Z）：cpa2 push run `53246692760` 与 dispatch run `53250168135` 均全绿，`swhesong/cpa2sub2api-filter:latest` 索引 `sha256:b3a0b615…`（source.injector `584bbf8…`）；ARM1/ARM2 filter 均 v66 healthy，ARM1 runtime `ready`，runtime/config-sync 已由 updater 于 05:33:51Z 自动晋级到 `60fd576…` 且 healthy；updater 未停止、未固定。细节见主题与教程第 76 节。
