# official runtime 上游超时与流恢复边界（2026-12-21）

## 背景

上游客户端此前未设置连接或 socket 读空闲上限。连接建立停滞或已开始的流长期不再产生数据时，活动请求可能持续占用 runtime lease，并阻碍同 scope 后续请求与消费者 generation 排空。

## 本地实现

| 参数 | 默认 | 作用 | 限制 |
|---|---:|---|---|
| `CPA2SUB2API_UPSTREAM_CONNECT_TIMEOUT` | 30 秒 | 建立上游连接 | 非法、非有限或非正值使用默认值，最大 3600 秒 |
| `CPA2SUB2API_UPSTREAM_READ_TIMEOUT` | 300 秒 | 任意一次 socket 读取允许的最长空闲时间 | 非法、非有限或非正值使用默认值，最大 3600 秒 |

总响应时长保持不设限。每次读取仍受空闲上限保护，因此持续有数据的长生成不会因总时长被截断。

响应头发出前的连接或读取超时由 `forward()` 作为 503 失败返回，活动请求租约在 `finally` 中释放。响应头发出后的读取超时无法再改写 HTTP 状态。runtime 关闭不完整流并记录错误类型，不补发完成事件，也不重放已向下游交付的内容。客户端须把缺失完成事件识别为流失败并使用已有有限重试机制。

## 配置入口

- `.env.example`
- `docs/official-cpa.compose.example.yml`

部署用的 `fsdownload/.env`、`config.yaml`、`docker-compose.yml` 与 `nginx.conf` 未修改。运行时参数变更要由部署配置显式传入后才会影响 VPS。

## 验证边界

本地定向测试覆盖超时解析与钳制、总时长不设限、首部前超时释放 lease、首部后中断关闭不完整流。未做真实上游压力测试、VPS 验证、镜像构建或 Codex 端到端调用。本地改动，尚未推送或部署。未修改 Sub2API、CPA、CPAMP 或 CLIProxyAPI 上游仓库。

## 2026-12-22 错误响应的 route fingerprint

长会话限制证据通常出现在上游错误响应，而不是成功流。runtime 现对路由范围的错误响应也追加 `x-cpa-route-id`，并在兼容重试和图片规范化重试替换错误响应时重新保留它。该值仍是 40 位路由摘要，不是账号标识或凭据。

回归覆盖：11 项 runtime request-error 测试通过，错误 502 的响应头包含请求对应的 route digest。真实上游错误、VPS 线上响应和 Codex 端到端学习仍未在本轮验证。
