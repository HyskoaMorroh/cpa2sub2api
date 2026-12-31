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
- 本仓库未修改 `.env`、`docker-compose.yml`、`nginx.conf`、根 `Dockerfile`，未执行
  commit/push 或 Docker 构建，未触碰本机 live cpa-injector 的 `.runtime`、18181
  进程或端口。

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
     `--self-check` 通过。真实 GitHub Actions 上的 filter 镜像构建仍待 lead 触发。
   - 说明：上述验证在临时副本完成，未执行 Docker build/push；最终镜像构建与在线
     验证需由 lead 触发 CI 后确认。

## 6. 风险与待办

- **尚未执行**：commit/push、Docker 构建、GHCR/Docker Hub 推送、VPS/compose 部署。
  在真实 CI/部署验收前，本主题只代表本地实现完成。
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
- 未修改根 README / `DOCKER_DEPLOY.md` / 部署 compose / nginx；文档入口目前为本文件
  与 `filter/README.md`，由 lead 决定是否在总 README 增加链接。部署侧需确认
  `/__remote_filter__/*` 不对外暴露、`REMOTE_FILTER_UPSTREAM` 显式传入、`/data`
  可写卷与 `/tmp` tmpfs。
