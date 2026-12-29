# Codex `max_output_tokens` incomplete 与过滤器阈值（2026-12-26）

> 2026-12-28 更新 · 本地改动，尚未远程更新。原图直连，明确单图超限且无输出才允许回退。跨层去重需透传 x-cpa-image-retried，渠道识别需可信 x-cpa-route-id。运行版本按工具箱 9 核对。 [连续性、验收与回退](Codex连续性与图片按需回退-20261228.md)

## 结论

本机截图显示 Responses 响应以 `response.incomplete` 结束，`incomplete_details.reason` 为 `max_output_tokens`。usage 的 output_tokens 包含推理 token，不能从界面可见文字长度反推输出用量。 OpenAI 的 [Responses 推理指南](https://developers.openai.com/api/docs/guides/reasoning?api-mode=responses&site_locale=en)说明，这一原因可能表示达到输出 token 上限，也可能表示达到模型上下文窗口。错误原因本身不足以区分二者。

本机三个会话中共找到 5 条同 reason 的失败响应。error 与 token usage 按同一 turn ID 关联，input 从 42,708 到 88,305，total 从 49,245 到 89,431。这推翻了“约 82K 是固定上下文上限”的简单判断。仍不能确认 custom provider 上游的真实限制，也不能由 reason 单独区分显式输出预算、provider 默认预算和上下文边界。

## 本机证据

| 观测 | input tokens | output tokens | reasoning output | total tokens |
|---|---:|---:|---:|---:|
| 2026-12-26 03:18 UTC | 42,708 | 6,809 | 2,553 | 49,517 |
| 2026-12-26 07:57 UTC | 47,711 | 1,534 | 434 | 49,245 |
| 2026-12-26 10:54 UTC | 79,705 | 1,208 | 348 | 80,913 |
| 2026-12-26 12:09 UTC | 81,855 | 608 | 365 | 82,463 |
| 2026-12-26 15:59 UTC | 88,305 | 1,126 | 276 | 89,431 |

- Codex 当时配置为 `model_context_window=1,000,000`、`model_auto_compact_token_limit=950,000`。按本机过滤器代码，Codex 有效自动压缩线和守卫信号分别是 `900,000` / `900,001`，因为实际阈值取 `min(950,000, 90% × 1,000,000)`。失败 usage 远低于该值，但配置项是本机声明值，不是 provider 上游限制的实测值。
- 五次响应均带 `response.incomplete` 与 `reason=max_output_tokens`。失败轮 usage 由 error turn ID 对应的 `token_usage_record` 取得，不能使用别的 turn 的 `token_count.last_token_usage` 替代。
- “新会话几轮”不代表请求 token 少。失败输入已从 42,708 到 88,305 tokens，且已用量并不聚集在单一阈值附近。
- 当前本机 `custom` provider 指向 `127.0.0.1:18181/v1`；过滤器状态报告上游为 `api.chiangma.com:443`。活动 `routes.json` 记录 original/filtered path 都是 `/v1`，没有 `/r/`。项目路由记录将 `api.chiangma.com/` 映射到 Sub2API，`/r/` 映射到 official runtime。因此 `agentrouterRequests=0` 只能排除 AgentRouter 分支，不能排除 Sub2API 服务。15:59:41 的 Codex incomplete 与过滤器 requestId 4335 的 Astra direct 请求失败相差约 29 ms，按时间和模型高度疑似同一请求，但没有共享 request ID。实际部署容器版本仍未核实。
- 运行中 Codex 客户端为 `codex-cli 0.180.0-alpha.5.1`。只读 checkout 的 `work/codex` main SHA 为 `2c3aa99b28a441c46d5ccff3deb0e794d7cef93b`，普通 Responses 构造源码未见 `max_output_tokens`（`codex-rs/core/src/client.rs:1552-1573`，`codex-rs/codex-api/src/common.rs:419-448`）。浅克隆没有可匹配 tag，不能确认本机二进制就是该源码构建，故实际失败请求的字段仍未知。

项目 README 还记录过 2026-12-15 对 `gpt-6.3-astra @ ai.chatflowsai.com` 的历史探测，300,001 tokens 返回 HTTP 200，950,001 tokens 返回 HTTP 502。它是另一日期、另一主机的直接探测，不证明当前 `api.chiangma.com` 路由的限制，也不支持把约 82K 写成该模型的通用窗口。

## 三个上游项目的代码边界

- **CPAMP**，2026-12-26 `main` 为 [`0b7a8c15`](https://github.com/cpamp-hq/cpamp/commit/0b7a8c15a198f840da35a5f7fcde92069b270585)。ingress 的 reverse proxy 处理路由前缀与转发头，不改 Responses body；没有自动上下文压缩或放大单次输出预算的逻辑。
- **CLIProxyAPI**，当次在线 main/build contract 解析为 41c5a700726273757b3b754fea054f6ebc31e68d。普通 Responses 请求转换见 [codex_openai-responses_request.go](https://github.com/router-for-me/CLIProxyAPI/blob/main/internal/translator/codex/openai/responses/codex_openai-responses_request.go)，保留 max_output_tokens，只在缺失或 null 时从旧版 token 字段补值。源码中的 16-token floor 见 [buildVerifyInferencePayload](https://github.com/router-for-me/CLIProxyAPI/blob/main/sdk/cliproxy/auth/conductor_execution.go#L4922-L4931)，只用于凭据验证 ping。上一版把这条验证探针逻辑误写成普通请求的 1–15 下限修正，现以本次已构建源码的路径和测试替代。后续构建仍在线解析上游当前 main，该 SHA 是本次检查点，不是长期依赖 pin。
- **Sub2API**，2026-12-26 `main` 为 [`c14f577e`](https://github.com/Wei-Shaw/sub2api/commit/c14f577e87fa1fcea28d9b4c1a88f17658d03ae6)。普通 Responses 路径保留非 null 的显式 `max_output_tokens`。只有显式 compact 路径或被识别为 compaction-trigger 的请求才进入 compact 归一化，Codex OAuth compact 转换会移除该字段。没有发现普通 Responses 请求按 usage 自动 compact 或针对已返回 `response.incomplete` 的专门重试。

这些源码说明各代理层可能如何处理请求，不能证明此次上游运行了哪一版，也不能单独判定具体失败原因。本地 `cpa2sub2api` checkout 的 `origin` 是 HyskoaMorroh fork，当前分支为 `clean-runtime-fix`，本地 HEAD 是 `7aaa71bc94943d8fdd5742590085228165a466c0`。远端 `origin/clean-runtime-fix` 为 `a35017415d9328b81bd5ab38f521df778c050eb3`，没有 `origin/main`。Wei-Shaw/sub2api 官方 `main` 当前是 `c14f577e87fa1fcea28d9b4c1a88f17658d03ae6`。本地项目有未提交改动，远端部署镜像版本仍未核实。
五条不同 token 规模的 incomplete 记录表明，单靠压缩阈值不能修复此类错误。下一步应以自然流量 v24 日志核对请求级预算和 route，再检查实际模型映射。

Sub2API 的 compact endpoint 只接收 Codex 已经发出的压缩请求；它不会替普通长会话按 token usage 自动压缩。即使 compact 正常工作，也不会增加单次 `/responses` 的 `max_output_tokens`。

## 当前处理与限制

- cpa-injector 过滤器 v24 本地源码已补充请求级显式 `maxOutputTokens` 观测，以及响应 `incomplete` reason、有限 usage 字段和来源类型日志；它保留上游结果，不重试或伪造完成状态。等待活动请求自然排空 10 分钟仍有 6–8 个活动请求，因此没有重启，当前运行实例仍为 v24。
- 暂不修改 Codex 的 `1,000,000` / `950,000` 配置，也不把约 `72,000` 或其他数值固化为 Astra 阈值。历史 300K 探测与当前路由不同，五条失败的用量也不支持固定 82K 上限。先取得请求级预算、实际 endpoint 和 provider 模型映射证据，避免过度压缩仍不能修复单次生成预算问题。
- Sub2API 这次只更新文档，不改请求实现，不推送，不部署。
- Git 归属更正：本地 `origin` 指向 HyskoaMorroh fork，分支为 `clean-runtime-fix`。2026-12-26 只读复核得到本地 HEAD `7aaa71bc94943d8fdd5742590085228165a466c0`、远端 `origin/clean-runtime-fix` `a35017415d9328b81bd5ab38f521df778c050eb3`，并且该 origin 没有 `main` 分支。此前把官方 Wei-Shaw/sub2api 的 `c14f577e...` 写成 `origin/main` 的记录已被本次核对替代。官方上游 `main` 的 SHA 是 `c14f577e87fa1fcea28d9b4c1a88f17658d03ae6`。

## 后续验证边界

过滤器 v24 的新日志需要活动请求排空并安全重启后才能验证在线效果。后续应在脱敏日志中关联同一请求的显式输出预算、实际 route、response reason 和 usage，再结合实际模型映射判断 provider 默认预算或上下文边界。未完成这些步骤之前，真实上游限制、失败的具体预算来源、远端当前 HEAD 以及生产生效状态均未验证。

相关 VPS 排障页见 [2026-12-26 追加条目](VPS全链路部署与故障排查-20261209.html#codex-incomplete-20261226)。

本地改动，尚未远程更新或部署。

## 2026-12-26 动态上游与输入项限制补记

- 修复 test_official_cpa_loopback.py 中固定 CLIProxyAPI SHA。启用本机编译 adapter 时，测试从该二进制的版本输出读取 commit，再将同一 commit 用于测试 runtime contract 和 health consumer 断言。若无法报告 40 位 commit，测试明确失败。
- 从在线构建 contract 解析并验证 CPA、CPAMP、Sub2API 三个上游当前 refs 后，完整 unittest 使用已编译 adapter 通过 102 项，跳过 6 项可选依赖测试。回环覆盖图片受限后缩小内联图、重签 PIN，以及 SSE 分块及时输出。
- 附件中的 Maximum of 1000 items allowed in input 是输入项数量限制，不是图片字节上限。过滤器对明确数值上限学习模型/可辨识账号策略，最多一次裁剪到最近连贯对话后重试。图片逻辑只在上游给出明确图片大小数值限制并且内联图超限时启动；没有大小限制或无法解析时原请求不压缩。
- 这轮是本地源码和测试更新。没有推送 GitHub、没有构建或部署 Docker 镜像，没有修改 VPS 配置。

## 2026-12-26 22:02 UTC 动态 GitHub 复核补记

- 在线只读查询显示 CLIProxyAPI 最新 published release 为 v8.1.38，release tag commit 与当时 GitHub main head 一致，为 41c5a700726273757b3b754fea054f6ebc31e68d。
- 同次 git ls-remote 查询显示 CPAMP main 为 0b7a8c15a198f840da35a5f7fcde92069b270585，Sub2API main 为 c14f577e87fa1fcea28d9b4c1a88f17658d03ae6，均与已有构建快照一致。
- 自动发布流程的 CPA 选择策略是在线解析最新 release，CPAMP 与 Sub2API 按当前 main 解析，再把实际 SHA 绑定进 contract。诊断文档里的 commit 仅用于追溯一次核验，不是手写的永久版本 pin。


## 2026-12-26 图片直连回归补充

Sub2API 图片额度解析器现在拒绝 `no limit for image size`、`image is not limited` 等否定语义，不会据此压缩或重试。`image exceeds 5 MB` 这类正向额度会解析为字节上限。cpa2sub2api 本地完整 unittest 已由 101 项增至 102 项，另有 6 项可选依赖测试跳过，新增环回断言确认否定额度错误只发送一次原始请求。

## 2026-12-27 补充：输出预算与图片尺寸独立

上下文压缩不会扩大单次响应的 max_output_tokens。当前 incomplete reason 仍需关联请求预算字段和 usage 才能区分输出预算与模型上下文边界。过滤器 v30 已补充脱敏请求级观察代码，但本机运行实例在 2026-12-27 20:31 UTC 仍是 v29、3 个活动请求，因此新字段尚未由运行实例产生。

Sub2API 的图片规范化路径不处理 response.incomplete、1000 输入项或 105 会话轮次。仅在上游明确给出单图字节限制且内嵌图超过该限制时才重试。无明确单图限制时请求原样直连。



## 2026-12-29 · v43 原会话保护

本地改动，尚未远程更新。详见[断流、次数限制、按需图片压缩和观测台验收](Codex-v43-原会话断流与压缩保护-20261229.md)。运行版本以状态查询为准。
