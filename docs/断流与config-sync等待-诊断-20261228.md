# 2026-12-28 晚 Codex 断流 + config-sync 等待诊断

时间：2026-12-28 20:33–21:30 CST（12:33–13:30 UTC）。只读分析；未改 VPS/未发计费模型探针。

## 一、结论分开看：这是三个不同问题

1. **本机 Codex 断流（20:33 起）**：过滤器到 `api.chiangma.com` 的请求在 **收到响应头前** 失败：Cloudflare 524×9、502×4、503×2，另 ECONNRESET×34、upstream_idle_timeout 120s×6、SSL bad record×4。当前经 Clash Verge 全局 TUN（fake-IP 198.18.0.5、节点 美国 凤凰城 02）访问；TUN 与切节点是放大器，**起病早于切节点**，首因是源站在 Cloudflare 120s 内没有响应头（上游/网关路径）。
2. **VPS config-sync 永久 waiting**：其循环**先**从 runtime `/health` 取 40 位 `binary_commit/consumer.commit`，取不到就不读 config、不 build、不 sync。日志确认它卡在这一步，并非新 YAML 解析错误。运行态若 `/health` 可读且 pin 为 `3fd0027…` 应能自愈。当前从公开路径看 **runtime 与 consumer 是活的**（见下），所以先看 config-sync 现在是否已恢复；若仍等待，优先查 config-sync→runtime 的 DNS/网络与 /health 超时，而不是改 config。
3. **`max_output_tokens` incomplete（12-26 历史）**：自动压缩只缩输入，不会增大单次输出预算。最新 CLIProxyAPI/Sub2API 普通 Codex 路径无默认输出上限注入/钳制；`response.incomplete` 不重试。12-26 五次失败 input 42.7k–88.3k、output 0.6k–6.8k，均远低于本机 900k 压缩线，无法用它解释；本轮 20:33–21:30 日志 **没有** response.incomplete，全是 transport。

## 二、关键证据

### 1. 本机过滤器 v39（PID 9356，20:00:58 起）

- 20:33 前 137/140 请求成功；20:33:10 #141、20:33:18 #140 是最后自然成功；20:33:22 #143 起 9 个 gpt-6.3-astra 请求 0 自然成功。
- #139 20:31:34 起（1596s 失败）、#142/#143/#144 20:33–20:47 起（1312–1628s 失败）、#145–149 在 21:02 被客户端取消。断流均在 **before-headers**。
- v39 不是起病原因；但新增重试/等待放大了时间：`outageDelay`（>5 次 transport 重置后退避可达 60s）、header timeout 120s×2^n（可到 240s）、generic 5xx（含 524）作为 transport 重试 10 次、总 deadline 30min。故 524 变成 20–27 分钟挂起。
- 无关项：无 auth_unavailable、无 HTML、无 HTTP 400、无 stream-error、无 incomplete；149/149 为 buffer mode 也不解释 headers 前失败。
- Clash：`clash-verge.exe` 2508 / `verge-mihomo.exe` 5676，TUN 全局，127.0.0.1:7897；`Resolve-DnsName api.chiangma.com` = 198.18.0.5（fake-IP），DoH 真 IP 104.21.14.182 / 172.67.160.34；20:34:26–28 订阅更新；20:45:16、20:46:36 大量 `Failed to close connection ... after switching proxy`，与 ECONNRESET 同秒；之后仍有成批 reset。经 WLAN 直连真 IP 的 `/health` 1.23s 正常；经 TUN 同一 /health 2–3.7s；同一时刻 key#1 出现 `schannel: failed to receive handshake`，key#2/3 200 → 出口路径确实间歇性 TLS 失败。20:33 前已出现首个 120s idle（#139 20:33:39），早于 20:45 切节点，所以 Clash 非首因。

### 2. VPS 的公开只读探测（从本机 21:13–21:25 CST）

