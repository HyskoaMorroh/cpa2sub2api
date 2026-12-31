# 动态引用 cpa-injector 与独立 filter 镜像（2026-12-31）

## 1. 结论

- 新增独立的 `cpa2sub2api-filter` 镜像构建链：每次 CI 从公开仓库
  `HyskoaMorroh/cpa-injector` 动态解析最新 `main` 提交并检出
  `tools/agentrouter-codex-filter/`，在 Node 24 下执行 `npm ci`、`npm run build`、
  `npm test`，把核心与生成的 `.runtime` 传入 `filter/Dockerfile`，构建并推送
  `ghcr.io/<owner>/<repo>-filter` 与 `$DOCKERHUB_USERNAME/cpa2sub2api-filter`。
- runtime / config-sync / updater 三个既有镜像与其发布逻辑保持不变；filter 构建
  失败只阻断 filter 自身发布，`:latest` 保留旧镜像。
- 新增 `repository_dispatch`（`types: [injector-updated]`）：cpa-injector 核心推送后
  触发本仓库重建 filter；该事件不重建 runtime/config-sync，且使用独立 concurrency
  组，不会取消正在进行的 runtime 发布。
- `npm run build` 在 cpa2sub2api 的 `injector` job 与 cpa-injector 的
  `core-ci-and-dispatch.yml` 中均加入了“首次 + 最多 3 次退避重试（10/20/30s，共最多
  4 次尝试）”的重试，仅包裹 build 命令；`npm test` 与校验步骤不重试。
- cpa-injector 的测试与 `image-recovery.cjs` 通过 `CPA_IMAGE_PYTHON` 调用
  `image-recovery.py`（Pillow）：两个 CI 的 build/test job 均安装
  `python3 python3-pil` 并设置 `CPA_IMAGE_PYTHON=python3`；filter **运行镜像**安装
  `python3 python3-pil ca-certificates`、验证 `from PIL import Image` 并设置
  `CPA_IMAGE_PYTHON=python3`，`verify` 阶段校验 `image-recovery.py` /
  `image-recovery.cjs` 存在与语法。
- 复制步骤使用整目录 `cp -a`，不存在扩展名白名单；`turn-window/` 全部 19 个文件
  （含 `README.md`、`integration-manifest.json`、`source.json`、`page/`、`vendor/`）
  与 `image-recovery.py/.cjs` 均被校验脚本列为必需项。背景：injector-dev 的一次
  独立手工 clean copy 漏了 `turn-window/README.md`，导致 Magpie 集成测试失败；
  本流程不依赖该手工副本，`.dockerignore` 对 19 个文件的包含性已逐项测试。
- 本主题的仓库与 CI 改动已提交、推送并完成真实镜像构建；`.env`、compose、Nginx
  与 ARM1 部署/验收结果见第 6 节。上述本地阶段未触碰本机 live cpa-injector 的
  `.runtime`、18181 进程或端口。

## 2. 改动文件

本仓库（`cpa2sub2api`）：

| 文件 | 说明 |
| --- | --- |
| `.github/workflows/docker-publish.yml` | 增加 `injector` / `filter` job、`repository_dispatch`、`CPA_INJECTOR_REPO` 传递、build retry、filter 标签与四类 source label；runtime `build` 在新 dispatch 事件下跳过。 |
| `filter/Dockerfile` | 新增三阶段 Node 24 镜像：`deps`（`npm ci --omit=dev`）、`verify`（provenance、策略、image-recovery 文件、`node --check`、`--self-check`）、`runtime`（`python3`+`python3-pil`、`CPA_IMAGE_PYTHON=python3`、`USER node`、`/data`、健康检查、entrypoint）。 |
| `filter/README.md` | filter 镜像构建/运行/安全边界/上线清单。 |
| `scripts/verify_injector_artifact.py` | 核心 artifact 的 source/build/artifact 三阶段失败关闭校验；重算快照摘要；stamp `injectorCommit`；写 `injector-build.json`。 |
| `scripts/retry_command.py` | 仅在 build 使用的有界退避重试包装器（默认首次 + 3 次重试）。 |
| `scripts/resolve_upstreams.py` | 动态解析 cpa-injector HEAD；修复仓库变量覆盖只写默认 repo 输出的问题，使 `CPA_INJECTOR_REPO` 等覆盖真正传入 checkout/契约步骤；三仓库旧调用保持原输出。 |
| `tests/test_dynamic_injector_ci.py` | 新增 workflow/Dockerfile/dockerignore/解析器/重试器/artifact 校验器契约与单测。 |
| `tests/test_upstream_ci_scripts.py` | 适配新增第 4 个 metadata-action 与 filter 构建参数（三个上游 build arg 现为 runtime×2 + filter×1），其余断言不变。 |
| `.dockerignore` | 白名单加入 CI 的 `third_party/cpa-injector/**` 与 `.runtime/**`；显式排除本地状态、密钥、日志、克隆缓存、备份、pycache 等。 |
| `.gitignore` | 忽略 CI 临时目录 `third_party/cpa-injector/`。 |

跨仓库（按 lead 2026-12-31 明确授权，仅 CI 文件，不改 cpa-injector 源码）：

| 文件 | 说明 |
| --- | --- |
| `C:\Users\devin\Desktop\cpa-injector\.github\workflows\core-ci-and-dispatch.yml` | `npm run build` 增加首次 + 最多 3 次退避重试（仅 build）；`--self-check` 补齐 `REMOTE_FILTER_UPSTREAM=http://sub2api:8080`、临时 `REMOTE_FILTER_STATE_DIR`、显式 `REMOTE_FILTER_POLICY_PATH="$PWD/remote-context-guard.json"`；安装 `python3 python3-pil` 并设置 `CPA_IMAGE_PYTHON=python3`。 |

