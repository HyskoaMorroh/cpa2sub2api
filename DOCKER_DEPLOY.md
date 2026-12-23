# 模型处理规则（2026-12-10 现行唯一版本）

> 本文件取代此前所有模型规则说明。旧文件中的“只保留文本模型”“排除 image/embedding”“flash 整类删除”“无证据回退全量目录”等说法全部作废。

## 1. 五类证据

| 标记 | 含义 | 来源 |
|---|---|---|
| A | 网站公开/登录模型清单 | 网站模型页、登录后页面 |
| A′ | LinuxDo 人工辅助清单 | 截图目录，人工辅助登录 |
| B | 在线检测清单 | `/v1/models`，带站点真实请求头 |
| H | 历史证据 | 上次成功检测/网站清单 |
| M | 人工证据文件 | `model_evidence.json` |

## 2. 处理总原则

```text
A / A′ / B / H / M 取并集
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

| 情况 | A/A′ | B | H/M | 处理 | 结果 |
|---|---|---|---|---|---|
| 1 | 有 | 200 有 | 可选 | 并集 → 两代 | 正常显示 |
| 2 | 有 | 200 不同 | 可选 | 并集，不互删 | 两边候选 |
| 3 | 有 | 401/403/429/超时 | 可选 | 保留 A/A′ | 只降优先级 |
| 4 | 有 | 200 空 | 可选 | 保留 A/A′ | 不覆盖 |
| 5 | 无 | 200 有 | 可选 | 用 B | 正常显示 |
| 6 | 无 | 失败 | 有 H/M | 用 H/M | 恢复 |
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
本 Key 自己成功 > 同站其他 Key 成功 > A/A′ > H/M > placeholder
```

不删除上游、Key、整个 section；充值或恢复后自动提高优先级。

## 5. 无证据与人工证据

没有 A/A′/B/H/M：

```text
cpa-disabled-placeholder
weight: 0
excluded-models: ["*"]
```

新增：

```text
model_evidence.json
```

```json
{
  "evidence": [
    {
      "host": "runanytime.hxi.me",
      "section": "codex-api-key",
      "models": ["gpt-6.2-sol"],
      "source": "manual"
    }
  ]
}
```

M 文件补充后：

```text
按 host + section 匹配
→ 恢复正常处理
→ 不再 placeholder
```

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
A / A′ / B / H / M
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

项目内已内置 tools/tesseract（Tesseract 5.4 + 中英文语言包）；没有同名 sidecar 时自动 OCR，有 sidecar 时优先 sidecar；复制到其他电脑无需另装。OCR 只提取模型名，仍按类型/两代/低档/flash 过滤。

## 人工截图优先级

人工截图 A′ 只作为最后兜底：在线检测 B 或网站清单 A/历史 H 存在时不读取截图；以后在线检测到新模型时截图自动失效，不会旧图污染新配置。

## 部署检查

- 仓内 Compose 样例的 `cpa2sub2api-release` 一次性生成并激活。手动管理员导入使用显式 `--sync --yes`。常驻 watcher 仅在配置 `CPA2SUB2API_AUTO_SYNC=1` 和管理凭据后自动同步。同步失败写入 `/app/state/config-sync-status.json`。
- 见 [Compose、后端、反代和健康检查步骤](docs/VPS全链路部署与故障排查-20261209.html#audit-remediation-20261211)。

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