- `GET https://api.chiangma.com/v1/models`（Sub2API，使用 custom provider key）→ 200，12 个模型，含 gpt-6.3-astra。说明 Sub2API 本身在服务。
- `GET https://api.chiangma.com/cpa/v1/models`（/cpa/ → 127.0.0.1:8381 official runtime，使用 config api-key）→ **200**，返回模型列表（created 为当前时间）；key#1 有一次 Clash TLS 失败，key#2/#3 200。说明 **runtime HTTP 进程和 consumer 都活着**；因此不应仅凭 config-sync waiting 判断 runtime 崩溃。
- 公开 `/cpa/health` 会 503（`/health` 不在 runtime 的 `_path` 允许列表，不能当健康探测）。
- 21:02 本机所有活动请求结束后，runtime 应该不再被 drain；**config-sync 可能已自行恢复**。先读当前状态与日志，若仍 waiting，再 restart config-sync（无需重启 runtime）。

### 3. 版本/镜像纠正与 updater 触发假设

- Docker Hub `swhesong/cpa2sub2api:latest` 今天 **11:02 UTC** 被定时重建并推送新 digest（`sha256:b2c00d79…`，上一版是 12-24 的 `710fe370…`）；revision label 仍是 **5058cb7**。今日镜像内嵌 **CLIProxyAPI v8.1.39 / commit `3fd0027da3ff6dd85e2f8d9e5d07a7c0e0908789`**（不是 8dbe34f/v8.1.37；后者是 12-24 镜像）。mihomo 也变为 v1.19.36。
- updater 每小时约 :29 检查（12-23 是 16:29:44Z 检查）；若今天 12:29 UTC 自动 promote 新 digest，正好在 12:33 故障前。**待用 updater 日志确认**（命令见下）。updater wait_ready 最长约 30 分钟，可能 promote/回滚；需要看日志里 candidate/promote/rollback。
- 用 5058cb7 代码 + 当前 config + CPA pin `3fd0027…` + CPAMP v1.14.14 + Sub2API v0.2.33 本地验证：contract、direct_plan、完整 `--direct` 均通过；新 config 的 15 个 openai-compatibility 组不会导致 builder 或 consumer 启动失败。用同镜像+新 state 本地起 runtime：health=200 ready，consumer v8.1.39、commit 3fd0027、bound_routes=183。故“新 YAML 打坏 runtime”基本排除。
- 待核口径：VPS audit 282 total/186 active 与本地 direct_plan 279/183 差 3；同步后再对账。

### 4. config-sync waiting 的机制（cpa2sub2api 5058cb7）

- `config-sync/entrypoint.sh:174-235`：每轮先 `probe_runtime_pin` → Python 8s 请求 `http://official-cpa-runtime:8381/health` → 取 `binary_commit` 或 `consumer.commit`；fresh 进程（LAST_RUNTIME_PIN 为空）取不到 40 位 commit 就 waiting，**不读 config、不 build、不 sync**。这就是“配置文件更新后无法自动同步”。
- runtime health 正常/503 均会带 `binary_commit`（本地用同镜像复现：空 state、旧 CURRENT 都会带 3fd0027）；只有进程崩溃/未监听、health >8s、非 JSON 500、缺 `--consumer-binary`（binary_commit=null）才会拿不到。
- 新 generation 激活时 `_ensure_consumer` 会等 active drain（`_wait_for_active_requests` 只警告不超时），且持有 activate_lock；长流/挂起流期间 health 可能被拖慢到 >8s。12:53 重启 config-sync 时本机仍有 5 个挂起请求；13:02 取消完，runtime 于 21:13 已能正常列模型。故 updater 重建 + 旧流 drain + fresh config-sync 的 8s probe 可能是一段自锁；现在可能已解除。
- 还须核对 VPS 上两者是否同一 `deploy_sub2api-network`（本地 compose：runtime 在 default+sub2api-network；config-sync 与 sub2api 在 sub2api-network）；若 runtime 被单独 recreate 后网络成员异常，config-sync 无法解析 `official-cpa-runtime`，但 nginx 主机端口仍可用——与“/cpa 正常、config-sync waiting”一致。

