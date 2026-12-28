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

#### 同 revision 的定时重建默认不自动 promote

Docker Hub 的 `latest` 可能被定时任务用**相同 git revision 再次重建**（换入更新的 CLIProxyAPI/Mihomo/基础镜像），digest 会变而 revision label 不变。把它当成普通发版替换正在服务的 runtime，可能出现“新候选健康检查不 ready、旧状态 pin 切换不过来”的风险。updater 现在比较候选与当前镜像的 `org.opencontainers.image.revision`：**runtime 与 config-sync 都只是同 revision 重建时跳过本次 promote，保留已经验证过的当前容器**；真正的新 commit 才进入预检/切换。

确认过某次同 revision 重建可用、要显式升级时，在 updater 环境里设 `ALLOW_SAME_REVISION_REBUILD=1`（compose 的 `cpa2sub2api-image-updater.environment`，改后重建 updater）。否则保持默认值 `0`。更新后仍按原流程：先预检，再切换，失败自动回滚。

另外，runtime `/health` 在激活锁被占用（drain、探测新二进制或启动 consumer）时会**立即返回 `status: starting` 的 503 并带 `binary_commit`/`consumer.commit`**，不再让 config-sync 的 8 秒探针排在 30 秒激活流程后面。正常 ready 后仍返回原来的 ready 结构；config-sync 继续只接受 40 位 commit，不放宽 pin 校验。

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

2026-12-24 起，流式响应也按同一原则处理：**只有捕获到上游明确的图片字节上限才压缩；没有限制或未超限时保持请求原样**（不同上游站能力不同，不做统一预压缩）。

```text
上游 200 SSE response.failed（尚未交付任何输出内容）：
  解析错误中的 <number> bytes
  → 只压缩超过该限值的内联图片
  → 用新的路由 Pin 重试一次

上游 HTTP 400/413：
  解析 <number> bytes
  → 只压缩超过该限值的内联图片
  → 重试一次

上游正常 / 无图片限制 / 原图未超限：
  请求体不改写，直接成功
```

2026-12-24 01:19 的请求 92 就是 200 SSE `response.failed` 的图片超限（1,424,578 字节 PNG 在 `custom_tool_call_output.output` 中），此前只处理 HTTP 400/413 因而失败；同内容请求 95 恰好收到 400，runtime 才在 01:19:45 降采样并重试成功。现在两种响应形态都只在错误给出具体限值后才压缩。

如果原图都不超过 1MiB：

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

2026-12-20 回归补充：每次上游尝试会重新签发一次性路由 PIN，图片缩放后的请求不会复用已消费的 nonce。第二次响应若为 SSE，runtime 会按事件流及时转发，不等到 <code>response.completed</code> 才发送首帧。已经向客户端输出内容后的断流仍不重放。

本地测试覆盖 <code>/r/&lt;route_id&gt;/v1/responses</code>、重试前后 PIN 不同、上游尚未结束时首帧已到达。当前完整 unittest 为 49 项通过、5 项因缺少本机 CPA 适配器跳过；这不证明生产 CPA、VPS 或真实上游已验收。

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
| Codex | astra/sol/terra/luna/vega/generic/新后缀 | **按产品系列**各留最新两代（不设跨系列下限） | generic 是独立线；-agt/-any 双名 |
| Claude | opus/sonnet/haiku/mythos/fable | **按产品系列**各留最新两代（不设全局 family 下限） | haiku 不是低档 |
| Gemini | argon/carbon/hydrogen/neon/pro/flash | **按产品系列**各留最新两代（不设跨系列下限） | flash 只保留最高等级 |
| OpenAI 兼容 | Claude/Codex/Grok/DeepSeek/Gemini/Kimi 六系列 | 每一系列内再**按产品系列**分别两代 | 一站一条，多 Key 在 api-key-entries；六系列以外不写 |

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

## 2026-12-18 保存密码弹窗与会话分类修复

AnyRouter 的 Too many active login sessions 归类为 session_limit，停止该账号重试并保留队列，不触发 IP 轮换。只有明确 IP 拒绝、Cloudflare 1020/1034 或地区不可用才进入跨国低延迟健康节点选择，并对当前账号最多重试一次。

保存密码登录流程现在区分前台短暂丢失与字段确实不可用。lost_foreground、lost_omnibox_focus、timeout 等传输故障会记录 password_picker_deferred，保持弹窗状态未完成并在下一轮重试，不再误记为 field_unavailable。共享 GUI 在停止任务前先处理子进程输出队列，再写中断快照，快照中的成功/失败计数与账号结果保持一致。

验证记录：agentrouter-checkin/tests/run-tests.ps1 -NoUi 通过 65 项门禁，保存密码回归 977 项。真实站点登录仍需单独使用可见 Chrome 无痕窗口取得运行日志证据。

## 0.21 与本地上下文守卫/CC Switch 的边界（2026-12-19）

本项目的 Sub2API/runtime 负责上游账户路由；Codex 的 105 轮、1000 输入项上限已由 cpa-injector 本机过滤器（agentrouter-codex-filter）的 context guard 在请求离开本机前处理：在下一次成功 response.completed 中只把 usage.total_tokens 改为当前 Codex 自动压缩阈值+1，触发 Codex 原生压缩。该守卫在 Sub2API 之前，因此 CC Switch 无论选择 Sub2API、官方 CPA 还是其它合规 HTTPS/本机 provider，只要 Codex 经过 127.0.0.1:18181，守卫都生效；Sub2API 不需要识别或重写这个 usage。不要在本项目侧再叠加同一计数，避免双计数。详见 cpa-injector/docs/上下文守卫-自动压缩-20261219.md。

## 0.22 上下文守卫与上游自动轮换协作（2026-12-20）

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

## 2026-12-23 发布与 VPS 更新记录

- GitHub `master` 镜像构建点：`b733dd89c66f607e7f2a37325b2b5fff1939b977`（前一提交 `6363e5a373f4b313d3161af6bb2fbb1895978851`）；其后仅有 docs-only 发布记录提交，当前 HEAD 以 `git log -1` 为准。
- CI run [`51347354009`](https://github.com/HyskoaMorroh/cpa2sub2api/actions/runs/51347354009) 全绿（resolve、Python 3.9/3.12/3.13 测试、build、config-sync、updater）。
- Docker Hub（`swhesong`，`linux/amd64` + `linux/arm64`）已推送 `latest` 与 `sha-b733dd89c66f607e7f2a37325b2b5fff1939b977`：
  - `cpa2sub2api` digest `sha256:1f79b2f8c9a41887d9b6aad94b7e68144710a90dc7813697815e47918edd31f6`
  - `cpa2sub2api-config-sync` digest `sha256:79cd49c6235bd5f9c7dbe1da278d25b3a64f77e1d3a030f6678195281e5e555b`
  - `cpa2sub2api-updater` digest `sha256:59f4ee58a5fda12100bbf0978d7e5ee98c0d454cec8846c6abe3d6f5228f6e4f`
- 首次 CI run `51346448695` 在 resolve 步骤因 `python scripts/*.py` 的 `sys.path` 不含仓库根而 `ModuleNotFoundError`；`b733dd8` 已修复并加 clean-cwd 回归。
- VPS 建议通过既有 `cpa2sub2api-image-updater` 立即预检/切换（会成对更新 runtime/config-sync，失败自动回滚）；完整只读验收、手动兜底、回滚与账号审计命令见 [发布与VPS更新-20261223.md](docs/发布与VPS更新-20261223.md)。本次未登录 VPS、未执行 VPS 更新。
