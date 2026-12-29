# 2026-12-09 现行操作手册（先读这一页）

> 本节是当前状态，优先于下面的历史记录。历史内容保留用于追溯，不再是日常操作步骤。

![runtime](https://img.shields.io/badge/CLIProxyAPI-latest-175cd3)
![sync](https://img.shields.io/badge/config--sync-auto-067647)
![targets](https://img.shields.io/badge/Sub2API-chiangma%20%2B%20siffcity-93370d)
![mode](https://img.shields.io/badge/manual%20approval-not%20required-b42318)

## 2026-12-10 复盘：为什么前几轮没有抓住根因

| 表象 | 真实原因 | 之前的错误做法 | 现在的做法 |
|---|---|---|---|
| `apikey.casa` 返回 403/HTML | 探活和账号请求没带 Codex `user-agent/originator`，Cloudflare 返回 1010 | 只看 `/v1/models`，没带真实请求头；把 403 当成模型不存在 | 探活复用配置请求头；runtime 保留身份头并合并 scope |
| 模型列表有 astra 但调用失败 | 网站清单是站点级，不代表每把 Key 都能推理 | 把网站清单直接当成账号能力 | 网站并集 + 真实推理失败证据分开处理 |
| 新系列被裁掉 | `product_line()` 只认 astra/sol/terra/luna | 新系列被当成 generic | 任意非通用后缀自动成为独立系列 |
| 上游 HEAD 前进后 mismatch | 只固定旧 commit，没有统一版本源 | 分别修 Dockerfile、手工 latest、本地 exe | CI 统一解析 HEAD，构建时校验 commit |
| CPA-Manager-Plus 契约漂移 | 使用了 `cpamp-hq/cpamp` 旧别名 | 旧别名重定向掩盖仓库变更 | 统一为 `seakee/CPA-Manager-Plus` |
| 同步失败被误判为配置错误 | `sync_failed` 同时覆盖 runtime/Sub2API | 先重启、先改配置 | 先看 runtime health，再看账户请求头和上游响应 |

**根本教训：**

```text
模型名字出现在 /v1/models ≠ 该账号能推理
探活 403 ≠ 模型不存在
网站清单 ≠ 每把 Key 的能力
构建成功 ≠ 镜像里的 commit 正确
配置同步成功 ≠ 上游一定可用
```

## 30 秒判断

| 你做了什么 | 需要执行什么 | 怎么确认 |
|---|---|---|
| CPAMP 添加/修改模型并保存 | 不需要命令，等待 watcher | 日志出现 `release ready` |
| cpa-injector 重新生成 config.yaml | 上传覆盖 `/opt/deploy/config.yaml` | `config-sync-status.json` 为 `ready` |
| 只改模型/账号 | 不需要 pull、不需要重建 runtime | Sub2API 前端刷新后模型出现 |
| 升级 runtime/config-sync 镜像 | 两个镜像一起 pull + recreate | runtime `-h` 与 `/health` |
| 同步失败 | 先看 status 和最后 50 行日志 | 不要先重启 |
| 本地 16-17-18 | 只在 VPS config-sync 停用时使用 | 两者不能同时写同一批账号 |

## 正常模型更新

```text
CPAMP 修改模型
→ 保存/应用
→ config-sync 10 秒内检测 config.yaml SHA
→ 生成 release
→ 激活 runtime
→ 同步 chiangma
→ 同步 siffcity
→ 前端刷新
```

不需要：

```text
docker compose pull
docker compose up --force-recreate
本地一键导入 16-17-18
手工 activate
手工改 Sub2API model_mapping
人工确认字段
```

## 关键设计

| 项目 | 当前策略 |
|---|---|
| 模型来源 | 网站清单 ∪ 探活清单，探活临时失败不清空网站模型 |
| 模型过滤 | Codex 系列两代、Claude 系列两代 + 全局下限 |
| `-agt/-any` | 真实名和别名都导出 |
| Sub2API 版本 | 自动跟随；不固定 `sub2api_source_ref`；每轮读取目标版本 |
| CPA runtime | 与 config-sync 成对发布；CI 校验 commit |
| 两个 Sub2API 目标 | chiangma + siffcity，使用 `--all-targets` |
| 人工确认 | 取消，不再要求非开发人员看字段 |

## 三条铁律

```text
1. 只改 config.yaml 时，不 pull、不重建镜像。
2. 升级镜像时，runtime 和 config-sync 必须一起 pull + recreate。
3. 本地 16-17-18 与 VPS config-sync 不能同时运行。
```

## 常用检查（可选，不是必须）

```bash
cd /opt/deploy

# 状态
docker compose --profile official-cpa exec -T cpa2sub2api-config-sync \
  sh -c 'cat /app/state/config-sync-status.json'

# 两个目标的同步报告
docker compose --profile official-cpa exec -T cpa2sub2api-config-sync \
  sh -c 'find /app/out/targets -name sync-report.json -print'

# runtime 健康
docker compose --profile official-cpa exec -T official-cpa-runtime \
  python -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8381/health', timeout=10)))"

# 镜像版本
docker compose --profile official-cpa exec -T official-cpa-runtime \
  /CLIProxyAPI/CLIProxyAPI -h | head -1
```

## 故障分诊

| 现象 | 先看哪里 | 处理 |
|---|---|---|
| `official_cpa_binary_commit_mismatch` | runtime `-h` | 成对 pull runtime + config-sync |
| `sync_failed` | `config-sync-status.json` + 最后 50 行日志 | 先看 runtime health，不要直接重启 |
| 两站版本不一致 | 日志 target version | 等待两站自动升级到同一版本，自动重试 |
| 模型白名单 0 | Sub2API「模型映射」页 | 可能是别名映射，不是同步失败 |
| 修改没生效 | `sha256sum config.yaml` | SHA 没变说明 CPAMP 没有写回文件 |

## 深度文档

- 图文教程：`docs/VPS全链路部署与故障排查-20261209.html`
- 部署细节：`DOCKER_DEPLOY.md`
- 模型规则：桌面 `999.txt`、`9999.txt`、`模型生成规则手册-20261204.docx`

---

# 2026-12-08 00:28 最新修正（现行）

本节是当前状态，优先于下面所有历史记录。

## 1. 模型不一致按多数保留

```text
同一 host + section + base-url 多个 Key 检测不一致
→ 多数 Key 的模型范围为准
→ 异常 Key 只报告，不反向裁剪多数
→ 日志 [模型不一致]
→ out/model-mismatches.json 写出异常 Key 指纹、缺失模型、独有模型
```

## 2. Key 实时目录优先

```text
Key 的 /v1/models 成功
→ 以该 Key 实时结果为准

网站 complete 清单
→ 仅当探活没有证据时回退
→ 站点级 441 不代表每个 Key 都能用
→ 不再用站点清单保护该 Key 不能用的模型
```

## 3. 网站模型一天缓存

```text
complete=true 且 fetched_at 在 1 天内
→ 跳过自动登录
→ 跳过网页模型采集
→ 直接使用已保存清单
```

超过 1 天，或显式刷新公开模型页，才重新读取。目的是一天最多登录/查询一次。

## 4. client_contracts 单文件不再直接中断

```text
某个公开源码文件本次未刷新
→ 沿用上次已核验快照
→ 记录 warning
→ 继续生成
```

不再因为 `sdk/proxyutil/proxy.go` 等单文件临时未刷新就整次失败。

## 5. GUI 当前状态

```text
CPA配置生成器.exe
84,012,162 bytes
2026-12-08 00:28:55

推荐默认：
自动推理参数、生成服务器配置、网页清单、自动登录：勾选
不联网、只读当前 Chrome、直接改写 config.yaml、只预览：不勾选

优先级页支持拖拽排序
参考目录默认 checkin-reference
“先体检（推荐）”是底部按钮，不是勾选项
```

## 6. ai.venlacy.com

```text
browser_sites.json: model_source=probe_only
custom_models.yaml: 只保留 probe/update，删除手工模型声明
生成时直接 /v1/models 探测，不登录、不读网页
```

## 7. 测试

```text
tests.test_frozen                         4/4 OK
tests.test_client_contracts               OK
tests.test_credential_model_audit          7/7 OK
```

## 8. 仍未完成

```text
VPS 替换新 config 后重建 release/runtime
验证 source_sha256 / pin_protocol / bound_routes
验证旧 gpt-6.2-sol 映射消失
全量 cpa-injector 测试尚未全绿
```

---

# CPA to Sub2API release converter

This repository contains a deployment-neutral converter for building Sub2API account releases from a CPA configuration.

## Configuration

All deployment values are supplied at runtime through environment variables, settings, or the management UI. This repository intentionally contains no production host names, upstream addresses, API keys, account files, or generated configuration.

Required values are documented in the application help and are supplied by the deploying operator. Do not commit deployment settings, credentials, generated releases, or private source snapshots.

## Build

Docker build arguments for base images are supplied by the build environment:

```bash
docker build \
  --build-arg PYTHON_IMAGE="$PYTHON_IMAGE" \
  --build-arg OFFICIAL_CPA_IMAGE="$OFFICIAL_CPA_IMAGE" \
  -t <registry>/<image>:<tag> .
```

The image can be built for `linux/arm64` with the same arguments.

## Verification

Run the unit tests with a reviewed Python environment before publishing an image. Test fixtures are synthetic and are not included in this release tree.


## 2026-12-07 Runtime 自愈修复与本次失效结论

### 结论

上一会话已经改了 `official_cpa_runtime.py`，但**没有重建/发布镜像**。实测本机旧 `latest` 镜像中：

```text
rebuild_from_source = False
_watch_source = False
```

也就是源码里的自愈逻辑根本没有进入运行镜像；VPS 仍运行旧 runtime。这是“改了但运行时又失效”的直接原因之一。

### 本次修改

- `official_cpa_runtime.py`
  - 启动时若挂载的 `config.yaml` 与 `CURRENT` 不一致：优先采用匹配的 `STAGED`，否则在容器内调用 `build_sub2api_release.py --direct` 重建并激活；
  - 监听 `/app/config.yaml`，文件变化后自动重建；
  - 重建失败时保留上一份已激活 generation 继续服务，`/health` 返回 `degraded` + 真实错误，而不是直接 503；
  - `/health` 暴露 `official_cpa_source_binding_mismatch`、`rebuild_error` 等真实原因。
- 部署 Compose：
  - release 服务保持一次性生成，但 runtime 已完全移除对它的 `depends_on`；
  - `up official-cpa-runtime` 不再顺带启动 release，避免每次 up 都重写 STAGED/CURRENT；
  - release 脚本里的 `attempt` 变量已用 Compose 转义写法，消除 `"attempt" variable is not set` 告警。
- 已实测新镜像：
  - 匹配状态：`/health` 200 `ready`；
  - 故意让源码不匹配且重建失败：`/health` 200 `degraded`，错误为 `official_cpa_source_binding_mismatch`，旧 generation 仍可用。
- 镜像 digest：`sha256:a36f2b3e919a92c3d2d0486f58f44a19fd8d606ec5d5c1fffd86271ff7d2d5ca`。

### 仍需区分

`degraded` 表示 runtime 仍可服务但**挂载的新 config 尚未成功生成新 generation**；一旦网络/源码恢复，watcher 会自动重试。若要求“配置改变后必须切换到新 generation 才返回 ready”，可设置 `CPA2SUB2API_RUNTIME_ALLOW_STALE=0` 恢复严格 503 语义。

### VPS

拉取新镜像并重建：

```bash
docker compose --profile official-cpa pull official-cpa-runtime
docker compose --profile official-cpa up -d official-cpa-runtime
```

然后检查：

```bash
docker compose exec -T official-cpa-runtime python -c "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8381/health', timeout=35).read().decode())"
```

`ready` 为完全同步；`degraded` 为旧 generation 仍在服务，需看 `rebuild_error`。


## 发布与同步验收（2026-12-07）

- Windows 使用一键导入菜单 `[16]` 生成、`[17]` 预演、`[18]` 同步。`[18]` 保留原有 YES 确认和目标备份。
- 同类型同主机的 Key 共用一档，CPA priority 不一致时停止转换；Sub2API 从 2 起逐档加 6。直接转换与官方 runtime 模式共用规则。
- 官方 runtime 模式下，`[18]` 写入前要求 `/health` 的 `status` 为 `ready`，并核对源配置摘要、generation 和绑定协议版本。`degraded` 会停止同步。Windows 启动菜单前，在同一终端设置 `CPA2SUB2API_OFFICIAL_RUNTIME=official`。Windows 如无法访问私有容器地址，可设 `CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN` 为可访问的私有 origin 或本地隧道地址。
- 部署示例见 [Compose 片段](docs/official-cpa.compose.example.yml) 和 [环境变量模板](.env.example)。两个文件用来准备独立部署副本。
- 本机验收：运行 `python -B -m unittest discover -s tests -p test_release_acceptance.py`。该套件使用合成配置和回环健康端点。

## 2026-12-07 官方 Runtime 逐路由绑定

镜像按官方 CLIProxyAPI v8.1.18 源码构建 Go 适配层。构建变量 `OFFICIAL_CPA_GO_IMAGE` 须提供 Go 1.26.10 或更新版本。Runtime 仅在内部回环 HTTP 端口联系 Go 进程。V8 执行副本使用 `server` 和 `oauth` 分组写入监听地址、端口和私有认证目录。

每条账号路由签名绑定 generation、源摘要、路由 ID、凭据和请求头摘要，检查时限和防重放。`generated-release.receipt.json` 记录导入文件 SHA-256、源文件与解析后源摘要，以及可导入账号、全量路由、启用和已绑定路由数。

设置 `CPA2SUB2API_TEST_CPA_BINARY` 为本机构建的适配器路径，执行 `python -m unittest discover -s tests -v`。Windows 原生二进制与隔离 Linux 容器均通过双上游 JSON、SSE、WebSocket 回环。无效绑定返回 HTTP 401 或 403。`[18]` 使用本地管理端夹具验证导入、读回、重复同步零写入及 generation 不匹配零写入。


## 2026-12-07 逐路由绑定与 latest 部署补记

- `third_party/cpa_pin` 在构建阶段给官方 CLIProxyAPI 注入 pin 中间件；Runtime 请求带 `x-cpa2sub2api-pin`。
- 健康检查验收：`consumer.pin_protocol == 1`；缺该字段说明线上仍是旧镜像。
- `build_sub2api_release.py` 兼容旧 Compose 的 `release` 参数；direct plan 无 runtime bundle 时不再读取 `runtime_bundle["routes"]`。
- `cpa2sub2api-release` 先在容器内生成/激活 STAGED，`official-cpa-runtime` 再启动。
- `pull_policy` 使用 `missing`，不用 `always`；日常更新由 Watchtower 或显式 `docker compose pull` 控制。
- Docker Hub 日常入口 `swhesong/cpa2sub2api:latest`；`release-pin-20261207` 只作为审计/回滚标签。
- VPS 更新：
  ```bash
  cd /opt/deploy
  docker compose --profile official-cpa pull official-cpa-runtime cpa2sub2api-release
  docker compose --profile official-cpa up -d --force-recreate cpa2sub2api-release official-cpa-runtime
  ```
- 验证：
  ```bash
  docker compose --profile official-cpa exec -T official-cpa-runtime     python3 -c "import json,urllib.request; print(json.dumps(json.load(urllib.request.urlopen('http://127.0.0.1:8381/health')), ensure_ascii=False, indent=2))"
  ```
  必须看到 `pin_protocol: 1`。


### 2026-12-07 VPS Runtime 验证通过

VPS 使用 `swhesong/cpa2sub2api:latest` 重建后，容器内 `/health` 返回：

```text
status: ready
generation: 1a9b29e2290093f8009e17c110a8e874b3c0a22c34c6814791c9569f7e9175ec
consumer.version: v8.1.18
consumer.commit: b2e9927fc1f8be7e4c801f1bec58a8fe6c2a3f00
consumer.pin_protocol: 1
consumer.bound_routes: 188
```

说明逐路由 CPA 凭证绑定已生效，不再是旧的 `keys[0]` 共享池。  
`cpa2sub2api-release` 与 `official-cpa-runtime` 独立启动；release 失败不会阻止 runtime 使用旧 generation。  
后续仍需在 Codex 新会话验证 `thinking_signature_invalid` 是否消失。


### 2026-12-07 `source_model_unavailable` / `model_not_found` 追加说明

- `{"error":"source_model_unavailable"}`：Runtime 发现该 route 的模型列表没有请求模型，通常是 Sub2API 数据库旧映射。
- `Model "gpt-6.2-sol" is not available for this group`：Sub2API 已把请求发到不支持该模型的上游账号（如 openminds.one / apikey.casa）。
- 这不是 Runtime pin 失效；pin 只保证 route 到源 CPA 凭证，不负责刷新 Sub2API 的账号模型映射。
- 修复：用当前 release 重新同步 Sub2API 账号映射；至少从 openminds.one、apikey.casa 的 CODEX 账号中移除 `gpt-6.2-sol`，保留 api666/newapi/gogo/agentrouter 等确实支持它的账号。


### Sub2API「自定义模型」与「模型映射」不是同一个字段

- `自定义模型（可选）` 编辑的是允许/自定义模型白名单。
- 导入 release 写入的是 `credentials.model_mapping`。
- 页面只显示 2 个自定义模型，并不代表旧的 `model_mapping` 已清空。
- `CODEX-apikey.casa-f93263e1` 报 `source_model_unavailable`、`CODEX-openminds.one-bac9ec8b` 报 `Model "gpt-6.2-sol" is not available for this group`，都是旧 `model_mapping` 仍包含 `gpt-6.2-sol`。
- 修复：在账号的「模型映射」中删除 `gpt-6.2-sol`，或用当前 release 重新同步账号映射；只改「自定义模型」可能不会清掉导入的 mapping。


### 2026-12-07 apikey.casa `gpt-6.2-sol` 旧映射溯源

```text
custom_models.yaml  apikey.casa：无 gpt-6.2-sol
config.yaml         apikey.casa：仅 gpt-6.1-sol、gpt-6-astra
当前 release 候选    apikey.casa：无 gpt-6.2-sol
旧 release 文件      out/generated-release.sanitized.json、out/priority-final.json：
                    CODEX-apikey.casa-f93263e1 仍含 gpt-6.2-sol
```

Sub2API 当前数据库的映射匹配旧 release，而不是当前 config。  
结论：生成器当前没有新增该模型；是旧发行包未重新导入/同步，数据库保留了旧 `credentials.model_mapping`。  
修复必须以当前 release 重新同步 Sub2API，并核对 `CODEX-apikey.casa-f93263e1` 的 `model_mapping` 不再包含 `gpt-6.2-sol`。仅改“自定义模型”白名单不清除导入的 `model_mapping`。


### 2026-12-07 release 后自动同步 Sub2API model_mapping

- `cpa2sub2api-release` 生成 release 后，若存在 `SUB2API_ADMIN_KEY`，自动执行 `build_sub2api_release.py --direct --sync --yes`。
- 这样当前 config 的 `model_mapping` 会写回 Sub2API，不再保留旧 release 的 `gpt-6.2-sol` 等过期映射。
- 服务器 `.env` 需设置：
  ```env
  SUB2API_BASE_URL=http://sub2api:8080
  SUB2API_ADMIN_KEY=<本机 cpa2sub2api/settings.json 中的管理员密钥>
  ```
- 不设置 key 时只生成/激活 Runtime，不写数据库；旧映射不会被清理。
- 同步失败只告警，Runtime 仍使用已生成 release；此时必须手动检查 Sub2API 账号 `model_mapping`。


### 2026-12-07 三份要求文件复核后的剩余缺口（不得声称全部通过）

已修复：
- `_refresh_browser_inventory` 仅在 `--probe-catalog-only` 时跳过；普通生成可先网页后批量探活。
- `custom_models.yaml` 的 `global.probe-all` 恢复默认 false。
- Compose healthcheck 要求 `status=ready` 且 `consumer.pin_protocol=1`；release 依赖 Sub2API healthy；release 生成后自动 `--sync` 当前 model_mapping。
- `.env` 增加 `SUB2API_BASE_URL` / `SUB2API_ADMIN_KEY`，旧账号映射由 release 同步覆盖。

仍未满足：
- gogo.aiqingxiang.xyz 同站多 Key 最终模型范围仍不一致；runanytime openai 共享条目仍会把一个 Key 的范围传播到其他 Key。
- AnyRouter 自动保存密码 live 路径仍待关闭无痕窗口后复验；NewAPI 441 已于 2026-12-07 22:41 登录并写入 inventory；逐站网页 smoke 未全做。
- 全量测试仍为红（约 1846 项，36 failure / 26 error），EXE 仍是 14:40 版本，晚于源码 16:14；不能声称冻结产物一致。
- 当前 `out/config.official.yaml`/`config.pruned.yaml` 不是由当前 `config.yaml` 生成；必须按文档命令重生成并重跑 model_audit/compare。
- 必保 required 模型被 floor 删除时没有逐项报告；文档行数/键数/digest 仍有旧值。
- `SUB2API` 旧 `model_mapping` 必须由本次 release 同步清理；`gpt-6.2-sol` 只能留在确实支持它的账号。


### 2026-12-07 正向改进：必保删除报告、导入安全、Compose 严格验收

- 输出 summary 新增 `required_model_drops`：声明为 required 但最终未输出的模型逐项列出 host/section/model，不再静默删除。
- `web_transfer` 在 official 配置下拒绝缺少 `official_cpa_runtime` 执行块的旧站内导入，避免 native base_url 覆盖逐路由绑定；导入前执行 `official_cpa_runtime.require_ready`。
- `docs/official-cpa.compose.example.yml` 同步主 compose：release 自动 sync、pull_policy missing、healthcheck 要求 ready+pin_protocol=1、start_period 180s。
- 主 compose healthcheck 同步要求 `consumer.pin_protocol=1`，release 依赖 Sub2API healthy。


## 2026-12-07 最终执行命令（可复制）

### 1. 上传程序生成的配置

```powershell
scp "C:\Users\devin\Desktop\cpa-injector\out\config.official.yaml" root@<VPS_IP>:/opt/deploy/config.yaml
```

### 2. 重建 release + runtime

```bash
cd /opt/deploy
docker compose --profile official-cpa up -d --force-recreate   cpa2sub2api-release official-cpa-runtime
```

### 3. 查看同步

```bash
docker compose --profile official-cpa logs -f --tail=100 cpa2sub2api-release
```

看到 `结果：complete` 后按 `Ctrl+C`。

### 4. 验证 health

```bash
docker compose --profile official-cpa exec -T official-cpa-runtime   python3 -c "import json,urllib.request; h=json.load(urllib.request.urlopen('http://127.0.0.1:8381/health')); print(json.dumps(h, ensure_ascii=False, indent=2))"
```

必须出现：

```text
status: ready
source_sha256: cab645ba12a0f5de780c4661ccc5abc0e544d83c6b908f877f4e4b21c04cdcac
consumer.pin_protocol: 1
consumer.bound_routes: 184
```

### 5. AnyRouter live

```powershell
cd C:\Users\devin\Desktop\cpa-injector
.\cpa-model-inventory.exe --site anyrouter.top --login --headful --write --checkin-directory .\checkin-reference
```

返回 `browser_in_use` 时，先关闭其它 Chrome 无痕窗口。

### 6. 当前禁止

```text
不要上传 config.official.preserved.yaml
不要手改 gpt-6.2-sol 映射
不要在 logs -f 看到 complete 后继续等
```

详细图文教程：

```text
tutorial.html
```


## 2026-12-07 NewAPI 441 live 通过

真实登录命令：

```powershell
cd C:\Users\devin\Desktop\cpa-injector
.\cpa-model-inventory.exe --site newapi.chiangma.com --login --website-catalog --write --headful --checkin-directory .\checkin-reference
```

实际输出：

```text
[登录] 参考项目 login-only 已回到同源站点，账号指纹 4813494d137e。
[网站清单] newapi.chiangma.com: 441 个候选模型
[写入] site_model_inventory.json
```

inventory 记录：

```text
authenticated_listing
fetched_at = 2026-12-07T22:41:13+0800
models = 441
complete = true
page_count = 23
source = https://newapi.chiangma.com/pricing
```

说明：

```text
441 是网页模型广场原始候选数量
不是全部直接写入 config
按文档的类型/两段式/版本下限/可用性规则筛选
最终 newapi 输出：
codex 8
claude 12
gemini 11
openai 50
```

所以 NewAPI 不再是“登录没成功”或“没有落盘”；登录和 inventory 写入均已完成。


## 2026-12-07 browser_in_use 根因与修复

根因：NewAPI/OmniAI 的 login-only 命令无条件带 `-KeepWindows`，登录读取 441 后把无痕窗口留在后台；AnyRouter 下一次保存密码登录会检测到已有无痕窗口并返回 `browser_in_use`。

修复：`collect_website_catalog` 对 NewAPI/OmniAI 传 `keep_windows=False`，读取完成后关闭自己开出的无痕窗口；AnyRouter 需要继续使用窗口读取 `/pricing`，仍保留窗口。

以后顺序执行：

```text
NewAPI 登录并读取 441
→ 自动关闭 NewAPI 无痕窗口
→ AnyRouter 保存密码登录
```

不会再因为 NewAPI 自己留下的窗口阻塞 AnyRouter。


## 2026-12-07 AnyRouter 模型页入口

AnyRouter 登录后会停在 `/profile`，这不是模型清单页。必须打开顶部 **Model Square / 模型广场**，地址为：

```text
https://anyrouter.top/pricing
```

`cpa-model-inventory --current-chrome` 只读取当前模型页；停在 `/profile` 会报“没有匹配该站模型页的无痕窗口”。  
先点顶部 Model Square，再执行：

```powershell
.\cpa-model-inventory.exe --site anyrouter.top --current-chrome --write
```

完整 `--login` 流程在无痕窗口清理干净、参考登录成功后，会继续导航到 `/pricing`。


## 2026-12-07 AnyRouter live 通过

真实保存密码采集结果：

```text
[清理] 已关闭 1 个残留登录无痕窗口。
[网站清单] anyrouter.top: 19 个候选模型
[写入] site_model_inventory.json
```

模型：

```text
claude-3-5-haiku-20241022
claude-3-5-sonnet-20241022
claude-3-7-sonnet-20250219
claude-fable-5-2
claude-opus-4-1-20250805
claude-opus-4-20250514
claude-opus-4-5-20251101
claude-opus-4-6
claude-opus-4-7
claude-sonnet-4-20250514
claude-sonnet-4-5-20250929
gemini-2.5-pro
gemini-4-carbon
gemini-4-neon
gemini-4-neon-cc-format
gpt-5-codex
gpt-6-astra
gpt-6-astra-cc-format
gpt-6.1-sol
```

inventory：

```text
authenticated_listing
fetched_at = 2026-12-07T22:55:10+0800
models = 19
complete = true
page_count = 1
source = https://anyrouter.top/pricing
```

窗口管理：

```text
NewAPI/OmniAI 读取后自动关闭
AnyRouter 读取后自动关闭
每次最多打开一个所属无痕窗口
```

`browser_in_use` 根因是 NewAPI 旧版本 -KeepWindows 留下的窗口；现已清理并修复。


### 2026-12-07 参考项目目录默认值修复

问题：本机保存过 `D:\Source code\AI software\agentrouter-checkin`，所以 GUI 下次打开时目录选择器仍跳 D 盘。

修复：

```text
保存的 checkin 目录已改为
C:\Users\devin\Desktop\cpa-injector\checkin-reference
```

GUI 现在会：

```text
1. 打开时直接显示当前参考目录
2. 输入框可编辑
3. 增加“应用目录”按钮
4. 仍然自动保存，无需额外保存键
```

注意：

```text
“选择参考项目目录”才是选择并保存
“打开目录”只是打开当前目录的资源管理器
D 盘仅作为上游参考源码，不选给 GUI
```


### 2026-12-07 优先级页支持拖拽排序

优先级页的 Treeview 现在支持：

```text
鼠标按住上游行拖动
→ 松开
→ 自动重算档位
→ 自动重算 Sub2API priority
→ 自动重算 CPA priority
```

不需要手动输入数字换位置。

注意：

```text
拖拽只改变界面顺序和显示数字
点“应用到 config.yaml”才写盘
```

规则仍为：

```text
Sub2API：2, 8, 14, 20 ...
CPA：按总上游数反向递减
```

底部增加提示：“可直接拖拽行排序；松开后档位和 priority 数字立即重算，点应用到 config.yaml 才写盘。”


### 2026-12-07 GUI 推荐默认值与按钮

GUI 默认推荐：

```text
自动推理模型参数：勾选
生成服务器配置（官方 CLIProxyAPI 镜像）：勾选
不联网（用上次缓存）：不勾选
浏览器抓取当前 Chrome 无痕窗口：不勾选
模型页要求登录时自动登录并读取清单：勾选
生成前读取已配置网页模型清单：勾选
直接改写 config.yaml：不勾选
只预览：不勾选
```

“先体检”是底部按钮，不是勾选项；已改名为：

```text
先体检（推荐）
```

先体检只检查配置整体问题；模型是否真实存在仍由生成时的网页清单/探活和最终逐凭据核验决定。要执行模型核对，必须取消“不联网”。


### 2026-12-07 模型不一致：多数优先并报告 Key（现行）

同一 `host + section + base-url` 的多个 Key 检测结果不同时：

```text
1. 按模型集合分组
2. 取多数 Key 的模型范围
3. 不因一个异常 Key 反向裁剪多数 Key
4. 日志打印 [模型不一致]
5. 写出 out/model-mismatches.json
```

报告包含：

```text
host / section / base_url
majority_count
每个 Key 的指纹
model_count
missing（多数有、该 Key 没有）
only_here（该 Key 独有）
```

限制：

```text
openai-compatibility 的 models 是整个条目共用的
异常 Key 仍在 api-key-entries 中时，运行时仍可能被调度
报告用于定位该 Key；修正权限/分组后重跑
```

如果该站有完整网站清单：

```text
网站清单优先
单 Key 窄范围不裁剪网站模型
```

如果完全没有网站清单：

```text
多数 Key 模型范围优先
异常 Key 只报告
```

早期“同范围一律取公共交集”的写法已废弃。

### 2026-12-07 网站模型一天缓存

生成时如果本机已有该站**完整**网页清单，且 `fetched_at` 在 1 天内：

```text
跳过自动登录
跳过网页模型采集
直接使用已保存的网站清单
```

超过 1 天，或勾选“生成前按清单刷新公开模型页”，才会重新读取。

目的：

```text
同一站一天内通常只登录/查询一次
避免每天多次登录网页
```

实现位置：`cpa_account_injector._refresh_browser_inventory` 进入登录前调用 `_recent_website_inventory(host, inventory_path)`。

注意：

```text
只有 complete=true 的网站清单才算一天缓存
probe_only 站本来就不做网页登录
手动刷新/强制刷新仍可覆盖缓存
```


### 2026-12-07 模型不一致按多数保留并报告 Key

同一 `host + section + base-url` 的多个 Key 检测结果不同时：

```text
不再反向裁剪多数 Key 的模型
→ 以多数 Key 的公共模型范围为准
→ 记录异常 Key 指纹、模型数、缺少的模型
→ 写出 out/model-mismatches.json
→ 日志打印 [模型不一致]
```

报告示例字段：

```json
{
  "host": "runanytime.hxi.me",
  "section": "openai-compatibility",
  "base_url": "...",
  "majority_count": 3,
  "keys": [
    {"credential": "credential#...", "model_count": 2, "missing": ["claude-sonnet-4-6"]}
  ]
}
```

处理方式：

```text
多数 Key 模型较多 → 保留多数范围
异常 Key → 只报告，不拿它反向裁剪多数
修正异常 Key 后重跑
```

注意：如果异常 Key 仍在同一 openai-compatibility 条目中，运行时仍可能被调度到它；报告用于定位并修正。


### 2026-12-08 00:50 配置自动同步：独立 watcher（现行）

`cpa2sub2api-release` 保持一次性生成器语义，不改成常驻服务：

```text
人工/紧急执行：docker compose run --rm cpa2sub2api-release
执行完退出，仍可用于手动重建
```

新增独立常驻服务：

```text
cpa2sub2api-config-sync
```

它：

```text
1. 每 10 秒计算 config.yaml SHA256
2. 连续两次 SHA 相同才动作（防上传一半）
3. YAML 解析通过才执行
4. 重建 release、同步 Sub2API、activate-staged
5. 失败保留旧 release，指数退避重试（最大 120 秒）
6. 成功写 /app/state/config-sync-status.json
7. 不替代一次性 release，不破坏旧命令
```

以后只需替换 `/opt/deploy/config.yaml`，watcher 自动处理。

首次部署（仅一次）：

```text
上传新的 docker-compose.yml
docker compose --profile official-cpa up -d
```

不需要每次 `--force-recreate`，也不重建镜像。

注意：watcher 使用 `CPA2SUB2API_OFFICIAL_IMAGE` 远程镜像；最新 Python 代码修复要进入 VPS，需要构建并推送新镜像 tag。


### 2026-12-08 00:45 `model_not_found` / 503 处理规则

Sub2API 记录：

```text
auth_unavailable: no auth available
last upstream error: model_not_found: Model "gpt-6.1-terra" is not available for this group
```

这不是 runtime 崩溃，而是：

```text
Sub2API 找到了账号
但该账号所属上游分组不提供这个模型
→ 没有可用 auth
→ 返回 503
```

关键原因：

```text
NewAPI 的 441 个模型是站点级清单
不是每个 Key/分组都能用全部 441 个
```

处理规则：

```text
1. 有当前 Key 的 /v1/models 结果时，以 Key 的实时结果为准
2. 网站完整清单只在探活没有证据时作为回退
3. 不能因为网站 441 里有 gpt-6.1-terra / gpt-6.2-sol
   就保护一个该 Key 实际不能用的模型
4. 修正配置后重新生成；仍报同样错误的 Key 属于上游分组问题，
   应修正该 Key 的分组/权限，而不是继续扩大模型清单
```

`gpt-6.2-sol`、`gpt-6.1-terra` 出现在 Sub2API 请求日志，说明 VPS 仍在使用旧 config 或旧 mapping；最新生成器会按 Key 实时目录裁剪。


## Config-sync sidecar image

The watcher is published separately from the runtime image:

```text
swhesong/cpa2sub2api-config-sync:latest
```

It is based on `${CPA2SUB2API_OFFICIAL_IMAGE}` and overlays the current
`build_sub2api_release.py`, `official_cpa_runtime.py`, and
`config-sync/entrypoint.sh`.

Build and push after changing sync/runtime Python code:

```bash
docker build -f config-sync/Dockerfile \
  --build-arg BASE_IMAGE=swhesong/cpa2sub2api:latest \
  -t swhesong/cpa2sub2api-config-sync:latest .
docker push swhesong/cpa2sub2api-config-sync:latest
```

Deploy:

```yaml
CPA2SUB2API_CONFIG_SYNC_IMAGE=swhesong/cpa2sub2api-config-sync:latest
```

The one-shot `cpa2sub2api-release` remains available for manual recovery.


### 2026-12-08 01:00 `model_not_found` 换上游

已加入模型级 404 冷却规则：

```text
上游返回 404 model_not_found / not available for this group
→ 只冷却该账号的该模型 3 分钟
→ 后续请求尝试支持该模型的其他上游
→ 所有候选都失败才 503
```

实现：

```text
build_sub2api_release.py
  _model_not_found_rule()
  scope=model
  error_code=404
  keywords=model_not_found / model is not available / not available for this group
```

Official runtime 的活跃账号会保留这条模型级 404 规则，停用账号仍不下发冷却规则。运行时向 Sub2API 保留原 404，具体换号由目标调度器处理。重新部署包含本次修复的 runtime 镜像后，用同一份配置同步账号，并在后台核对错误码 404、模型级和 3 分钟。

镜像：

```text
swhesong/cpa2sub2api:latest
swhesong/cpa2sub2api:latest
swhesong/cpa2sub2api-config-sync:latest
swhesong/cpa2sub2api-config-sync:latest-arm64
```

GitHub：

```text
https://github.com/HyskoaMorroh/cpa2sub2api
master commit 29bfce7
```

注意：这只能让“其他上游确实支持该模型”的情况自动换路；如果所有候选都不支持，503 仍是正确结果。


### 2026-12-08 01:04 runanytime 实测

本机用当前 config 的 runanytime openai 条目，对 4 个真实 Key 执行 `/v1/models`：

```text
credential#cb262252: 缺 gemini-2.5-pro / gemini-3.1-pro-preview / gemini-3.1-pro-preview-customtools
credential#75f444ef: 缺 claude-sonnet-4-6 / gemini 三项 / grok-4.7
credential#c6fa48d8: 缺 claude-sonnet-4-6 / gemini 三项 / grok-4.7
credential#4d29546c: 缺 claude-sonnet-4-6 / gemini 三项 / grok-4.7
```

按并集处理：

```text
保留 claude-sonnet-4-6、gpt-6-astra、grok-4.7
删除所有 4 个 Key 都没有的 3 个 gemini 模型
校验不再抛“逐凭据终检失败”，配置可以写出
```

单 Key 缺模型不再拖累整条；请求遇到 404/model_not_found 会冷却该 Key 的该模型并尝试下一个上游。


### 2026-12-08 01:55 内联图片自动压缩

之前项目**没有**处理图片大小，只处理模型目录和请求体上限；`gpt-6.1-sol` 的 1 MiB 限制来自上游模型。

现在 `official_cpa_runtime.py` 调用 `image_normalize.py`，但**不写死 1 MiB**：

```text
先按原图转发
上游返回 400/413 且 body 写明真实上限（如 larger than 1048576 bytes）
→ 读取该上游真实上限
→ 只处理 data:image/...;base64, 内联图片
→ 缩放到该上限以下
→ 原请求自动重试一次
小于上限 → 不改
远程 http(s) 图片 URL → 不下载、不改
上游没写明数字 → 不猜、不压缩
```

日志：

```text
[runtime] upstream image limit N bytes; downscaled M inline image(s) and retrying
```

因此 Codex 发送大截图时，runtime 会自动压缩后再交给上游，避免：

```text
model rejects images larger than 1048576 bytes
```

前提：VPS 使用新版 runtime 镜像 `swhesong/cpa2sub2api:latest`（已含 Pillow 和 image_normalize）。


路由重试会为同一上游重新签名，避免被 CPA 防重放拒绝。按上游给出的图片字节上限判断，低于或等于上限的图片保持原样，压缩后仍超限的结果不采用。重试成功的 SSE 仍按流转发。本次修复随重新构建并部署的 runtime 镜像生效。

### 2026-12-08 02:15 图片 400 不污染后续请求

之前 `official_cpa_runtime` 会把所有 `>=400` 的结果按 session scope 缓存 3600 秒；大图 400 后，后续小图请求会直接命中缓存，看起来“路由坏了”。

已改为：

```text
只缓存 429 / 500 / 502 / 503 / 504 / 524
400 / 413 等客户端错误只影响当前请求
不写入 session error cache
```

因此：

```text
大图超限
→ 当前请求返回 400 或自动压缩重试
→ 下一张小图请求正常发往上游
```

需要新版 runtime 镜像 `swhesong/cpa2sub2api:latest`。


### 2026-12-08 02:35 图片格式覆盖

`image_normalize.py` 现在覆盖三种内联图片：

```text
OpenAI Responses / Chat:
  image_url: "data:image/...;base64,..."

Anthropic Claude:
  source: {type: base64, media_type: image/png, data: "..."}

Gemini:
  inline_data / inlineData: {mime_type: image/png, data: "..."}
```

仍然是：

```text
先原图请求
上游 400/413 写明真实上限才压缩
按该上游上限缩放/重编码
自动重试一次
远程 http(s) URL 不下载
```

`.env` 保持用户要求：

```text
CPA2SUB2API_OFFICIAL_IMAGE=${DOCKERHUB_USERNAME}/cpa2sub2api:latest
CPA2SUB2API_CONFIG_SYNC_IMAGE=${DOCKERHUB_USERNAME}/cpa2sub2api-config-sync:latest
```

不再固定 20261208 tag。

### 2026-12-08 逐条复核补记

独立 watcher 的同步和显式激活都成功后才写 ready。同步失败跳过显式激活。激活失败以 sync_failed 记录原因，并在退避后重试。跨服务的发布事务和失败回滚仍需验证。

## 2026-12-10 模型处理矩阵

完整图文矩阵见：`docs/VPS全链路部署与故障排查-20261209.html` 第 10 章。

```text
网站清单 A + 在线检测 B
→ 并集
→ 按类型过滤
→ 系列两代
→ 低档词排除
→ 404 负证据
→ 权限组隔离
→ config.yaml models
→ Sub2API model_mapping
```

无证据不写全量，使用 `cpa-disabled-placeholder` 停用；LinuxDo 运营清单仅 runanytime，其他截图只作对照；api666 临时停站用历史证据。Sub2API 只写真实模型映射，404 做模型级冷却，403/429/503 不整站停用。

## 2026-12-10 最终决策

A/A′/B/H/M 取并集；探活失败只降低优先级，不删除模型。同站任意 Key 成功全段共用，其余 Key 低优先级。无证据 placeholder，model_evidence.json 补充后恢复。404 只做 Key-模型 24h TTL，不删除上游/Key。flash 每站/每类型只保留最高等级；low/lite/mini/fast/nano 低档排除。直接证据清理旧模型，新证据恢复原停用类型。LinuxDo 使用 allow_operator_listing、login_method=linuxdo、OPERATOR_LISTING_DIR、OPERATOR_LISTING_SITES。