## 三、VPS 上先做这些只读检查（按顺序）

```bash
cd /opt/deploy
docker compose --profile official-cpa ps
docker inspect -f '{{.Name}} status={{.State.Status}} health={{.State.Health.Status}} restarts={{.RestartCount}} exit={{.State.ExitCode}} oom={{.State.OOMKilled}}' \
  deploy-official-cpa-runtime-1 deploy-cpa2sub2api-config-sync-1
docker exec deploy-cpa2sub2api-config-sync-1 sh -c 'cat /app/state/config-sync-status.json'; echo
docker logs --tail 80 deploy-cpa2sub2api-config-sync-1
docker logs --tail 150 deploy-official-cpa-runtime-1
```

- 若状态仍 waiting：**现在本机 Codex 已空闲，restart 一次 config-sync**，看是否拿到 pin：

```bash
docker compose --profile official-cpa restart cpa2sub2api-config-sync
docker logs -f --tail 100 deploy-cpa2sub2api-config-sync-1
```

- 仍 waiting 时，在 **config-sync 容器内**验证 DNS/健康（关键，区分网络与 pin）：

```bash
docker exec -i deploy-cpa2sub2api-config-sync-1 python - <<'PY'
import urllib.request, urllib.error, socket
try:
    print("dns", socket.gethostbyname_ex("official-cpa-runtime"))
except Exception as e: print("dns-error", type(e).__name__, e)
for url in ("http://official-cpa-runtime:8381/health",):
    try:
        r=urllib.request.urlopen(url,timeout=45); print(r.status, r.read().decode()[:1500])
    except urllib.error.HTTPError as e:
        print(e.code, e.read().decode()[:1500])
    except Exception as e: print(type(e).__name__, e)
PY
```

- 看 updater 是否 12:29 左右 promote/回滚，以及网络成员：

```bash
docker logs --since 2026-12-28T11:30:00Z --until 2026-12-28T13:10:00Z deploy-cpa2sub2api-image-updater-1 2>&1 | tail -n 120
docker inspect -f '{{.Name}} {{json .NetworkSettings.Networks}}' deploy-official-cpa-runtime-1 deploy-cpa2sub2api-config-sync-1 sub2api
```

- 对照运行时真实 binary commit / 启动参数：

```bash
docker exec deploy-official-cpa-runtime-1 /CLIProxyAPI/CLIProxyAPI -h | head -3
docker inspect deploy-official-cpa-runtime-1 --format '{{json .Config.Cmd}} {{json .Config.Env}}' | head -c 5000
```

## 四、后续修复方向（待日志确认后实施）

1. **config-sync 防自锁**：fresh 进程在 health 暂时超时/无 pin 时，允许从共享 state/镜像构建元数据/环境变量或上一次已验证 pin 取 40 位 commit 作为兜底；probe 超时从 8s 调大或由 runtime 提供不阻塞的 quick pin；runtime `/health` 在 activate_lock 被占用时先返回带 `binary_commit` 的 “starting/draining 503”，避免 8s 超时丢 pin。
2. **updater 同 revision 重建**：定时重建改变 digest/依赖但 revision 不变，容易让 release 状态失去可追溯性；建议镜像标签/记录包含 build 日期+上游 commit，或同 revision 不自动 promote 无代码变更的重建，更新前检查 runtime/config-sync binary commit 与已有 pin。
3. **本地过滤器降挂起**：将 headerTimeout 从 120s 降到 45–60s、限制 headerTimeouts 次数、限制 generic 5xx 重试/outageDelay/整体 deadline（保留原上游状态码与错误体给 Codex）；这些是 mitigations，不掩盖上游失败。
4. **Clash**：临时绕过 TUN/换稳定节点对比；给 api.chiangma.com 直连/固定节点；不作为唯一根因。
5. **响应头**：Sub2API 默认剥 `x-cpa-route-id` / `x-cpa-image-retried`；若要跨层归因/图片去重，需在 config 的 `security.response_headers` 允许并验证；当前不是 524 原因。不要盲目全局 allowlist。
6. **max_output_tokens**：待 v39 自然复现后读 request-started `maxOutputTokens` 与 response-incomplete usage；当前证据仅支持“上游默认/模型预算或上下文边界”，自动压缩无法解决；不要直接改 1M/950k 或伪造预算。