未改动（保留其他任务未提交改动）：`docs/official-cpa.compose.example.yml`、
`tests/test_one_shot_release.py`、根 `Dockerfile`、`config-sync/`、`updater/`。

## 3. 流水线设计

```text
schedule / push / tag / PR / workflow_dispatch / repository_dispatch
  └─ resolve ──► test (Python matrix)
       │             │
       ├─► injector ─┤（checkout 公共 cpa-injector @ resolved commit → npm ci →
       │             │   npm run build [retry] → npm test → verify+stamp+prune →
       │             │   upload cpa-injector-core artifact，含隐藏 .runtime）
       │             │
       └─────────────┴─► filter（下载/校验 artifact → buildx 多架构 → 非 PR 推送）
       │
       ├─► build（仅非 repository_dispatch；runtime/config-sync/updater 原逻辑）
       └─► config-sync（needs build；build 跳过时自动跳过）
```

- `filter` 不依赖 runtime `build`，两套镜像独立失败；`injector` 或 `filter` 失败时
  filter 不推送。`repository_dispatch` 只跑 `resolve/test/injector/filter`。
- filter 镜像名：`ghcr.io/${{ github.repository }}-filter`；Docker Hub 沿用既有
  `DOCKERHUB_REPO` 规则加 `-filter`（默认仓库名即 `cpa2sub2api-filter`）。
- filter 标签：`latest`（默认分支）与 `sha-<完整提交>`；PR 只构建不推送。PR/非默认
  分支不产生 `latest`。
- 三个既有上游 build arg 在 runtime 镜像仍各出现 2 次；filter job 另传 1 次，并写入
  filter 镜像 label 与 build-info。
- cpa-injector 检出使用公开仓库，无自定义 secret；`persist-credentials: false`，
  checkout 固定到 resolve 的 commit 并校验 `git rev-parse HEAD`。
- 不使用 `actions/cache` 缓存 injector 工作区/.runtime；filter Docker 构建无
  `cache-from`/`cache-to`，避免旧核心 layer 复用。

## 4. 校验与 provenance

`scripts/verify_injector_artifact.py`（仅 Python 标准库）：

  - **source**：`git ls-files` 对比核心复制树与检出提交逐字节一致；拒绝多余文件、
    预置 `.runtime` / `node_modules`、本地状态/密钥/日志/备份、pycache；必需文件
    齐全（含 `image-recovery.py` / `image-recovery.cjs`、`turn-window/` 全部 19 个
    文件）；`package.json` 的
    check/test 必须覆盖 `remote-filter.cjs` /
  `remote-filter.test.cjs`；策略必须 `enabled=true`、`compression.enabled=true`、
  `strategies.ccr.enabled=false`。
- **build**：manifest 必须为 version 2；配置的所有 source results / references
  必须 `ok=true`、commit 合法、URL 未漂移；独立按 cpa-injector `snapshotDigest()`
  算法重算 `upstream-modules` 快照摘要；剪除旧版本模块快照；将 injector 检出提交写入
  `.runtime/upstream-sync.json` 顶层 `injectorCommit` / `injectorRepository`；生成
  `injector-build.json`，记录三个已解析上游提交、策略/锁文件/manifest/快照摘要。
  重复执行幂等。
- **artifact**：剪除 `node_modules`、`upstreams` 克隆缓存与测试临时目录后，再次校验
  最终上传/下载产物；要求 `injector-build.json` 与 manifest、策略、package-lock 以及
  本次 `resolve` 的三个上游提交完全一致；拒绝任何额外 `.runtime` 项/本地状态/篡改。

`injector` job 在 build/test 前安装 Python/Pillow 并设置 `CPA_IMAGE_PYTHON=python3`；
在 build/test 后调用 build 阶段 stamp，清理后调用 artifact 阶段；
`filter` job 下载 artifact 后再校验一次。Dockerfile `verify` 阶段还会再核对
`injector-build.json` 与 manifest 的 `injectorCommit`/`injectorRepository`，并执行
`--self-check`（无监听；临时状态目录；显式 `REMOTE_FILTER_UPSTREAM`）；运行镜像安装
`python3-pil` 并设置 `CPA_IMAGE_PYTHON=python3`，Docker 构建时会实际验证
`from PIL import Image` 可导入。

`.runtime/upstream-sync.json` 中的 `cli-proxy-api` / `cpamp` / `sub2api` reference
commit 来自 cpa-injector 构建时对各自 GitHub HEAD 的独立解析；`resolve` job 解析的
`cpa` 是最新 release tag，二者不强制逐位相等。流程校验 reference 完整性/来源，
并把 `resolve` 的三个提交单独记录到 build-info 与镜像 label。

运行时健康信息读取优先级（injector-dev 实现）：manifest 顶层 `injectorCommit` →
`.runtime/injector-build.json` → `REMOTE_FILTER_BUILD_COMMIT`。本流程 stamp manifest
并在运行镜像设置 `REMOTE_FILTER_BUILD_COMMIT`，实测 self-check 报告
`commitSource="manifest:injectorCommit"`。

## 5. 验证记录（2026-12-31，本地）

1. 语法与解析
   - `python -m py_compile` 新增/修改脚本通过。
   - PyYAML `safe_load`：`.github/workflows/docker-publish.yml` 与
     `cpa-injector/.github/workflows/core-ci-and-dispatch.yml` 均解析成功
     （jobs 分别为 6 个 / 2 个）。
