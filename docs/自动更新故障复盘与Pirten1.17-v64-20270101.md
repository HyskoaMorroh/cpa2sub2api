# 自动更新故障复盘、priority 准入、Pirten 1.17 与 filter v64

> **后续状态（2027-01-01 17:40:40Z）：** 本文 4.1 的 image-updater 手动停止属于当时止损，不是现行状态。updater 已恢复常驻并持续自动跟随 latest；最终 `168f9c5` 实现 1800 秒默认窗口、10ms 非阻塞排他准入轮询，失败不持锁/不宣布 drain/不阻塞请求，并在已持空闲排他锁且容器、运行镜像、配置未变时修复官方 tag 漂移，随后执行原有锁内复核、事务与回滚；回滚的有界排空和旧函数/注释保留。现场 17:11/17:19 旧版曾取得空闲锁，但因本地 runtime tag 指向候选而非运行镜像被晋级门拒绝，此根因已修。第一轮 1800 秒窗口（17:41:02–18:11:02Z）以 94,723 次非阻塞探测全部 busy、0 released 超时结束，第二轮自 18:13:25Z 开始，截至 18:15:44Z 尚未取得锁；runtime/config-sync 仍为 `97f89e5` healthy，实际晋级尚未完成，不能写成已晋级。本文保留 13:57–14:13 的 503/超时/止损回执作为历史证据；最终恢复过程、验证与边界见 [自动更新恢复与空闲窗口晋级](自动更新恢复与空闲窗口晋级-20270101.md)。

> 2027-01-01 · 本轮结论快照。除特别注明外，时间均为 UTC。
>
> 本轮把两条互相独立的故障链分开处理：
>
> 1. **配置 priority 准入失败**：12:57 的 updater preflight 拒绝候选，因为当时的 `config.yaml` 中间版本存在同类型同主机 priority 不一致。该约束由生成器在 2026-12-07 的 `22e335c` 引入，不是 v63 或本轮新增；当前配置 `496c02dc…` 已无冲突，config-sync 已于 13:47:15 `ready`、`targets_synced=true`，runtime `/health` 为 `ready`。
> 2. **Pirten 1.17.0 上游契约变化导致 filter 自动构建失败**：10:44 定时 run `53127356806` 的 `injector` job 连续重试 4 次均报 `missing Pirten signal contextLimitError`，因此 `filter` job 被跳过，没有新 filter 镜像。cpa-injector `41ac9f36…`（v64、包 12.24.0）已改为静态读取 250K/1M 阈值，并支持新的交接建议措辞；完整回归 **452/452**，在线构建成功。
> 3. **filter v64 已自动发布并上线**：cpa-injector core CI `53147321727` 成功；cpa2sub2api dispatch `53147550107` 成功；`swhesong/cpa2sub2api-filter:latest` 摘要 `sha256:461d9859…`（13:55:06），ARM1/ARM2 都会在下一个 5 分钟定时器自动切换。ARM2 于 14:00:36 完成；ARM1 已于 14:00:19 把新流量切到 v64 候选，旧容器仍有长流，清理会由定时器恢复续做，没有强停。
> 4. **runtime/config-sync 的 32d6d78 晋级受真实长流影响，且 drain 窗口会拒绝新请求**：updater 在 13:57:41、14:05:04 两次进入 300 秒排空；两次均因仍有活跃请求而在 14:02:41、14:10:04 超时并释放 drain intent，没有替换运行中的 `97f89e5` 容器。14:12:04 又自动开始第三轮，14:12:33 再次进入排空。ARM1 Nginx 按分钟统计的 503 在排空期间达到每分钟 35–38 个；为避免反复排空继续冲击线上，**14:13:31 手动停止 image-updater 容器**，锁随即释放，runtime/config-sync 保持 healthy、未停止任何活动请求。候选相对运行版本只有文档/AGENTS/README 差异（见 `git diff --name-status 97f89e5 32d6d78`），没有 runtime 代码差异。**不要把“健康已恢复”写成“已晋级”，也不要把 updater 写成仍在自动重试。**
> 5. **本机上传集合已与 VPS 对齐**：`C:\Users\devin\Desktop\fsdownload` 下四个文件（`.env`、`config.yaml`、`docker-compose.yml`、`nginx.conf`）在 13:54:30 核对时均与 ARM1 `/opt/deploy` / `/etc/nginx` 一致；当前 config 为 653,877 字节、SHA256 `496c02dc10f822ba3fd9ac8239ec105d4e6cb2785ffd672eb096f1ef7a31c24f`、`config-version: 8`。本机 `cpa-injector\config.yaml` 也是同一哈希。不要再用 19:03 的旧版 `55689ed8…` 覆盖 VPS。
>
> 本轮没有发起新的计费模型请求；没有输出 API Key、管理密钥或订阅密码。示例命令只读哈希、版本、计数和健康字段。