## 五、最新上游代码对照（2026-12-28）

- cpamp `e8c20afd…`（19:52）；CLIProxyAPI `d7cf8b61…`（17:50）；sub2api `efc24fdc…`（12-27；之后 main 又前进到 9440458c）。
- 普通 Codex Responses：不注入默认 `max_output_tokens`；只将正数 1–15 抬到 16（codex_executor_request.go）；16 下限的 verify ping 与普通请求无关；Responses 翻译保留原值，缺/null 才由 max_tokens 补。sub2api 真实 Codex 跳过归一化块，仅 Ollama clamp；OAuth 保留正数、删 null、compact 删字段。`response.incomplete` 两代理不重试/failover。
- timeouts：sub2api 默认 first_output=0、stream_data=180s、keepalive=10s，first_output_max_switches=1；18?新码有 SSE pre-output failover/keepalive 计数修复；CLIProxyAPI 自 8dbe34f 起 codex 流核心无改动。自 12-26 后无新预算/超时退化证据。
- CPAMP ingress 不改 body；manager/supervisor 仅环境变量隔离；不在 api `/v1` 的推理链路。
- 5058cb7 镜像（今天重建）内 CLiProxyAPI 3fd0027/v8.1.39；8dbe34f/v8.1.37 是 12-24 镜像与旧 CI 解析值；勿按 8dbe34f 写 pin。

## 六、21:30 CST 最新回执：已恢复，但 updater 仍可能重试新候选

- `config-sync-status`: **ready**，sha `0ec8227199…`，source_sha `787b046026…`，`targets_synced=true`，updated 13:18:39Z；TARGET-A 282 不变，TARGET-B 原 279 → 282（更新 263、新增 3），release ready 13:18:39Z。新配置已真正生效。
- runtime/config-sync 均 `running/healthy`、restarts=0、exit=0、OOM=false；config-sync 容器内 DNS=172.25.0.5，`/health`=200 ready；consumer `v8.1.38 / 41c5a700…`、bound_routes=186；config-sync pin=`41c5a700…`。网络成员正确（runtime 同时在 deploy_default、deploy_sub2api-network；config-sync/sub2api 在 deploy_sub2api-network）。
- config-sync 时间线：13:12:15 started；13:12:15 首次探针尚 unavailable；13:12:28 取得 runtime pin `41c5a700…`；13:12:48 检测 stable config；13:18:39 ready。即“waiting”在取得 pin 前是设计行为；这次在手动 restart + 本地长请求清空后恢复。
- updater 日志（11:30–13:10）：11:35:05 candidate pulled + preflight passed + promote（当时 279 账号）；**11:41:20 runtime health unhealthy → rolled back to previous image IDs**；12:41:34 candidate pulled + preflight passed（282 账号、cpa `d7cf8b6`）+ promote（12:41:47）。当前运行 binary 仍是 **v8.1.38/41c5a700**（旧镜像），Docker Hub 最新候选为 v8.1.39/3fd0027；说明 12:41 的候选很可能在 13:10 后再次被 rollback（需查看 13:10 以后 updater 日志确认）。
- 风险：Docker Hub 最新仍比当前运行镜像新，updater 周期约 1 小时，可能在 13:41 UTC 左右再次 promote 同一候选 → 若候选/状态切换问题未修复，可能再次触发 runtime unhealthy + config-sync waiting。**在看到 13:10 后 updater 日志确认 rollback 后，先临时 stop updater 保住可用状态，再诊断候选镜像。** 不要同时重启 config-sync/runtime。
- 当前 pin=41c5a700（v8.1.38）；最新候选 3fd0027（v8.1.39）说明“revision 5058cb7”不能唯一标识镜像（Docker Hub 多次重建同 revision，digest 不同）；后续 pin/验收以 `/health` 的 consumer.commit 与镜像 digest 为准。