2. Python 回归
   - `python -m unittest tests.test_dynamic_injector_ci tests.test_upstream_ci_scripts`
     → **55 tests OK**（含动态检出/无硬编码 commit、Dockerfile `.runtime`/非 root/
     self-check、labels、dockerignore 白名单、repository_dispatch、解析器兼容、
     重试器、artifact 校验器失败关闭、完整 turn-window 树与 image-recovery 必需项）。
   - `python -m unittest discover -s tests -p test_release_acceptance.py`
     → **16 tests OK**。
   - `python -m unittest tests.test_gateway_headers tests.test_preview_gateway_headers
     tests.test_official_updater_policy tests.test_updater_recovery`
     → **30 tests OK**。
   - `python -m flake8 scripts/... tests/... --select=E9,F63,F7,F82` → 0 条。
3. 真实 cpa-injector 核心临时副本集成（不触碰 live 目录/进程/端口）
   - 从本机核心复制可公开文件（排除 `.runtime`/`node_modules`/备份/日志/pycache）到
     临时 git 仓库；第一轮临时提交 `b87097d3cde5f9d120a17b98389d7460941a02fc`
     用于完整 npm 生命周期，第二轮 clean checkout 临时提交
     `2f7d3be897b1bdd663821714562381f9174a94fe` 用于 source/build/artifact/
     self-check 复核；第三轮 clean checkout 临时提交
     `9c6cf927e952d7c11016ae036c0142ddcfe27bf6` 使用最新
     `remote-filter.test.cjs`（50498 字节）与全部 19 个 `turn-window` 文件重跑完整
     npm 生命周期（三者仅临时验证用，非公开仓库 commit）。
   - `verify_injector_artifact.py source` 通过（69 个可公开文件，含
     `image-recovery.py` / `image-recovery.cjs` 与全部 19 个 `turn-window` 文件）。
   - `npm ci --no-audit --no-fund` 成功（2 个包）。第三轮 Windows 本地验证使用
     `CPA_IMAGE_PYTHON=python`（真实 Python 可执行文件；Windows 的 `python3` 是
     `.cmd` shim，Node `spawn` 不能直接执行，属 Windows 本地差异）。
   - 第三轮 `npm run build`（经 `retry_command.py`）一次成功：candidate
     `346 pass / 0 fail`（31s），`.runtime` 正常发布；随后独立 `npm test`：
     **346 pass / 0 fail**（30s）。（Windows 本地用 `npm.cmd` + `CPA_IMAGE_PYTHON=python`，
     Linux CI 用 `npm` + `python3`。）
   - 第三轮 `build --write-build-info` 与清理后的 `artifact` 校验均通过（产物
     `.runtime` 仅余 `upstream-sync.json` + `upstream-modules`；测试残留的
     `.runtime/test-*` 与 `upstreams` 克隆缓存被清理）。
   - 第三轮 `node remote-filter.cjs --self-check` 通过：`ok=true`、`filterVersion=47`、
     `compressionLoaded=true`、`guard.enabled=true`、`ccr.enabled=false`、
     `commitSource="manifest:injectorCommit"`、injector commit 与临时提交
     `9c6cf927…` 一致；产物包含 `image-recovery.py`。
   - 独立 Linux 容器验证（injector-dev 执行，`node:24-bookworm-slim` +
     `apt-get install git python3 python3-pil`，Pillow 9.4.0，`CPA_IMAGE_PYTHON=python3`）：
     从真实 repo 复制且含全 19 个 `turn-window` 文件与最新
     `remote-filter.test.cjs` 的 clean 目录中，`npm run build` 一次通过（candidate
     `346 pass / 0 fail`，38.1s），随后 `npm test` `346 pass / 0 fail`（32.0s），
     `--self-check` 通过。
   - 说明：上述验证在临时副本完成；真实 GitHub Actions 构建、镜像推送与在线验收
     已由 lead 执行，证据见第 6 节。

## 6. 上线与端到端验收（2026-12-31 08:55 CST）

### 6.1 提交、CI 与镜像

- 公开核心 `HyskoaMorroh/cpa-injector` `main`：`8f4b344`（远程适配器/租户隔离）→
  `7423e07`（README 缓冲语义修正）→ `082eca6`（`proxy_loop` 仅对回环上游判定）。
  core CI `52870476534`、`52872160190` 均成功；首次真实 CI 的 346 项测试通过。
- `cpa2sub2api` `master`：`e3e06c7`（本主题代码与既有一步发布/on-shot profile 修复）。
  push CI `52870661475` 全部 job 成功（resolve/test/injector/filter/build/config-sync）；
  cpa-injector 推送触发的 `repository_dispatch` CI `52870728628` 成功，只运行
  resolve/test/injector/filter，`build`/`config-sync` 按设计 skip；循环修复后的
  dispatch CI `52872366136` 同样成功。两次 dispatch 证明 cpa-injector 更新会自动
  触发 filter 重建，且不会顺带重建 runtime。
- 最终 filter 镜像：`swhesong/cpa2sub2api-filter:latest`，Docker Hub index digest
  `sha256:e1949b2fbf2e4bbef4e9a6e143ab35c9bd2757927bb2ddb7e01204666e46c348`
  （linux/amd64 + linux/arm64）；label 为 injector
  `082eca6934e2a39c4438d95fcb6a6cd3121ac5f4`、CPA `ca3da71e...`、
  CPAMP `e4a1e061...`、Sub2API `0cc9f5da...`。上一版
  `sha256:b5158022...`（injector `8f4b344`）已被替换。