## 1. 上游最新代码基准

| 上游 | 2027-01-01 核对结果 | 对本项目的含义 |
|---|---|---|
| `router-for-me/CLIProxyAPI` | main / 最新 release `v8.2.0`，提交 `96d7d7bb7bbfbd0501eb384e91cca9237ca26ac6` | runtime 实际运行同一提交。`config-version: 8` 的 `api-keys.<provider>[].keys[]` 新布局已合法；旧顶层字段仍然兼容；凭证 priority 越大越优先。管理操作以 `/v8/management` 为准。 |
| `cpamp-hq/cpamp` | main `0af1e8f45c37ca6df780cf48c66f984f4052799f`；release `v2.0.4` | v2.0.4 非破坏、无需迁移，最低 CPA `v8.1.29`；修复 CPA 8.2.0 下仪表盘刷新、请求监控和凭证下载 404。ARM1 CPAMP `/health` 在 13:53 显示 `running_version=v2.0.4`、`active_slot=v2.0.4`、`base_image_version=v2.0.2`、`ok=true`，说明控制面自身的签名槽位更新已完成。 |
| `Wei-Shaw/sub2api` | main / `v0.2.34`，提交 `73c6954c498473e98a166d2143d5653dae8458d3` | ARM1 `sub2api` 容器 revision 为该提交、health `healthy`。Sub2API 账号 priority 数值越小越优先；渠道限制的 404 `model_not_found` 仍不能推断全局模型不存在。 |
| `jliushi/magpie-pirten-turn-guard` | main `b5c3c67eef2533c437f95f45f35f70cfc64bb118`，版本 `1.17.0` | `contextLimitError` 不再是对外可读的字面量，而由 `contextLimit.source + handoffAdvice.source` 动态构造；上下文阈值扩为 250K/1M，交接建议出现“整理交接摘要后在新会话中继续”等新写法。这是 filter 构建失败的真正上游变更。 |

2027-01-01 10:44 的定时构建（run `53127356806`）在 resolve 阶段已经解析并绑定：CLIProxyAPI `96d7d7bb…`（`v8.2.0`）、CPAMP `0af1e8f4…`、Sub2API `73c6954c…`、injector `fab1c54…`。因此这次失败不是“用了旧上游”，而是 injector 的 Pirten 适配器没有跟上该构建当时在线解析到的 1.17.0。

v64 dispatch 构建的 filter `/health` 进一步显示 `build.references` 中 CLIProxyAPI、CPAMP、Sub2API 三条均为 `ok=true`，Pirten 为 `b5c3c67…` 且 `ok=true`。镜像内 CPAMP 源码引用为 `0af1e8f4…`，即 v2.0.4。

## 2. 故障链 A：为什么 priority 会挡住 updater

### 2.1 直接证据

- 12:57:03 updater 拉取候选后运行 config-sync release preflight；12:57:15 抛 `build_sub2api_release.LocalFileError: 同类型同主机的 CPA priority 不一致，已停止：codex-api-key / apixu.online`，随后 `preflight failed; current containers remain untouched`。
- 13:20 左右的 config-sync 日志也出现同一类错误，位置是 `codex-api-key / sub.omniai.cc`。这说明触发时配置里这两个站点的同段 priority 曾暂时不同；随后用户更新了配置。
- 当前 VPS config（496c）`api-keys.codex` 中：`sub.omniai.cc` 的 codex 条目 priority 全为 960，`apixu.online` 的 codex 条目 priority 全为 595；`openai-compatibility` 是另一个段，同主机 86/11 与 codex 段不冲突。按 `(section, hostname)` 分组 conflicts=0。

