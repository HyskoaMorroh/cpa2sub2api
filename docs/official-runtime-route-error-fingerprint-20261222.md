# official runtime 路由错误指纹补充（2026-12-22）

## 根因

`official_cpa_runtime.py` 之前只在 `_stream_response()` 的成功流路径附加 `x-cpa-route-id`。上游 4xx/5xx 会在 `forward()` 中直接读取错误体并返回，过滤器因此只能看到模型和窗口，无法把限制证据关联到稳定 route。

## 修复

- 新增统一的路由响应头附加逻辑。
- 原始上游错误、Persistent 兼容重试后的错误、图片规范化重试后的错误都带同一个 40 位 route digest。
- 已存在同名响应头时先移除，再以已认证的 `/r/<route_id>/` 路径写入唯一正确值，避免上游伪造或旧值覆盖本地关联。
- 仅使用路由摘要，不输出账号名、API Key、Cookie、密码、管理密钥或令牌。

## 验证与边界

- `python -B -m unittest tests.test_official_runtime_request_errors -v`：11 项通过。
- 全量 `python -B -m unittest discover -s tests -q`：84 项通过、5 项跳过，退出码 0。
- 本地改动，尚未推送、构建镜像、部署 VPS 或验证真实 Codex 上游。