### 6.2 ARM1 部署

- 原始上传文件备份：`/root/cpa-remote-filter-backup-20261231`（`.env`
  `5f70dc9f...`、compose `4dabfc75...`、config.yaml `55689ed8...`、Nginx
  `fc96b33a...`）。
- 当前远程：`.env` `8be06df3e6a9b4f5`、compose `c0b7eba330bcf06a`、Nginx
  `53f1a84aea95b30a`；`/opt/deploy/config.yaml` 保持 `55689ed8...` 未被覆盖
  （VPS 的 config.yaml 比本机上传副本新，本主题不需要修改账号配置）。
- 默认 profile 已恢复 `vmqfox,official-cpa`，ARM1 上
  `deploy-cpa2sub2api-filter-1`、`config-sync`、`image-updater`、`sub2api`、
  `official-cpa-runtime` 均在运行；filter/config-sync/sub2api/runtime healthy。
  updater 正在按设计等待 runtime 空闲后晋级新 runtime 镜像（不强制打断活动请求）。
- 镜像下发：filter 使用 Watchtower 跟随 `latest`（`watchtower.enable=true` 标签，
  不在禁用清单）；image-updater 仍只管理 runtime/config-sync 成对发布，不把
  filter 绑入其事务。本次首次上线为立即生效手动 pull 并重建一次，之后
  cpa-injector 推送触发的 filter 新镜像由 Watchtower 轮询拉取。
- filter 容器内端口改为 `18080`（宿主回环仍为 `8071`）。首测暴露了 `proxy_loop`
  的端口比较未区分主机：容器内 8080 与 `http://sub2api:8080` 相同被误判为回环。
  已在线先改容器端口恢复服务，并修复核心（`082eca6`）使其只在回环上游时判环；
  新镜像已用“两个容器都监听 8080”的本地冒烟验证 200，远程继续保留 18080。
- Nginx：`/v1/responses`、`/v1/responses/compact` 的普通 GET/POST/HEAD 走
  `responses_backend`（filter 主、Sub2API 8070 backup）；WS Upgrade 与 OPTIONS
  直连 Sub2API；filter 连接不可用或 5xx 快速回落 backup（POST 的 5xx 不重放）。
- Sub2API 已配置并重启生效 `SECURITY_RESPONSE_HEADERS_ENABLED=true`、
  `SECURITY_RESPONSE_HEADERS_ADDITIONAL_ALLOWED=x-cpa-route-id,x-cpa-image-retried,x-should-retry`；
  启动日志确认 `additional_allowed` 列表。**隐藏头必须放在 `location /` 与
  `/v1/responses`，不能放在 api server 级**：Sub2API 调 runtime 的 `/r/` 也经过
  同一 Nginx，server 级隐藏会让 Sub2API 收不到证据头（首次上线即遇到，已修正并重载）。

### 6.3 验收证据

- 公网无效 Key `POST /v1/responses` → 401（经 filter 到 Sub2API）；公网有效最小
  Responses 请求 → 200，且客户端响应不含 `x-cpa-route-id`、`x-cpa-image-retried`、
  `x-should-retry`。`/r/` 内部链路保留证据头。
- filter `/__remote_filter__/health`（截至 2026-12-31 00:57 UTC）：ok=true、
  filterVersion=47、injector commit `082eca6...`、active=4、requests=76、
  recorder success=146、`observedChannelResponses=13`、`contextGuardSignals=2`、
  缓冲选择 75；日志出现 `context-guard-account-observed`（hash 指纹）与
  `channelObserved:true`，证明 Sub2API→runtime 的渠道证据已送达并用于学习。
- 重启 Sub2API 期间，filter 记录 `retry-scheduled kind=transport`，随后这些请求
  以 success 完成（约 45–60 秒）；说明前置过滤器的有限重试/保活确实在恢复。
- config-sync 启动后完成首次双目标同步：TARGET-A 不变；TARGET-B 按当前
  config.yaml 更新/创建/删除账号并读回核对；`config-sync-status.json`
  `status=ready`、`targets_synced=true`。运行状态与账号结果以该状态文件为准。

### 6.4 边界与运维提示

- 本机 cpa-injector 的请求也经 `https://api.chiangma.com/v1/responses` 进入本
  Nginx，因此会同时经过本机过滤器和远程过滤器（两层）；实测流量 success。两层
  重试/缓冲会叠加，均由各自 30min deadline/预算约束。Nginx 对客户端隐藏证据头，
  因此本机过滤器仍按原方式学习（通常无渠道指纹），远程过滤器负责渠道级学习。
- 远程仅接管 Responses HTTP/SSE；WebSocket、OPTIONS、Chat Completions、Messages、
  管理面与其他路径继续由 Sub2API/runtime 原生处理。
- 远程 CCR 关闭（无远程 retrieve MCP、全局内容 store 不适合多租户）；安全默认
  压缩策略（session-dedup/lite/headroom 等）、原生压缩信号、turn-window、上下文
  守卫、有限重试/保活、图片恢复与限额学习保留。`bufferAlwaysModels` 中的
  `gpt-6.2-sol`/`gpt-6.3-astra`/`gpt-6-luna` 会完整缓冲后再交付语义输出，并发送
  15s `response.in_progress` 心跳；这是用首字延迟换断流可重试性。
- 已交付语义输出后不重放；Cloudflare 边缘超时无法由服务端重试消除；POST 的
  filter 502/503/504 不在 Nginx 重放（避免重复生成）；filter 进程不可用时的连接
  层回落已由本地上线前 55 项 Nginx 冒烟验证。