### 2.2 设计来源与原因

`build_sub2api_release.py::_plan_entries`（约 1598–1619 行）为每个 `(section, hostname)` 记录 source priority，遇到不同值就 fail-closed。该校验于提交 `22e335c01839d6583ebc6b888b7d85d1302ce83d`（2026-12-07）引入；v63 只改 cpa-injector 的容量错误重连与会话轮换，没有修改该生成器或该校验。

原因是方向相反且生成器按站点排名映射：

- CLIProxyAPI：priority 越大越优先，同优先级内再按权重/顺序选择。
- Sub2API：priority 数值越小越优先，同值内按账号规则调度。
- 生成器在 `_plan_entries` 后按 `(section, host)` 聚合，按 `-source_priority, host` 排序，再把站点名次投影为 Sub2API priority；因此它要求同一类型同一主机在 CPA 侧共享一个 source priority，才能无损地保持 CPA 的同档/跨档顺序。

所以这是**有意的有损边界保护**，不是偶发比较错误。要支持“同一站点内不同 Key 使用不同 priority”，必须重新设计生成器的账号级排序/映射并增加回归，不能只删这一行校验。

### 2.3 当前恢复

- 13:34:04 config-sync 检测到稳定配置 496c；13:47:15 `release ready 496c…`。最终状态 `status=ready`、`targets_synced=true`、`auto_sync=true`、audit `total=319 / active=216 / inactive=103`；无密钥明细的 TARGET-A、TARGET-B 同步报告均已写出。
- runtime `/health`：`status=ready`、`source_sha256=8ee8fba9…`、`generation=036b3153…`、`binary_commit=expected_commit=96d7d7bb…`、`consumer.version=v8.2.0`、`pin_protocol=1`、`bound_routes=216`。Docker health 在非 drain 窗口为 healthy。
- 因此 priority 故障属于“用户写入的中间版本触发既有准入”，在当前配置上没有遗留冲突；本轮没有放宽或绕过准入。

## 3. 故障链 B：Pirten 1.17.0 与 v64

### 3.1 上游变化

Pirten 1.15/1.16 时代适配器可以从字面量 `const callLimitError = /…/`、`const contextLimitError = /…/` 中读取数值边界。1.17.0 迁移到：

```js
const contextLimit = /(?:输入)?上下文(?:已接近|已达到?|达到)\s*(?:250\s*K|1\s*M)\s*上限/i
const contextLimitError = new RegExp(contextLimit.source + /[，,。.]\s*/.source + handoffAdvice.source, 'i')
```

同时 `handoffAdvice` 支持“整理/生成/保存/交接摘要后在新会话继续”等写法；真实样例包括：

- `当前会话上下文已接近 250K 上限，请直接新开一个会话继续`
- `当前会话输入上下文已达 1M 上限，请直接新开一个会话继续。`
- `当前会话输入上下文已达到 1 M 上限，建议在新会话中继续。`
- `当前会话已达 100 轮上限，建议整理交接摘要后在新会话中继续。`

旧适配器等待字面量 `contextLimitError`，因此 10:44 的 injector job 在 `npm run build` 四次重试后失败；`filter` job 被 GitHub Actions 跳过。此时 `build` 与 `config-sync` job 仍成功，所以已有 v63 filter 继续在线，但不会产生新 filter 镜像。

### 3.2 v64 改动

代码提交 `41ac9f36f2ad3ccddfcda9b7d2db3119b39d2405`（`fix(filter): support Pirten 1.17 dynamic context limits`，`FILTER_VERSION=64`，包 `12.24.0`）：

