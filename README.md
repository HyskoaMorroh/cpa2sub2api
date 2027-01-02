# 模型处理规则（2026-12-10 现行唯一版本）

> 2027-01-02 · 旧工作区修复与最新上游契约：代码提交 `60fd57665ee5dbedb8c16ba3746e347818bf9942`，完整回归 **370 项通过、9 项环境跳过、0 失败**。从旧 `feat/drain-intent` 只抽取 release 真正缺失的严格单图上限、provider 拒绝优先、歧义完成证据（不合并无生产链的 Ops 专用策略字段/加载器及旧草稿）。以最新完整源码 archive 实际 `derive`：Sub2API 非流式 options wrapper、CPA 内嵌 `CodexPlans`/模型前缀新路径/流式包装/V8 provider group fields、CPAMP YAML `v8FirstPut` 包装/新版编辑器/新版 provider 写入关系三系统全部成功。CPAMP 管理回退严格按 `X-CPA-Version`（仅缺失/不可解析/&lt;8.2 才回退 v0，8.2+ 禁止回退，`X-Server-Version` 不作 CPA 版本），基址仅剥离精确 management 后缀。Ops 默认 `errors` 视图仍有意排除 business-limited/429/529；CPAMP 可选 writer 差异仍以警告呈现且不放宽文档校验。发布与 CI 回执：push CI run `53246692760` 全部 job 成功（更新 2027-01-02T04:20:47Z）；Docker Hub 主镜像 `sha256:c3dd26fe…`、config-sync `sha256:1d4d297c…`、updater `sha256:ebd279dc…` 的 revision 均为 `60fd576…`，主镜像与 config-sync 的 source labels 为 CPA/CPAMP/Sub2API `96d7d7bb…`/`0af1e8f4…`/`3fee6b9a…`。cpa-injector 最终 filter 提交 `584bbf8…` 的 core CI run `53249865050` 全绿并 dispatch；下游 cpa2 run `53250168135` 全绿（resolve、test 3.9/3.12/3.13、injector、filter；build/config-sync 按设计跳过），最终 filter 镜像 `sha256:b3a0b6155b9a1d3593af904af0031f45d5f58004f5997b2902f027fcf3cde460`、revision `60fd576…`、source.injector `584bbf8…`。截至 2027-01-02T06:03Z，ARM1/ARM2 filter 均 v66 healthy；ARM1 runtime/config-sync 已由 updater 于 05:33:51Z 自动晋级到 `60fd576…`（runtime `ready`，binary/expected/consumer `96d7d7bb…`），updater `60fd576…` 未停止、未固定。本次新增图 76-2（发布与自动晋级时间线），详见 [主题记录](docs/旧工作区修复与最新上游动态契约-20270102.md) · [教程第 76 节](docs/VPS全链路部署与故障排查-20261209.html#legacy-repair-contracts-20270102) · [动态源码兼容复核](docs/dynamic-source-contracts.md)。

> **固定规矩（2027-01-01 起）**：本项目任何修改（代码、测试、配置、脚本、规则、文档、版本、镜像、部署/回滚等）都必须同步更新唯一图文 HTML 教程 [VPS全链路部署与故障排查](docs/VPS全链路部署与故障排查-20261209.html)，并包含本次执行命令、关键证据和至少一张新增/更新图示；未更新教程视为文档同步未完成，不得宣称完成。详见规则文件 AGENTS.md 与同步记录 [图文教程同步与固定规矩](docs/图文教程同步与固定规矩-20270101.md)。

> 2027-01-02 · 权限范围分组 additive 闭环：保留 section 基础组作为现有 API Key 的兼容聚合视图，新增按 section+platform+canonical `model_mapping` 哈希命名的 exclusive scope 分组（`CPA-Scope-<短名>-<hash12>`，描述 marker `cpa2sub2api-scope:v1:<section>`）。有效非 inactive 账号同时绑定基础组和当前 scope 组；mapping 变化只移除该账号的同 section 自动 scope 成员，保留基础组、operator 自定义组和旧组对象本体。空 mapping/inactive 不建 scope；同名组 exclusive/描述/平台/状态不符或创建后读回失败均在账号写入前失败关闭。现有 29 把 Key（28 把已绑定基础组）不自动改绑；前端可通过 exclusive scope 组建立隔离的新 Key。测试由 317 增至 **323 项通过、9 项环境跳过**（`test_group_readback` 24 项）。404 自动回执与 V8 契约也已在 cpa-injector 形成闭环。发布回执见主题与教程第 75 节：代码提交 e8081a9（权限范围实现）与 d9d1e29（CI 发现并修正官方导入测试期望）；最终 CI run 53198374218 全部 job 成功，全量 323 项通过、9 项环境跳过。Docker Hub 主镜像 `0d26f408…`、config-sync `29d0936c…`、updater `fc020af5…`、filter `debb3b7f…` 已发布，主镜像 revision label=`d9d1e29`。截至 2027-01-01T22:08:30Z，第二个 1800 秒窗口于 22:06:36Z 结束：`idle admission observation ended after 80213 non-blocking probe(s): 80213 busy, 0 released after non-idle readback`，随后记录 `runtime remained active for 1800s; deferring promotion without interrupting new requests`。runtime/config-sync 仍为 `168f9c5` healthy，filter 已运行 revision `d9d1e29` 且 healthy；updater 保持运行并继续后续尝试，未停用、未固定版本、未执行 drain，线上晋级仍待下一次真实空闲窗口。详见主题与教程第 75 节。

> 2027-01-02 · 未提交正向增量整合、分组读回失败关闭与模型矩阵直通：从旧 feat/drain-intent 工作区抽取并整合到干净 release master 的正向修复包括分组归属读回/operator 绑定保护、CPA 原始配置 SHA-256/同源重定向、发布 tag 命名空间/固定 SHA、图片重放边界、updater 预检 --keep-forced-alias-plain 一致性，以及直通 source fidelity 回归。提交 `dac9e9b`、push CI `53189771691` 全部 job 成功（19:52:04Z），全量 **317 项通过、9 项环境跳过**；Docker Hub 主镜像 `9b202302…`、config-sync `1d4b7538…`、updater `79d0f84c…`、filter `f11921c3…` 已发布，filter 标签含 injector `2f2a99a`。旧分支不是基线、未整树覆盖；线上是否自动晋级仍看 VPS 空闲窗口，不把镜像推送当已运行。详见 [主题记录](docs/未提交正向增量整合与模型矩阵直通-20270102.md) · [教程第 74 节](docs/VPS全链路部署与故障排查-20261209.html#positive-delta-matrix-20270102)。

> 2027-01-01 · 自动更新恢复、原子准入与 tag 漂移修复（最终 `168f9c5`）：手动停止 image-updater 的临时止损已解除，updater 常驻并按 latest digest 自动跟随。最终修复版 17:40:40Z 运行（revision `168f9c5…`、image ID `sha256:9aa33233…`）：默认无锁观察窗口 1800 秒、10ms 非阻塞 `probe` 原子准入、探测计数诊断；并在晋级门前修复官方 tag 漂移——已查明 17:11/17:19 旧版成功拿到空闲排他锁却因本地 runtime tag 指向候选镜像而被 `current_pair_unchanged` 拒绝；新逻辑只在已持空闲排他锁且容器/运行镜像/配置 SHA 全部未变时把官方 tag 修回运行镜像，不重建容器、不跳过检查，异常变化仍失败关闭。旧 `wait_for_runtime_idle`/`nowait`、缺省有界排空回滚、事务/readiness/自动回滚及既有函数注释保留；runtime/config-sync 代码与锁协议未改。定向 46 项、全量 287 项（9 项环境跳过）通过；CI `53173940487`（head `168f9c5`）全绿。第一轮 1800 秒窗口（17:41:02–18:11:02Z）以 94,723 次非阻塞探测全部 busy、0 次 released 超时结束；第二轮从 18:13:25Z 开始，截至 18:15:44Z 尚未取得排他锁，runtime/config-sync 仍为 `97f89e5` running/healthy——updater 已恢复运行、tag 门禁根因已修，但 runtime 实际晋级仍待下一次真实空闲窗口，不能写成已晋级；未停用、未固定版本。上游 CI 本次在线解析回执 `96d7…/3fee…/0af1…/8c0c…`，无固定依赖。详见 [主题记录](docs/自动更新恢复与空闲窗口晋级-20270101.md) · [教程第 73 节](docs/VPS全链路部署与故障排查-20261209.html#idle-promotion-updater-20270101) · [动态源码兼容复核](docs/dynamic-source-contracts.md)。

> 2027-01-01 · 自动更新故障复盘与 v64（filter 已发布；runtime updater 有意暂停）：12:57Z 的 priority preflight 失败由中间配置触发生成器 2026-12-07（`22e335c`）既有 fail-closed，不是 v63；当前 496c 同段同主机 conflicts=0、config-sync ready/targets_synced、runtime v8.2.0 健康。Pirten 1.17.0 把 `contextLimitError` 改为动态 RegExp 并扩展 250K/1M，定时 run `53127356806` 的 injector 四次失败；cpa-injector 提交 `41ac9f36…`（v64、包 12.24.0）静态解析并通过 **452/452**，core CI `53147321727`、dispatch `53147550107`、filter 镜像摘要 `sha256:461d9859…` 均成功，ARM1/ARM2 自动切换，ARM2 完成、ARM1 新流量 v64 且旧容器等长流。**runtime/config-sync 晋级 32d6d78 未完成**：两次 300 秒排空超时，排空窗口拒绝新请求并使 ARM1 Nginx 出现 35–38 次/分钟 503；14:13:31Z 手动停止 image-updater 止损，锁释放、runtime/config-sync 仍为 `97f89e5` healthy。候选仅文档差异，恢复前需低峰/蓝绿方案，勿直接重启 updater。CPAMP 自身槽位已运行 v2.0.4（修 CPA 8.2 的 404），Sub2API 仍为 v0.2.34。详见 [主题记录](docs/自动更新故障复盘与Pirten1.17-v64-20270101.md) · [教程第 72 节](docs/VPS全链路部署与故障排查-20261209.html#auto-update-pirten-v64-20270101) · [动态源码兼容复核](docs/dynamic-source-contracts.md)。

> 2027-01-01 · Codex 安全缓冲等待提示与“降智”误判：截图中的 `Giving this request a little extra thought` 是 Codex 官方 transient safety buffering 等待提示，不是 cpa2sub2api/过滤器的错误，也不是自动降智。erchian 线程仍为 `gpt-6.3-astra` + `persistent`，无 `model/rerouted`、无 WARN/ERROR；ARM1 filter v63 对应窗口 43 个请求全部成功、0 错误/重试/会话轮换。只有手动点击 `Retry` 并确认才会更换为可能较弱的更快模型；超长线程约 432.5MB/累计约 11.35 亿 tokens 并触发 MidTurn auto-compact。本轮只更新诊断文档与教程，未修改代码、镜像或部署，未剥离安全缓冲信号，未发起计费请求。详见 [主题记录](docs/Codex安全缓冲等待提示与降智误判-20270101.md) · [教程第 71 节](docs/VPS全链路部署与故障排查-20261209.html#safety-buffering-20270101)。

> 2027-01-01 · Sub2API 缓冲容量耗尽误报模型不可用与 filter v63：本机 Codex `6.3 Astra Persistent` 的 `This model isn't available` 不是模型目录缺失，而是上游账号 4303 返回容量耗尽文本却带 `model_not_found` 错误码；Sub2API 已写出 HTTP 200 SSE 无法内部换号，过滤器 v61 又判为终态。cpa-injector v62（`7326e57`）改判可重试 `availability`，v63（`1b0f04a`，`FILTER_VERSION=63`、包 12.23.0）在容量重试前主动轮换上游会话键，避免粘性会话反复送回坏账号；真正模型不存在仍为终态。本地 451/451 与在线构建通过，core CI `53115857149` 成功；本仓库 dispatch `53116033843` 首次因 Python 3.9 时间窗断言失败，失败 job 官方重跑后通过，filter job 推送镜像 `sha256:31344e2b…`（2027-01-01T09:04:08Z）。ARM2 于 09:05:35Z 完成升级，ARM1 于 09:05:14Z 切换候选并在旧 v62 请求 6840 排空后于 09:12:21Z 完成；两端均 `filterVersion=63`、injector `1b0f04a…`、镜像 ID `sha256:079244bc…`、healthy，Nginx 原哈希保持、无候选残留。部署后未发起新的计费模型请求。详见 [主题记录](docs/Sub2API缓冲容量耗尽误报模型不可用与v63会话轮换-20270101.md) · [教程第 70 节](docs/VPS全链路部署与故障排查-20261209.html#capacity-rotation-v63-20270101) · [动态源码兼容复核](docs/dynamic-source-contracts.md)。

> 2027-01-01 · 上游兼容、自动更新与最终验收（已推送并部署）：cpa-injector `main` `e3c50f2`（`FILTER_VERSION=61`、包 12.21.0，含 `ca3f618` 的 Pirten 1.15 动态限额兼容）与 cpa2sub2api `97f89e5` 已推送。cpa2sub2api CI run `53106302199` 的 Python 3.9/3.12/3.13 测试矩阵、build、filter、config-sync 全部成功；在线契约绑定 CLIProxyAPI `v8.2.0` `96d7d7bb…`、CPAMP `v2.0.3` `bf2cc8ac…`、Sub2API `v0.2.34` `73c6954c…` 并核对 25 条源码记录。2027-01-01 07:49:35–07:52:42 UTC，ARM1 官方 updater 在真实流量下完成排空、切换与验收：runtime/config-sync/updater revision 均 `97f89e5`；runtime `/health` ready，binary/expected/consumer 均 `96d7d7bb…`、version `v8.2.0`、193 路由；config-sync ready、`targets_synced=true`、sha `55689ed8…`；CPAMP 控制面健康显示运行版本 `v2.0.3`（active_slot `v2.0.3`，base image `v2.0.2`）。两端 filter 于 07:30 UTC 自动升级到 `filterVersion=61`、injector `e3c50f2…`，managed image `sha256:c021094e…`，Nginx 原哈希保持、无候选残留。晋级前曾出现 runtime `latest` 标签指向候选而运行容器仍为旧镜像的状态，updater 安全拒绝重复晋级；07:47:52 将 `latest` 恢复为运行中旧镜像后，下一轮自动晋级成功。CLIProxyAPI v8.2.0 退役 core 内置 `/v0/management` 路由，`tool.py` 已改用 `/v8/management/config.yaml?raw=true`；GitHub API 403/429/网络失败时按官方 `/releases/latest` canonical 页面回退。Sub2API v0.2.34 的渠道级 404 仍只做单模型短暂冷却，不升级为账号永久停用。完整对照、边界与验收见 [最终功能差异审计与验收](docs/最终功能差异审计与验收-20270101.md) 与 [动态源码兼容复核](docs/dynamic-source-contracts.md)；本次执行命令、4 张图示与恢复时间线见 [图文教程第 69 节](docs/VPS全链路部署与故障排查-20261209.html#session-commands-20270101)。

> 2026-12-31 · 观测台用户级登录与按用户数据隔离（final filter）：cpa-injector `main` `64dd826`（含主体 `9527331`、表单同源兼容 `bf34159`、退出竞态修复 `64dd826`）已推送；core CI `52919613063`、cpa2sub2api `52919792214` 均成功；`swhesong/cpa2sub2api-filter:latest` 摘要 `sha256:1f91ad452d0c1fabdcab80345357f10db6be2030ed0e75434ae3a356f60c08b5`（image ID `sha256:3e95ab6c…`；injector `64dd826`、CPA `ca3da71e`、CPAMP `c4688187`、Sub2API `73c6954c`）。ARM1/ARM2 已运行同一最终镜像并 healthy：`/__remote_filter__/ui` 改为 **Sub2API 邮箱或用户名 + 密码** 登录（原生表单可保存密码、TOTP 第二步、服务端会话 Cookie）；普通用户只看到自己名下 API Key 的请求，管理员可选“仅自己/全部”并在“全部”最近请求看到调用者（用户名/邮箱 + Key 名称）。`aci.chiangma.com` 免密自动认证已撤销并统一要求登录；两站 Nginx 不再注入 Authorization。`REMOTE_FILTER_SUB2API_ADMIN_KEY` 仅由服务端读取用户/Key 归属，原始 Key 只在内存做 SHA-256、不落盘不下发；上线前历史请求只留在管理员“全部”并标为未归属，不计入个人视图。配置与验收详见 [动态引用 cpa-injector 与独立 filter 镜像](docs/动态引用cpa-injector与独立filter镜像-20261231.md) §10 与 cpa-injector `CORE_README.md` Remote observatory 一节。

> 2026-12-31 · 远程观测台与 ARM2 等价上线（filter 最终镜像）：cpa-injector `main` `9e9b8c2`（含 `2738e79`）已推送，core CI `52898436132`、cpa2sub2api run `52898676224` 均成功；`swhesong/cpa2sub2api-filter:latest` 摘要 `sha256:687ea4b5b31ebeb634414eed360f86ad0f6e8aa54f8bc9da497f229f228a2f70`（injector `9e9b8c2`、CPA `ca3da71e`、CPAMP `e4a1e061`、Sub2API `d3dc15d7`）。ARM1/ARM2 运行同一镜像（image ID `sha256:33821b87…`）；ARM1 已重建，ARM2 新增独立 `/opt/cpa-remote-filter`（127.0.0.1:18084）与 `/v1/responses` Nginx 入口，并为 ARM2 Sub2API 补齐证据头透传。两站新增只读实时观测台 `/__remote_filter__/ui`（`REMOTE_FILTER_DASHBOARD_TOKEN` + HttpOnly 会话；仅 UI 经 Nginx，health/metrics 公网 404；两站公网 UI 200、登录/snapshot/双帧 SSE、非法 Key 401 均已验收）。HTTP 输入边界、SSE 背压/并发、浏览器侧过期/吊销边界与真实学习口径见 [动态引用 cpa-injector 与独立 filter 镜像](docs/动态引用cpa-injector与独立filter镜像-20261231.md) §9 与 cpa-injector `CORE_README.md`。本机 live 仍 v46/PID 12136、pending reload 排队，未强停。

> 2026-12-31 · 过滤器 v48 / 远程镜像二次上线：cpa-injector `main` `32591dc` 已推送，core CI `52892946223`、cpa2sub2api dispatch `52893131471` 均成功；`swhesong/cpa2sub2api-filter:latest` 摘要 `sha256:a8e34b68fba4a9a4fe83847346d041d12728bdf267d81ad79e2cd2b44683183c`（injector `32591dc`、CPA `ca3da71e`、CPAMP `e4a1e061`、Sub2API `d3dc15d7`）。ARM1 filter 已重建，health `filterVersion=48`、健康、公网无效 Key 401。v48 新增：原生压缩被拒后的本地摘录回退、近 250K/硬轮次安全折叠、脱敏 400 限额裁剪、显式/观测器缺模型能力重放、`auth_unavailable` 重试、嵌套密文清理、缓冲下客户端工具参数重试、输出前最大流时长单次重试、窗口容量可配置与观测台计数。已交付输出/绑定/状态型请求/顶层密文/本地摘要质量等边界见 [动态引用 cpa-injector 与独立 filter 镜像](docs/动态引用cpa-injector与独立filter镜像-20261231.md) §8 与 cpa-injector `CORE_README.md`。本机 live 仍持续有 4–5 个活动请求，已排队空闲重载，未强停。

> 2026-12-31 · 远程 Responses 过滤器与 cpa-injector 动态引用（filter 镜像已发布并上线 ARM1）：新增独立 `cpa2sub2api-filter`（Node 24 + Python/Pillow），CI 每次从公开仓库 `HyskoaMorroh/cpa-injector` 解析最新 `main`，执行 `npm ci`/`npm run build`/`npm test` 后构建；镜像记录 injector 与 CPA/CPAMP/Sub2API 三个上游提交。cpa-injector 推送会通过 `repository_dispatch(injector-updated)` 只重建 filter。Nginx 的 `/v1/responses`、`/v1/responses/compact` 走 filter（WS 与 OPTIONS 直连 Sub2API；filter 不可用时回落 backup）。远程 filter 在 Sub2API 前承担上下文守卫、原生压缩信号、安全历史压缩、turn-window、有限重试/保活、usage 信号与限额学习，Sub2API 继续负责鉴权、选号、计费与首字前 failover。Sub2API 现透传 `x-cpa-route-id`/`x-cpa-image-retried`/`x-should-retry`，Nginx 只对客户端隐藏这些证据头，`/r/` 内部链路保留。实测公网正常请求 200、证据头对客户端隐藏、context guard 命中、渠道证据学习生效、Sub2API 重启期间 filter 重试后恢复；filter 容器内端口为 18080，默认 profile 恢复 `vmqfox,official-cpa`。详见 [动态引用 cpa-injector 与独立 filter 镜像](docs/动态引用cpa-injector与独立filter镜像-20261231.md)。

> 2026-12-31 · [原会话断流、图片与镜像核验](docs/原会话断流、图片与镜像核验-20261231.md)。本地改动，尚未远程更新。原会话排障先核对同一请求的失败阶段、是否已输出和重试预算。输入压缩不扩大单次输出预算。图片默认直连，仅确认单图字节硬上限、实际超限且可安全重发时，才压缩超限内嵌图并重试一次。更新器先核对两幅候选镜像，预检后再次检查输入是否变化。 直接重建按当前镜像二进制绑定来源，激活前复核批次提交。

> 2026-12-31 · 自动更新失效与最高容错修复（新镜像已发布；后续 `.env`/compose/`nginx.conf` 已上传，见上方远程过滤器记录）：`config-sync`/`image-updater` 被旧 profile 排除后停止，旧更新器又跳过同 revision 重建，runtime 停在 `d7cf8b6`；手动直连 rebuild 未 pin 又生成 `ca3da71e` 契约，先后出现 `source_binding_mismatch` 与 `binary_commit_mismatch` 两次 503。四文件现已更新（`COMPOSE_PROFILES=vmqfox,official-cpa`、`ALLOW_SAME_REVISION_REBUILD=1`、runtime/config-sync `pull_policy: missing`、one-shot 独立 profile、epay 网络、NextChat 修复），新镜像含直连 pin、更新器候选成对/隔离预检/事务/自愈/回滚；`epay-app`/`epay-web`/`chatgpt-next-web` 已由你重建 healthy。新镜像由 CI 从 `master` `3b03c07` 发布（运行 52855907255，全部成功）；上传配置后一次 `docker compose up -d`，之后由 updater 自动拉取，不需要手动 pull。详见 [自动更新失效与最高容错修复](docs/自动更新失效与最高容错修复-20261231.md) · [图文教程](docs/VPS全链路部署与故障排查-20261209.html#vps-incident-20261231)。

> 2026-12-31 · 配置重复与账号缺失已修复（本地，未部署）：生成器已修正同段同 Key 跨主机防重与 Gemini `models/` 前缀准入；两份 `config.yaml` 已清理旧 `api.pirten.com` 重复并迁移到 `free.pirten.com`，`token.cdn01.us` 三把按实际改为 `claude`，free 的 Gemini 已归位。最终 codex 122 / gemini 31 / claude 68 / openai 17（共 238 条），同段跨主机重复 0；定向回归 348 项及全量 2172 项（45 skip）均通过。未上传 VPS，未修改 CPAMP/Sub2API。详见 [修复报告](docs/配置生成重复与账号缺失修复-20261231.md) · [只读分析快照](docs/配置生成重复与账号缺失分析-20261231.md)。

> 2026-12-29 · 上游流中断语义修复：上游 HTTP 200 在 JSON/SSE 输出中途断开时，runtime 现在显式关闭已提交的下游 transport，客户端观察到不完整传输并可由上层有限重试；正常 EOF、图片直连和既有函数/变量保持不变。详见 [上游流中断误判修复](docs/Codex-上游流中断误判修复-20261229.md)。
> 2026-12-29 · 在线上游与重大 BUG 复核见 [在线上游与重大 BUG 复核](docs/Codex-20261229-在线上游与重大BUG复核.md)，记录在线提交绑定、图片限制边界和全量回归结果。

> 2026-12-30 · 过滤器 v46（历史记录，12.8.0）· 停启直连修复：空闲/自动停止（`--if-idle`）不再恢复直连，只有显式停止才恢复；新增接入时间与 Codex 旧进程绕过检测（菜单 31 / `codex-route-check`），watcher 可自动恢复；v44 的 UTF-8 乱码、误重启与 import-plan 警告修复继续保留。详见 [v46 过滤器停启直连与 Codex 接入保护](docs/Codex-v46-过滤器停启直连与Codex接入保护-20261230.md)。VPS 配置和镜像仍按安全规则未动。

> 2026-12-30 · Python 回归入口修复：新增 `tests/__init__.py`，并将两个跨测试模块引用改为包内导入，同时保留直接运行测试文件的兼容回退。现在 `python -B -m unittest discover -s tests -t . -q` 实测 **163 项通过、6 项按环境跳过、0 失败**。

> 2026-12-30 · 恢复直连与图文整合：要直连请用菜单 **14**（或 `-Action smart-stop` / 普通 `node filter.cjs stop`）；v46 的 `stop --if-idle` 默认保留 18181，不能当作直连开关。此前沟通背景、v41–v46 版本、命令、现场/修复后截图与整本《故障自救手册》已并入 [VPS 图文教程第五部分](docs/VPS全链路部署与故障排查-20261209.html#part-5) 和 [故障自救手册 §13](docs/故障自救手册-20261228.html#v42-v46-history)。

> 2026-12-30 · 过滤器 v44（历史阶段）· 工具箱接入修复：中文控制台 GBK 解码 Node UTF-8 导致 status JSON 不可读，菜单 13 曾反复停启并报“无法确认新实例已接管”，菜单 29/30 乱码；已统一 UTF-8 读取并增加端口连通保护，旧 watcher 循环已消除，缺失的可选 import-plan 不再告警。详见 [v44 接入失败与中文乱码修复](docs/Codex-v44-接入失败与中文乱码修复-20261230.md)。

> 2026-12-29 · 过滤器 v43（v44 前序）：v42 实时学习器已于 12:14 随 v43 安全重载上线，`filterVersion=43`、`observer.status=ready`；v43 另纳入原会话断流与压缩保护、Pirten 历史脱敏适配、在线重试策略契约。详见 [Codex-v43 原会话断流与压缩保护](docs/Codex-v43-原会话断流与压缩保护-20261229.md)。VPS 配置和镜像仍按安全规则未动。

> 2026-12-29 · 过滤器 v42：新增实时学习器，从本机 Codex/CC Switch 日志与只读 Sub2API 错误详情学习渠道能力/模型限额，并修复 4342（api.pirten.com）“本站只收文本”通用 400 不被重试的问题；原生压缩 400 重试保留。**配置侧发现漂移：** Sub2API 已有 `api.pirten.com` 三个账号，但本地 `cpa-injector/config.yaml` 与 `accounts.txt` 均无该站点；本机观测台只告警，不自动改配置/账号，未上传或重启 VPS。完整证据与上线前置条件见 [Codex 错误全量排查与 v42 实时渠道学习](docs/Codex错误全量排查与v42实时渠道学习-20261229.md)。

> [2026-12-28 逐站核对与双站候选](docs/网页并集与双站候选验收-20261228.md) · [一次性服务与并发](docs/一次性双站生成与并发一致性-20261228.md)。网页验收未通过，仅供本地复核。

> cpa2sub2api 在响应已含输出、工具项或明确认证不可用时阻止 Persistent 参数回退和图片重发。过滤器 v39–v47 历史上在收到 auth_unavailable 时停止本层重发；v48 起将池级 `auth_unavailable` 归为 availability 并在预算内重试（真实 401/403 认证拒绝仍终止）。HTTP 400 只有通用 upstream_error 或参数拒绝时保留错误。HTTP 200 返回 HTML 时，符合条件的请求最多重试一次，仍收到 HTML 则返回 upstream_html_response。流式 internal_server_error 仅在未交付、无状态绑定、无工具执行迹象且无业务拒绝时尝试一次恢复。已观察到服务端搜索等操作后提前断流不重放。

> 本地改动，尚未远程更新。过滤器 v38 仅对空正文且有有效等待时间的 HTTP 429 新增有限退避。输入项折叠前检查整条工具链，缺失、重号、类型不匹配或包含附件时保留原请求。两端图片回退都识别单个输出项。已出现工具项时不因图片或输入项超限重新发送。运行版本以工具箱 9 为准。


> 本地改动，尚未远程更新。v37 在 HTTP 400 仅含通用 upstream_error 时原样返回。有明确断流证据时保留有限重试。工具箱第 25 项分别统计请求预算、上游回报差异和输出用量，按回报优先、请求次之比较。未知预算不推断。

> 2026-12-28 更新 · 本地改动，尚未远程更新。原图直连，明确单图超限且无输出才允许回退。跨层去重需透传 x-cpa-image-retried，渠道识别需可信 x-cpa-route-id。运行版本按工具箱 9 核对。 [连续性、验收与回退](docs/Codex连续性与图片按需回退-20261228.md)。v36 增量包括可选的 turnWindow 窗口规划、流开场预算关联、退避策略恢复与图片重发保护，详细开关见链接。

> 本文件取代此前所有模型规则说明。旧文件中的“只保留文本模型”“排除 image/embedding”“flash 整类删除”“无证据回退全量目录”等说法全部作废。


本地改动，尚未远程更新。见 [2026-12-26 逐站模型与双站路由核查](docs/逐站模型与双站路由核查-20261226.md)。离线转换 288 条路由，248 条启用。全站采集和双站调用尚未验收。

Codex 的 response.incomplete / reason=max_output_tokens 诊断入口见 [2026-12-26 记录](docs/Codex-max_output_tokens-incomplete与过滤器阈值-20261226.md)。历史五条失败仍无法区分输出预算与上下文边界。2026-12-26 本地 unittest 在动态上游契约和已编译 CPA adapter 下通过 102 项，跳过 6 项可选依赖测试。cpa-injector v28 为未部署源码；21:26 UTC 本机过滤器仍是 v24 且有活动请求，故新观测尚未验证在线效果。

## 0. 修改配置文件后执行什么（先看这张图）

![改了什么文件→执行什么命令](docs/images/config-change-matrix.png)

先判断改的是哪一类文件，不要因为改了配置就习惯性 `pull` / `force-recreate` 全部服务。

| 修改内容 | 必须执行 | 不要执行 | 完成标志 |
|---|---|---|---|
| 只改 `config.yaml`（账号/站点/模型） | 上传 `config.yaml`，等 config-sync 自动同步 | 不要 `pull`，不要重建 runtime | 日志出现 `release ready` |
| 只改 `.env` 的代理/runtime 参数 | `docker compose --profile official-cpa up -d --force-recreate official-cpa-runtime` | 不要重建全部服务 | runtime `status: ready` |
| 只改 `.env` 的 Sub2API 参数 | `docker compose --profile official-cpa up -d --force-recreate cpa2sub2api-config-sync` | 不要重建 runtime | config-sync `ready` |
| 改 `docker-compose.yml` | `docker compose config --quiet` 后 `docker compose --profile official-cpa up -d` | 不要全量 `down` | `docker compose ps` 正常 |
| 改 `nginx.conf` | `nginx -t` 后 `nginx -s reload` | 不要重启整个 Docker | `nginx -t` 通过 |
| 改代码/镜像 | `docker compose pull` 后重建 runtime（必要时 config-sync） | 不要只 upload 源码就以为生效 | runtime health `ready` |
| CPAMP 页面改 Provider/模型 | 页面 Save | 不执行 VPS 命令 | 页面保存成功 |

### 改完后的验证

按修改类型逐项验证：见 [HTML 教程第 18.8 节](docs/VPS全链路部署与故障排查-20261209.html#verify-after-change)。

### 只改 config.yaml 的最短流程

Windows 本地：

```powershell
cd C:\Users\devin\Desktop\cpa-injector
scp config.yaml root@129.146.27.128:/opt/deploy/config.yaml
```

VPS：

```bash
cd /opt/deploy
cp config.yaml config.yaml.bak-$(date +%Y%m%d-%H%M%S)
docker compose --profile official-cpa logs -f cpa2sub2api-config-sync
```

看到：

```text
stable config detected
release ready
```

即可。**只改 config.yaml 时不要 pull，也不要 force-recreate runtime。**

### 改 .env 的两种情况

代理/runtime 参数：

```bash
cd /opt/deploy
docker compose --profile official-cpa up -d --force-recreate official-cpa-runtime
```

Sub2API 参数：

```bash
cd /opt/deploy
docker compose --profile official-cpa up -d --force-recreate cpa2sub2api-config-sync
```

### 改 compose / nginx

```bash
cd /opt/deploy
docker compose config --quiet
docker compose --profile official-cpa up -d

docker compose exec -T nginx nginx -t
docker compose exec -T nginx nginx -s reload
```

### 详细文档

- [配置同步命令](配置同步命令.md)
- [图文教程](docs/VPS全链路部署与故障排查-20261209.html)


## 0.1 镜像已经修了什么，VPS 只需要做什么

![镜像修复 vs VPS 配置](docs/images/image-vs-vps.png)

先分清两件事：

| 已经在镜像里 | 只能在 VPS 配一次 |
|---|---|
| 通用 `GET .../models` 模型列表 | `docker-compose.yml` 的 `127.0.0.1:8381:8381` |
| Gemini `/v1beta/models` 兼容 | `/etc/nginx/nginx.conf` 的 `/r/ → 8381` |
| Mihomo 多订阅、代理注入、防抖 | `.env` 的订阅/镜像/代理参数 |
| config-sync 动态 CPAMP 契约 | `config.yaml` 的账号、站点、模型 |

### 现在不需要重复执行修复命令

如果已经验证过：

```bash
docker compose port official-cpa-runtime 8381
# 127.0.0.1:8381
```

```bash
curl -sS -o /dev/null -w '%{http_code}\n' \
  http://127.0.0.1:8381/health
# 200
```

并且公网 active route 返回 200，就不要再 pull/recreate。

### 一次性部署四步（仅新机器）

![VPS 最少操作](docs/images/minimal-vps-steps.png)

```bash
cd /opt/deploy
docker compose pull official-cpa-runtime cpa2sub2api-config-sync

# 确认 docker-compose.yml 有：
#   ports:
#     - "127.0.0.1:8381:8381"

# 确认 /etc/nginx/nginx.conf 的 /r/：
#   proxy_pass http://127.0.0.1:8381;
#   不写 allow/deny，不覆盖 real_ip_header

docker compose --profile official-cpa up -d --force-recreate \
  official-cpa-runtime cpa2sub2api-config-sync

curl -sS -o /dev/null -w '%{http_code}\n' \
  http://127.0.0.1:8381/health
# 200
```

### 日常只上传 config.yaml

```bash
scp config.yaml root@129.146.27.128:/opt/deploy/config.yaml
cd /opt/deploy
docker compose --profile official-cpa logs -f cpa2sub2api-config-sync
# 看到 release ready 即可
```

只改 `config.yaml` 时不要 pull，也不要重建 runtime。只有镜像更新才执行 `docker compose pull`。

详细：[最小 VPS 操作](配置同步命令.md)、[图文教程第 19 章](docs/VPS全链路部署与故障排查-20261209.html#image-vs-vps)。


## 0.2 动态契约与自动更新（当前实现）

![自动更新器：预检通过才切换](docs/images/auto-update-preflight.png)

主链路每次构建读取最新公开源码，但不是无脑放行：

ref=latest 先查询 GitHub Releases API。遇到 API 403、429 或网络失败时，构建会读取该仓库的官方 /releases/latest 页面，校验唯一 canonical release URL 的 GitHub 域名、仓库路径和 tag，再解析对应 Git commit。页面缺失、歧义或指向别的仓库时仍失败关闭，不改用本地离线源码或猜测 ref。

```text
CLIProxyAPI / Sub2API / CPAMP / Codex / Claude Code
→ 语义解析
→ legacy 或 V8 双布局
→ 字段能证明才写入
→ 不能证明时停止，保留旧 release
```

已兼容：

```text
expandV8Groups  / ExpandV8Groups
groupLegacyKeys / GroupLegacyKeys
源码文件移动后的 basename + 内容标记回退
```

### 镜像更新：专用更新器负责

```text
cpa2sub2api-image-updater
  → 拉取 runtime / config-sync latest
  → 候选 config-sync 预检
  → 失败：保留旧容器
  → 成功：切换
  → release ready + runtime health
  → 失败：自动回滚旧镜像
```

VPS 不需要放脚本，不需要创建 `/opt/deploy/scripts`。更新器已经内置在远程镜像：

```text
swhesong/cpa2sub2api-updater:latest
```

updater 自身镜像由 Watchtower 自动更新；runtime/config-sync 这一对仍由 updater 预检、切换、回滚。**首次切换到共享准入锁配置时，不能只重建 Watchtower 和 updater。**旧 runtime/config-sync 没有锁协议，updater 会安全拒绝晋级。先进入维护窗口、停新流量并确认请求排空，再按[首次迁移与 CPAMP 更新流程对照](docs/发布准入门闩与更新器原子切换-20261231.md)备份配置、初始化共享锁并更新 runtime/config-sync。此后才启用 updater。

日常镜像更新仍由 updater 处理。它会先解析并拉取不可变 digest，再做候选预检；晋级时会排空参与者。锁持有期间新请求可能收到带 `Retry-After: 2` 的 HTTP 503，因此这套单服务 Compose 切换不等价于 CPAMP 的签名槽位更新。CPAMP 控制面迁移、既有 v2 槽位升级和独立 CPA 引擎更新是三条不同流程，均不由本项目 updater 代办。updater 容器通过 `.env` 的绝对路径 `CONFIG_YAML_PATH=/opt/deploy/config.yaml` 调用 Compose，避免相对 `./config.yaml` 被解析到宿主机错误目录 `/deploy`。

#### 同 revision 的定时重建：上传部署默认放行，脚本自身仍默认保守

Docker Hub 的 `latest` 可能被定时任务用**相同 git revision 再次重建**（换入更新的 CLIProxyAPI/Mihomo/基础镜像），digest 会变而 revision label 不变。若直接跳过，runtime 会停在旧二进制，而 config-sync 又按新上游生成契约，最终出现 `official_cpa_binary_commit_mismatch` 503。updater 现在要求候选 runtime/config-sync 成对一致（revision、三个 source label、两个实际二进制 commit），在隔离状态目录完成预检；切换前再次核对镜像 ID、容器、config 指纹、runtime 的 `active_requests` 与 config-sync 的 `syncing` 状态；切换后只接受新容器启动后的新时间戳，失败自动回滚并等待旧版本 ready；晋级前写入待处理事务，updater 被 Watchtower 重建或崩溃后仍可恢复/回滚。容器存在但被停止时默认 `docker start` 自愈（计划维护可把 `.env` 的 `CPA_AUTO_HEAL_SERVICES=0` 并重建 updater）。

基于这些校验，**上传 `.env` 设 `ALLOW_SAME_REVISION_REBUILD=1`，compose 的 updater env 默认 `1`**；更新器脚本自身在没有部署覆盖时仍默认 `0`（单元测试保持该保守默认）。本部署请保持 `1`，否则 CI 同 revision 重建换入的新 CLIProxyAPI 二进制会被跳过。

runtime 与 config-sync 在上传 compose 中为 `pull_policy: missing`：普通 `docker compose up -d` 不会隐式拉取并绕过更新器预检；首次缺镜像仍会拉取。需要人工升级时显式执行 `docker compose pull official-cpa-runtime cpa2sub2api-config-sync` 后成对 `up -d`；日常交给更新器（其内部以 `buildx imagetools inspect` 解析 digest 并用 `docker pull repo@digest` 拉取候选，不移动官方 `latest` 标签；预检、排空并写入事务后才切换）。`.env` 的 `COMPOSE_PROFILES=vmqfox,official-cpa` 让普通 `up -d` 也管理常驻控制面；一次性 `cpa2sub2api-release` 已移到独立 `official-cpa-release` profile，只有手动运行才启动：

```bash
docker compose --profile official-cpa-release run --rm cpa2sub2api-release
```

`COMPOSE_PROJECT_NAME=deploy` 在 `.env` 显式固定，让 Watchtower 的容器屏蔽清单稳定展开为 `deploy-*`，并避免 updater 内部 Compose 与实际项目名不一致。更新器状态卷 `cpa2sub2api-updater-state` 只存晋级事务与 last-known-good，不是业务数据；详情与恢复边界见 [自动更新失效与最高容错修复](docs/自动更新失效与最高容错修复-20261231.md)。

2026-12-31 后续为镜像替换加上了跨容器“发布准入锁”：runtime 转发、config-sync 激活 generation 和 updater 替换镜像必须争用同一个卷内文件锁，避免“刚检查完空闲、请求却已进入”或“切换期间 config-sync 正好重建”的竞态。新 Compose 增加一次性 `cpa2sub2api-cutover-init`、`cpa2sub2api-cutover` 卷，并把该卷只读挂载给 runtime/config-sync/updater。升级旧部署时必须先备份、核对共享文件与 inode，并在已排空和 updater 暂停的维护窗口里把三方一起切到带协议的新镜像；不要在运行中删除或重建该卷。晋级、回滚和崩溃恢复现以容器切换完成后的状态时间戳作为就绪屏障，排空等待期间旧 config-sync 写出的 `ready` 不会被当成新实例验收。实现、CPAMP 官方更新流程对照、验证和迁移步骤见 [发布准入锁与更新器原子切换](docs/发布准入门闩与更新器原子切换-20261231.md)。

另外，runtime `/health` 在激活锁被占用（drain、探测新二进制或启动 consumer）时会**立即返回 `status: starting` 的 503 并带 `binary_commit`/`consumer.commit`**，不再让 config-sync 的 8 秒探针排在 30 秒激活流程后面。正常 ready 后仍返回原来的 ready 结构；config-sync 继续只接受 40 位 commit，不放宽 pin 校验。

CPAMP 官方更新页分别覆盖 1.x→v2 数据迁移、既有 v2 签名槽位、Docker 底座/Native 包和托管 CPA Engine，也说明标准代理变量、TUN Fake-IP、Linux Native/systemd 状态保持与回滚、迁移源挂载和 `cleanup-derived` 数据库维护边界。留在 1.x 的日常更新另见 1.x 历史版文档；v2 页面还说明补丁更新、推理前缀补齐和迁移未完成时的 bootstrap UI。上述 CPAMP 专属流程均不由 cpa2sub2api updater 执行。迁移未完成时的 /health 503、旧 Managed v2 缺 inferenceBasePath 的网关 503，与本项目排空期间带 official_cpa_runtime_update_in_progress 的 503 来源不同。对照 [CPAMP 官方更新页](https://cpamp-docs.seakee.dev/operations/update.html)的流程和就绪时间戳竞态修复见[专题记录](docs/CPAMP官方更新流程对照与就绪验收修复-20261231.md)。

VPS 只保留：

```text
/opt/deploy/.env
/opt/deploy/docker-compose.yml
/opt/deploy/config.yaml
/opt/deploy/nginx.conf
```

前三份由 Compose 读取；`nginx.conf` 由宿主机 Nginx 读取，修改后执行 `nginx -t && systemctl reload nginx`。VPS 不放更新脚本、生成器或补丁文件，全部逻辑由远程镜像提供。

### 配置更新：仍然自动同步

```text
CPAMP 保存 / 上传 config.yaml
→ config-sync 检测稳定 SHA
→ 自动生成 release
→ 激活 runtime
→ 同步 TARGET-A / TARGET-B
→ release ready
```

日常只改账号、模型、优先级时：

```text
只上传 config.yaml
不需要 pull
不需要重建 runtime
不需要手工执行 config-sync
```

详细：[自动更新与双格式](配置同步命令.md)、[图文教程第 20 章](docs/VPS全链路部署与故障排查-20261209.html#dynamic-auto-update)。



## 0.3 runtime commit 不一致怎么恢复

![runtime commit 不一致错误链](docs/images/runtime-commit-mismatch.png)

如果 config-sync 日志只写：

```text
Sub2API sync failed
```

先不要改 TARGET-A / TARGET-B，先看 runtime：

```bash
curl -sS http://127.0.0.1:8381/health | python -m json.tool
```

看到：

```json
{
  "status": "unavailable",
  "error": "official_cpa_binary_commit_mismatch",
  "binary_commit": "旧 commit",
  "expected_commit": "新 commit"
}
```

说明 runtime 镜像和 config-sync 源码版本不一致。

恢复必须成对：

```bash
cd /opt/deploy

docker compose pull \
  official-cpa-runtime \
  cpa2sub2api-config-sync

docker compose --profile official-cpa up -d --force-recreate \
  official-cpa-runtime \
  cpa2sub2api-config-sync
```

恢复后：

```text
health: ready
config-sync: release ready
status.sha == sha256sum config.yaml
```

详细排查：[图文教程第 21 章](docs/VPS全链路部署与故障排查-20261209.html#runtime-commit-mismatch)。



## 0.4 图片超限时怎么处理

![原图直连与安全重试](docs/images/continuity-replay-20261231.svg)

先原图发送。HTTP 400、413、422 或可识别的 HTTP 200 流内拒绝，都要核对完整错误。只有上游明确给出单图字节硬上限、内嵌图确实超限且仍可安全重发，才会只压缩超限图片并重试一次。其余图片保持原样，远程 URL 不下载。没有统一的 1 MiB 上限。

未给出上限、未超限、存在竞争错误或已交付内容时，保留原图并返回实际结果。限速、像素、格式、输入项数和总请求体上限不触发压缩。重试标记用于跨层去重，路由标识只在来源可信时用于渠道关联。详见[原会话断流、图片与镜像核验](docs/原会话断流、图片与镜像核验-20261231.md)。

### 压缩规则

```text
透明图 → PNG
非透明图 → JPEG
缩放：1.0 → 0.9 → ... → 0.25
JPEG 质量：88 → 80 → ... → 48
```

只处理：

```text
OpenAI image_url data URL
Anthropic source.type=base64
Gemini inline_data / inlineData
```

远程 URL 不下载，multipart 不处理。

### 历史排查记录与镜像检查

runtime 镜像漏了：

```text
image_normalize.py
```

导致：

```text
import image_normalize 失败
→ image_normalize=None
→ 压缩逻辑关闭
```

已修复：

```text
commit 2994e49
Dockerfile COPY image_normalize.py
```

### 更新后确认

实际部署前要核对主镜像与 config-sync 的修订、源码标签、二进制提交及配置。预检后发现活动请求或输入变化时保留原服务。正式健康核对 binary_commit、expected_commit、consumer.commit 与本次构建。 先只读查看镜像与服务状态。

```bash
docker compose --profile official-cpa images
docker compose --profile official-cpa ps official-cpa-runtime cpa2sub2api-config-sync
```

日志期望：

```text
[runtime] upstream image limit 1048576 bytes;
downscaled 1 inline image(s); retry body prepared
```

详细原理：[图文教程的图片超限章节](docs/VPS全链路部署与故障排查-20261209.html#image-compression)。

2026-12-20 回归补充：每次上游尝试会重新签发一次性路由 PIN，图片缩放后的请求不会复用已消费的 nonce。第二次响应若为 SSE，runtime 会按事件流及时转发，不等到 <code>response.completed</code> 才发送首帧。已经向客户端输出内容后的断流仍不重放。

本地测试覆盖 <code>/r/&lt;route_id&gt;/v1/responses</code>、重试前后 PIN 不同、上游尚未结束时首帧已到达。该次回归的 unittest 为 49 项通过、5 项因缺少本机 CPA 适配器跳过；这不证明生产 CPA、VPS 或真实上游已验收。

## 0.5 非美国出口与地区优先级（2026-12-14）

受限站点使用站点级 `proxy-url`，不使用全局代理。当前 `sub.omniai.cc` 的 Codex 条目和 OpenAI Compatibility key 使用：

```yaml
proxy-url: http://official-cpa-runtime:7891
```

入口为：

```text
127.0.0.1:7891 → NON_US
127.0.0.1:7890 → PRIORITY（普通流量，仍为美国优先）
```

`NON_US` 的生成逻辑是：

```text
解析节点服务器域名/IP
→ GeoIP 排除服务器在 US / CN / HK 的节点
→ NON_US fallback
   NON_US_TAIWAN → NON_US_SINGAPORE →
   NON_US_UNITED_KINGDOM → NON_US_OVERSEAS
→ 地区内部才使用 url-test
```

因此不会再出现“韩国节点实际在美国”或“美国跳过后直接选加拿大”的情况。

CPAMP 的 Pick Models 链路是：

```text
CPAMP → cpa-manager-plus → cli-proxy-api:8317
→ CPA api-call 的 proxy_url → official-cpa-runtime:7891 → NON_US
```

只更新 official-cpa-runtime 不够，还需要确认 `cli-proxy-api` 与 `cpa-manager-plus` 已更新。

详细记录：[非美国出口与地区优先级-20261214](docs/非美国出口与地区优先级-20261214.md)。

![非美国出口与地区优先级](docs/images/non-us-priority.png)

## 0.6 稳定性修复：契约 pin、health 切换（2026-12-15）

本次 Codex 无回复的根因已定位为两层：

```text
runtime 二进制 4481... 与 config-sync 契约 466d... 不一致
config-sync 日志打印了 pin，但 build_sub2api_release 仍解析 HEAD
→ health 返回 official_cpa_binary_commit_mismatch
→ Sub2API 503，Codex Thinking
```

同时，runtime 的 health 会无限等待 `self.active` 清零，旧 Codex 长流不结束时甚至看不到 mismatch。已修复：

- `verify_contract` 在显式允许时真正使用 `CPA_SOURCE_REF` / `CPAMP_SOURCE_REF`。
- runtime 先检查二进制版本/commit，再等待活动流；排空最多 15 秒，可用 `CPA2SUB2API_CONSUMER_DRAIN_TIMEOUT` 调整。
- CI 的 docs-only push 不再重建镜像，避免无意义的上游版本漂移。

配置审计结论：VPS `config.yaml` 与本地 `fsdownload/config.yaml` 的 SHA 均为 `597a...`；`.env`、`docker-compose.yml`、`nginx.conf` 没有制造本次 mismatch。`api.chiangma.com/health` 是 Sub2API，不是 official runtime；runtime health 在 8381。nginx 当前没有 `/cpa/` location，是后续需评估的潜在缺口。

完整复盘：[稳定性复盘-20261215](docs/Codex本机对话无回复诊断-20261215.md)。

![稳定性三个确定性缺陷](docs/images/runtime-stability-fixes.png)

## 0.7 2026-12-15 收尾：配置唯一源、路由、版本审计与 filter v15

- 发布树与本地工作树的运行时代码/测试已对齐；部署 tag 始终是 `latest`。文档里的 revision（如 `e51ee443...`、`b1beee62...`、`77af645d...`、`8ebd45ec...`）只是某次 CI 的 image revision 审计记录，不是需要人工选择、确认或固定的版本。
- 唯一部署配置为 `fsdownload/config.yaml`；cpa-injector 根目录 `config.yaml` 与 cpa2 working 的 config 作为 mirrors 已同步。新增 `config-manifest.json` 与 `verify_config_source.py`，可比较 canonical、mirrors 和 config-sync 线上 SHA。
- `nginx.conf` 新增 `/cpa/` → official runtime 8381 路由；`/r/`、`/`、`/health` 的归属已在文档中明确。
- 已审计独立 `cli-proxy-api`、CPAMP、Sub2API 镜像，当前均与 GitHub HEAD 对齐。
- 本地 Codex filter 升级到 v16：默认不限制活动 Responses 请求；显式设置 `CODEX_FILTER_MAX_ACTIVE` 才启用上限；`official_cpa_runtime_*` 503 不再重试 10 次。
- 完整收尾记录与标准排查手册见 [稳定性复盘-20261215](docs/Codex本机对话无回复诊断-20261215.md) 和 HTML 第 25 章。

![稳定性治理收尾](docs/images/stability-remediation-map.png)

## 0.8 为什么只改 config 会 503（2026-12-15 补充）

config 改动会触发 config-sync 重新生成 release。旧流程会重新解析上游 HEAD，而镜像里的 runtime 二进制没有跟着变，所以出现 `official_cpa_binary_commit_mismatch` 和 503。

现在已进一步收口：

- config-sync 每轮都从 runtime health 读取实际二进制 commit；
- health ready 用 `consumer.commit`，health 503 用 `binary_commit`；
- health 暂时不可用时保留上一个 pin，不回退 HEAD；
- config 变更只改变业务字段，不再改变期望的二进制版本；
- 新 runtime 镜像到来时 pin 自动更新，部署 tag 始终 `latest`。

这修复的是“只改 config 导致版本错配 503”这一类问题。无效配置、上游模型/站点故障、上游 schema 变更、网络问题仍可能导致错误，不能被“绝对零故障”承诺掩盖。详细流程图与排查见 [稳定性复盘](docs/Codex本机对话无回复诊断-20261215.md) 和 HTML 第 26 章。

![为什么只改 config 会触发 503](docs/images/config-change-safety.png)

## 0.9 2026-12-15 附图错误与 429 回归（补充）

同一天截图里的错误是五类问题，不是同一个故障：

- `400 chat_completions_disabled`：ai.chatflowsai.com 的 7 把 key 同时写在 `openai-compatibility` 和 `codex-api-key`；站点只接受 Responses。已删除重复的 OpenAI 兼容条目，保留 Codex key，新 config SHA-256 为 `b29672abf3b2826571cc5548091b05dc46589b8639709c67229342356da10a5c`；VPS 需上传。
- `502 Upstream HTTP/2 stream failed`：上游/HTTP2 流在输出后中断，不是版本契约错配。运行时代码新增 502/400 窄关键词 3 分钟模型级冷却，需新镜像生效；若持续，禁用该站 Codex 段。
- `__nonexistent_model_probe__` 404：模型探测，不是用户请求。
- 00:18 的 Cloudflare 502：runtime 未 ready 时的历史故障。
- `429 Too Many Requests`：本机 filter v15 默认并发上限 4 的回归；旧会话/重试退避占满槽位。已改为 v16 默认不限制并重启，`maxActiveRequests=0`。

![附图错误逐条排查](docs/images/error-triage-20261215.png)

## 0.10 2026-12-15 02:37 上游实测与分组选择

直接使用同一把 ai.chatflowsai.com key 测试：

```text
GET  /v1/models              200（能列出 gpt-6.3-astra）
POST /v1/chat/completions    400 chat_completions_disabled
POST /v1/responses           200，completed
POST /v1/responses streaming 200，到 response.completed
POST /v1/responses HTTP/2    200，到 response.completed
```

所以站点没有整体停用；只是 Chat Completions 被停用，`/models` 和 `/v1/responses` 正常。CPAMP 的模型选择器只看 `/models`，不能证明 Chat Completions 可用。

分组规则：

```text
Codex（/v1/responses）→ API Key 用 CPA-Codex → codex-api-key → /v1/responses
普通 Chat Completions 客户端 → API Key 用 CPA-OpenAI → openai-compatibility → /v1/chat/completions
```

截图 2/3 的“从分组复制账号”不是协议选择，编辑分组应保持空白；小写 `codex` 是遗留/手工分组，配置生成器维护的是 `CPA-Codex`。详见 HTML 第 28 章和 [group-choice.png](docs/images/group-choice.png)。

![上游实测与分组选择](docs/images/group-choice.png)

## 0.11 配置变更 503 预检（2026-12-15）

改 config 前按四段检查：

1. 基线：runtime `/health=ready`、`consumer.commit` 等于当前二进制、config-sync `status=ready`、日志有 `pin release contract to this commit`、canonical/mirror hash 一致。
2. 本机预检：`verify_config_source.py` 通过；`build_sub2api_release.py --direct` 生成计划，确认 `accounts/active`、目标模型覆盖、没有同站同时保留 Chat Completions/Responses 重复协议。
3. 执行：只上传 `config.yaml`；不要 pull/recreate runtime；syncing 是过程，不要重复重建。
4. 验收：config-sync=ready、health=ready、consumer.commit 未变、bound_routes>0、无 `official_cpa_runtime_*` 503；Codex 发短消息验证。

当前新 config 预检：265→258 accounts、229→222 active、openai-compatibility 14→13、codex-api-key 107 不变（chatflows 保留 7 把 key）；gpt-6.3-astra 在 CPA-OpenAI 仍有 4 个站、CPA-Codex 仍有 Codex 账号。完整命令和红灯条件见 HTML 第 29 章。

![配置变更 503 预检](docs/images/config-change-preflight.png)

## 0.12 Codex 自动压缩失败（2026-12-15 13:30–13:45）

当前错误不是 config 版本链 503，也不是 400 分组错配或 429 并发上限。Codex 日志显示 `LocalCompaction(PreTurn/MidTurn)`、`run_auto_compact{reason=ContextLimit}`，并自动重试 5 次；本机配置 `model_context_window=1,000,000`/auto compact=200k，请求体达到 8–16MB。Sub2API #50181/#50192 显示多个 CPA-Codex 账号 /v1/responses 上游 502，不是协议选错。

本机 filter 不是根因：filteredRequests=0、blockedRequests=0；但默认并发无限制和重试层会放大多个长压缩请求。建议停止旧会话“继续”，新建会话；模型规格是 1M（272K 之前写错了），保留 context_window=1,000,000；当前 auto compact=200k 会在 200k 提前触发，可改 900k 或设 0；需要自动压缩时使用真正支持该流程的 provider。

已补 502 冷却关键词 `Upstream request failed after synthetic prefix`。详见 HTML 第 30 章与 [compaction-failure-20261215.png](docs/images/compaction-failure-20261215.png)。

![自动压缩失败排查](docs/images/compaction-failure-20261215.png)

## 0.13 模型上下文与 reasoning effort 实测（2026-12-15 14:10）

官方模型目录中 gpt-6.1-sol / gpt-6.2-astra / gpt-6.3-astra 的 context_window 都是 1,000,000。直接测试 gpt-6.3-astra @ ai.chatflowsai.com：300,001 tokens → HTTP 200；950,001 tokens → HTTP 502（不是 context_length_exceeded，而是第三方链路失败）。所以 272K 是错的；模型规格 1M，但第三方站点目前不能稳定承载接近 1M 的请求。

Reasoning effort 实测：gpt-6.3/6.2/6.1 的 max 都是 200；ultra/persistent 返回 502 或 400。本地 `[desktop] enabled-reasoning-efforts` 目前只有 low/medium/high/xhigh/max，缺少 ultra/persistent；`show-ultra-in-model-picker-slider` 默认 false。Codex 进程启动于 14:10:40，config.toml 修改于 14:10:44，所以当前进程还加载着旧配置；要看到 max 必须完全退出并重开 Codex。Ultra 需要同时加入 enabled 列表并打开 show-ultra 开关，但当前上游不支持，不建议开启。

![模型上下文与 reasoning 选项](docs/images/reasoning-levels-20261215.png)

### 为什么改了 config.toml 仍看不到 Max/Ultra

Codex 桌面端的模型选择器不只读 `config.toml [desktop]`，还受桌面 Settings/持久化状态影响。当前 `.codex-global-state.json` 没有 `enabled-reasoning-efforts`/`show-ultra-in-model-picker-slider` 键，UI 仍按默认值（默认没有 max、Ultra 开关关闭）；同时当前 `codex` 进程启动早于最后一次 config 保存。

请在 Codex 里打开 **Settings → General → Available reasoning levels** 勾选 Max；Ultra 还需要 **Ultra in model picker slider** 开关（不同版本可能在 Settings → Configuration）。如果当前显示的是 Power slider，请点 **Advanced** 或模型名称进入完整选择器。API 认证的自定义 provider 可能禁用 Ultra 开关（Codex issue #35519）。修改后完全退出并重开 Codex。

## 0.15 上游会话 105 模型轮次上限（2026-12-16）

两个 Codex 任务同时报 HTTP 400：

```text
code: session_turn_limit_exceeded
message: 当前会话模型已回复 105 轮，达到上限。
Codex 请输入 /compact 压缩上下文后继续，或输入 /new 新开会话；
其他客户端请新建对话。
```

这不是本地 filter/Sub2API 的 400、不是 429 并发、不是 1M 上下文，也不是 config-sync 503；是上游第三方中转对**单个会话内模型回复次数**的限制。filter 当时 blockedRequests=0、lastUpstreamStatus=400；Sub2API 记录 account keyruo.com、upstream /v1/responses、upstream status 400、error code `session_turn_limit_exceeded`。长自主任务每个工具回合都会消耗一次模型回复，因此很容易到 105。

处理：旧会话直接点“继续”会继续 400，不能解决；按上游提示在当前会话发送 `/compact`，压缩成功后继续；若压缩仍 502 或不允许，则新建会话并带交接摘要。两个任务分别处理，各自都需要 compact 或 new。

注意：这是**轮次限制**，不是 token 上下文限制；降低 auto_compact token 阈值不会解除这个 400。Max/Ultra 属于 reasoning effort，也不会改变该限制。


## 0.16 677 日志复盘：并发写入、配置目录与切换上限（2026-12-16/17）

完整分析见 [docs/677日志分析与修复-20261217.md](docs/677日志分析与修复-20261217.md)。

- `677.txt` 中多数失败是同一状态目录被多个进程同时写入：runtime 的 `_watch_source`、config-sync 的两次构建，以及 image-updater 的预检——预检也会写生产 `STAGED/CURRENT`。日志因此反复出现 `official_runtime_staged_generation_changed`、`official_cpa_runtime 健康检查返回 HTTP 503`、`runtime health not ready`。修复：config-sync 成为唯一构建/激活者，runtime 在配置了 config-sync 的栈里关闭源监听（`CPA2SUB2API_OFFICIAL_RUNTIME_SOURCE_WATCH=0`）；config-sync 只构建一次，删除同步后的二次激活；updater 预检使用隔离的 `/tmp` 状态目录。
- `priority 不一致`（`codex-api-key / api.xingchiapi.com`、`codex-api-key / jarvisai.to`）是配置快照本身在更新过程中出现同类型同主机多档位；cpa-injector 已显式拒绝输入不一致，当前 canonical 配置无此问题，不是需要放宽的运行时错误。
- 日志末尾 `config.yaml 读不了（这是一个目录）` 的最终根因：updater 容器内以 `/deploy/docker-compose.yml` 调用 Compose，相对 `./config.yaml` 被解析到宿主机 `/deploy/config.yaml`，Docker 因此创建了同名目录；生产实际文件在 `/opt/deploy/config.yaml`（普通文件，532341 字节，SHA `b1b965...`，容器内同 SHA，config-sync 状态 ready）。修复：compose 的 config.yaml 源改为 `${CONFIG_YAML_PATH:-./config.yaml}`，`.env` 设置 `CONFIG_YAML_PATH=/opt/deploy/config.yaml` 并传入 updater 环境；另加 `create_host_path:false`。
- 2026-12-17 现场核对：VPS 只有 project `deploy` 下的 config-sync/runtime/image-updater 三个服务，挂载源是 `/opt/deploy/config.yaml`；日志中的 `cpa2sub2api-config-sync-1` 是旧容器历史日志，不存在并行 stack。
- 切换上限提示原来按 `站×类型` 统计全部账号（且把 disabled 算进去）；改为按分组的**启用**账号统计后当前为 generic 96（需要 98）、Gemini 29（需要 31）。`.env` 已设 `SUB2API_MAX_ACCOUNT_SWITCHES=120`、`SUB2API_MAX_ACCOUNT_SWITCHES_GEMINI=40` 并传入 config-sync/release。
- 长同步时序修正：双目标 193+193 账号同步实测约 8 分 23 秒；updater 的验收窗口默认改为 1800 秒且下限钳到 1800，config-sync 在同步期间每 30 秒刷新 `updated` 心跳，避免 healthcheck 120 秒后误报 unhealthy。
- 最新上游核对通过：CLIProxyAPI `b2b8f86`、CPAMP release `ef83c08`（dev `e799b41`）、Sub2API `3e37083`；cpa-injector 侧未发现需要改的业务逻辑。

## 0.17 自动更新恢复与最终验收（2026-12-17）

![自动更新恢复与最终验收](docs/images/auto-update-success-20261217.png)

最终根因是 updater 在容器内以 `/deploy/docker-compose.yml` 调用 Compose，相对 `./config.yaml` 被解析成宿主机 `/deploy/config.yaml` 并被 Docker 创建成目录；生产文件实际在 `/opt/deploy/config.yaml`。修复为 `.env` 的 `CONFIG_YAML_PATH=/opt/deploy/config.yaml` 和 compose 的绝对 bind source。

VPS 实际升级成功：

```text
05:43:06Z preflight passed, promoting candidate images
05:51:24Z config-sync release ready b1b965...
05:51:29Z updater promoted latest successfully
TARGET-A/B 各更新 193、读回一致
config-sync ready, auto_sync=true, targets_synced=true
runtime/config-sync 均 healthy
```

自动更新链路：Watchtower 更新 updater 镜像，updater 预检并成对更新 runtime/config-sync，config-sync 自动监听 config.yaml 并同步两个目标。另提交 `94e5189`：验收窗口最低 1800 秒，同步期间每 30 秒刷新 `updated`，避免长同步误报 unhealthy。完整时间线和实际命令见 [docs/677日志分析与修复-20261217.md](docs/677日志分析与修复-20261217.md)。


### 2026-12-18 只新增实测修复（同步说明）

- 本说明同步自 `cpa-injector`：只新增模式改为逐凭据判定可用，自动探测新 Key 的未声明类型，只写本次目录实际返回有效模型的类型。
- 只新增请求不受常规 24 小时冷却误拦；502/503/504 最多 2 轮有界重试；403/429 立即停止。
- Gemini `/v1beta/models` 返回 400/401/403/404/405 时回退通用 `/v1/models`，实际 URL 记录在 `models_source`。
- 完整记录见 `C:/Users/devin/Desktop/cpa-injector/docs/只新增上游实测与未声明类型修复-20261218.md`。

### 2026-12-31 同段同 Key 防重与 Gemini 前缀修复

- 同段同 Key 默认不再追加到另一个主机；同站不同租户路径仍独立。确需多主机并存，显式加 `--allow-same-key-multi-host`；旧主机已有重复不会被只新增自动删除，要先做 canonical 迁移。
- 原生 Gemini 返回的 `models/gemini-...` 先去掉 `models/` 再判断类型，修复只新增准入误杀。`token.cdn01.us` 三把按上游实际从 `codex` 声明改为 `claude`。
- 最终配置：codex 122 / gemini 31 / claude 68 / openai 17（共 238 条），同段同 Key 跨主机重复 0；4 个 Key 仍缺失（chatflows codex 3、12zx codex 1）；gogo 5 把 Gemini 已通过 openai 兼容组回退。本轮未部署。详见 [修复报告](docs/配置生成重复与账号缺失修复-20261231.md) 与 [VPS 图文教程](docs/VPS全链路部署与故障排查-20261209.html#config-fix-20261231)。

## 0.18 独立只新增上游配置（2026-12-17）

配置生成器新增独立模式 `--add-new-upstreams`：只把 `accounts.txt` 有、原 `config.yaml` 没有的上游补进新文件，旧条目原文保留；原 `config.yaml`、常规 `out/config.official.yaml` 等生成文件都不改写。**它不是 Sub2API 增量同步**，产物仍交给原 config-sync 流程。

```powershell
python cpa_account_injector.py --add-new-upstreams --target official `
  --config config.yaml --accounts accounts.txt --sites custom_models.yaml
```

默认独立输出 `out/config.official.add-only.yaml`（V8 时 `out/config.official.add-only.v8.yaml`）。该模式会**只对新增上游逐类型在线检测**，只把检测通过、可用的类型写入；原有上游不探活、不更新。`openai-compatibility` 按 CPA Injector 图文指南第 10.4 节矩阵只接受 OpenAI/Codex、Claude、Gemini 三家族，Grok、DeepSeek、Kimi 不进入该段。**legacy 与 V8 都支持**，沿用原项目的 `--output-format auto|legacy|v8` 规则（V8 输入 auto 输出 V8）。必须在线，不能用 `--offline`/`--dry-run`；拒绝 `--in-place`、native、站点抓取/刷新和常规输出路径冲突。无新增上游或检测失败时不写文件；GUI 对应“只新增上游（独立文件）”按钮。完整规则见[独立只新增上游配置生成](docs/独立只新增上游配置生成-20261217.md)。

## 1. 五类证据

| 标记 | 含义 | 来源 |
|---|---|---|
| A | 网站公开/登录模型清单 | 网站模型页、登录后页面 |
| A′ | LinuxDo 运营截图清单 | 普通 LinuxDo 站网页采集失败（非人机验证）后读取配置的截图 OCR；显式 `linuxdo_screenshot_only: true` 的 runanytime.hxi.me、ai.venlacy.com、windhub.cc 为截图专用例外，不尝试网页；不是登录回执 |
| B | 在线检测清单 | `/v1/models`，带站点真实请求头 |
| H | 历史证据 | 上次成功检测/网站清单 |
| M | 人工对照材料 | 用户提供的 PDF、DOCX 或截图，仅用于偏差核验 |

Sub2API 上游站点页没有模型表，跳过网页登录，只对对应凭据执行只读 `GET /v1/models` 获取 B。前端 `model_mapping` 是配置转换结果，不是上游网站清单 A。网页登录遇到人机验证时暂停本站，不自动勾选，也不回退到截图 OCR。完整规则见[目录来源与网页采集规则](docs/模型目录来源与网页采集规则-20261226.md)。

## 2. 处理总原则

```text
A / A′ / B / H 按矩阵条件取并集；M 只用于偏差核验
→ 按 host + section 对应类型过滤
→ 按产品系列取最新两代
→ 低档词过滤
→ flash 每站/每类型只保留最高等级
→ 404 只做 Key-模型 TTL
→ 不删除上游、不删除 Key
```

探活失败：

```text
401/403/429/超时/503
→ 只降低该站/该 Key 优先级
→ 不删除模型
→ 不回落全量目录
```

## 3. 情况矩阵

| 情况 | A/A′ | B | H | 处理 | 结果 |
|---|---|---|---|---|---|
| 1 | 有 | 200 有 | 可选 | 并集 → 两代 | 正常显示 |
| 2 | 有 | 200 不同 | 可选 | 并集，不互删 | 两边候选 |
| 3 | 有 | 401/403/429/超时 | 可选 | 保留 A/A′ | 只降优先级 |
| 4 | 有 | 200 空 | 可选 | 保留 A/A′ | 不覆盖 |
| 5 | 无 | 200 有 | 可选 | 用 B | 正常显示 |
| 6 | 无 | 失败 | 有 H | 用 H | 恢复 |
| 7 | 无 | 失败 | 无 | placeholder | 停用 |
| 8 | 临时停站 | 不探活 | 有 H | 历史模型 + 停用 | 恢复后重核 |
| 9 | 临时停站 | 不探活 | 无 H | placeholder | 停用 |
| 10 | 任意 | 404 model_not_found | 任意 | Key-模型 24h TTL | 到期重试 |
| 11 | 有新证据 | 任意 | 旧配置 | 清理旧模型；恢复原停用类型 | 自动修正 |

## 4. 同站 Key

```text
同 host + section 任意一把 Key 成功
→ 作为同站同类型的候选证据；导出按各密钥所属条目的终检结果映射
```

优先级：

```text
本 Key 自己成功 > 同站其他 Key 成功 > A/A′ > H > placeholder
```

上述优先级用于普通生成和未探测的 sibling。add-only 中本批直接探测失败的新 Key 不借同站成功 Key 的模型，只能使用自己的 A/H 或写占位；已验证权限组优先于站点级 common，组别未知或不同时不跨组并集。

不删除上游、Key、整个 section；充值或恢复后自动提高优先级。

## 5. 无证据与人工证据

没有新鲜 A/A′/B 时，按矩阵检查源配置中的 H（历史）证据。M（人工对照材料）不进入候选，也不能用于恢复模型。源条目满足以下条件时保留原模型和启用状态：

```text
有 models
weight > 0
没有 excluded-models: ["*"]
```

只有新凭据、源条目本来无有效模型或本来就是占位时，才写：

```text
cpa-disabled-placeholder
weight: 0
excluded-models: ["*"]
```

OpenAI 兼容段没有 excluded-models 字段：全无模型时写 provider `disabled: true` + 每个 `api-key-entries[].weight: 0`；不要照抄扁平段的 `excluded-models: ["*"]`。

人工 PDF、DOCX、截图和工作簿只用于差异审计。不得把 M 文件里的模型名写入生成候选；缺少 A/A′/B/H 时按矩阵生成 placeholder。

## 6. 404

```text
404 model_not_found
→ 只记录/消费该 Key-该模型 TTL
→ 到期重试
→ 不删除上游
→ 不删除 Key
→ 不删除其他 Key/模型
```

运行时层（Sub2API 模型级短冷却 / cpa2sub2api 路由白名单）负责真实 404 的模型级冷却；配置生成器的 `MODEL_404_TTL_FILE` 过滤器按 host+section+Key-SHA256+model 消费回执。唯一自动生产者是 cpa-injector `client_compatibility.verify_and_apply` 的定向验证：同时满足 `direct_model_rejection`、HTTP 404、`model_not_found` 和实际生成启动才写 TTL（默认 86400 秒）；普通生成不发推理请求，写失败不影响验证结论，记录不含明文 Key。

上面的 24 小时用于目录探测。Sub2API 处理实际请求时，启用的官方路由导出默认 3 分钟的模型级 404 冷却；另外保留两条窄粒度保护：上游返回 `400 chat_completions_disabled`，或流式返回 `502 Upstream HTTP/2 stream failed` 时，只冷却该账号上的该模型 3 分钟。匹配规则时仅暂停该账号上的该模型。停用路由不导出冷却规则；运行时不整体不可用（例如 runtime 自己 503）不带这些关键词，不会误冷却所有路由。

官方运行时激活前逐字节核对暂存 source.yaml 与发布包。出现 official_runtime_staged_source_changed 时，重新导出同一份已审核发布包，再激活。

## 7. 低档与 flash

低档排除：

```text
mini
fast
nano
lite
low
```

按独立词判断，避免误伤 `slow`、`allow`、`low-latency`。

flash 特殊：

```text
不整类删除
每个站 + 每个类型只保留最高等级的 flash
```

示例：

```text
deepseek-4.0-flash
deepseek-4.17-flash
→ 只保留 deepseek-4.17-flash
```

不按文本/非文本排除：

```text
image / vision / embedding / audio / video / transcribe / content-safety
→ 不作为删除理由
```

## 8. 按类型

| 类型 | 系列/家族 | 保留 | 特殊 |
|---|---|---|---|
| Codex | astra/sol/terra/luna/vega/generic/新后缀 | **按产品系列**各留最新两代（不设跨系列下限） | generic 是独立线；-agt/-any 双名 |
| Claude | opus/sonnet/haiku/mythos/fable | **按产品系列**各留最新两代（不设全局 family 下限） | haiku 不是低档 |
| Gemini | argon/carbon/hydrogen/neon/pro/flash | **按产品系列**各留最新两代（不设跨系列下限） | flash 只保留最高等级 |
| OpenAI 兼容 | OpenAI/Codex、Claude、Gemini 三家族 | 每一家族内再**按产品系列**分别两代 | 一站一条，多 Key 在 api-key-entries；其他家族不写 |

证据对应：

```text
Codex 只用 codex 证据
Claude 只用 claude 证据
Gemini 只用 gemini 证据
OpenAI 兼容按模型家族拆
同站清单不得跨类型使用
```

## 9. LinuxDo 人工辅助

不再硬编码主机名。

配置字段：

```yaml
allow_operator_listing: true
login_method: linuxdo
```

环境变量：

```text
OPERATOR_LISTING_DIR=人工截图目录
OPERATOR_LISTING_SITES=UPSTREAM-11,UPSTREAM-12
```

截图目录：

```text
operator-listings/
  UPSTREAM-11/
    codex-api-key/
      screenshot.png
  UPSTREAM-12/
    claude-api-key/
      screenshot.png
```

程序从截图提取网站登录模型清单，作为 A′；仍按类型、两代、低档/flash 过滤。

## 10. 直接证据清理与恢复

配置：

```yaml
cleanup_on_direct_evidence: true
restore_on_new_evidence: true
```

规则：

```text
A/A′/B 出现
→ 清理该 host+section 中证据外的旧模型
→ 原先停用的类型重新出现证据
→ 自动恢复
```

不删除上游和 Key。

## 11. accounts.txt 站点要点

| 站点/段 | 账号 | 证据/状态 | 处理 |
|---|---:|---|---|
| UPSTREAM-02/codex | 19 | B=1 `gpt-6.1-sol` | 全段共用 |
| UPSTREAM-06/codex | 7 | B=2 | 用 B；低优先级 |
| UPSTREAM-06/claude | 7 | 当前无效 | H/M 或 placeholder |
| UPSTREAM-07/codex | 5 | B=1，503 | H/B，低优先级 |
| UPSTREAM-07/claude | 5 | B 失败 | H/M 或 placeholder |
| UPSTREAM-01/codex | 5 | 停站，H=4 | 历史过滤 + 停用 |
| UPSTREAM-05/codex | 1 | 带头 200 | 用 B |
| UPSTREAM-05/claude | 1 | 用 B | 正常 |
| UPSTREAM-05/gemini | 1 | 用 B | 正常 |
| UPSTREAM-03/codex | 5 | B=2 | 用 B |
| UPSTREAM-03/claude | 5 | B=9/10 | 用 B |
| UPSTREAM-03/gemini | 5 | 目录有，/v1beta 503 | 保留目录、低优先级，等账号 |
| UPSTREAM-08/codex | 3 | B=4，429 | H/B，低优先级 |
| UPSTREAM-08/claude | 6 | B=6，403/429 | H/B，低优先级 |
| UPSTREAM-04/codex | 1 | B=1 | 用 B |
| UPSTREAM-04/claude | 1 | 429 | H/M 或 placeholder |
| UPSTREAM-09/codex | 5 | B=2 | 用 B |
| UPSTREAM-10/codex | 3 | B=2 | 用 B |
| UPSTREAM-11 | — | A′ LinuxDo | 运营清单 + B |
| UPSTREAM-12 | — | A′ LinuxDo | 运营截图 + B |

## 12. 最终显示链路

```text
A / A′ / B / H 按矩阵条件合并；M 仅用于差异报告
→ 并集
→ 类型过滤
→ 产品系列两代
→ 低档/flash
→ 404 TTL
→ config.yaml models
→ Sub2API model_mapping
→ 前端显示
```

禁止：

```text
无证据写全量目录
custom_models 全量兜底
401/403/429/503 删除模型
404 删除上游或 Key
把 /gemini、/codex、/claude 当 URL 后缀
同站清单跨类型使用
```

## 12.1 cpa2sub2api 的矩阵职责（2027-01-02）

cpa2sub2api 的正式 config-sync 走 `build_sub2api_release.py --direct`，本地直通也强制 `model_mode="source"`。它不独立采集 A/A′/B/H，也不在直通路径再次按两代、低档/flash 或家族规则裁剪模型；它精确复制 cpa-injector 已经核定的 `models[]`，只按来源执行 alias、`excluded-models` 和 Sub2API `model_mapping` 转换。因此第 10 节模型的执行层是 cpa-injector，cpa2sub2api 的职责是**直通保真**，不能用旧 `model_selection.py` 再筛一次。

`model_selection.py` 仍保留给显式兼容入口（例如历史 `model_mode="highest"`）。它不是正式同步路径的一部分，也不是第 10 节的执行层。新增直通验收测试覆盖 Codex/Claude/Gemini 多代、多家族、多 flash 与 placeholder，断言 `model_mapping` 与源 `models[]` 逐项一致。

权限组隔离现已进入 Sub2API 分组与前端：基础 section 组继续服务已有 API Key 的兼容聚合访问；`build_sub2api_release.py` 默认再为每个精确 `model_mapping` 建 exclusive 的 `CPA-Scope-<短名>-<hash12>` 组（描述 `cpa2sub2api-scope:v1:<section>`），账号同时绑定基础组和对应 scope 组。相同 mapping 共用组，不同 mapping 不混组；mapping 变化只移除旧自动 scope 成员，保留基础组、operator 自定义组和旧组对象本体。现有 API Key 不自动改绑，需要隔离的新 Key 可在 Sub2API 前端绑定 exclusive scope 组。404 自动回执与 V8 契约已在 cpa-injector 闭合；详见 [权限范围分组主题](docs/权限范围分组与跨项目闭环-20270102.md) 与 [教程第 75 节](docs/VPS全链路部署与故障排查-20261209.html#scope-groups-closure-20270102)。

## 人工截图 OCR 状态

截图 OCR 依赖运行环境提供的 Tesseract 或同名 sidecar。Tesseract 二进制不随项目源码或镜像发布，避免把平台专用二进制和语言包写入版本库。OCR 只提取模型名，仍按类型/两代/低档/flash 过滤。

## 人工截图优先级

现行矩阵只把 LinuxDo 的已配置截图作为 A′ 来源。先尝试该站完整网页目录，只有实际失败且原因不是人机验证，并且站点与类型都有截图记录时才进行 OCR。遇到人机验证时暂停本站，不自动勾选，不执行截图回退。A′ 按矩阵参与证据合并，不因 B 或 H 已存在而跳过。

Sub2API 上游站点页没有上游模型表。cpa-injector 对这些站跳过网页登录，只通过对应凭据执行只读 GET /v1/models 获取 B。Sub2API 前端的 model_mapping 是配置转换后的下游结果，不能当作上游网站清单 A。完整边界见[目录来源与网页采集规则](docs/模型目录来源与网页采集规则-20261226.md)。

## 配置更新命令（通用）

```powershell
cd <cpa-injector>
python cpa_account_injector.py --config config.yaml --accounts accounts.txt --sites custom_models.yaml --target official --out out/config.official.yaml --probe-all --refresh-site-inventory --browser-inventory --no-live-model-audit -y
scp out/config.official.yaml root@129.146.27.128:/opt/deploy/config.yaml
```

只改 config.yaml 不需要 pull/recreate；更新镜像时才执行：

```bash
cd /opt/deploy
docker compose pull official-cpa-runtime cpa2sub2api-config-sync
docker compose --profile official-cpa up -d --force-recreate official-cpa-runtime cpa2sub2api-config-sync
```

## runtime 版本自动对齐

config-sync 每轮读取 `official-cpa-runtime /health`：

- runtime 正常：按最新 CPA/CPAMP contract 生成。
- runtime 返回 `official_cpa_binary_commit_mismatch`：自动把 release 固定到 runtime 二进制的实际 commit，继续同步账号，状态日志写 `pin release contract`。
- config-sync 会持续把契约 pin 到当前 runtime 镜像内的实际 CPA commit；换上新 runtime 镜像后，health 给出新 commit，pin 自动更新到新 commit，而不是回退到 HEAD。
- 可用 `CPA_SOURCE_REF` / `CPAMP_SOURCE_REF` 手工固定，配合 `CPA2SUB2API_ALLOW_SOURCE_PIN=1`；正常部署不需要设置。

## 镜像内置代理（可选）

`swhesong/cpa2sub2api:latest` 镜像内置 Mihomo。部署时只需在 `.env` 填：

```env
MIHOMO_SUBSCRIPTION_URL=https://你的机场订阅地址
```

或由 compose 传入。runtime 容器启动时会：

- 下载 Clash/Mihomo YAML 订阅到容器 `/tmp`（不写 VPS 文件）
- 启动容器内 `mihomo`，监听 `127.0.0.1:7890`
- 在 CPA consumer 的执行副本中注入 `requests.proxy-url`（普通流量的 7890）
- 站点需要单独出口时，源 `config.yaml` 的条目可以写 `proxy-url`；official runtime 会保留并优先使用该站点代理
- 清空 `MIHOMO_SUBSCRIPTION_URL` 即恢复直连

VPS 不需要安装 Clash，也不需要新增配置文件；只需更新 runtime 镜像并填 `.env`。

### 多个 Clash 地址与延迟自动选择

`MIHOMO_SUBSCRIPTION_URLS` 支持逗号或换行分隔的多个订阅：

```env
MIHOMO_SUBSCRIPTION_URLS=https://sub1.example/sub,https://sub2.example/sub
```

镜像会生成：

```text
proxy-providers: 每个订阅一个
proxy-groups.AUTO: url-test
  url: https://www.gstatic.com/generate_204
  interval: 300
  tolerance: 50
```

Mihomo 每 300 秒测延迟，自动使用当前最低延迟的有效节点；订阅失效时自动换到其它 provider。

如果手里是多个直接代理端点：

```env
MIHOMO_PROXY_URLS=http://user:pass@1.2.3.4:7890,socks5://5.6.7.8:1080
```

### 节点优先级

生成的内置 Mihomo 配置按以下顺序选择：

```text
1. 美国节点（UNITED_STATES）
2. 台湾节点（TAIWAN）
3. 新加坡节点（SINGAPORE）
4. 英国节点（UNITED_KINGDOM）
5. 其他海外节点（OVERSEAS，排除大陆、美国、台湾、新加坡、英国、香港）
6. 香港节点（HONGKONG）
7. 全部节点兜底
```

容器内 `mihomo_health.py` 每 60 秒测每个节点延迟：

```text
当前类型有 <=800ms 节点 → 选最低延迟
当前类型全部 >800ms → 切下一个类型
```

不是启动时只选一次。

如果节点名没有地区标记，无法识别为台湾/香港，会进入其他海外或 AUTO 兜底组。

### 按站点非美国出口：NON_US（2026-12-14）

上面的 `PRIORITY` 是普通上游的全局顺序。受限站点（例如 `sub.omniai.cc`）不走 `PRIORITY`，而是通过条目上的 `proxy-url` 进入 7891：

```text
NON_US_TAIWAN → NON_US_SINGAPORE → NON_US_UNITED_KINGDOM → NON_US_OVERSEAS
```

`NON_US` 是 fallback 组；每个地区组内部才是 url-test。节点名称不可信，因此会先解析节点服务器 IP，排除服务器在 US / CN / HK 的节点。香港目前不进入 NON_US。

普通 `PRIORITY` 仍保持：

```text
美国 → 台湾 → 新加坡 → 英国 → 其他海外 → 香港
```

CPAMP Pick Models 不直接走 official-cpa-runtime，而是经过 `cpa-manager-plus` → `cli-proxy-api` 的 CPA `api-call`；详见 [非美国出口与地区优先级-20261214](docs/非美国出口与地区优先级-20261214.md)。

### 800ms 自动降级

`MIHOMO_LATENCY_THRESHOLD` 默认 `800`（毫秒）：

```text
台湾组内所有节点都 >800ms
→ 使用其他海外组中延迟最低且 <=800ms 的节点

其他海外也都 >800ms
→ 使用香港组中延迟最低且 <=800ms 的节点

香港也都 >800ms
→ 使用全部节点中延迟最低的节点
```

容器内 `mihomo_health.py` 每 60 秒通过 Mihomo API 测一次延迟，并通过 `PUT /proxies/PRIORITY` 设置当前出口；不会只在启动时选一次。

### 防抖与稳定性重构

默认参数：

```env
MIHOMO_LATENCY_THRESHOLD=800   # 超过即视为不可用
MIHOMO_LATENCY_TARGET=400      # 期望值，仅用于观测
MIHOMO_MIN_HOLD_SECONDS=600    # 选中后至少保持 10 分钟
MIHOMO_SWITCH_IMPROVEMENT=0.30 # 新节点至少快 30% 才考虑
MIHOMO_SWITCH_CONFIRM=2        # 连续 2 轮确认
MIHOMO_FAIL_CONFIRM=2          # 当前节点连续 2 轮失败/超限才换
MIHOMO_MAX_SWITCHES_PER_HOUR=6
MIHOMO_PROBE_WORKERS=12        # 并行测速
MIHOMO_SCORE_SAMPLES=3         # 中位数样本
```

行为：

- 并行探测所有节点，取中位数延迟。
- 当前节点在 800ms 内时，不因为 1–5ms 波动切换。
- 只有新节点连续 2 轮快 30% 以上，且已保持 10 分钟，才切换。
- 当前节点连续 2 轮失败或 >800ms，立即在同类型内换最低延迟。
- 同类型全部 >800ms 连续 2 轮，才进入下一类型。
- 每小时最多 6 次切换，避免 IP 抖动。


## 双站共享路由验收（2026-12-13）

首次部署或 Runtime 状态卷为空时，`cpa2sub2api-release`、`cpa2sub2api-config-sync` 与 `official-cpa-runtime` 必须使用相同的 `CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL`。该值应是两站均可访问的 HTTPS 根地址。Runtime 的 `CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN` 使用容器内地址 `http://official-cpa-runtime:8381`。对应 Compose 与变量见 [部署示例](docs/official-cpa.compose.example.yml) 和 [.env.example](.env.example)。

ARM1 的 Nginx 将 /r/ 转到 127.0.0.1:8381。部署目录 fsdownload 中的 Compose 在 official-cpa-runtime 服务上将 8381 仅发布到宿主机回环。管理员可先用 docker compose --profile official-cpa config --quiet 校验文件，再以 docker compose port official-cpa-runtime 8381 核对已部署容器。应返回 127.0.0.1:8381。

Sub2API 的临时目录预览只接收平台、账号类型、URL、密钥和可选模型映射。需要自定义请求头的账号，须从获准的服务端按实际账号参数另验目录。两台站点各自的真实推理、模型输出与承接账号另行记录。

## 2026-12-13 模型同步故障与兼容性说明

Gemini 的 `POST /api/v1/admin/accounts/<id>/models/sync-upstream` 曾返回 502：runtime 旧逻辑只处理精确 `/v1/models`，Sub2API Gemini 使用 `/v1beta/models`。现已改为任意认证后的 `GET .../models` 返回当前 route 模型列表。

VPS 只需更新 runtime：

```bash
cd /opt/deploy
docker compose pull official-cpa-runtime
docker compose --profile official-cpa up -d --force-recreate official-cpa-runtime
```

不需要修改 `.env`、`config.yaml`、`docker-compose.yml`、`nginx.conf`。

注意：CPAMP 的 `Pick Models` 是直连 Provider，不经过 runtime；若上游没有 `/v1beta/models`，仍会显示 404。实际生成时若上游没有该模型，会报 `Model unavailable`，应换模型或换上游，不是代理问题。

完整图文教程：`docs/VPS全链路部署与故障排查-20261209.html`。

## 文档同步约定

凡是从沟通中确认的事实、修复、配置格式、排障方法和运维步骤，都必须同步更新 README、`docs/` 主题文档和图文 HTML；涉及两个项目时两边一起更新。完整规则见 [AGENTS.md](AGENTS.md)。


## 2026-12-16 目录采集与核对

Facai 使用 GitHub 与 Passkey 登录网页，保留 API 禁探。见[目录与登录核验](docs/目录与登录核验-20261216-r6.md)。第六批仅为本地候选，尚未远程更新。

## 2026-12-16 第七批目录复核

Venlacy、Windhub 归入 LinuxDo，仅检测接口。RunAnytime 可用指定截图。Facai 只经 GitHub 和 Passkey 登录网页，API 禁探。双站运行时显式入口优先于旧绑定。第七批未启用网页登录，112 条凭据通过，162 条未核。详见[判型矩阵、命令与差异](docs/上游判型与目录偏差-20261216-r7.md)。本地改动，尚未远程更新。

## 2026-12-17 无痕窗口与目录复核

可见采集窗口在导航前后和翻页时核实最大化状态。CCLL 已单独核对公开页 6 项，可免登录。第七批原始结果保留。详见[窗口与目录复核记录](docs/Chrome窗口与目录复核-20261217.md)。本地改动，尚未远程更新。


## 2026-12-17 目录与凭据复核

常驻同步默认关闭。启用需显式设置 CPA2SUB2API_AUTO_SYNC=1，双站数量校验使用 CPA2SUB2API_EXPECTED_TARGETS=2。一次性服务另行核对。详见[本地复核记录](docs/目录与凭据复核-20261217.md)。本地改动，尚未远程更新。


## 2026-12-17 F 批新源复核

正式源前缀 b1b965abe9dc，候选前缀 56fb171d7865。277 条中 104 条通过终检，173 条未核。本地业务 Compose 已接入同步开关，运行前核对实际环境。详见[F 批新源与双站复核](docs/F批新源与双站复核-20261217.md)。本地改动，尚未远程更新。


## 2026-12-17 G 批双站回读

其他凭据无共同型号时，受限条件下保留原启用凭据的自身历史。G 批终检通过 116 条，161 条未核。两站只读各 261 条，1 条分组不同。候选仍拟停用 26 条，暂缓同步。独立目录检查只选启用线路。明确账号受限的响应进入待核。AnyRouter 无痕独立复核 19 项与历史网页截图转录相同，未回填原批。详见[G 批与双站差异](docs/G批双站回读与目录复核-20261217.md)。本地改动，尚未远程更新。


## 2026-12-17 目录范围与重开核对

带凭据的选型按协议及完整路径核对。终检与本批目录检查共用冷却。声明未排除全部型号但最终仍停用的条目见 inactive_after_declaration，实际重开数查 reopened_final。安装版离线预演通过。G 批仍为旧程序生成的候选，暂缓同步。版本、验证限制和差异见[G 批复核第 7 节](docs/G批双站回读与目录复核-20261217.md)。本地改动，尚未远程更新。

## 2026-12-18 保存密码弹窗与会话分类修复

AnyRouter 的 Too many active login sessions 归类为 session_limit，停止该账号重试并保留队列，不触发 IP 轮换。只有明确 IP 拒绝、Cloudflare 1020/1034 或地区不可用才进入跨国低延迟健康节点选择，并对当前账号最多重试一次。

保存密码登录流程现在区分前台短暂丢失与字段确实不可用。lost_foreground、lost_omnibox_focus、timeout 等传输故障会记录 password_picker_deferred，保持弹窗状态未完成并在下一轮重试，不再误记为 field_unavailable。共享 GUI 在停止任务前先处理子进程输出队列，再写中断快照，快照中的成功/失败计数与账号结果保持一致。

验证记录：agentrouter-checkin/tests/run-tests.ps1 -NoUi 通过 65 项门禁，保存密码回归 977 项。真实站点登录仍需单独使用可见 Chrome 无痕窗口取得运行日志证据。

## 0.21 与本地上下文守卫/CC Switch 的边界（2026-12-19）

本项目的 Sub2API/runtime 负责上游账户路由。本段记录 2026-12-19 当时的本机守卫设计。2026-12-26 的源码复核更正了 session_turn_limit_exceeded 的处理方式，现行边界见 0.23 与当天诊断记录。

## 0.22 上下文守卫与上游错误协作的历史记录（2026-12-20，硬限额规则见 0.23）

本轮未修改本仓库调度代码：`remap_priority`/`domain_buckets` 的严格优先级分桶是同域名多 Key 冗余的原有设计（`tool.py` 的注释说明）。Sub2API 只调度最小 priority 桶，同桶失败/冷却后才降桶；输出后 `stream_failed_after_output` 不能重放。cpa-injector 使用两级缓冲：历史 `bufferModels` 依据最小轮次选择模式；重新发生输出后断流的模型升级到 `bufferAlwaysModels`，缓冲请求在内容交付前失败才重试。CCR 持久 store 与 retrieve MCP 的实现属于本机 cpa-injector。本轮没有修改本仓库调度代码、部署配置或 VPS。详见 [上下文守卫与上游自动轮换协作](docs/上下文守卫与上游自动轮换-协作说明-20261220.html)。如需改本仓库代码，必须 GitHub push + Docker Hub 镜像 + VPS 重建容器后生效。

### 2026-12-20 过滤器资源保护衔接

`cpa-injector` 的完整缓冲模式现在会在响应超过 `CPA_FILTER_RESPONSE_SPOOL_THRESHOLD_BYTES`（默认 8 MiB）后落到本机 0600 临时文件，并在完成、重试、取消或异常时清理。Sub2API/runtime 不读取该文件，也不改变账号调度、priority 分桶、session sticky 或输出后不重放规则。

该改动只发生在 Codex → cpa-injector → CC Switch 的本机前置层。当前仓库没有修改、没有生成新镜像，也没有部署 VPS。

### 2026-12-20 本机过滤器续做回执

09:38 UTC 再读过滤器 HTTP health 为 filterVersion=20、state=filtering、activeRequests=4、contextGuardSignals=2、原生压缩请求/完成=2/1。仍有在途请求，不能把未完成的压缩计作成功。本回执仍只代表本机过滤器。

2026-12-20 08:24 UTC 本机过滤器 CLI 与 HTTP health 均报告 filterVersion=20、state=filtering、守卫启用、bufferMinTurns=60，当时有 6 个活动请求。此前的自动重载流程已完成，本轮没有手工重启。完整本机 Node 回归通过 113/113，Windows PowerShell 5.1 工具箱写回回归通过。有效 overflowAt=95，overflowModel 为空，真实上游切模尚未验收。这是 cpa-injector 本机证据，不代表本仓库代码已修改或 VPS 已部署。本轮未改 Sub2API 调度逻辑、部署配置或线上容器。

## 2026-12-20 CPA 证据与 ARM2 路由边界

本轮 CPA 证据使用 A/A′/B 并集，H/M 仅用于审计。26 个凭据在线检测成功，257 个未核验，5 个站点网页登录未完成。ARM2 的 Invalid OpenAI base URL 根因是默认 http://official-cpa-runtime:8381/r/<route-id> 只在 ARM1 Docker 网络内可解析。详见 docs/CPA与Sub2API本轮证据及双站路由-20261220.md。本轮未上传、未重启、未部署、未上线。


## 2026-12-20 17:27 UTC 全项目收尾审计

- 过滤器菜单 12 已改为运行与 npm test 相同的完整 Node 回归，覆盖 filter、retry、dashboard、context guard、compression/CCR 和动态 GitHub 上游同步测试。旧菜单 1–18 行为保留，新增菜单 19–24 不变。
- 本轮验证：npm run check 通过，npm test 117/117 通过；Windows PowerShell 5.1 工具箱写回测试通过；python -B -m unittest discover -s tests -v 48 项通过、5 项按环境跳过。跳过项需要本地 CPA 适配器二进制，不能写成端到端通过。
- 当前本机过滤器：filterVersion=20、state=filtering、contextGuard.enabled=true、turnLimit=90、inputItemLimit=800、bufferMinTurns=60、bufferModels=gpt-6.3-astra、bufferAlwaysModels=gpt-6.3-astra、compression.enabled=true、CCR 开关为 true、activeRequests=2。仍有在途请求时不手工重启，待守护进程在 activeRequests=0 后安全重载。
- 当前限制：overflowModel 为空，只有离线 mock 切模验证，没有真实上游切模回执。Sub2API 未发送可关联账号指纹头，accountPolicies 为空，当前学习只能按模型/窗口证据工作。真实 Codex 新会话尚未观察到带 omniroute_ccr_retrieve 工具声明的请求，CCR 现场命中仍待观察。
- 在线核对的官方仓库 main HEAD 为 cpamp 4e38f377599b303cf08af63d6d2a98ea0c67a1cc、CLIProxyAPI eaa493953b0e41801e6db03d7deda2367e3f0bab、Sub2API fd2cd2e02eb9d99059b4f32a175a044f060eb21f。这些只作审查快照，未写成运行时硬编码依赖。Magpie 两个仓库当前缓存与远端 HEAD 一致。
- 本轮未修改 Sub2API/CPA 服务端、VPS 配置、Docker 镜像或远程仓库，也未把本地合成测试当作真实上游长期恢复证明。


## 2026-12-21 AgentRouter Gemini 协议与请求头修复

针对 `agentrouter.org` 的 Gemini 模型，实测：`GET /v1/models` 可列模型（Codex 页能拉取），`GET /v1beta/models` 为 404（CPAMP Gemini Picker 必然失败），`POST /v1/responses` 返回 503「无可用渠道」；换用**完整 Codex CLI 请求头**（user-agent / originator / version / accept）走 Gemini 原生 `v1beta/models/...:generateContent` / `:streamGenerateContent` 返回 200。旧的 GeminiCLI 头返回 401。`base-url` 用裸 `https://agentrouter.org`，不要加 `/v1beta`；`x-goog-api-key` 由 CPA Gemini executor 自动设置。模型元数据、`priority: 20`、`weight: 1`、`request-scoped-errors` 原样保留；21 个 AgentRouter Gemini 条目的 headers 全部同步为手改模板，**Codex/Claude/OpenAI 及其他参数不动**（Codex 上游 117 条，AgentRouter Codex 21 条 priority 15）。

生成器新增 `apply_agentrouter_gemini_headers()` 仅在最终写出前同步 AgentRouter Gemini headers；不是一次性手改。完整离线生成验证输出有日志 `[AgentRouter Gemini] 仅同步 Gemini 类型请求头...`。旧的会删 Codex 模型/换账号的 `apply_agentrouter_gemini_native` 已删除。21 条账号中实际仅 2 条返回 200，其余 19 条为上游分组无渠道（按用户要求保留账号，不擅自删）。完整图文教程见同文档《VPS全链路部署与故障排查》第 45 章：`docs/VPS全链路部署与故障排查-20261209.html#agentrouter-gemini-20261221`。

边界：正常联网生成才会刷新动态契约；本次验证用了 `--offline --allow-cached-contracts`，不宣称已与最新 GitHub 全部参数对齐。VPS 自动更新只覆盖镜像与 config-sync，不改 `/opt/deploy/config.yaml`；源配置文件由所有者手动上传，本次未自动动 VPS。此前擅自改 Codex/VPS 的操作已全部回滚。

## 2026-12-21 GPT-6.3 Astra Persistent 多上游兼容（official runtime）

本轮针对 `gpt-6.3-astra` 的 Persistent 请求返回 400 做了跨上游兼容。Sub2API 错误 #55239、#55232 显示 `CPA-Codex` group70 的 apifuli 账号返回：

```text
level "disabled" not supported, valid levels: low, medium, high, xhigh, max
```

根因是 Codex UI 的 Persistent 在 Responses 线上使用 `reasoning.effort="disabled"`（可能同时带 `reasoning.experimental.persistent`）；apifuli 不接受该 wire value。Sub2API 的 `openai_reasoning_effort_policy.go` 只有在分组设置 `max_reasoning_effort` 后才对 GPT-6.3 的 `disabled` 做上限转换；当时 group70 的该字段为空，于是原值透传到 apifuli。不能为了 apifuli 把整个分组的上限设为 max，否则其他支持 Persistent 的上游也会被一起降档。因此修改只放在本仓库自己的 official runtime，不改 Sub2API、CLIProxyAPI、CPAMP 的源码。

### 修复：按固定账号 route 的兼容回退

已推送 `master`，提交：[925867b feat(runtime): support mixed GPT-6.3 Persistent upstreams](https://github.com/HyskoaMorroh/cpa2sub2api/commit/925867b6b2ad7825aaf60ea13813b6af1f4016c5)。

修改文件：

- `official_cpa_runtime.py`
  - 新增 `_persistent_effort_fallback_body(body, error_body)`：仅当 HTTP 400、错误正文同时含 `disabled` / `not supported`、模型名含 `gpt63`（在去掉 `.` 和 `-` 后判断）、顶层 `reasoning.effort` 为 `disabled` 时，将 `effort` 设为 `max` 并移除 `reasoning.experimental.persistent`；其它情况返回 `None`。
  - `OfficialRuntime.__init__` 增加 `_persistent_downgrades` 集合，key 为 `(bundle["sha256"], route_id, registered)`。
  - `forward()` 第一次**原样发送**请求；仅在收到符合条件 400 后，针对当前请求重试一次并把该 route/model 记入缓存；后续相同 route/model 预先转换。bundle 重载产生新 sha 后缓存自动失效。
  - 提取共用 `_stream_response(request, upstream)`，普通成功和兼容重试都走原流式返回语义，不把 SSE 缓冲成整包。
  - 成功重试日志：`[runtime] route <route_id前12位> rejected Persistent effort=disabled; retrying this request with effort=max`。
- `tests/test_persistent_effort_fallback.py`
  - 覆盖“兼容上游收到原始 `disabled` + `experimental.persistent` 且只调用一次”；
  - 覆盖“不支持上游返回指定 400 后用 max 重试成功，同 route 后续直接兼容，不重复撞 400”。

行为边界：

- 支持 Persistent 的上游：请求与以前完全一致，原生能力保留；
- 不支持的上游：以前必然 400，现在同一请求用 max 重试恢复可用；
- 其它模型、其它上游、普通 effort、账号、priority、weight、headers 和 `config.yaml` 不变；
- runtime 不会修改分组上限；没有删账号或全局降档。`Ultra` 仍由 Codex 客户端解析（本机模型目录 `multi_agent_reasoning_effort=xhigh`，实际发送 `xhigh`），不因 max 上限失效；
- 该方案是兼容回退，不是让 apifuli 原生支持 Persistent，也不是调度器级的“只选支持账号”。严格持久原生仍需要上游支持或 Sub2API 调度器账号级能力过滤。

### 测试、发布与自动更新实测

- 本地：新回归 2 项通过；runtime pinning/watch 8 项通过。
- GitHub Actions [run 50774955542](https://github.com/HyskoaMorroh/cpa2sub2api/actions/runs/50774955542) 全绿：Python 3.9/3.12/3.13、resolve、build、config-sync 全部 success。
- Docker Hub：`swhesong/cpa2sub2api:latest` 已更新，image label `org.opencontainers.image.revision=925867b6b2ad7825aaf60ea13813b6af1f4016c5`，amd64/arm64 均构建；`swhesong/cpa2sub2api-config-sync:latest` 也更新。提交基于干净发布分支，没有混入旧工作目录的未提交改动。
- VPS 自动更新（CST）：17:56–18:07 GitHub 推送/构建/推送完成；18:35:07 updater `candidate images pulled; running config-sync release preflight`；18:35:19 `preflight passed; promoting candidate images`；runtime/config-sync 自动 Recreated/Started；18:36:44 `promoted latest successfully; release ready for 2cc087cd786472ea07682a5128520a055d2534158a6d14ee7e9a5b15631fe36f`；18:36:58 只读复核容器 running/healthy、两个容器 revision 均为 `925867b…`、config-sync `status=ready`。

这次更新由 VPS 上既有的 `deploy-cpa2sub2api-image-updater-1` 自动完成，**没有手动 pull/restart**。该容器 `UPDATE_INTERVAL=3600`、`RestartPolicy=unless-stopped`，挂载 Docker socket；它只管理 `official-cpa-runtime` 与 `cpa2sub2api-config-sync`。流程为 pull → 比较 image ID → 用当前 `/opt/deploy/config.yaml` 做隔离预检 → 重建 → 等配置同步 ready/runtime healthy → 成功，失败则保持或回滚。它不管理 `sub2api`、`cli-proxy-api`，也不生成源配置。

只读检验命令：

```bash
docker inspect deploy-official-cpa-runtime-1 --format '{{.State.Status}} {{.State.Health.Status}} {{index .Config.Labels "org.opencontainers.image.revision"}}'
docker inspect deploy-cpa2sub2api-config-sync-1 --format '{{.State.Status}} {{.State.Health.Status}} {{index .Config.Labels "org.opencontainers.image.revision"}}'
docker logs --since 2026-12-21T10:30:00Z deploy-cpa2sub2api-image-updater-1 2>&1 | grep -E 'checking remote latest|candidate images pulled|preflight passed|promoted latest successfully|rolling back'
docker exec deploy-cpa2sub2api-config-sync-1 sh -c 'cat /app/state/config-sync-status.json'
```

当前前提：Sub2API 的 `CPA-Codex` group70「推理强度上限」保持 `不限制（跟随请求）`，不能设为 max；18:22 CST 只读 SQL 核对 group70 `max_reasoning_effort` 为空、`max_reasoning_effort_over_limit=downgrade`，28 个 active OpenAI 分组全部不限制。若设为 max，Sub2API 会在到达 runtime 前把 Persistent 改为 max，runtime 无法看到原始值。

范围：已验证代码、Actions、镜像自动发布和容器健康；未在本轮另发真实 Codex Persistent 请求做端到端业务验收。cpa-injector 本轮无代码变更，其 `thinking.levels` 仍不含 disabled；问题不在生成配置。

完整图文见同文档《VPS全链路部署与故障排查》[第 46 章](./docs/VPS全链路部署与故障排查-20261209.html#gpt63-persistent-20261221)。

本轮相关的 **CPA-SmartFilter 不需要修改或重新打包**：它是独立的 Windows 本机过滤器入口，只做前置过滤、上下文守卫和流重试，不包含 cpa2sub2api 的 official runtime，也不负责把 `reasoning.effort="disabled"` 改写为 max。按固定账号 route 的兼容在服务器 runtime；继续使用当前 EXE 即可，模型刷新、配置修复、上下文守卫等既有功能不受影响。


## 2026-12-21 上游源码提交一致性

发布工作流的 resolve job 选择 CPA 最新正式 release、Sub2API HEAD 和 CPAMP HEAD，并输出各自的 40 位 commit。契约检查现在把这三项提交作为显式 ref 传入 `verify_contract(current=True)`，检查报告中三项 refs 必须与 resolve 输出逐项一致。运行时 CPA 二进制与 config-sync 的 CPA/CPAMP pin 因此由同一份解析结果验收。

`tutorial.html` 已加入 push 与 pull-request 的文档路径忽略清单。文档单独变化不会触发运行镜像工作流，代码同批变化仍会触发。tag、定时和手动触发行为保持原状。

在线版本核对快照（2026-12-21）：[CLIProxyAPI v8.1.35](https://github.com/router-for-me/CLIProxyAPI/releases/tag/v8.1.35)、[Sub2API v0.2.31](https://github.com/Wei-Shaw/sub2api/releases/tag/v0.2.31)、[CPAMP 稳定版 v1.14.14](https://github.com/cpamp-hq/cpamp/releases/tag/v1.14.14)。运行和构建仍动态解析提交，不把这些版本写成固定运行依赖。

本地回归代码已加入三源提交对齐、陈旧 ref 拒绝与 tutorial 文档路径过滤测试。本地改动，尚未推送或部署。

## 2026-12-21 official runtime 上游超时与不完整流保护

`official_cpa_runtime` 的上游 HTTP 客户端现有有界连接和读空闲超时，同时保留无限制的总响应时长，避免合法长生成被总时长阈值截断。默认连接超时为 30 秒，默认读空闲超时为 300 秒。可在 runtime 环境配置 `CPA2SUB2API_UPSTREAM_CONNECT_TIMEOUT` 与 `CPA2SUB2API_UPSTREAM_READ_TIMEOUT`，单位为秒，最大值为 3600 秒；非法、非有限或非正值回退各自默认值。

连接失败或响应头到达前超时返回 503，并通过 `finally` 释放活动请求租约。响应头已发出后发生读超时或传输中断时，runtime 关闭不完整流并记录脱敏错误类别，不发送第二个 HTTP 状态，也不重放已开始输出的内容。消费者应将缺少完成事件视为流失败并按已有有限重试策略处理。

`.env.example` 与 `docs/official-cpa.compose.example.yml` 给出参数入口。部署用 `.env`、`docker-compose.yml` 和上游配置没有在本轮修改。定向本地测试覆盖参数校验、无总时长限制、首部前连接超时释放租约和首部后不完整流关闭。真实上游、VPS、镜像发布与端到端 Codex 调用未验证。本地改动，尚未推送或部署。

## 2026-12-22 路由错误证据与持续审计补充

official runtime 现在对 `/r/<40位route_id>/...` 路由的上游响应统一保留 `x-cpa-route-id`，包括上游 4xx/5xx、Persistent 兼容重试失败和图片规范化重试失败。该值以已认证的 `/r/<route_id>/` 路径为唯一权威来源，若上游伪造或返回旧的同名响应头，runtime 会先移除再写入正确 route digest。它只用于本机过滤器按窗口/模型关联脱敏限制证据，不包含账号名、API Key、Cookie、管理密钥或令牌。成功流此前已有该响应头，本轮补齐的是错误返回路径。

定向 `tests.test_official_runtime_request_errors` 为 11 项通过，新增断言确认 502 错误仍携带路由摘要。全量 `python -B -m unittest discover -s tests -q` 为 84 项通过、5 项跳过，退出码 0。跳过项属于本机缺少 CPA 适配器等环境限制。

本轮只修改本地 runtime、测试和文档，未推送远程仓库，未构建或发布 Docker 镜像，未修改 VPS/生产配置。

## 2026-12-23 账号快照来源漂移只读审计

2026-12-23 的只读诊断确认 Sub2API 线上 279 个账号仍是旧配置快照：`extra.cpa2sub2api_official_runtime.source_sha256` 全为 `02ab9d5d…`，账号 4170 的 `model_mapping` 仍只有 `{gpt-6.3-astra: gpt-6.3-astra}`；当前 `fsdownload/config.yaml` 已无该模型，canonical source 为 `645435d3…`。VPS 的 config-sync 状态、日志与回执当时没有取得，所以“状态 ready/targets_synced 与旧快照并存”的原因仍需现场核对，不能从本地推断。

- **现有 `--sync` 读回已经覆盖**：`_differences` 会比较 `extra`（含 official runtime 的 source_sha256 / route_id）与 `credentials`（含 model_mapping）；最终读回仍有 `update` 时 `phase=verify_failed`，`sync_targets` 抛错、config-sync 不会据此写 ready。如果 VPS 运行当前代码，旧快照应让同步失败；优先核对 VPS 的 `/opt/deploy/config.yaml`、config-sync 日志、状态文件和 `sync-report.json`，不要把它误判成读回不检查 runtime 字段。已加回归测试固定该检测。
- **只读审计工具**：扩展 `account_parity.py` 的 `compare`，可比较 `runtime_source_sha256` / `runtime_route_id`，并支持 `--expected-source-sha256`、`--expected-source-config`（按当前 config 计算 canonical digest）或 `--planned`（由生成批次提供预期 source），报告 `runtime_source.A/B` 的 `source_matched` / `source_stale` / `source_missing` / `source_not_matching` 与 `route_identity_mismatch`。CLI 不联网、只读本地 JSON：

  ```bash
  python -B account_parity.py --left accounts.json --expected-source-config ../config.yaml --fail-on-stale
  ```

  `--fail-on-stale` 在任一被审计账号没有预期 source 时退出 1；把管理接口的只读账号响应保存成 JSON 即可直接传入。完整字段、单快照/双站用法和证据边界见[账号快照来源漂移只读审计](docs/账号快照来源漂移只读审计-20261223.md)。
- **状态可观测性**：`config-sync-status.json` 在 `ready` 且本轮回执的 `source_file_sha256` 与当前原始 config `sha` 一致时新增 canonical `source_sha256`；不改变成功条件、`LAST_SYNCED_SHA` 或 `targets_synced` 的语义。

本地改动，尚未推送、构建镜像或部署 VPS；未修改 `.env`、生产配置或 `cpa-injector`。`account_parity.py` 当前不在 Docker 镜像 COPY 列表内，属于仓库/运维侧只读工具；`config-sync/entrypoint.sh` 的状态字段也需下次重建 config-sync 镜像后生效。旧 mapping 只是 compaction 被固定到 4170 的路径条件，不是 `invalid_prompt` 的充分原因；清掉快照后仍需复测。


## 2026-12-25 默认生成保留停用占位
CPA-injector 的本地候选现保留纯占位为停用状态。接收前仍需验证生成契约与当前运行时 revision，确认启停差异、账号映射和目标站只读回查。未远程更新。见 [输入验收说明](docs/默认生成零权重占位修复-20261225.md)。

## 0.23 上游限制观测与动态契约更正（2026-12-26）

- 更正 0.15、0.21 与 0.22 中沿用的固定轮次数和自动 session 轮换说明。当前 session_turn_limit_exceeded 是明确的会话硬拒绝，过滤器记录并在后续请求前按已学习策略触发原生压缩，不自动换 session ID 重放失败调用。自动换 ID 可能丢失服务端上下文或重复工具调用。
- 明确 Maximum of N items allowed in input 后，过滤器按模型及可识别账号记录精确证据。常规守卫预先发压缩信号。命中上游硬拒绝时最多一次裁剪历史并保留连贯尾部重试。输入项限制不触发图片压缩。
- 图片处理分离于上下文输入项限制。只有上游明示单图字节上限且内嵌图片实测超限时才缩小超限图片。没有大小限制时原请求体直连。远程图片 URL 保持原样。
- 2026-12-26 22:02 UTC 的只读 GitHub 复核得到 [CLIProxyAPI 最新 release](https://github.com/router-for-me/CLIProxyAPI/releases/latest) 在 22:02 UTC 为 v8.1.38/commit 41c5a700726273757b3b754fea054f6ebc31e68d，当时 main head 相同。[CPAMP main](https://github.com/cpamp-hq/cpamp/tree/main) 为 0b7a8c15a198f840da35a5f7fcde92069b270585，[Sub2API main](https://github.com/Wei-Shaw/sub2api/tree/main) 为 c14f577e87fa1fcea28d9b4c1a88f17658d03ae6。后续构建动态解析 CLIProxyAPI 最新 release 与其余两个项目的 main，然后校验解析 commit 和生成契约一致。这里的 SHA 是一次核验记录，不是运行时固定 pin。
- 这次只修改本机源码、测试和文档。没有推送、构建或部署镜像，没有修改 VPS 配置文件。

## 2026-12-27 逐站目录并集与下游候选复核

规则前审计有 24 组完整在线目录，176 条站点类型模型项。规则后隔离候选含 239 个配置条目、288 个凭据和 700 条模型注册。下游候选 288 条路由中 245 条启用、43 条停用，814 条映射中 803 条启用。账号同步、VPS 文件和运行时均未更改。详细边界、版本快照和差异工作簿见[本轮复核记录](docs/逐站目录并集与下游路由候选复核-20261227.md)。

## 0.24 2026-12-27 上游限额观察与图片直连边界

任务书中的 1000 input 项、105 次模型回复、HTTP/2 流中断和最长流时长属于不同故障。输入项和会话轮次由 cpa-injector 的上下文守卫学习和提前压缩。图片处理不参与这两种恢复。

official runtime 只在上游明确拒绝单图字节上限、且请求中至少有一张超限内嵌图时做有损压缩和条件重试。没有明确单图上限时保持原请求体。远程图片 URL 不抓取、不改写。总请求体字节、分辨率上限、普通 400 和“没有图片大小限制”等文案不会触发压缩。

2026-12-27 19:40 UTC 核验的 CLIProxyAPI release 为 v8.1.39，提交 3fd0027da3ff6dd85e2f8d9e5d07a7c0e0908789。Sub2API main 为 efc24fdc0bc22376cb0c5652960c4637269155b9。CPAMP main 为 f911170fc74c24216ad8bb68178b5e06ee551b17。此处为日期快照，构建解析仍动态跟随在线 release/main 并验证相同提交，不把 SHA 固定成永久版本。

Python 3.14 完整 unittest 现为 105 项全部通过、0 项跳过。此前 6 项依赖 CLIProxyAPI 二进制的环回用例，已使用由 GitHub 最新 release 动态解析并构建的临时测试二进制补跑。代码、README 与 VPS 教程均为本地改动，未修改 .env、生产 config.yaml、docker-compose.yml、nginx.conf 或 VPS，也未发布镜像。详见 [本轮限额与图片回退记录](docs/Codex断流限额与图片回退-20261227.md)。

## 2026-12-28 一次性双站生成与并发一致性

一次性服务默认只生成本地文件，不同步账号也不激活 Runtime。显式双站同步时，两站共用同一有效并发计划，依次取 CLI --concurrency、settings.json 的 default_concurrency 或默认 3。目标失败会停止流程，但不构成跨站回滚。细节见[一次性双站生成与并发一致性](docs/一次性双站生成与并发一致性-20261228.md)。本地改动，尚未远程更新。


## 2026-12-29 · v40 请求诊断

本地改动，尚未远程更新。过滤器 v40 在改写历史前固定会话和窗口，按本轮响应渠道核对容量，区分主动折叠、拒绝后折叠和原生压缩。图片先传原图，仅在明确单图字节限制且可安全重发时尝试一次。网关仅在兼容回退完整成功后记忆参数。运行版本以工具箱第 9 项为准。缺少 completed 状态的 response.done 不计成功，原样保留且不重发。超长未闭合 SSE 帧转直通，下一帧恢复解析。 [五项目依据和操作说明](docs/Codex-v40-五项目联查-20261229.md)


## 2026-12-29 网页、在线目录与候选核对

本地改动，尚未远程更新。E 版以本凭据本批完整目录为先，其次核对同站、同端点、同协议、同权限范围的完整代表目录，多份取交集。503 或不完整回执不视为成功。无适用新证据时只回退本人合规历史或原有启用型号。明确拒绝、停用、零权重和全量排除不据此重开。 同筛选差异 37 项，27 项人工独有均未生成。候选 184 条启用、106 条停用、446 条启用映射。仅 CCLL 登录核验通过。[E 版核对](docs/模型采集与候选核对-20261229.md) · [双站回读](docs/双站分组与调用核查-20261229.md)

### 早批记录（B、C 版）

本地改动，尚未远程更新。以下为北京时间 2026 年 12 月 29 日的独立批次，旧批数据仅供追溯。 网页和在线目录取并集后共 146 条。全站重算后下游 184 条启用、106 条停用，启用映射 452 对。本批代表目录按组取交集，历史凭据目录仅供自身使用。仅本地转换，未同步。c 版已合并通过核验的公开页和登录页，按站点及类型去重共 188 条，31 站网页状态见逐站覆盖表。桌面《CPA-差异与缺证逐型号复核-20261229.xlsx》逐项列出 37 条差异、239 条缺证原名及 452 条启用映射。详见[本轮来源、异常与交付位置](docs/模型采集与候选核对-20261229.md)。


### 凭据来源复核与登录复测

gogo 新增 5 条 Gemini 凭据不再借用站点旧目录，均以零权重停用。Jarvis、OpenMinds、OmniAI 的原有凭据不再借用其他凭据的历史目录。明确拒绝、停用、零权重或全量排除不能凭历史重开。

67 项差异中，仅程序 40 项有 10 项启用，仅人工 27 项有 9 项启用。后者涉及 13 条凭据与型号记录。来源表列命中依据，历史网页及代表范围均不能证明该凭据本轮实测可用。


## 2026-12-29 · v43 原会话保护

本地改动，尚未远程更新。详见[断流、次数限制、按需图片压缩和观测台验收](docs/Codex-v43-原会话断流与压缩保护-20261229.md)。运行版本以状态查询为准。


## 2026-12-29 · v44 本机过滤器

[本地工具提议恢复、观测台停机与原生压缩计数](docs/Codex-v44-本地工具提议与停机核验-20261229.md)。第 25 项查看本地诊断。仅扫描本地日志可在过滤器目录运行 node codex-observer.cjs scan --local-only。当前进程版本以状态查询为准。


2026-12-29 · [原文保护、渠道标识与图片重试检查](docs/Codex-v44-本地工具提议与停机核验-20261229.md)。本地改动，尚未远程更新。网关只读预览检查运行配置与信任范围。过滤器 v45 候选隔离在线构建 314 项通过，覆盖连续用户消息、工具链、并发计数、HTTP 524 等待边界和观测台误报。网关已补图片重发后连接异常的防重复标记，运行版本请用工具箱 9 核对。

工具箱第 25 项按请求统计 HTTP 524，区分普通、原生压缩和旧记录未知，单列原生压缩失败和重试恢复。停止原因分为等待预算、总期限、次数上限及未知。旧日志缺少等待明细时显示证据不足。只读诊断无需重启。网关本地回归 155 项通过，在线核验 25 条来源记录。待上传 Compose 已传递普通流、图片流和图片非流保活参数，构建核对上游配置范围。首个响应头前的 524 仍需单独排查。


## 2026-12-29 双站分组与客户端调用核查

2026-12-29 13:14 UTC 含停用组回读。两站各 282 条托管账号，使用相同的共享 HTTPS 路由。分组 92 条一致、117 条确认不同、73 条关联未知。快照 153 的启停与调度不同。目标 gpt-6.2-sol 每站 15 条 Codex 精确映射通过可见调度条件。ARM2 尚缺本站客户端实测，暂不能确认故障原因和账号参数完全一致。 [E 版核对](docs/模型采集与候选核对-20261229.md) · [双站回读](docs/双站分组与调用核查-20261229.md)

ARM2 已按 `gpt-6.2-sol` 精确筛查 2026-11-29 16:26:51 至 2026-12-29 16:26:51（UTC）的后台错误列表，两段均为 HTTP 200、0 条匹配。该结果仅覆盖所查列表，ARM2 真实客户端调用仍待验收。 [图文核查口径](docs/VPS全链路部署与故障排查-20261209.html#arm2-request-errors-20261229)

### 早批记录（08:29 UTC）

本地改动，尚未远程更新。按未删除组复核，ARM1 有 8 组，ARM2 有 6 组。6 个同名组中 4 个成员不同，2 个成员相同。计入缺组后，282 个账号中 190 个分组关联不同，92 个相同。第 4 组还存在启停差异。

两台容器使用同一代表账号查询免费目录，均返回 HTTP 200，各 3 项，含 gpt-6.2-sol。ARM1 客户端于 07:14:12 UTC 单次调用 /v1/responses，HTTP 200，返回模型与请求相符，状态 completed，输出 OK。ARM2 尚未发送推理请求，缺少已确认归属本站的客户端授权。

使用下游 account_parity.py 的 group_audit 区分缺组与缺成员。当前源码回归 163 项，157 项通过、6 项跳过，无失败。

[双站分组与调用核查](docs/双站分组与调用核查-20261229.md) · [图文步骤](docs/VPS全链路部署与故障排查-20261209.html#arm-group-audit-20261229)


## 2026-12-31 DeepLX 与目录验收

[查看本批回执、脱敏排障命令和未完成的双站验收](docs/目录完整性与DeepLX排障-20261231.md)。

## 2027-01-01 最终功能差异审计与验收

本轮以最新 CLIProxyAPI v8.2.0、CPAMP v2.0.3、Sub2API v0.2.34 及六个离线参考项目为对照，完成 cpa-injector 与 cpa2sub2api 的最终功能差异审计、上游兼容修复、自动更新与远端验收。主要结论：

- cpa-injector v61（`ca3f618`）兼容 Pirten 1.14/1.15 的 `sessionLimit` 动态正则，识别 80 轮、95 次、旧 100 轮/次与 250K；测试同步修复 `e3c50f2` 后 CI 与隔离构建均为 447/447。
- cpa2sub2api `97f89e5` 纳入 v8.2 管理 API 迁移、GitHub API 限流时官方 release 页回退、发布就绪时间戳屏障、准入锁竞态修复与 config-sync 实例身份校验；相关 64 项测试通过（2 项按环境跳过），在线契约 25 条通过。
- ARM1 官方 updater 自动完成 runtime/config-sync 从 `57972c2` 到 `97f89e5` 的预检、排空、切换与验收；新 runtime 运行 CLIProxyAPI v8.2.0 `96d7d7bb`、193 路由，config-sync 就绪并完成目标同步。两端 filter 自动升级到 v61，Nginx 配置哈希未变。
- “完全代替参考项目”只能在请求路径的压缩、轮次/额度信号、同会话恢复、流式重试、图片回退、观测与动态更新范围内声明；独立客户端、终端/桌面接管、完整管理前端与 `magpie-turn-window 0.7.0` 固定版本例外仍是明确边界。详见 [最终功能差异审计与验收](docs/最终功能差异审计与验收-20270101.md)。