- 远程 filter 资源边界：单请求体默认 128 MiB、并发默认 64、单容器 1.5 CPU/1G；
  超限返回明确 JSON 413/429，可用 `REMOTE_FILTER_MAX_BODY_BYTES`/
  `REMOTE_FILTER_MAX_ACTIVE` 调整。超过 128 MiB 的 Responses 请求会被 filter 以
  413 拒绝，需要时调大上限；Nginx 本身仍允许至 512 MiB。
- 本地 `config.yaml`（585,587 字节）仍较 VPS（589,487 字节）旧；本次未上传覆盖，
  云端 config-sync 继续以 VPS 文件为准。后续若要让本地副本与线上一致，应单独
  做一次受控同步，不与本次过滤器发布混在一起。

## 7. 风险与待办

- 本主题已完成 commit/push、Docker Hub/GHCR 构建推送、VPS 部署与端到端验收；
  后续由 cpa-injector 开发推送和本仓库发布继续触发 filter 自动更新。
- **前置条件**：公开仓库 `HyskoaMorroh/cpa-injector` 必须存在并包含
  `tools/agentrouter-codex-filter/`、根 `.gitignore`（忽略 `__pycache__`/本地状态）
  与 `core-ci-and-dispatch.yml`；当前 core workflow `TARGET_REPO` 固定
  `HyskoaMorroh/cpa2sub2api`。dispatch 需在 cpa-injector 配置
  `CPA2SUB2API_DISPATCH_TOKEN`；未配置只告警，不阻断 schedule/manual 构建。
- 首次真实 `injector` job 会安装 `python3-pil` 并执行 `npm ci`/`npm run build`
  （访问 npm 与 GitHub）；filter 运行镜像因 `python3`+`python3-pil` 体积会增加。
  若公共仓库网络受限或 npm 源不可达，filter 不会发布，旧镜像保留。build 重试已覆盖
  GitHub 克隆瞬时失败；`npm run build` 内部的契约校验失败也会在重试耗尽后失败
  （不会假绿），独立 `npm test` 不重试。
- 公共仓库如果误提交本地 `.runtime`、账号/配置/状态文件，source/build 校验会失败
  阻断（预期行为）。
- 根 README 与 `DOCKER_DEPLOY.md` 已加入本条入口与部署说明（docs-only 提交不会
  触发新的镜像构建）；文档入口为本文件与 `filter/README.md`。部署侧已确认
  公网只代理只读观测台 UI/登录/快照/SSE 路径（需要独立
  `REMOTE_FILTER_DASHBOARD_TOKEN`；健康与指标仍仅对回环/私网 socket 放行，
  公网 `/__remote_filter__/health`、`/metrics` 返回 404）、
  `REMOTE_FILTER_UPSTREAM` 显式传入、`/data` 可写卷与 `/tmp` tmpfs。

## 8. v48 原会话续接发布与 ARM1 升级（2026-12-31 11:27 CST）

- **injector**：`HyskoaMorroh/cpa-injector` `main` 推送 `32591dc`（11 files，
  `feat(filter): recover original sessions after compaction and limit rejections`）。
  core CI `52892946223` 成功（core 1m15s、dispatch 3s）；cpa-injector 回归由 CI
  366 项通过。新增能力：原生压缩被拒后的本地摘录回退、近 250K/硬轮次安全折叠、
  脱敏通用 400 的限额裁剪、显式/观测器缺模型能力重放、`auth_unavailable` 重试、
  嵌套密文清理、缓冲下客户端工具参数重试、输出前最大流时长单次重试、窗口容量
  可配置与观测台新计数。边界（已交付输出/绑定/顶层密文/本地摘要质量等）见
  cpa-injector 本地报告《错误.docx 逐条排查与 v48 原会话续接修复》与
  `CORE_README.md`；本仓库内的对应记录见下文验收与最终报告。
- **重建**：cpa-injector 推送触发 `repository_dispatch(injector-updated)`，
  cpa2sub2api run `52893131471` 成功（resolve、Python 3.9/3.12/3.13 测试、
  injector、filter 全部成功；build/config-sync 按设计 skipped）。filter 构建
  2m55s。
- **镜像**：`swhesong/cpa2sub2api-filter:latest` 索引摘要
  `sha256:a8e34b68fba4a9a4fe83847346d041d12728bdf267d81ad79e2cd2b44683183c`
  （linux/amd64 + linux/arm64）。ARM1 上 `RepoDigests` 与 Docker Hub latest 匹配；
  镜像标签：injector `32591dc1930daf74e3aa49968c97216ac6df9a27`、CPA
  `ca3da71e2d62c4a08c41539b24cbb854a0c85db5`、CPAMP
  `e4a1e061d536f489c590aeb2306d07fee1b2feb7`、Sub2API
  `d3dc15d7bc27ee824dacfbd9cd6a2ce7324de9fa`；cpa2sub2api 仓库 revision
  `5f61a72882cb766353872c770f804a433412732d`。本次 resolve 的 Sub2API commit
  已从上次的 `0cc9f5da` 前进到 `d3dc15d7`，镜像内实际携带最新的 filter 构建。
- **ARM1 升级**：`cd /opt/deploy && docker compose --profile official-cpa pull
  cpa2sub2api-filter && docker compose --profile official-cpa up -d --no-deps
  cpa2sub2api-filter`；容器健康，`nginx -t` 成功。升级后健康：`ok=true`、
  `filterVersion=48`、injector `32591dc`、Recorder success=1152/failed=26、
  `contextGuardWindows=42`；公网无效 Key 探针返回 401；filter 近期日志无
  `service-error`/`stream-error`/`transport-error`。