- `pirten-adapter.cjs` 只解析下载源码中的数值/字面量结构，不执行下载的正则。识别动态 `contextLimitError = new RegExp(contextLimit.source + … + handoffAdvice.source)`，并把 250K、1M 量化为 `nearK=250/1024`、`nearThresholds`；旧 1.15 单阈值返回形状保持不变。
- 扩展本地静态交接建议与信号识别，覆盖 250K/1M、`1 M`、`输入上下文`、`建议在新会话中继续`、`整理交接摘要后…继续` 等；250K/1M 之外如 2M 明确拒绝。
- `contracts-extra.test.cjs` 增加 1.17 真实源码形态与消息样例；在线构建后对 `.runtime` 追加 1M 集成断言。
- `proxy.cjs`、package/package-lock、`remote-filter.test.cjs` 同步版本断言。

验证回执：

- `npm run check` 退出 0；定向 Pirten 测试 5/5；`npm test` **452/452** 通过。
- 对真实 1.17.0 clone 调用 `validatePirten` 成功，signals 为 calls=100、limits=[80,95,100]、nearK=250、nearKs=[250,1024]；1M 消息识别返回 `nearK=1024`。
- 在线构建成功，manifest `updatedAt=2027-01-01T13:47:05.816Z`；`.runtime/upstream-sync.json` 记 Pirten `b5c3c67…`、`ok=true`。
- core CI `53147321727`（head `41ac9f36…`）：13:48:24 启动，core 成功、dispatch 成功，整条 run 成功。
- cpa2sub2api dispatch `53147550107`（event `repository_dispatch`，head `32d6d78…`）：Python 3.9/3.12/3.13、injector、filter 均成功，13:55:16 完成；Docker Hub filter 标签在 13:55:06 更新为 `sha256:461d9859687bdf4e39efa4cd8b3d1d4945d2e8d95a711eccd7751708bd45e8df`。

### 3.3 filter 自动升级回执

| 主机 | 切换情况 | 最终/当前可核对状态 |
|---|---|---|
| ARM1 | 5 分钟 timer 在 13:55:06 检查时镜像尚未发布（13:55:06），下一次 14:00:06 检测到 `079244bc… → 2e1bb131…`；14:00:16 候选 ready，14:00:19 Nginx 切至 8072。 | 新流量已由候选 `filterVersion=64`、injector `41ac9f36…` 服务；14:04:19 旧 v63 容器仍有长流，服务继续等待、由后续定时器恢复清理；ARM2 已完成清理。ARM1 旧容器最终清理状态见下方“收尾”。 |
| ARM2 | 14:00:01 检查，14:00:06 发现新镜像；14:00:08 候选 ready，14:00:10 Nginx 切 18084→18085，14:00:21 旧容器排空停止，14:00:26 恢复 18084，14:00:36 移除旧镜像并完成。 | 14:00:22 启动的 `cpa2sub2api-filter` 为 v64，镜像 ID `sha256:2e1bb131e7a83b4df1b5e8acadaa20cbd07e9632da2dfde2bc9dd7350d51939f`、health healthy、`filterVersion=64`；Nginx 哈希恢复 `828fb6fd…`，无候选残留。 |

两侧新镜像均记录 injector `41ac9f36f2ad3ccddfcda9b7d2db3119b39d2405`。ARM2 的 filter `/health.build.references` 已确认 `cpamp 0af1e8f4…`、`cli-proxy-api 96d7d7bb…`、`sub2api 73c6954c…` 和 `magpie-pirten-turn-guard b5c3c67…` 全部 `ok=true`。

## 4. updater 自动更新链与时间线

updater 默认 `UPDATE_INTERVAL=3600` 秒、`CUTOVER_DRAIN_TIMEOUT=300` 秒、`BUSY_RETRY_INTERVAL=120` 秒。12:57 的 preflight 失败不是“以后永远不重试”，而是在失败后休眠一小时；13:47 配置已恢复，下一次整点检查是 13:57:15。

