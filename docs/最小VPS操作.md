# 最小 VPS 操作

> 目标：代码修复全部交给远程镜像；VPS 只保留 `.env`、`docker-compose.yml`、`config.yaml` 三类配置，镜像更新交给内置更新器。

![镜像修复 vs VPS 配置](images/image-vs-vps.png)

![VPS 最少操作](images/minimal-vps-steps.png)

## 1. 镜像已经包含的修复

```text
swhesong/cpa2sub2api:latest
  - 通用 GET .../models 模型列表
  - Gemini /v1beta/models 兼容
  - CPA 版本对齐
  - Mihomo 多订阅与代理注入
  - 代理防抖 / 优先级 / 延迟切换

swhesong/cpa2sub2api-config-sync:latest
  - config-sync 动态契约
  - runtime 导出与账号生成
  - legacy / V8 双布局

swhesong/cpa2sub2api-updater:latest
  - 自动更新 runtime / config-sync
  - 预检、切换、健康检查、失败回滚
```

这些都不需要在 VPS 上手工改代码。

## 2. VPS 只配一次的内容

```text
docker-compose.yml:
  official-cpa-runtime:
    ports:
      - "127.0.0.1:8381:8381"

/etc/nginx/nginx.conf:
  location ^~ /r/ {
      proxy_pass http://127.0.0.1:8381;
      # 不写 allow/deny，不覆盖 real_ip_header
  }
```

说明：

- 端口映射属于 Compose，不能烤进镜像。
- nginx 属于宿主机服务，不能烤进 runtime 镜像。
- `.env`、`docker-compose.yml`、`config.yaml` 属于部署/业务配置，不是镜像内容。

## 3. 自动更新器（方案 B）

VPS **不需要**放：

```text
/opt/deploy/scripts/auto_update_official_cpa.sh
```

脚本已经在远程镜像：

```text
swhesong/cpa2sub2api-updater:latest
```

VPS 只需 compose 中引用：

```yaml
cpa2sub2api-image-updater:
  image: ${CPA_UPDATE_IMAGE:-swhesong/cpa2sub2api-updater:latest}
  profiles: [official-cpa]
  volumes:
    - /var/run/docker.sock:/var/run/docker.sock
    - ./:/deploy:ro
```

流程：

```text
每小时检查 latest
→ 拉取 runtime / config-sync
→ 候选 config-sync 预检
→ 失败：保留旧容器
→ 成功：切换
→ 等待新的 release ready + runtime health
→ 失败：自动回滚旧镜像
```

![自动更新器](images/auto-update-preflight.png)

一次性生效：

```bash
cd /opt/deploy

docker compose --profile official-cpa up -d --force-recreate \
  watchtower \
  cpa2sub2api-image-updater
```

之后镜像更新不需要手动：

```text
docker compose pull
docker compose up -d --force-recreate
```

## 4. 日常只上传 config.yaml

```bash
scp config.yaml root@<VPS>:/opt/deploy/config.yaml

ssh root@<VPS>
cd /opt/deploy
docker compose --profile official-cpa logs -f cpa2sub2api-config-sync
```

看到：

```text
release ready
```

即完成。

```text
只改 config.yaml
→ 不需要 pull
→ 不需要 force-recreate runtime
→ config-sync 自动生成 release 并同步 Sub2API
```

## 5. 手动兜底命令

自动更新器不可用时才使用：

```bash
cd /opt/deploy

docker compose pull official-cpa-runtime cpa2sub2api-config-sync

docker compose --profile official-cpa up -d --force-recreate \
  official-cpa-runtime cpa2sub2api-config-sync
```

| 情况 | 命令 |
|---|---|
| 只改账号/模型 | 上传 `config.yaml`，等 `release ready` |
| 自动更新器故障 | 上面的 pull + up |
| 改了 nginx | `nginx -t` 后 `nginx -s reload` |
| 改了 compose | `docker compose config --quiet` 后 `up -d` |

## 6. 验收

```bash
docker compose ps official-cpa-runtime
docker compose port official-cpa-runtime 8381
curl -sS -o /dev/null -w '%{http_code}\n' \
  http://127.0.0.1:8381/health
docker compose exec -T cpa2sub2api-config-sync \
  sh -c 'cat /app/state/config-sync-status.json'
```

期望：

```text
Up (healthy)
127.0.0.1:8381
200
{"status": "ready", ...}
```

## 7. legacy / V8 双格式

```text
legacy:
  codex-api-key:
    - api-key: ...
      base-url: ...

V8:
  config-version: 8
  api-keys:
    codex:
      - base-url: ...
        keys:
          - api-key: ...
```

两种布局会生成同一份账号计划。  
V8 输入无法无损转换时，程序停止并保留原文件，不写半份配置。