- **未改变的运维边界**：本机 live 仍持续有 4–5 个活动请求，尚未在 active=0 窗口
  重载；已排队 `pending-context-guard-reload.json`，watcher 会在首次空闲时装载
  v48。远程仅普通 GET/POST `/v1/responses`、`/v1/responses/compact` 经 filter；
  WS Upgrade、OPTIONS、HEAD、Chat Completions、Messages、`chiangma.com` vhost
  继续直连 Sub2API。运行中 Sub2API/CPAMP/runtime 与 resolved 的版本漂移与
  Watchtower label 语义仍需运维在低峰收口；本次只对 filter 做了手动重建并验证。
- **回滚**：旧 filter 镜像 digest `sha256:e1949b2f...`（injector `082eca6`）
  在 ARM1 镜像缓存与 Docker Hub 历史中保留；`docker compose up -d --no-deps`
  可回退到指定 digest。旧 runtime/config-sync 未重建；VPS `/opt/deploy/config.yaml`
  仍保持 `55689ed8...` 未被覆盖。

## 9. 远程观测台与 ARM2 等价上线（2026-12-31 12:15 CST）

- **代码与 CI**：cpa-injector `main` 在 `32591dc` 之上新增 `2738e79`
  （`feat(filter): add secure remote observatory`）与 `9e9b8c2`
  （`fix(filter): accept Pirten 1.10 handoff contract`）。首次 core CI
  `52897839608` 因上游 `jliushi/magpie-pirten-turn-guard` 1.10.0 删除
  `callLimitError`/`contextLimitError` 常量而失败；`9e9b8c2` 改为对 1.10+ 使用
  精确的 100 次/250K 回退识别（边界变化 fail-closed），本地 `npm run build`
  对最新上游成功、全量 **369/369** 通过。core CI `52898436132` 成功；
  cpa2sub2api run `52898676224` 成功（4m42s；resolve、Python 3.9/3.12/3.13、
  injector、filter 全成功，build/config-sync skipped）。
- **最终镜像**：`swhesong/cpa2sub2api-filter:latest` 索引摘要
  `sha256:687ea4b5b31ebeb634414eed360f86ad0f6e8aa54f8bc9da497f229f228a2f70`
  （amd64 `148d3962796e…`、arm64 `f843de80b0fa…`），ARM1/ARM2 上 image ID
  `sha256:33821b87bb08406d5d938815ba2ee3d39a65d4cb2b2757596aef42f847205f5b`
  与 latest 摘要一致；injector label `9e9b8c284eee4d85bf6703fbb7b8cfdc85255723`、
  CPA `ca3da71e…`、CPAMP `e4a1e061…`、Sub2API `d3dc15d7…`、仓库 revision
  `de92ab8bbfd4958bdf1aebfcaa082ea4c79f0075`。
- **远程观测台**：`/__remote_filter__/ui` 为只读实时观测台，需配置
  `REMOTE_FILTER_DASHBOARD_TOKEN`（16–256 位 URL 安全字符；未配置时 UI 路径全
  404）。登录 `POST /ui/login`（JSON）经常量时间比较后种下 `HttpOnly`、
  `SameSite=Strict`、`Path=/__remote_filter__/` 的 Cookie（浏览器 `Max-Age`
  12 小时，HTTPS 时带 `Secure`）；`NODE_ENV=production` 下非 HTTPS 登录返回
  `https_required`，登录/退出拒绝跨站 `Origin`/`Sec-Fetch-Site`。令牌不进入
  HTML、snapshot、`localStorage`、Access 日志或查询参数；支持 `Authorization:
  Bearer` 只读自动化。页面只读，无 stop/restart/控制面动作，使用 CSP
  （`connect-src 'self'`、`frame-ancestors 'none'`）、`X-Frame-Options: DENY`、
  `Cache-Control: no-store`；`/health`、`/metrics` 公网仍 404。
- **观测数据**：SSE 每秒 snapshot、15s 注释 ping；背压时跳过生成并在 `drain`
  恢复，1 MiB 缓冲或 20s 无 drain 断连；并发流上限 8（超限 429），容器停机
  主动关闭流。学习文件按 mtime/size 缓存；窗口作用域的 model 汇总不重复计数；
  channels 仅使用真实账号指纹（完整指纹键、最多渲染 50 行），recentEvidence 上限
  24 行；上下文 token 能力有独立展示，本机报错/关联列显示“不采集”，文件缺失或
  非法时 observer 为 `degraded`。12 小时与退出为浏览器 Cookie 边界，非服务端
  会话吊销；立即吊销需轮换令牌并重启容器，已打开 SSE 亦随之关闭。详见 cpa-injector
  `CORE_README.md` 的 Remote observatory 一节。
- **ARM1**：04:11:38Z pull + `--no-deps` 重建，容器 healthy；health v48/injector
  `9e9b8c2`；真实流量 `request-started=23`、`context-guard-account-observed=14`、
  `observedChannelResponses=14`。公网 UI 200、登录 200 + HttpOnly/Strict/Secure
  Cookie、snapshot 200、SSE 连续两帧、health/metrics 404、非法 Key 的
  `/v1/responses` 与 `/v1/responses/compact` 均 401。