## 七、13:12 回滚确认（21:33 CST 用户回执）

- updater 13:12:03：`new release did not become ready in 1800s; rolling back`，重建回滚前 image IDs。
- 当前实际运行：
  - runtime image `sha256:cb3e422c…`，created **2026-12-26 17:34 CST**；CLIProxyAPI v8.1.38/41c5a700。
  - config-sync image `b4bc2d37…`，created 2026-12-27 17:55 CST。
  - updater image `4b1a742c…`，created 2026-12-17 14:02 CST（当前已 `docker stop`）。
  - 今日候选（Docker Hub 11:02 UTC 重建，CLIProxyAPI v8.1.39/3fd0027、mihomo v1.19.36）在 11:35 与 12:41 两次被 promote 均未 ready；11:41 和 13:12 两次回滚。
- 回滚后 13:12:15 config-sync 启动 → 13:12:28 pin 41c5a700 → 13:18:39 ready，无需再手动动作。证明确认：**新配置/新 282 账号与候选失败无关**（11:35 第一次候选失败时还是旧 279 配置）。
- 用户已 `docker stop deploy-cpa2sub2api-image-updater-1`：正确。保持停止，直到候选镜像失败原因定位并修复；不要重启 updater 或再 promote 新候选。
- 当前 VPS ready 配置的 raw sha 是 `0ec8227199…`，源 canonical `787b0460…`；但本机 canonical 仍是 `391d22c5…`（553908B，20:18:17）。**二者不是同一份字节**，需确认 VPS 这份是否后来用 cpa-injector 新生成并上传的版本；若确认，需同步本机 canonical/mirrors；若不是，需查谁在上传。当前不要贸然上传本地 391d22 覆盖，以免再触发重建。

## 八、继续收尾：默认最优菜单 + 候选防复发代码（2026-12-28 21:45–22:xx CST）

### 1. 工具箱默认最优状态

- 推荐默认常开（当前均已开）：**13 智能分流 + 15 开机自启 + 19 上下文守卫 + 23 CCR retrieve MCP + 24 CCR 持久上下文压缩**。
- **27 主动折叠默认关闭**（保守；改写可见历史，需单独开启）；其余菜单不是开关：1–8/22 一次性，9–12/21/25/26 只读诊断，14/16/20 停用，18 修复。
- 新增菜单 **28：一键应用推荐最优状态**（幂等，保持 27 原设置）；修正提示 `[0-26] → [0-28]`。恢复 UTF-8 BOM，Windows PowerShell 5.1 测试通过。
- 当前核对：filter v39 filtering、autostart VBS + `CPA-Injector-SmartFilter-Health` Ready、guard enabled、compression/CCR enabled、`ccr-retrieve` MCP 路径匹配、turnWindow 关闭。
- 文档：`C:\Users\devin\Desktop\cpa-injector\docs\工具箱推荐默认状态-20261228.md`。

### 2. cpa2sub2api 新提交（41a4040）

