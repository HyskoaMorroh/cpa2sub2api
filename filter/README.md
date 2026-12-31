# cpa2sub2api-filter（独立远程过滤镜像）

本目录只定义独立的 `cpa2sub2api-filter` 镜像。它把 [cpa-injector](https://github.com/HyskoaMorroh/cpa-injector)
公共仓库里的 `tools/agentrouter-codex-filter/` 核心（以及构建生成的 `.runtime`）打进
Node 24 镜像，以 `remote-filter.cjs` 监听 8080，为远程 Sub2API 提供上下文守卫、压缩、
重试/心跳与用量信号。runtime / config-sync / updater 三个既有镜像不包含本目录代码。

> 当前状态：本地实现已完成并通过单测与临时副本集成验证；尚未 commit/push、尚未执行
> Docker 构建或在线部署。首次真实发布由维护者完成，见文末上线清单。

## 1. 构建来源与流水线

`.github/workflows/docker-publish.yml` 中与本镜像相关的 job：

| job | 作用 |
| --- | --- |
| `resolve` | 解析三个既有上游与 cpa-injector 最新 `main` 提交；输出 `injector_commit` / `injector_repo`。仓库变量 `CPA_INJECTOR_REPO` 可覆盖，留空仍用 `HyskoaMorroh/cpa-injector`。 |
| `injector` | 用解析出的 commit 检出**公开** cpa-injector 仓库（不需要 secret，`persist-credentials: false`）到 `injector-src`，复制核心到 `third_party/cpa-injector`；校验源树；安装 `python3-pil` 并设置 `CPA_IMAGE_PYTHON=python3`；Node 24 下执行 `npm ci`、`npm run build`（最多 3 次退避重试）、`npm test`；校验并 stamp `.runtime/upstream-sync.json`；清理缓存后上传 `cpa-injector-core` artifact（`include-hidden-files: true`，确保 `.runtime` 被传出）。 |
| `filter` | 依赖 `resolve` / `test` / `injector`，不依赖 runtime `build`。下载 artifact 并再次校验；用 `filter/Dockerfile` 构建多架构镜像；非 PR 时推送 GHCR 与（已配置凭据时的）Docker Hub。 |
| `build` / `config-sync` | 行为保持不变：`push`/`tag`/PR/`schedule`/`workflow_dispatch` 仍触发；新事件 `repository_dispatch(injector-updated)` 不重建 runtime/config-sync，只重建 filter。 |

镜像名与标签：

- GHCR：`ghcr.io/<owner>/<repo>-filter`（本仓库即 `ghcr.io/HyskoaMorroh/cpa2sub2api-filter`）。
- Docker Hub：`$DOCKERHUB_USERNAME/<DOCKERHUB_IMAGE 或仓库名>-filter`；默认仓库名下即
  `$DOCKERHUB_USERNAME/cpa2sub2api-filter`。与 config-sync/updater 相同，只有
  `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN` 都设置时才推送。
- 标签：`latest`（仅默认分支）与 `sha-<40位提交>`；PR 只构建不推送。

### 触发与 cpa-injector 自动联动

- `cpa-injector/.github/workflows/core-ci-and-dispatch.yml` 在核心推送后执行
  build（同样最多 3 次退避重试）、测试与 `--self-check`，成功且配置了
  `CPA2SUB2API_DISPATCH_TOKEN` 时向本仓库发送 `repository_dispatch`，
  `event_type=injector-updated`。
- 本工作流收到 `injector-updated` 后仍会重新 `resolve` 最新 cpa-injector `main`，
  不信任 payload 里的旧 SHA；仅 `test`/`injector`/`filter` 生效，`build` 与
  `config-sync` 被跳过。`repository_dispatch` 使用独立 concurrency 组，不会取消
  正在进行的 runtime 发布构建。
- 若 dispatch token 未配置，cpa-injector 的 workflow 会告警但不失败；每日本仓库
  schedule 与手动触发仍会拉到最新核心。

### 构建重试（仅 `npm run build`）

cpa-injector 的 build 会从 GitHub 克隆固定上游，偶发 TLS/连接中断。`injector` job
用 `scripts/retry_command.py` 包裹**仅 build 命令**：

```bash
python3 scripts/retry_command.py --retries 3 --backoff-seconds 10 \
  --cwd third_party/cpa-injector -- npm run build
```

即首次尝试 + 最多 3 次重试（共 4 次），失败后依次等待 10 / 20 / 30 秒；最终失败返回
最后一次退出码。`npm test` 与后续校验步骤完全不在重试范围内，失败立即阻断。注意
`npm run build` 内部本就会执行 cpa-injector 自己的源码契约校验；若该内部校验失败，
重试耗尽后仍会失败，不会产生“绿”的假象。

cpa-injector 的测试与 `image-recovery.cjs` 会通过 `CPA_IMAGE_PYTHON`（默认 `python`）
调用 `image-recovery.py`，该脚本使用 Pillow 处理按需图片。因此 `injector` job 在
`npm ci` 之前执行 `sudo apt-get install -y --no-install-recommends python3 python3-pil`，
并在 job 级设置 `CPA_IMAGE_PYTHON=python3`（`npm run build` 内部的隔离校验会继承该
变量）；`cpa-injector` 的 `core-ci-and-dispatch.yml` 做了相同处理。

## 2. 镜像内容与安全边界

- 构建上下文由 `.dockerignore` 白名单控制；仅 `third_party/cpa-injector/`（CI 临时
  产物）、`filter/Dockerfile` 等显式条目进入，根目录 `.env`、账号、配置、日志、历史
  备份均不进入。
- 镜像分三阶段：`deps`（按 `package-lock.json` 执行 `npm ci --omit=dev`）、
  `verify`（校验必需文件含 `image-recovery.py`/`image-recovery.cjs`、provenance、
  策略安全默认，执行 `node --check` 与 `--self-check`）、`runtime`（安装
  `python3 python3-pil ca-certificates` 并验证 `from PIL import Image`，仅复制校验后的
  `/app/injector`，`USER node`）。运行镜像设置 `CPA_IMAGE_PYTHON=python3`，因为远程
  filter 复用 `image-recovery.py` 做按需图片处理；因此镜像体积会增加，这是预期取舍。
- `.dockerignore` 还显式排除 `third_party/cpa-injector` 下的 `.env*`、`config.yaml`、
  `accounts.txt`、`node_modules`、`.runtime/upstreams` 克隆缓存、`.runtime` 运行态
  文件（`context-guard-windows.json`、`context-guard-learned.json`、
  `session-affinity.json`、`metrics.json`、`ccr-store.json` 等）、日志、`.git` 与
  历史备份；`__pycache__`/`.pyc` 同样排除。
- 镜像中 `/app/injector/.runtime` 只保留已验证的
  `upstream-sync.json` + `upstream-modules/<name>/<commit>/source`；不含本机账号、
  学习状态、CCR store、日志或上游克隆缓存。`injector-build.json` 记录本次核心提交、
  上游解析提交、策略与 manifest/快照摘要。
- 复制步骤使用整目录 `cp -a`（无扩展名白名单），`turn-window/` 全部文件（含
  `README.md`、`integration-manifest.json`、`source.json`、`page/`、`vendor/`）与
  `image-recovery.py`/`image-recovery.cjs` 均必须进入 artifact 与镜像；校验脚本把
  `turn-window/` 的 19 个文件与 image-recovery 文件列为必需项，缺少任意一项立即失败
  （避免手工 clean copy 漏 `README.md` 导致 Magpie 集成测试失败）。
- 公开仓库检出失败、npm ci/build/test 失败、校验失败或 Docker 构建失败时，`filter`
  job 不会推送；`:latest` 仍指向旧的完整镜像。找不到/无法访问 cpa-injector 仓库只
  阻断 filter，不破坏既有 runtime 发布链。
- 缓存：`injector` job 不使用 `actions/cache` 缓存工作区/.runtime；filter 构建刻意
  不配置 `cache-from` / `cache-to`，每次均从本次运行解析的 cpa-injector 产物构建。

校验脚本 `scripts/verify_injector_artifact.py` 分三阶段（`source` / `build` /
`artifact`）失败关闭：

1. **source**：检出 HEAD 必须等于 resolve 的 commit；`third_party/cpa-injector` 必须
   与 git checkout 逐字节一致且无多余文件；必需文件（`remote-filter.cjs`、
   `remote-context-guard.json`、`remote-filter.test.cjs`、`turn-window/` 全 19 个
   文件、`image-recovery.py/.cjs` 等）齐全；`package.json` 的
   `check` 覆盖 `remote-filter.cjs`、`test` 覆盖 `remote-filter.test.cjs`、`build`
   使用 `upstream-sync.cjs`；策略 `enabled=true`、`compression.enabled=true`、
   `strategies.ccr.enabled=false`；禁止预置 `.runtime`/`node_modules`/本地状态。
2. **build**：校验 `.runtime/upstream-sync.json` 为 version 2，所有配置的 source
   result 与 reference 都 `ok=true`、commit 合法、URL 未漂移；按 cpa-injector 的
   `snapshotDigest()` 算法重算每个 `upstream-modules` 快照摘要；剪除旧版本快照；把
   解析出的 injector commit 写入 manifest 顶层 `injectorCommit` / `injectorRepository`；
   写入 `injector-build.json`（含 `resolvedUpstreams` 三个提交、manifest/policy/lock
   摘要）。可重复执行（幂等）。
3. **artifact**：下载后的最终产物不得含 `node_modules`、upstreams 克隆缓存、测试
   临时目录或本地状态；`injector-build.json` 必须与 manifest、策略、package-lock
   及本次工作流解析出的三个上游提交完全一致；缺少/过期/被篡改一律失败。

> 说明：`.runtime/upstream-sync.json` 里的 `cli-proxy-api` / `cpamp` / `sub2api`
> reference 是 cpa-injector 在自身 build 时对 GitHub HEAD 的独立解析，和本仓库
> `resolve` job 解析的 `cpa`（最新 release）/`cpamp`/`sub2api` 不强制逐位相等
> （例如 CPA release tag 可能落后于 HEAD）。本流程校验这些 reference 完整、来源
> 未漂移，并把本仓库解析出的三个提交单独记入 build-info 与镜像 label。

## 3. 运行时契约

| 项 | 值 / 说明 |
| --- | --- |
| Entrypoint | `node /app/injector/remote-filter.cjs` |
| 监听 | `0.0.0.0:8080`（`REMOTE_FILTER_PORT` 可覆盖），镜像 `EXPOSE 8080` |
| 上游 | **无默认值**，必须由部署显式提供 `REMOTE_FILTER_UPSTREAM`（例如 `http://sub2api:8080`） |
| 状态目录 | `REMOTE_FILTER_STATE_DIR=/data`；需挂载运行用户 `node`（uid 1000）可写卷 |
| 策略 | `REMOTE_FILTER_POLICY_PATH=/app/injector/remote-context-guard.json` |
| 状态文件 | 运行后由 remote-filter 写入 `/data`：`session-affinity.json`、`context-guard-windows.json`、`context-guard-learned.json`、`metrics.json` |
| 构建标识 | `REMOTE_FILTER_BUILD_COMMIT=<injector commit>`；同时 manifest 顶层 `injectorCommit` 优先被 health 读取 |
| Python/Pillow | 运行镜像安装 `python3`、`python3-pil`、`ca-certificates`；`CPA_IMAGE_PYTHON=python3` 供 `image-recovery.cjs` 调用 `image-recovery.py` |
| 用户 | `USER node`；`/app/injector` 与 `/data` 均归 `node`；支持 `read_only: true` 根文件系统（`/tmp` 用 tmpfs） |
| 健康检查 | 镜像 `HEALTHCHECK` 与 compose 均调用 `node /app/injector/remote-filter.cjs --healthcheck`（读取 `REMOTE_FILTER_PORT`，访问 loopback `/__remote_filter__/health`） |
| 信号 | `STOPSIGNAL SIGTERM`；remote-filter 自行处理 SIGTERM/SIGINT 优雅退出 |

运行策略 `remote-context-guard.json`（随 cpa-injector 源码公开，镜像内不修改）：
`enabled=true`、`turnLimit=90`、`inputItemLimit=800`、`contextWindowTokens=1000000`、
`autoCompactTokenLimit=950000`、`agents=["codex"]`、`protocols=["responses"]`、
`compression.enabled=true`、`compression.strategies.ccr.enabled=false`。远程模式关闭
CCR 持久 store，避免跨租户内容；状态按 API Key 派生租户隔离。

健康/指标端点 `/__remote_filter__/*` 只允许 loopback 或私有/Docker 内网；Nginx 不应
对外暴露该路径（由部署配置保证，本仓库未修改 nginx/compose）。`/__codex_filter__*`
管理路由在远程模式不可用。

### 镜像 label

```text
io.cpa2sub2api.source.injector=<resolved cpa-injector commit>
io.cpa2sub2api.source.injector.repo=<resolved owner/repo>
io.cpa2sub2api.source.cpa=<resolved CLIProxyAPI commit>
io.cpa2sub2api.source.cpamp=<resolved CPAMP commit>
io.cpa2sub2api.source.sub2api=<resolved Sub2API commit>
```

runtime / config-sync / updater 既有 label 与构建参数保持不变。

## 4. 本地校验与手动构建

```bash
python -m unittest tests.test_dynamic_injector_ci tests.test_upstream_ci_scripts
python -m unittest discover -s tests -p test_release_acceptance.py
python - <<'PY'
import yaml
from pathlib import Path
for path in (".github/workflows/docker-publish.yml",):
    yaml.safe_load(Path(path).read_text(encoding="utf-8"))
PY
```

本地手动 `docker build` 需要先把**干净**的 cpa-injector 核心构建产物放到
`third_party/cpa-injector`（推荐下载 CI 的 `cpa-injector-core` artifact；不要直接复制
本机正在运行的 cpa-injector 工作目录，其中包含 `.runtime` 运行态、日志与账号配置）。
`third_party/cpa-injector/` 已在 `.gitignore` 中，**不得提交**。

```bash
docker build -f filter/Dockerfile \
  --build-arg NODE_IMAGE=node:24-bookworm-slim \
  --build-arg INJECTOR_REPO=HyskoaMorroh/cpa-injector \
  --build-arg INJECTOR_SOURCE_COMMIT=<40位提交> \
  --build-arg CPA_SOURCE_COMMIT=<40位提交> \
  --build-arg CPAMP_SOURCE_COMMIT=<40位提交> \
  --build-arg SUB2API_SOURCE_COMMIT=<40位提交> \
  -t cpa2sub2api-filter:local .
```

`filter/Dockerfile` 会运行 `--self-check`，缺上游 env 时会有意失败；手动
`docker run` 需显式传 `-e REMOTE_FILTER_UPSTREAM=http://sub2api:8080`、挂载 `/data`，
并可按部署方式加 `--read-only --tmpfs /tmp`。`NODE_IMAGE` 必须为 Node 24 系列。

## 5. 首次上线清单（未在本轮执行）

1. 创建/推送公开仓库 `HyskoaMorroh/cpa-injector`：包含
   `tools/agentrouter-codex-filter/`、根 `.gitignore` 与
   `.github/workflows/core-ci-and-dispatch.yml`；不要在公开仓库提交本机
   `.runtime`、账号、日志、备份或 `.env`。
2. 在 cpa-injector 仓库配置 secret `CPA2SUB2API_DISPATCH_TOKEN`（能向
   `HyskoaMorroh/cpa2sub2api` 发送 repository dispatch；当前 core workflow 的
   `TARGET_REPO` 为该仓库，如仓库迁移需同步修改）。
3. 在 cpa2sub2api 仓库确认既有 `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` /
   `DOCKERHUB_IMAGE`；可选 `CPA_INJECTOR_REPO`、`NODE_IMAGE`、`BUILD_PLATFORMS`。
   不设 `CPA_INJECTOR_REPO` 即用默认公开仓库。
4. 提交并推送 cpa2sub2api 改动（含本目录、workflow、脚本与测试）；等待首次 CI：
   确认 `injector`、`filter` 成功，GHCR（及 Docker Hub）出现
   `cpa2sub2api-filter:latest` 与 `sha-<commit>`，检查 image labels 与
   `docker history`/配置无本地状态。
5. 部署侧（compose）继续使用 `REMOTE_FILTER_UPSTREAM` 显式上游、`/data` 可写卷、
   `read_only` 根文件系统与 `/tmp` tmpfs；确认健康检查通过、`/__remote_filter__/*`
   未被 Nginx 对外暴露。部署、nginx 与 `.env` 不在本目录改动范围。
6. 真实镜像与部署验收前，不要把本目录描述为“已上线”；以发布仓库与 CI 结果为准。