- **ARM2（api.siffcity.ccwu.cc）**：主 compose 给 Sub2API 增加
  `SECURITY_RESPONSE_HEADERS_ENABLED=true` 与
  `SECURITY_RESPONSE_HEADERS_ADDITIONAL_ALLOWED=x-cpa-route-id,x-cpa-image-retried,x-should-retry`，
  配置 hash `52c746dc…` → `4c98e948…`，04:12:48Z 重建 healthy。新增独立
  `/opt/cpa-remote-filter` Compose 项目（容器 `cpa2sub2api-filter`、
  `127.0.0.1:18084→18080`、外部网络 `sub2api-vps_sub2api-backend`、独立状态卷、
  Watchtower `enable=false`）；filter 与 ARM1 同镜像、同策略、healthy。Nginx 增加
  `responses_backend`（18084 主、18083 backup）、`/v1/responses`、`/compact`、
  UI 路径与 `/__remote_filter__/` 404，公网探针：UI 200、health/metrics 404、
  非法 Key 401，filter 日志确认请求进入。ARM2 当前仅有非法 Key 探测
  （`observedChannelResponses=0`），尚无真实渠道学习样本；已对齐证据头环境，
  真实流量到达后进入同一学习路径。
- **等价与差异**：两站同镜像摘要/版本；健康快照深比较 `filterVersion`、`upstream`、
  `guard`、`build` 完全相等，`policy` 仅 `loadedAt` 时间戳不同。guard 配置
  （turnLimit 90、
  inputItemLimit 800、contextWindowTokens 1,000,000、autoCompact 950,000、
  bufferAlwaysModels 3、bufferModels `gpt-6.3-astra`、bufferMinTurns 60、CCR
  关闭）、同 Nginx Responses/观测台路由语义、同 Sub2API 证据头透传与客户端隐藏。
  WS/OPTIONS/HEAD、Chat Completions、Messages 在两边同样直连 Sub2API。两站为
  独立 VPS/账号池/状态，模型结果与统计不会逐位相同；ARM1 另有 runtime/config-sync/
  updater 与 `/r/`、`/cpa/`，ARM2 为单站 Sub2API。