- `41a4040d53d1bbb8b36f108c76f900e72d2fa208`：`fix(runtime): expose pin during activation and skip same-revision rebuild promotion`。
- runtime `/health`：activation_pending 且 `activate_lock` 被占用时，立即返回 `status:"starting"` 的 503，并带 `binary_commit` / `expected_commit` / `consumer.commit` / `pending_generation`；不再让 config-sync 8s 探针排在 drain/启动流程后面。ready 结构与 pin 校验不变；新增 2 条回归测试，runtime 相关 26 项通过。
- updater：比较旧/新镜像 `org.opencontainers.image.revision`；runtime 与 config-sync 都只是同 revision 重建时默认跳过 promote（`ALLOW_SAME_REVISION_REBUILD=1` 才显式允许），真实新 commit 才进入预检/切换。这正对应当天 `5058cb7` 定时重建新 digest（v8.1.39/3fd0027）两次失败回滚的问题。
- CI run 52307398853（41a4040）**全部成功**（resolve/test 3.9/3.12/3.13/build/config-sync/updater）。2026-12-28 13:51–13:55 UTC 新镜像已推送 Docker Hub，rev=41a4040：
  - runtime digest `sha256:9b8b89900cc0a87c2bfbfa7643dcdc63ce82cba392787f5e9f3755e2b39c4b2f`，内嵌 **CLIProxyAPI v8.1.40 / d7cf8b619c3f…**；
  - config-sync digest `sha256:7d5b593e730300f372b30492844afbd385954504f3814b2544c529c4d1fb402c`；
  - updater digest `sha256:e69bc9d00906a048105ecffbec373b877ce6bb8af9133991d9720a4b45f36f95`（已本地验证脚本含 `ALLOW_SAME_REVISION_REBUILD` 守卫，sh -n 通过）。
  - 截至 21:51 仍运行已验证的 cb3e422c（12-26 runtime，v8.1.38/41c5a700）/ b4bc2d37（12-27 config-sync）；updater 已停；尚未切换新镜像。**22:20 更新：41a4040 已自动升级成功，见第十节。**

### 3. 镜像更新建议

- **短期（已被 22:20 更新取代）**：回滚后先保持旧镜像 + updater 停止验证 Codex；22:19 起更新 updater 镜像后 41a4040 自动升级成功（第十节）。
- **新版本 41a4040 已发布**：优先只更新 updater 镜像（它带同 revision 跳过守卫），再让它预检/切换 runtime+config-sync；或保存旧 image IDs 后手动成对 pull/recreate。任何情况下 runtime/config-sync 必须成对更新；失败按旧 IDs 回滚（若 updater 自动回滚，先 `docker stop deploy-cpa2sub2api-image-updater-1` 防止下一小时重试）。除 `.env`/`config.yaml`/`docker-compose.yml`/`nginx.conf` 外不上传任何文件；镜像只走 Docker Hub。
- 若希望完全冻结旧镜像：可将 `.env` 中两个 image 变量改为旧镜像 `@sha256:…` digest 后再动 updater；不要在未确认 digest 前操作。

## 九、HTML 更新与最终实测（22:15 CST）

- 本机真实调用已连续恢复：#151（14:05:42→14:05:57，15.0s，gpt-6.3-astra）与 #152（14:06:28→14:06:42，13.6s）均 success；filter v39、requests=152、active=0、lastStatus=200、transportRetries 仍 55（未再增长）。截图中的“Ctx resume”是 Codex 本地工具态；该请求已成功。
- 两份主图文教程已更新：
  - cpa-injector：`docs/VPS全链路部署与故障排查-20261209.html` 第 63–66 章；
  - cpa2sub2api：`docs/VPS全链路部署与故障排查-20261209.html` 第 58–61 章；
  - `_release_pin_clean/docs` 副本同步为 cpa2sub2api 版本（只在本机，未 commit/push，避免再触发镜像构建）。