| 时间（UTC） | 事件 |
|---|---|
| 10:44:24 | 定时 run `53127356806` 开始；head `32d6d78`。 |
| 10:45–10:53 | `injector` 因 Pirten 1.17 契约四次重试失败，`filter` 被跳过；`build`/`config-sync` 成功，runtime/config-sync 镜像发布，已有 v63 filter 继续服务。 |
| 12:57:15 | updater 对候选 `97f89e5→32d6d78` 的 preflight 因 `codex-api-key / apixu.online` priority 失败，保留现有容器。 |
| 13:27:16（CST 21:27） | VPS `/opt/deploy/config.yaml` 为 496c、653,877 字节；随后 config-sync 开始最终稳定同步。 |
| 13:47:15 | config-sync `release ready 496c…`，`targets_synced=true`。 |
| 13:48:24 | v64 core CI 启动；13:50:20 core job 成功并触发 dispatch。 |
| 13:57:15 | updater 再次检查；13:57:23 拉取候选并开始 preflight；13:57:39 预检输出 `accounts=216 / source_accounts=319`，13:57:41 开始排空。 |
| 14:02:41 | 排空 300 秒超时，updater 释放 drain intent；运行容器仍为 `97f89e5`，`/health` 恢复 ready。 |
| 14:04:41 | updater 自动按 120 秒间隔重试；14:04:48 重新预检，14:05:04 再次排空。 |
| 14:10:04 | 第二次排空 300 秒超时，再次释放；仍保留运行中的 `97f89e5` 容器。 |
| 14:12:04 | updater 第三次检查；14:12:13 拉取候选并预检；14:12:33 再次进入排空。 |
| 14:13:31 | 为防止排空再次造成线上 503，手动停止 image-updater 容器（exit 137）；锁释放，runtime/config-sync 保持运行且 health 恢复 healthy。 |

### 4.1 当前未完成项（必须如实记录）

截至本节核对，runtime/config-sync 的自动晋级**没有完成**，原因不是 preflight 或镜像缺失，而是 runtime 的真实活跃请求在 300 秒窗口内没有完全结束。14:12:04 updater 进行第三次检查，14:12:33 再次进入排空。此时已经确认排空会造成真实用户 503，因此采取止损：14:13:31 停止 `deploy-cpa2sub2api-image-updater-1`（exit 137），drain 锁随进程释放；runtime/config-sync 容器未停止，运行中的模型请求未被强断。停止后 runtime/config-sync Docker health 均 `healthy`，runtime `/health` 返回 200、`ready`，在后续一次高负载探测中 `/health` 曾 10 秒超时，但 Docker health 保持 healthy。手动停止后由于容器策略为 `unless-stopped`，updater 不会自动重启；在重新启动前，runtime/config-sync 的自动更新处于**有意暂停**状态。

**新发现的风险边界**：`official_cpa_runtime.py` 的 admission 设计会在 updater 持有 `release-admission.lock` 的 drain 窗口拒绝新请求并返回 503（`official_cpa_runtime_update_in_progress` / health 的 `starting`），直到所有旧请求约定释放。相关代码：`forward()` 在 `cutover_busy` 时返回 503（约 1821–1823 行），`health()` 在无法取得 shared admission 时返回 503 `starting`（约 1692–1700 行）。正常情况下 drain 只持续很短；当 SSE 长流持续超过 300 秒时，会出现“5 分钟无法晋级、释放后再等 2 分钟重试”的循环。ARM1 Nginx `/var/log/nginx/access.log` 按分钟聚合的 503 回执：

| 窗口（CST） | 503 计数示例 |
|---|---|
| 第一轮 21:57–22:02 | 5、33、36、35、38、28 |
| 第二轮 22:05–22:10 | 12、37、37、36、37、5 |
| 释放后的 22:03–22:04、22:11 以后 | 22:03 仅 2 个；22:04、22:11–22:14 为 0 |

这与两次 `draining active work` 及超时释放的日志吻合，说明不是普通上游偶发错误，而是自动晋级准入对线上流量的真实冲击。本轮没有修改 runtime 锁协议、没有增加超时或杀掉长流；已做的止损仅是停止 updater。后续应单独评审“空闲预检 + 蓝绿切换/不阻塞新请求”的方案，再决定何时恢复 updater。候选为纯文档差异时，不应为了消灭重试而中断在线请求。

## 5. 本机项目与上传文件的核对

### 5.1 四个上传文件