- **运维边界**：ARM2 filter 被 Watchtower 排除，后续需在 `/opt/cpa-remote-filter`
  手动 `pull` + `up -d`；ARM1 runtime/Sub2API/CPAMP 与 resolved 的版本漂移、
  ARM2 Sub2API 旧版本仍按前文记录，不伪装为已升级。两站共用同一只读观测令牌；
  轮换/吊销需同时更新两站并重启 filter。配置备份：ARM1
  `/root/backups/remote-observatory-20261231-113834/`（及本地
  `_work-backups\remote-observatory-20261231-113834\`）；回滚 ARM1 可指定旧镜像
  `sha256:a8e34b68…`，ARM2 可停止/移除新 filter 项目并恢复主 compose、Nginx 备份。
- **本机 live**：v48 pending reload 已恢复为
  `pending-context-guard-reload.json`，watcher 运行中；截至 12:15 CST 仍有活动
  请求，live 仍为 v46/PID 12136，未强停。

## 10. 观测台用户级登录与按用户数据隔离（2026-12-31）

### 10.1 取代 §9 的临时令牌/公开入口模式

- 按用户后续要求，`/__remote_filter__/ui` 的登录框从“访问令牌”改为
  **Sub2API 邮箱或用户名 + 密码**；`aci.chiangma.com` 的 Nginx 免密自动注入
  Authorization 已撤销，任何公网访问都必须先登录。`REMOTE_FILTER_DASHBOARD_TOKEN`
  只保留为可选的运维/自动化 `Authorization: Bearer` 凭证，不再用于浏览器登录，
  也不再由 Nginx 注入；`aci.chiangma.com` 根路径仍直接打开观测台页面，但现在
  先显示登录表单。
- **历史边界**：功能上线前过滤器没有调用者归属字段，历史请求无法安全拆分到个人；
  它们只在管理员“全部”视图中显示并标为“未归属”，不会出现在任何人的个人视图。
  个人统计只覆盖上线后的新请求。

### 10.2 登录、会话与映射

- 浏览器原生表单 POST 到 `/__remote_filter__/ui/login`（`autocomplete=username` /
  `current-password`，支持浏览器保存密码），`dashboard-auth.cjs` 用服务端
  `REMOTE_FILTER_SUB2API_ADMIN_KEY` 解析用户名到邮箱，再调用 Sub2API
  `POST /api/v1/auth/login` 校验密码。支持 TOTP 第二步（服务端保存 Sub2API 临时
  token，浏览器仅拿 HttpOnly 挑战 Cookie，5 分钟内最多 5 次尝试）。
- 登录后只签发不透明 HttpOnly 会话 Cookie（`Secure`、`SameSite=Strict`、
  `Path=/__remote_filter__/`、默认 12 小时）；服务端保存会话哈希，退出时删除会话、
  清 Cookie 并关闭该会话 SSE。密码、Sub2API access/refresh token、TOTP 临时 token
  与原始 API Key 均不落盘、不写日志、不返回浏览器。
- `sub2api-directory.cjs` 分页读取管理端用户与该用户 API Key，原始 Key 只在内存
  计算与代理一致的 SHA-256 租户 ID；跨用户重复 Key 视为歧义并从所有个人视图剔除。
  目录默认 60 秒刷新，失败保留上一份完整映射；只有当前目录映射的 Key 才创建租户
  记录器（伪造 Key 不能挤占真实用户）。同一 Key 归属变化时清除旧租户历史，重启后
  由持久化的归属表继续校验。
- 会话每次请求和 SSE tick 均按当前目录重新校验：账号删除/禁用立即失效，角色降权
  立即失去 `all`；管理员浏览器 `all` 需目录映射新鲜且当前仍为活跃管理员，否则退回
  `own`；运维 Bearer 始终拥有全部权限。

### 10.3 按请求归属与范围隔离

- `proxy.cjs` 在请求解析出租户后、任何观测事件之前回调 `onTenantResolved`
  （POST 与允许的 GET 均归属）；`tenant-metrics.cjs` 将同一事件写入全局 Recorder
  和所属租户 Recorder。个人视图只合并本人名下租户记录器，**不返回**全局 stats、
  守卫配置、observer 证据、upstream 或其他调用者行；`scope=all` 仅管理员且由服务端
  强制（`userId` 等查询参数无效，普通用户返回 403 `scope_forbidden`）。
- 管理员“全部”返回全局数据，最近请求新增“调用者”列（Sub2API 用户名/邮箱与 Key
  名称）；个人范围的调用者标签只取已验证会话身份，避免可变请求 ID 串人。请求 ID
  在重启后从已持久化的最大 ID 之后继续。`tenant-metrics.json` 仅保存不透明哈希、
  归属用户 ID、请求 ID 与 Recorder 安全字段。
- 前端新增当前用户、管理员“仅自己/全部”切换、数据范围提示；个人范围隐藏全局
  守卫/学习卡片。原生表单、管理员/普通用户范围切换、退出、TOTP 和并发/隔离边界
  均有自动化测试。

### 10.4 发布与实机验收

- 最终镜像：`swhesong/cpa2sub2api-filter:latest` 摘要
  `sha256:1f91ad452d0c1fabdcab80345357f10db6be2030ed0e75434ae3a356f60c08b5`
  （image ID `sha256:3e95ab6c…`；injector `64dd826`、CPA `ca3da71e`、CPAMP
  `c4688187`、Sub2API `73c6954c`）。cpa-injector 最终提交 `64dd826`；core CI
  `52919613063`、cpa2sub2api `52919792214` 成功。ARM1/ARM2 均运行该镜像并
  healthy，health v48、目录映射 ready（ARM1 28 用户/29 Key；ARM2 1 用户/3 Key）。
- 配置：ARM1 `nginx.conf` `68f152ea…`（74,501 B）、`docker-compose.yml`
  `765aca5c…`（135,384 B）、`.env` 不变；ARM2 Nginx `828fb6fd…`（65,952 B）、
  filter compose `def395bd…`（2,594 B）、独立 `.env` 600 权限并含 ARM2 管理员 Key。
  ARM1 compose 用 `${SUB2API_ADMIN_KEY:-}` 传入
  `REMOTE_FILTER_SUB2API_ADMIN_KEY`；ARM2 独立 env 使用 ARM1 `.env` 中的
  `SUB2API_SIFFCITY_ADMIN_KEY`。两站 Nginx UI 路由把 `X-Real-IP`/
  `X-Forwarded-For` 设为 `$remote_addr`，登录体 8 KiB，保持 SSE 关缓冲；aci 所有
  位置不再 include 认证文件/隐藏退出按钮，旧 include 已移入备份。
- 公网与真实 Chrome（Playwright + 系统 Chrome，27/27 检查通过）：
  - aci 根路径 200 显示 Sub2API 登录表单；无会话 snapshot 401、health 404；
    ARM1/ARM2 的 API UI 均 200 登录页、无会话 snapshot 401。
  - 错误密码回跳并显示“邮箱/用户名或密码不正确”，无 Cookie、不回显密码；用户名
    `root` + 密码与邮箱 + 密码两种方式均登录成功。
  - 管理员默认“全部”：200 条最近请求有 3 个不同调用者标签（96 条含邮箱），
    observer/stats/guard 正常；切换“仅自己”后 79 条请求、1 个调用者且全部等于
    当前用户，payload 无 observer/stats/contextGuard/upstream，页面隐藏全局卡片；
    再切回“全部”恢复。两站管理员 own/all 均验证。
  - Cookie 为 `HttpOnly` + `Secure` + `SameSite=Strict` + `Path=/__remote_filter__/`
    + 带过期时间；`document.cookie` 与 localStorage 均无会话/凭证。
  - 退出后立即显示登录页、`/ui/session` 为 `{"authenticated":false}`、Cookie 清除，
    服务端会话与 SSE 同时吊销。ARM2 无页面 JS 错误；ARM1 仅有 CSP 按设计拦截
    Cloudflare Insights 的既有报错。
  - 实机验收中额外发现并修复：Chrome 在 `Referrer-Policy: no-referrer` 下原生表单
    发送 `Origin: null`（仅对 `Sec-Fetch-Site: same-origin` 放行，跨站仍拒绝）；
    退出按钮 fetch 与重载竞态（改为等待退出成功后直接收起应用、清 SSE/登录态）。
- 备份与回滚：本地 `_work-backups\remote-user-auth-20261231-141505\`，远端两站
  `/root/backups/remote-user-auth-20261231-141505/`（旧 Nginx/compose/env、自动认证
  include 与验证证据）。回滚 ARM1 需恢复 Nginx/compose 并重建 filter；ARM2 恢复
  `/opt/cpa-remote-filter` 的 compose/env 与 Nginx 后重建。
- 未实机覆盖：普通用户实机登录（无授权生产密码，不能擅自创建/改生产账号）与 TOTP
  实机步骤（管理员未开 TOTP）由自动化测试覆盖；两站 Sub2API 登录验证码当前关闭，
  若未来开启需另行适配（观测台密码适配器不提供验证码证明）。
