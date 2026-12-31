# 模型处理规则（2026-12-10 现行唯一版本）

> 2026-12-31 · 远程 Responses 过滤器上线（ARM1）：独立 `cpa2sub2api-filter` 镜像每次构建从公开 `HyskoaMorroh/cpa-injector` 最新 `main` 动态检出并在 CI 内完成 `npm ci`/`npm run build`/`npm test`；`cpa2sub2api` 推送或 cpa-injector 的 `repository_dispatch` 都会更新该镜像。Nginx 将 Responses 普通 HTTP/SSE 路由到 filter（WS/OPTIONS 直连 Sub2API，filter 不可用回落），Sub2API 透传内部证据头且 Nginx 仅对客户端隐藏。生产 filter 容器内端口 18080（上游 `http://sub2api:8080`），默认 profile 为 `vmqfox,official-cpa`。详见 [动态引用 cpa-injector 与独立 filter 镜像](docs/动态引用cpa-injector与独立filter镜像-20261231.md)。

> 2026-12-31 · 自动更新失效与最高容错修复（新镜像已发布）：旧 `config-sync`/`image-updater` 被 profile 排除后停止，旧更新器又跳过同 revision 重建，runtime 停在旧二进制；手动直连 rebuild 未 pin 意外生成新契约，先后触发 `source_binding_mismatch` 与 `binary_commit_mismatch` 两次 503。新四文件启用 `official-cpa` 默认 profile、`ALLOW_SAME_REVISION_REBUILD=1`、runtime/config-sync `pull_policy: missing`、one-shot 独立 profile；新镜像含直连 pin、更新器候选校验/隔离预检/事务/自愈/回滚。详见 [自动更新失效与最高容错修复](docs/自动更新失效与最高容错修复-20261231.md) 与 [图文教程第八部分](docs/VPS全链路部署与故障排查-20261209.html#vps-incident-20261231)。

> 2026-12-31 · [原会话断流、图片与镜像核验](docs/原会话断流、图片与镜像核验-20261231.md)。本地改动，尚未远程更新。实际部署前要核对主镜像与 config-sync 的修订、源码标签、二进制提交及配置。预检后发现活动请求或输入变化时保留原服务。正式健康核对 binary_commit、expected_commit、consumer.commit 与本次构建。 更新器本身也需要核对镜像修订，不能仅凭容器运行判定已升级。 直接重建按当前镜像二进制绑定来源，激活前复核批次提交。

> 本地改动，尚未远程更新。过滤器 v38 仅对空正文且有有效等待时间的 HTTP 429 新增有限退避。输入项折叠前检查整条工具链，缺失、重号、类型不匹配或包含附件时保留原请求。两端图片回退都识别单个输出项。已出现工具项时不因图片或输入项超限重新发送。运行版本以工具箱 9 为准。


> 2026-12-28 更新 · 本地改动，尚未远程更新。原图直连，明确单图超限且无输出才允许回退。跨层去重需透传 x-cpa-image-retried，渠道识别需可信 x-cpa-route-id。运行版本按工具箱 9 核对。 [连续性、验收与回退](docs/Codex连续性与图片按需回退-20261228.md)。v36 增量包括可选的 turnWindow 窗口规划、流开场预算关联、退避策略恢复与图片重发保护，详细开关见链接。

> 本文件取代此前所有模型规则说明。旧文件中的“只保留文本模型”“排除 image/embedding”“flash 整类删除”“无证据回退全量目录”等说法全部作废。

## 1. 五类证据

| 标记 | 含义 | 来源 |
|---|---|---|
| A | 网站公开/登录模型清单 | 网站模型页、登录后页面 |
| A′ | LinuxDo 运营截图清单 | 网页采集失败（非人机验证）后，按站点和类型读取配置的截图 OCR；不是登录回执 |
| B | 在线检测清单 | `/v1/models`，带站点真实请求头 |
| H | 历史证据 | 上次成功检测/网站清单 |
| M | 人工对照材料 | 用户提供的 PDF、DOCX 或截图，仅用于偏差核验 |

## 2. 处理总原则

```text
A / A′ / B / H 按矩阵条件取并集；M 只用于偏差核验
→ 按 host + section 对应类型过滤
→ 按系列/家族取最新两代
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
→ 全段共用该模型证据
```

优先级：

```text
本 Key 自己成功 > 同站其他 Key 成功 > A/A′ > H > placeholder
```

不删除上游、Key、整个 section；充值或恢复后自动提高优先级。

## 5. 无证据与人工证据

没有符合矩阵条件的 A/A′/B/H：

```text
cpa-disabled-placeholder
weight: 0
excluded-models: ["*"]
```

人工 PDF、DOCX、截图和工作簿只用于差异审计。不得把 M 文件里的模型名写入生成候选；缺少 A/A′/B/H 时按矩阵生成 placeholder。

## 6. 404

```text
404 model_not_found
→ 该 Key-该模型 24 小时 TTL
→ 到期重试
→ 不删除上游
→ 不删除 Key
```

上面的 24 小时用于目录探测。Sub2API 处理实际请求时，启用的官方路由导出默认 3 分钟的模型级 404 冷却。匹配 model_not_found 等规则时，仅暂停该账号上的该模型。停用路由不导出冷却规则。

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
| Codex | astra/sol/terra/luna/vega/新后缀 | 每系列最新两代 | generic 同主代；-agt/-any 双名 |
| Claude | opus/sonnet/haiku/mythos/fable | 每家族最新两代 | 旧代下限；haiku 不是低档 |
| Gemini | argon/carbon/hydrogen/neon/pro | 每系列最新两代 | flash 只保留最高等级 |
| OpenAI 兼容 | OpenAI/Claude/Gemini 家族 | 按家族分别两代 | 一站一条，多 Key 在 api-key-entries |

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
OPERATOR_LISTING_SITES=runanytime.hxi.me,api.facai.cloudns.org
```

截图目录：

```text
operator-listings/
  runanytime.hxi.me/
    codex-api-key/
      screenshot.png
  api.facai.cloudns.org/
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
| freegg.app/codex | 19 | B=1 `gpt-6.1-sol` | 全段共用 |
| ai.chatflowsai.com/codex | 7 | B=2 | 用 B；低优先级 |
| ai.chatflowsai.com/claude | 7 | 当前无效 | H/M 或 placeholder |
| api.xingchiapi.com/codex | 5 | B=1，503 | H/B，低优先级 |
| api.xingchiapi.com/claude | 5 | B 失败 | H/M 或 placeholder |
| api666.zzzcoding.org/codex | 5 | 停站，H=4 | 历史过滤 + 停用 |
| apikey.casa/codex | 1 | 带头 200 | 用 B |
| apikey.casa/claude | 1 | 用 B | 正常 |
| apikey.casa/gemini | 1 | 用 B | 正常 |
| gogo.aiqingxiang.xyz/codex | 5 | B=2 | 用 B |
| gogo.aiqingxiang.xyz/claude | 5 | B=9/10 | 用 B |
| gogo.aiqingxiang.xyz/gemini | 5 | 目录有，/v1beta 503 | 保留目录、低优先级，等账号 |
| k40.shengqainbang.cn/codex | 3 | B=4，429 | H/B，低优先级 |
| k40.shengqainbang.cn/claude | 6 | B=6，403/429 | H/B，低优先级 |
| keyruo.com/codex | 1 | B=1 | 用 B |
| keyruo.com/claude | 1 | 429 | H/M 或 placeholder |
| openminds.one/codex | 5 | B=2 | 用 B |
| sub.omniai.cc/codex | 3 | B=2 | 用 B |
| runanytime.hxi.me | — | A′ LinuxDo | 运营清单 + B |
| api.facai.cloudns.org | — | A′ LinuxDo | 运营截图 + B |

## 12. 最终显示链路

```text
A / A′ / B / H 按矩阵条件合并；M 仅用于差异报告
→ 并集
→ 类型过滤
→ 系列/家族两代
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

## 人工截图 OCR 状态

截图 OCR 依赖运行环境提供的 Tesseract 或同名 sidecar。Tesseract 二进制不随项目源码或镜像发布，避免把平台专用二进制和语言包写入版本库。OCR 只提取模型名，仍按类型/两代/低档/flash 过滤。

## 人工截图优先级

现行矩阵只把 LinuxDo 的已配置截图作为 A′ 来源。先尝试该站完整网页目录，只有实际失败且原因不是人机验证，并且站点与类型都有截图记录时才进行 OCR。遇到人机验证时暂停本站，不自动勾选，不执行截图回退。A′ 按矩阵参与证据合并，不因 B 或 H 已存在而跳过。

Sub2API 上游站点页没有上游模型表。cpa-injector 对这些站跳过网页登录，只通过对应凭据执行只读 GET /v1/models 获取 B。Sub2API 前端的 model_mapping 是配置转换后的下游结果，不能当作上游网站清单 A。完整边界见[目录来源与网页采集规则](docs/模型目录来源与网页采集规则-20261226.md)。

## 部署检查

- 仓内 Compose 样例的一次性服务默认仅生成本地文件，不激活 Runtime、不写双站账号。设置 CPA2SUB2API_ONESHOT_SYNC=1 后才显式传入 --all-targets --sync --yes。该双站模式对两站应用同一有效并发值，并逐目标核对 Runtime 代次。常驻 watcher 仍由 CPA2SUB2API_AUTO_SYNC=1 和管理凭据单独控制。详细行为见[一次性双站生成与并发一致性](docs/一次性双站生成与并发一致性-20261228.md)。
- 见 [Compose、后端、反代和健康检查步骤](docs/VPS全链路部署与故障排查-20261209.html#stability-remediation-20261215)。

## 配置同步命令

完整命令见：

```text
配置同步命令.md
```

只改 config.yaml：

```bash
scp <本地>/config.official.yaml root@<VPS>:/opt/deploy/config.yaml
```

config-sync 自动同步；只有更新镜像时才执行 runtime + config-sync 成对 pull/recreate。

## runtime 版本自动对齐

症状：

```json
{"status":"unavailable","error":"official_cpa_binary_commit_mismatch"}
```

原因：config-sync 跟随最新 CPA contract，runtime 镜像里的 CLIProxyAPI 还是旧 commit。runtime 会拒绝启动 consumer，`/health` 返回 503。

自动恢复：

```text
config-sync 读取 /health 的 binary_commit
→ 自动把 release 固定到该 commit
→ 继续同步账号
→ 换上新 runtime 镜像后 health ready
→ 自动清除 pin，重新跟随最新源码
```

更新 runtime 和 config-sync（必须成对）：

```bash
cd /opt/deploy

docker compose pull \
  official-cpa-runtime \
  cpa2sub2api-config-sync

docker compose --profile official-cpa up -d --force-recreate \
  official-cpa-runtime \
  cpa2sub2api-config-sync
```

验证：

```bash
docker exec -it deploy-official-cpa-runtime-1 \
  /CLIProxyAPI/CLIProxyAPI -h | head -1

docker exec -it deploy-official-cpa-runtime-1 python -c '
import json, urllib.request
print(json.load(urllib.request.urlopen("http://127.0.0.1:8381/health", timeout=10)))
'

docker compose --profile official-cpa exec -T cpa2sub2api-config-sync \
  sh -c 'cat /app/state/config-sync-status.json'
```

只改 config.yaml 时不要执行 pull/recreate。



## 核对 ARM1 共享路由的本机监听（2026-12-13）

首次启动或 Runtime 状态卷为空时，release、config-sync 与 `official-cpa-runtime` 要传入同一 `CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL`，指向两站可访问的 HTTPS 根地址。Runtime 的健康检查使用容器内地址 `http://official-cpa-runtime:8381`，通过 `CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN` 设置。

ARM1 的 Nginx 将 /r/ 转到 127.0.0.1:8381。部署目录 fsdownload 中的 Compose 在 official-cpa-runtime 服务上将 8381 仅发布到宿主机回环。管理员可先用 docker compose --profile official-cpa config --quiet 校验文件，再以 docker compose port official-cpa-runtime 8381 核对已部署容器。应返回 127.0.0.1:8381。

Sub2API 的临时目录预览只接收平台、账号类型、URL、密钥和可选模型映射。需要自定义请求头的账号，须从获准的服务端按实际账号参数另验目录。两台站点各自的真实推理、模型输出与承接账号另行记录。


## 2026-12-17 目录与凭据复核

常驻同步默认关闭。启用需显式设置 CPA2SUB2API_AUTO_SYNC=1，双站数量校验使用 CPA2SUB2API_EXPECTED_TARGETS=2。一次性服务另行核对。详见[本地复核记录](docs/目录与凭据复核-20261217.md)。本地改动，尚未远程更新。

## 2026-12-17 677 日志修复部署要求

- 2026-12-17 现场核对只有 `deploy` project；日志里的 `cpa2sub2api-config-sync-1` 是旧容器历史日志。
- `/opt/deploy/config.yaml` 是普通文件（532341 字节，SHA b1b965...）。updater 容器内以 `/deploy/docker-compose.yml` 调用 Compose，必须通过 `.env` 的 `CONFIG_YAML_PATH=/opt/deploy/config.yaml` 使用绝对路径；相对 `./config.yaml` 会被解析到宿主机 `/deploy/config.yaml`。Compose 的 config.yaml 绑定已加 `create_host_path:false`，updater 预检也会先检查文件类型。
- config-sync 传入 `CPA2SUB2API_AUTO_SYNC=1` 与 `CPA2SUB2API_EXPECTED_TARGETS=2`；runtime 传入 `CPA2SUB2API_OFFICIAL_RUNTIME_SOURCE_WATCH=0`，由 config-sync 单独构建和激活。
- `.env` 使用 `SUB2API_MAX_ACCOUNT_SWITCHES=120`、`SUB2API_MAX_ACCOUNT_SWITCHES_GEMINI=40`，并传给 config-sync/release；改后重建 Sub2API。
- 完整复盘：[docs/677日志分析与修复-20261217.md](docs/677日志分析与修复-20261217.md)。


## 2026-12-17 F 批新源复核

正式源前缀 b1b965abe9dc，候选前缀 56fb171d7865。277 条中 104 条通过终检，173 条未核。本地业务 Compose 已接入同步开关，运行前核对实际环境。详见[F 批新源与双站复核](docs/F批新源与双站复核-20261217.md)。本地改动，尚未远程更新。


## 2026-12-17 G 批双站回读

其他凭据无共同型号时，受限条件下保留原启用凭据的自身历史。G 批终检通过 116 条，161 条未核。两站只读各 261 条，1 条分组不同。候选仍拟停用 26 条，暂缓同步。独立目录检查只选启用线路。明确账号受限的响应进入待核。AnyRouter 无痕独立复核 19 项与历史网页截图转录相同，未回填原批。详见[G 批与双站差异](docs/G批双站回读与目录复核-20261217.md)。本地改动，尚未远程更新。


## 2026-12-17 目录范围与重开核对

带凭据的选型按协议及完整路径核对。终检与本批目录检查共用冷却。声明未排除全部型号但最终仍停用的条目见 inactive_after_declaration，实际重开数查 reopened_final。安装版离线预演通过。G 批仍为旧程序生成的候选，暂缓同步。版本、验证限制和差异见[G 批复核第 7 节](docs/G批双站回读与目录复核-20261217.md)。本地改动，尚未远程更新。

## 2026-12-17 自动更新最终验收

updater 在容器内以 `/deploy/docker-compose.yml` 调用 Compose，相对 `./config.yaml` 被解析成宿主机 `/deploy/config.yaml`。修复为 `.env` 的 `CONFIG_YAML_PATH=/opt/deploy/config.yaml`，compose 的 config bind 使用该绝对路径；一次性重建 watchtower + updater 后，预检通过。2026-12-17 实际结果：preflight passed → runtime/config-sync recreated → TARGET-A/B 各更新 193 个账号 → config-sync ready、targets_synced=true；runtime/config-sync healthy；updater 05:51:29Z 记录 `promoted latest successfully`。自动更新链路：Watchtower 更新 updater 镜像，updater 预检并成对更新 runtime/config-sync，config-sync 自动同步双站；日常只需上传 config.yaml。提交 `94e5189` 增加 1800 秒验收窗口下限和 30 秒状态心跳。完整时间线、命令见[677 日志分析与修复](docs/677日志分析与修复-20261217.md)，图示见 [HTML 第 34 章](docs/VPS全链路部署与故障排查-20261209.html#auto-update-success-20261217)。


## 2026-12-20 本机 cpa-injector 缓冲资源保护边界

完整缓冲的 Responses SSE 超过 `CPA_FILTER_RESPONSE_SPOOL_THRESHOLD_BYTES`（默认 8 MiB）后写入本机 0600 临时文件，并在完成、重试、取消或异常时清理。落盘失败返回 `response_buffer_spool_failed`，不会让过滤器进程退出。该文件只存在于 Windows 本机 cpa-injector，Sub2API/runtime 不读取它，也不改变本项目的账号调度和 priority 语义。

本地过滤器当前回归为 `npm run check` 通过、`npm test` 122/122。cpa2sub2api Python unittest 执行 52 项，47 项通过，5 项因缺少本机 CPA 适配器二进制跳过。以上均为本地代码证据，未表示 VPS、镜像或真实上游已部署。


## 2026-12-21 上游源码提交验收

发布前的契约门禁必须使用 resolve job 解析出的同一组 CPA、Sub2API、CPAMP commit。检查报告少任一提交或与 resolve 输出不一致时，发布 job 失败。构建继续使用动态解析结果，镜像部署 tag 保持 `latest`。本地改动，尚未推送或部署。

# 一次性双站生成与并发一致性（2026-12-28）

## 当前行为

- --one-shot --direct 默认只在本地生成导入文件和运行时回执，不连接两个 Sub2API 目标、不激活 Runtime。
- 只有显式 --sync --yes --all-targets 才进入双站账号同步。两站地址和管理凭据必须分别解析，且 Runtime 当前已就绪并与本次计划属于同一代次。
- 一次性双站同步使用同一有效并发计划。命令行 --concurrency 优先；未给时读取 settings.json 的 default_concurrency，没有值则为 3。该值会参与两站现有账号的并发差异和写入计划。
- 同步逐目标核对 Runtime 代次。目标失败即停止后续步骤，并保留每站自己的报告和备份。如果第一站已完成、第二站失败，第一站结果可能已经写入，故流程不构成跨站原子事务。一次性服务不会因同步结果激活 Runtime。

![一次性双站生成与并发流程](docs/images/one-shot-dualsync-concurrency-20261228.png)

## 验收边界

### 当前本地 Python 回归入口

项目测试目录已保持为可导入包。Windows 本机可直接运行：

`python -B -m unittest discover -s tests -t . -q`

2026-12-30 实测 163 项通过、6 项因缺少本机 CPA 适配器等环境依赖跳过、0 项失败。该结果仍仅代表本地源码回归，不代表 VPS、镜像或真实上游已部署。

这些行为由本地源码与隔离测试核对。本轮未连接目标 VPS、未运行容器、未上传配置、未同步账号、未部署或上线。CPA2SUB2API_ONESHOT_SYNC 默认 0，只有改为 1 才由 Compose 一次性服务传入显式双站同步参数。镜像 tag 和上游版本规则不变。


## 2026-12-29 网页、在线目录与候选核对

本地改动，尚未远程更新。E 版以本凭据本批完整目录为先，其次核对同站、同端点、同协议、同权限范围的完整代表目录，多份取交集。503 或不完整回执不视为成功。无适用新证据时只回退本人合规历史或原有启用型号。明确拒绝、停用、零权重和全量排除不据此重开。 同筛选差异 37 项，27 项人工独有均未生成。候选 184 条启用、106 条停用、446 条启用映射。仅 CCLL 登录核验通过。[E 版核对](docs/模型采集与候选核对-20261229.md) · [双站回读](docs/双站分组与调用核查-20261229.md)

ARM2 已按 `gpt-6.2-sol` 精确筛查 2026-11-29 16:26:51 至 2026-12-29 16:26:51（UTC）的后台错误列表，两段均为 HTTP 200、0 条匹配。该结果仅覆盖所查列表，ARM2 真实客户端调用仍待验收。 [图文核查口径](docs/VPS全链路部署与故障排查-20261209.html#arm2-request-errors-20261229)

### 早批记录（B、C 版）

本地改动，尚未远程更新。以下为北京时间 2026 年 12 月 29 日的独立批次，旧批数据仅供追溯。 网页和在线目录取并集后共 146 条。全站重算后下游 184 条启用、106 条停用，启用映射 452 对。本批代表目录按组取交集，历史凭据目录仅供自身使用。仅本地转换，未同步。详见[本轮来源、异常与交付位置](docs/模型采集与候选核对-20261229.md)。


## 2026-12-29 · v43 原会话保护

本地改动，尚未远程更新。详见[断流、次数限制、按需图片压缩和观测台验收](docs/Codex-v43-原会话断流与压缩保护-20261229.md)。运行版本以状态查询为准。


## 2026-12-29 · v44 本机过滤器

[本地工具提议恢复、观测台停机与原生压缩计数](docs/Codex-v44-本地工具提议与停机核验-20261229.md)。第 25 项查看本地诊断。仅扫描本地日志可在过滤器目录运行 node codex-observer.cjs scan --local-only。当前进程版本以状态查询为准。


2026-12-29 · [原文保护、渠道标识与图片重试检查](docs/Codex-v44-本地工具提议与停机核验-20261229.md)。本地改动，尚未远程更新。网关只读预览检查运行配置与信任范围。过滤器 v45 候选隔离在线构建 314 项通过，覆盖连续用户消息、工具链、并发计数、HTTP 524 等待边界和观测台误报。网关已补图片重发后连接异常的防重复标记，运行版本请用工具箱 9 核对。

工具箱第 25 项按请求统计 HTTP 524，区分普通、原生压缩和旧记录未知，单列原生压缩失败和重试恢复。停止原因分为等待预算、总期限、次数上限及未知。旧日志缺少等待明细时显示证据不足。只读诊断无需重启。网关本地回归 155 项通过，在线核验 25 条来源记录。待上传 Compose 已传递普通流、图片流和图片非流保活参数，构建核对上游配置范围。首个响应头前的 524 仍需单独排查。


## 上游流中断验收（2026-12-29）

本地 runtime 在上游 HTTP 200 流中途断开时会关闭已提交的下游 transport，避免残缺 JSON/SSE 被当作正常 EOF。发布前运行 python -m unittest tests.test_stream_abort tests.test_official_runtime_request_errors，再按本文件的镜像、健康检查和回滚步骤执行。当前修复为本地改动，尚未远程更新。
