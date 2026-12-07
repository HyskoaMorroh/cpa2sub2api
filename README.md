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

镜像按官方 CLIProxyAPI v8.1.17 源码构建 Go 适配层。构建变量 `OFFICIAL_CPA_GO_IMAGE` 须提供 Go 1.26.10 或更新版本。Runtime 仅在内部回环 HTTP 端口联系 Go 进程。V8 执行副本使用 `server` 和 `oauth` 分组写入监听地址、端口和私有认证目录。

每条账号路由签名绑定 generation、源摘要、路由 ID、凭据和请求头摘要，检查时限和防重放。`generated-release.receipt.json` 记录导入文件 SHA-256、源文件与解析后源摘要，以及可导入账号、全量路由、启用和已绑定路由数。

设置 `CPA2SUB2API_TEST_CPA_BINARY` 为本机构建的适配器路径，执行 `python -m unittest discover -s tests -v`。Windows 原生二进制与隔离 Linux 容器均通过双上游 JSON、SSE、WebSocket 回环。无效绑定返回 HTTP 401 或 403。`[18]` 使用本地管理端夹具验证导入、读回、重复同步零写入及 generation 不匹配零写入。
