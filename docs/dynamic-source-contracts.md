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

更新器通过 `compose pull --policy always` 获取候选，切换时使用 `--pull never`。拉取会更新宿主机的本地标签，预检未通过时现有容器仍在运行。不要在等待核验期间另行执行全栈 `docker compose up -d`，否则可能跳过检查。配置继续引用 `latest`，回退依据是切换前保存的镜像 ID 和已核对的摘要。

详见[原会话断流、图片与镜像核验](原会话断流、图片与镜像核验-20261231.md)。