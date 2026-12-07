# Container deployment

The image is deployment-neutral. Supply CPA source configuration and all target settings at runtime.

Do not build host names, API keys, model lists, or private configuration into the image.

For ARM64 hosts, build with `--platform linux/arm64` and the base-image build arguments required by the Dockerfile.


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


## 官方 runtime 部署模板（2026-12-07）

1. 参考 [环境变量模板](.env.example) 填写独立部署副本。将 [Compose 示例](docs/official-cpa.compose.example.yml) 的两个服务和卷合并到副本的主 Compose，保留现有 `sub2api-network` 定义。CPA 和 CPAMP 服务的 `image` 分别引用 `CPA_IMAGE` 和 `CPAMP_IMAGE`，部署值由环境提供。
2. 从副本目录运行 `docker compose --profile official-cpa config --quiet` 验证，再启动 `docker compose --profile official-cpa up -d official-cpa-runtime`。runtime 读取挂载的 `config.yaml`，自动生成并校验源摘要。需要显式生成时可使用 `docker compose --profile official-cpa run --rm cpa2sub2api-release`。
3. 通过容器内 `/health` 验证 `ready` 及 `consumer.pin_protocol` 为 `1`。`[18]` 同时核对源配置摘要和本批 generation。`degraded` 会停止同步。在 Windows 启动官方模式菜单前设置 `CPA2SUB2API_OFFICIAL_RUNTIME=official`。可设置 `CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN` 指向可访问的私有 origin 或本地隧道，程序自动追加 `/health`。

## 2026-12-07 官方 Runtime 逐路由绑定

Go 适配层基于官方 CLIProxyAPI v8.1.17 源码。设置构建变量 `OFFICIAL_CPA_GO_IMAGE`，选择支持 Go 1.26.10 或更新版本的镜像。Go 进程监听容器内部回环 HTTP 端口。V8 私有执行副本使用 `server` 和 `oauth` 分组，原始挂载文件用于批次校验。

本地 Linux 容器以 `--network none` 通过同模型两上游的普通 JSON、SSE、WebSocket，核对每条路由的 Key 和请求头。无效签名、旧批次和重放返回 HTTP 401 或 403。`[18]` 已通过本地 Admin 夹具导入和读回。核对 `generated-release.receipt.json` 的源文件 SHA-256、导入文件 SHA-256、解析后源摘要、generation 与账号和路由计数。VPS 部署及真实上游另行验收。