| 文件 | 本机 | ARM1 VPS | 结论 |
|---|---|---|---|
| `.env` | 22,811 字节，SHA256 `1374ee69…` | SHA256 `1374ee69…` | 一致 |
| `config.yaml` | 653,877 字节，SHA256 `496c02dc…`，本地 21:38:50 | 653,877 字节，SHA256 `496c02dc…`，21:27:16 CST | 一致 |
| `docker-compose.yml` | 138,406 字节，SHA256 `31519f09…` | SHA256 `31519f09…` | 一致 |
| `nginx.conf` | 74,501 字节，SHA256 `68f152ea…` | `/etc/nginx/nginx.conf` SHA256 `68f152ea…` | 一致 |

以上仅比较哈希/大小；未打印 `.env`、密钥或密码。之前 19:03 的旧 config `55689ed8…` 与 VPS 不一致，当前本地文件已在 21:38 更新为 496c，旧文件不能回盖。

### 5.2 `C:\Users\devin\Desktop\fsdownload\cpa2sub2api` 是什么

该目录当前在旧分支 `feat/drain-intent`（HEAD `c7aeb5e`，2027-01-01 01:48 +0800），有大量已跟踪文件的未提交修改和未跟踪文档/测试；它不是 `master` 发布基线。和发布 clone `release-cpa2sub2api-admission`（`master` `32d6d78`）逐文件比对时，关键代码如 `build_sub2api_release.py`、`tool.py`、`dynamic_source_contract.py`、`filter/Dockerfile` 的哈希均不同，虽然 `scripts/auto_update_official_cpa.sh` 与 `official_cpa_runtime.py` 恰好一致。因此：

- 该目录可用于本地分析/查历史，不应作为 CI 发布或 VPS 上传的唯一基准。
- 本轮发布与提交仍以发布 clone 的 `master` 为准；文档同步后只把**本轮变更文件**复制回该目录，不切分支、不重置、不提交该目录的脏状态。
- 其 config 已与 VPS 496c 一致，不能因为目录代码旧就误以为四个上传文件也旧。

## 6. 验收与边界

### 6.1 已通过

- v64：`npm run check`、5 项 Pirten 定向、**452/452** 全量、真实 1.17.0 `validatePirten`、在线构建、core CI `53147321727`、dispatch `53147550107` 全部通过。
- 上游来源：filter `/health` 记录 CLIProxyAPI `96d7d7bb…`（v8.2.0）、CPAMP `0af1e8f4…`（v2.0.4）、Sub2API `73c6954c…`（v0.2.34）、Pirten `b5c3c67…`（1.17.0）均 `ok=true`。
- 配置恢复：496c 稳定、同段同主机 priority 无冲突、config-sync ready targets_synced、runtime health ready/216 路由、CPAMP active slot v2.0.4。
- filter 镜像：latest 摘要 `sha256:461d9859…`；ARM2 v64 已完整切换并清理；ARM1 新流量已切 v64、旧容器等待长流。
- 上传文件：四件均与 VPS 当前文件一致。

### 6.2 未完成或未改变

- runtime/config-sync 仍运行 `97f89e5`；`32d6d78` 候选未晋级，且 image-updater 已为阻止 503 循环而手动停止自动更新。原因、503 证据与恢复条件见 4.1，不伪称已经完成自动晋级。
- priority fail-closed 校验未放宽；v64 未修改 cpa2sub2api 生成器。
- CPAMP v2.0.4 是通过其自身槽位机制已在控制面运行；本轮没有重建或替换 CPAMP 容器。
- 未发起新的计费探针；没有修改 Sub2API 账号、Redis、Postgres 或 Nginx 路由规则来绕过 drain。
- 未修改 `C:\Users\devin\Desktop\fsdownload\cpa2sub2api` 的分支或提交历史。

### 6.3 回滚边界

- filter v64 失败时可凭旧 managed image ID `sha256:079244bc563c941c5227999e267bbd6736061aa62251032c460cb4ec7eed2520` 与旧标签摘要 `sha256:31344e2b…` 回退；v64 新镜像 ID 为 `sha256:2e1bb131…`。不要直接重写 VPS 的 `latest` 标签或用旧分支覆盖。
- runtime/config-sync 晋级失败时由 updater 的 preflight/ready 屏障和事务回滚保护；当前旧运行镜像是 `97f89e5`。如果采用人工维护窗口，先在停写/低峰验证没有长流，再运行原有 updater，不要额外 `docker compose up -d` 绕过准入。
- 手动停止的 updater 不会因 `unless-stopped` 重启策略自行恢复；若直接 `docker start`，它会重新尝试同一候选并可能再次制造 300 秒排空窗口。只有在确认低峰/无长流，或先修复 drain 策略后，才应恢复。
- 若后续要支持同站不同 Key priority，需要单独评审生成器的账号级映射与回归；不要为了让它“看起来通过”而删除准入门闩。

