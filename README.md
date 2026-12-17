# 模型处理规则（2026-12-10 现行唯一版本）

> 本文件取代此前所有模型规则说明。旧文件中的“只保留文本模型”“排除 image/embedding”“flash 整类删除”“无证据回退全量目录”等说法全部作废。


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

updater 自身镜像由 Watchtower 自动更新；runtime/config-sync 这一对仍由 updater 预检、切换、回滚。首次切换到该配置时，需要上传 compose 后执行一次：

```bash
docker compose --profile official-cpa up -d --force-recreate --no-deps watchtower cpa2sub2api-image-updater
```

此后不再需要手工为每次发版停止 updater 或手动 pull/recreate runtime/config-sync。updater 容器内通过 `.env` 的绝对路径 `CONFIG_YAML_PATH=/opt/deploy/config.yaml` 调用 Compose，避免相对 `./config.yaml` 被解析到宿主机错误目录 `/deploy`。

VPS 只保留：

```text
/opt/deploy/.env
/opt/deploy/docker-compose.yml
/opt/deploy/config.yaml
```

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

![图片超限处理流程](docs/images/image-compression-flow.png)

当前不是预先压缩，而是：

```text
先原图转发
→ 上游 400/413
→ 从错误里解析 <number> bytes
→ 只压缩超限的 JSON 内联图片
→ 重试一次
```

如果上游没有限制，或者原图没超限：

```text
不压缩，直接成功
```

如果错误里没有明确字节数：

```text
无法解析限制，不压缩，返回上游错误
```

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

### 这次为什么没压缩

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

```bash
cd /opt/deploy
docker compose pull official-cpa-runtime
docker compose --profile official-cpa up -d --force-recreate official-cpa-runtime
```

日志期望：

```text
[runtime] upstream image limit 1048576 bytes;
downscaled 1 inline image(s) and retrying
```

详细原理：[图文教程第 22 章](docs/VPS全链路部署与故障排查-20261209.html#image-compression)。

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

## 0.18 独立只新增上游配置（2026-12-17）

配置生成器新增独立模式 `--add-new-upstreams`：只把 `accounts.txt` 有、原 `config.yaml` 没有的上游补进新文件，旧条目原文保留；原 `config.yaml`、常规 `out/config.official.yaml` 等生成文件都不改写。**它不是 Sub2API 增量同步**，产物仍交给原 config-sync 流程。

```powershell
python cpa_account_injector.py --add-new-upstreams --target official `
  --config config.yaml --accounts accounts.txt --sites custom_models.yaml
```

默认独立输出 `out/config.official.add-only.yaml`（V8 时 `out/config.official.add-only.v8.yaml`）。该模式会**只对新增上游逐类型在线检测**，只把检测通过、可用的类型写入；原有上游不探活、不更新。`openai-compatibility` 只允许使用 Claude/Codex/Grok/DeepSeek/Gemini/Kimi 六系列，其他型号不写入。**legacy 与 V8 都支持**，沿用原项目的 `--output-format auto|legacy|v8` 规则（V8 输入 auto 输出 V8）。必须在线，不能用 `--offline`/`--dry-run`；拒绝 `--in-place`、native、站点抓取/刷新和常规输出路径冲突。无新增上游或检测失败时不写文件；GUI 对应“只新增上游（独立文件）”按钮。完整规则见[独立只新增上游配置生成](docs/独立只新增上游配置生成-20261217.md)。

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
→ 作为同站同类型的候选证据；导出按各密钥所属条目的终检结果映射
```

优先级：

```text
本 Key 自己成功 > 同站其他 Key 成功 > A/A′ > H/M > placeholder
```

不删除上游、Key、整个 section；充值或恢复后自动提高优先级。

## 5. 无证据与人工证据

没有新鲜 A/A′/B/M 时，先回退到源配置中的 H（历史）模型。源条目满足以下条件时保留原模型和启用状态：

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

新增：

```text
model_evidence.json
```

```json
{
  "evidence": [
    {
      "host": "UPSTREAM-11",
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
| Codex | astra/sol/terra/luna/vega/新后缀 | 每系列最新两代 | generic 同主代；-agt/-any 双名 |
| Claude | opus/sonnet/haiku/mythos/fable | 每家族最新两代 | 旧代下限；haiku 不是低档 |
| Gemini | argon/carbon/hydrogen/neon/pro | 每系列最新两代 | flash 只保留最高等级 |
| OpenAI 兼容 | Claude/Codex/Grok/DeepSeek/Gemini/Kimi 六系列 | 按家族分别两代 | 一站一条，多 Key 在 api-key-entries；六系列以外不写 |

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