- 新章节：连串故障全复盘（镜像同 revision 重建 → pin 竞态 → 30min 回滚 → 13:18 恢复）、高容错六层与 41a4040 更新步骤、工具箱 1–28 推荐默认、本次会话记录 + 双项目功能地图 + 运维速查。
- 新增图片/截图（docs/images）：`incident-chain-20261228.svg`、`two-project-architecture-20261228.svg`、`fault-tolerance-20261228.svg`、`menu-recommended-20261228.svg`、`session-20261228-toolbox-menu.png`、`session-20261228-codex-request.png`；并把 `断流与config-sync等待-诊断-20261228.md` 与 `工具箱推荐默认状态-20261228.md` 复制到两项目 docs。
- 两份功能专题 HTML 也追加了 12-28 会话补记：cpa-injector `上下文守卫与自动轮换-图文教程-20261220.html`；cpa2sub2api `上下文守卫与上游自动轮换-协作说明-20261220.html`（clean repo 同步）。
- 验证：HTML 解析通过；所有 `#fragment` 内部链接可解析；所有本地图片存在；新 section 全部位于 `<main>` 内（侧栏 TOC 自动识别，展示 5 篇 · 64 章 · 199 节）；四个新 SVG 经 Edge 渲染逐张检查并修正了文字溢出。


## 十、41a4040 自动升级成功与自助排障手册（22:20–22:25 CST）

- 14:19:11 UTC：用户拉取并重建 `cpa2sub2api-updater` 镜像（41a4040，带同 revision 守卫与 fast pin）；updater 启动后 pull runtime/config-sync。
- 14:19:16 UTC：`candidate revisions: runtime=5058cb7→41a4040, config-sync=5058cb7→41a4040`；preflight 通过。
- 14:19:32 UTC：`preflight passed; promoting candidate images`，重建 runtime/config-sync。
- 14:20:53 UTC：`promoted latest successfully; release ready for 0ec82271999…`。**自动更新成功；旧镜像 cb3e422c/b4bc2d37 仍可回滚。**
- 22:22 CST 只读验证：公开 `/cpa/v1/models`（带 config api-key）200；Sub2API `/health` 200；filter v39 requests=152、active=0、lastStatus=200、transportRetries=55 未增长（#151/#152 已成功）。新 runtime 应内嵌 CLIProxyAPI v8.1.40 / d7cf8b6，需用 `/health` 的 consumer.commit 与 `CLIProxyAPI -h` 实机核对。
- 自动更新链已恢复：updater 保持运行；以后真实新 revision 自动 preflight→promote→等待→成功/回滚；同 revision 定时重建由守卫跳过；无需长期手动更新。
- 新增自助文档：
  - `cpa-injector/docs/故障自救手册-20261228.html` 与 `fsdownload/cpa2sub2api/docs/故障自救手册-20261228.html`（独立可打印，含故障流程图、恢复阶梯、取证命令、证据包模板、禁止清单）。
  - 两份主教程新增章节（cpa-injector 第 67 章 / cpa2sub2api 第 62 章）及 TOC/顶栏入口；状态文字已更新为 41a4040 自动升级成功。
  - 新图：`troubleshooting-tree-20261228.svg`、`recovery-ladder-20261228.svg`。
- 待用户确认：新 runtime `/health` 的 consumer.commit 与 `-h` 一致；发一条短消息做升级后真实调用；VPS config raw sha `0ec822…` 与本机 `391d22…` 是否同一生成版本。


## 2026-12-29 · v40 请求诊断

本地改动，尚未远程更新。过滤器 v40 在改写历史前固定会话和窗口，按本轮响应渠道核对容量，区分主动折叠、拒绝后折叠和原生压缩。图片先传原图，仅在明确单图字节限制且可安全重发时尝试一次。网关仅在兼容回退完整成功后记忆参数。运行版本以工具箱第 9 项为准。缺少 completed 状态的 response.done 不计成功，原样保留且不重发。超长未闭合 SSE 帧转直通，下一帧恢复解析。 [五项目依据和操作说明](Codex-v40-五项目联查-20261229.md)


## 2026-12-29 · v44 本机过滤器

[本地工具提议恢复、观测台停机与原生压缩计数](Codex-v44-本地工具提议与停机核验-20261229.md)。第 25 项查看本地诊断。仅扫描本地日志可在过滤器目录运行 node codex-observer.cjs scan --local-only。当前进程版本以状态查询为准。