## 7. 复现与验收命令（只读、无密钥）

```powershell
# cpa-injector 本地回归
cd C:\Users\devin\Desktop\cpa-injector\tools\agentrouter-codex-filter
npm run check
node --test --test-name-pattern=Pirten contracts-extra.test.cjs
npm test

# 查看 CI 与 dispatch
gh run view 53147321727 -R HyskoaMorroh/cpa-injector --json status,conclusion,jobs
gh run view 53147550107 -R HyskoaMorroh/cpa2sub2api --json status,conclusion,jobs
```

VPS 侧只读核对（在 ARM1 上）：

```bash
date -u +%Y-%m-%dT%H:%M:%SZ
sha256sum /opt/deploy/.env /opt/deploy/config.yaml /opt/deploy/docker-compose.yml /etc/nginx/nginx.conf
docker inspect deploy-official-cpa-runtime-1 deploy-cpa2sub2api-config-sync-1 \
  --format '{{.Name}} revision={{index .Config.Labels "org.opencontainers.image.revision"}} health={{if .State.Health}}{{.State.Health.Status}}{{end}}'
docker logs --since 2027-01-01T13:57:00Z deploy-cpa2sub2api-image-updater-1 | grep '\[cpa-updater\]'
curl -fsS --max-time 10 http://127.0.0.1:8071/__remote_filter__/health
```

运行时健康字段应包含 `status=ready`、`binary_commit=expected_commit=consumer.commit=96d7d7bb…`、`consumer.version=v8.2.0`、`pin_protocol=1`、`bound_routes=216`；若处于 updater drain 窗口，`/health` 会暂时 503/starting，这是上述 4.1 的边界，不等于配置或二进制损坏。

## 8. 相关文档

- 图文教程：[VPS全链路部署与故障排查](VPS全链路部署与故障排查-20261209.html)
- 动态源码契约：[dynamic-source-contracts.md](dynamic-source-contracts.md)（cpa2sub2api 发布树）
- 前序 v63：[Sub2API缓冲容量耗尽误报模型不可用与v63会话轮换](Sub2API缓冲容量耗尽误报模型不可用与v63会话轮换-20270101.md)
- 上游来源（滚动）：[CLIProxyAPI v8.2.0](https://github.com/router-for-me/CLIProxyAPI/tree/96d7d7bb7bbfbd0501eb384e91cca9237ca26ac6)、[CPAMP v2.0.4](https://github.com/cpamp-hq/cpamp/releases/tag/v2.0.4)、[Sub2API v0.2.34](https://github.com/Wei-Shaw/sub2api/tree/73c6954c498473e98a166d2143d5653dae8458d3)、[Pirten 1.17.0](https://github.com/jliushi/magpie-pirten-turn-guard/tree/b5c3c67eef2533c437f95f45f35f70cfc64bb118)。

## 9. 收尾记录

- ARM1 filter：14:00:19 已切换至 v64 候选；14:04、14:09、14:14 的定时运行都记录旧 v63 容器仍有长流，脚本继续保留候选服务并由下一次运行续做清理。14:16:54 检查时旧容器仍在、候选 healthy；该等待不改变新流量已由 v64 服务的事实，也未强停旧请求。
- runtime/config-sync：13:57:41–14:02:41、14:05:04–14:10:04 两轮排空超时，14:12:04 第三轮开始、14:12:33 进入排空；14:13:31 因真实 503 止损而停止 updater，容器保持 `97f89e5`。未来若在低峰/无长流时恢复并成功，以 updater 日志的 `promoted latest successfully` 与容器 revision 为准；本文不改写已记录的超时、503 与手动停止回执。
