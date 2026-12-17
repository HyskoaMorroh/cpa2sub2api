# 模型处理规则（2026-12-10 现行唯一版本）

> 本文件取代此前所有模型规则说明。旧文件中的“只保留文本模型”“排除 image/embedding”“flash 整类删除”“无证据回退全量目录”等说法全部作废。

## 1. 五类证据

| 标记 | 含义 | 来源 |
|---|---|---|
| A | 网站公开/登录模型清单 | 网站模型页、登录后页面 |
| A′ | LinuxDo 人工辅助清单 | 截图目录，人工辅助登录 |
| B | 在线检测清单 | `/v1/models`，带站点真实请求头 |
| H | 历史证据 | 上次成功检测/网站清单 |
| M | 人工证据文件 | `model_evidence.json` |

## 2. 处理总原则

```text
A / A′ / B / H / M 取并集
→ 按 host + section 对应类型过滤
→ 按系列/家族取最新两代
→ 低档词过滤
→ flash 每站/每类型只保留最高等级
→ 404 只做 Key-模型 TTL
→ 不删除上游、不删除 Key
```

探活失败：

```text
401/403/429/超时/503
→ 只降低该站/该 Key 优先级
→ 不删除模型
→ 不回落全量目录
```

## 3. 情况矩阵

| 情况 | A/A′ | B | H/M | 处理 | 结果 |
|---|---|---|---|---|---|
| 1 | 有 | 200 有 | 可选 | 并集 → 两代 | 正常显示 |
| 2 | 有 | 200 不同 | 可选 | 并集，不互删 | 两边候选 |
| 3 | 有 | 401/403/429/超时 | 可选 | 保留 A/A′ | 只降优先级 |
| 4 | 有 | 200 空 | 可选 | 保留 A/A′ | 不覆盖 |
| 5 | 无 | 200 有 | 可选 | 用 B | 正常显示 |
| 6 | 无 | 失败 | 有 H/M | 用 H/M | 恢复 |
| 7 | 无 | 失败 | 无 | placeholder | 停用 |
| 8 | 临时停站 | 不探活 | 有 H | 历史模型 + 停用 | 恢复后重核 |
| 9 | 临时停站 | 不探活 | 无 H | placeholder | 停用 |
| 10 | 任意 | 404 model_not_found | 任意 | Key-模型 24h TTL | 到期重试 |
| 11 | 有新证据 | 任意 | 旧配置 | 清理旧模型；恢复原停用类型 | 自动修正 |

## 4. 同站 Key

```text
同 host + section 任意一把 Key 成功
→ 全段共用该模型证据
```

优先级：

```text
本 Key 自己成功 > 同站其他 Key 成功 > A/A′ > H/M > placeholder
```

不删除上游、Key、整个 section；充值或恢复后自动提高优先级。

## 5. 无证据与人工证据

没有 A/A′/B/H/M：

```text
cpa-disabled-placeholder
weight: 0
excluded-models: ["*"]
```

新增：

```text
model_evidence.json
```

```json
{
  "evidence": [
    {
      "host": "UPSTREAM-11",
      "section": "codex-api-key",
      "models": ["gpt-6.2-sol"],
      "source": "manual"
    }
  ]
}
```

M 文件补充后：

```text
按 host + section 匹配
→ 恢复正常处理
→ 不再 placeholder
```

## 6. 404

```text
404 model_not_found
→ 该 Key-该模型 24 小时 TTL
→ 到期重试
→ 不删除上游
→ 不删除 Key
```

## 7. 低档与 flash

低档排除：

```text
mini
fast
nano
lite
low
```

按独立词判断，避免误伤 `slow`、`allow`、`low-latency`。

flash 特殊：

```text
不整类删除
每个站 + 每个类型只保留最高等级的 flash
```

示例：

```text
deepseek-4.0-flash
deepseek-4.17-flash
→ 只保留 deepseek-4.17-flash
```

不按文本/非文本排除：

```text
image / vision / embedding / audio / video / transcribe / content-safety
→ 不作为删除理由
```

## 8. 按类型

| 类型 | 系列/家族 | 保留 | 特殊 |
|---|---|---|---|
| Codex | astra/sol/terra/luna/vega/新后缀 | 每系列最新两代 | generic 同主代；-agt/-any 双名 |
| Claude | opus/sonnet/haiku/mythos/fable | 每家族最新两代 | 旧代下限；haiku 不是低档 |
| Gemini | argon/carbon/hydrogen/neon/pro | 每系列最新两代 | flash 只保留最高等级 |
| OpenAI 兼容 | OpenAI/Claude/Gemini 家族 | 按家族分别两代 | 一站一条，多 Key 在 api-key-entries |

证据对应：

```text
Codex 只用 codex 证据
Claude 只用 claude 证据
Gemini 只用 gemini 证据
OpenAI 兼容按模型家族拆
同站清单不得跨类型使用
```

## 9. LinuxDo 人工辅助

不再硬编码主机名。

配置字段：

```yaml
allow_operator_listing: true
login_method: linuxdo
```

环境变量：

```text
OPERATOR_LISTING_DIR=人工截图目录
OPERATOR_LISTING_SITES=UPSTREAM-11,UPSTREAM-12
```

截图目录：

```text
operator-listings/
  UPSTREAM-11/
    codex-api-key/
      screenshot.png
  UPSTREAM-12/
    claude-api-key/
      screenshot.png
```

程序从截图提取网站登录模型清单，作为 A′；仍按类型、两代、低档/flash 过滤。

## 10. 直接证据清理与恢复

配置：

```yaml
cleanup_on_direct_evidence: true
restore_on_new_evidence: true
```

规则：

```text
A/A′/B 出现
→ 清理该 host+section 中证据外的旧模型
→ 原先停用的类型重新出现证据
→ 自动恢复
```

不删除上游和 Key。

## 11. accounts.txt 站点要点

| 站点/段 | 账号 | 证据/状态 | 处理 |
|---|---:|---|---|
| UPSTREAM-02/codex | 19 | B=1 `gpt-6.1-sol` | 全段共用 |
| UPSTREAM-06/codex | 7 | B=2 | 用 B；低优先级 |
| UPSTREAM-06/claude | 7 | 当前无效 | H/M 或 placeholder |
| UPSTREAM-07/codex | 5 | B=1，503 | H/B，低优先级 |
| UPSTREAM-07/claude | 5 | B 失败 | H/M 或 placeholder |
| UPSTREAM-01/codex | 5 | 停站，H=4 | 历史过滤 + 停用 |
| UPSTREAM-05/codex | 1 | 带头 200 | 用 B |
| UPSTREAM-05/claude | 1 | 用 B | 正常 |
| UPSTREAM-05/gemini | 1 | 用 B | 正常 |
| UPSTREAM-03/codex | 5 | B=2 | 用 B |
| UPSTREAM-03/claude | 5 | B=9/10 | 用 B |
| UPSTREAM-03/gemini | 5 | 目录有，/v1beta 503 | 保留目录、低优先级，等账号 |
| UPSTREAM-08/codex | 3 | B=4，429 | H/B，低优先级 |
| UPSTREAM-08/claude | 6 | B=6，403/429 | H/B，低优先级 |
| UPSTREAM-04/codex | 1 | B=1 | 用 B |
| UPSTREAM-04/claude | 1 | 429 | H/M 或 placeholder |
| UPSTREAM-09/codex | 5 | B=2 | 用 B |
| UPSTREAM-10/codex | 3 | B=2 | 用 B |
| UPSTREAM-11 | — | A′ LinuxDo | 运营清单 + B |
| UPSTREAM-12 | — | A′ LinuxDo | 运营截图 + B |

## 12. 最终显示链路

```text
A / A′ / B / H / M
→ 并集
→ 类型过滤
→ 系列/家族两代
→ 低档/flash
→ 404 TTL
→ config.yaml models
→ Sub2API model_mapping
→ 前端显示
```

禁止：

```text
无证据写全量目录
custom_models 全量兜底
401/403/429/503 删除模型
404 删除上游或 Key
把 /gemini、/codex、/claude 当 URL 后缀
同站清单跨类型使用
```

## 人工截图 OCR 状态

项目内已内置 tools/tesseract（Tesseract 5.4 + 中英文语言包）；没有同名 sidecar 时自动 OCR，有 sidecar 时优先 sidecar；复制到其他电脑无需另装。OCR 只提取模型名，仍按类型/两代/低档/flash 过滤。

## 人工截图优先级

人工截图 A′ 只作为最后兜底：在线检测 B 或网站清单 A/历史 H 存在时不读取截图；以后在线检测到新模型时截图自动失效，不会旧图污染新配置。

## 配置更新命令（通用）

```powershell
cd <cpa-injector>
python cpa_account_injector.py --config config.yaml --accounts accounts.txt --sites custom_models.yaml --target official --out out/config.official.yaml --probe-all --refresh-site-inventory --browser-inventory --no-live-model-audit -y
scp out/config.official.yaml root@<VPS>:/opt/deploy/config.yaml
```

只改 config.yaml 不需要 pull/recreate；更新镜像时才执行：

```bash
cd /opt/deploy
docker compose pull official-cpa-runtime cpa2sub2api-config-sync
docker compose --profile official-cpa up -d --force-recreate official-cpa-runtime cpa2sub2api-config-sync
```

## runtime 版本自动对齐

症状：

```json
{"status":"unavailable","error":"official_cpa_binary_commit_mismatch"}
```

原因：config-sync 跟随最新 CPA contract，runtime 镜像里的 CLIProxyAPI 还是旧 commit。runtime 会拒绝启动 consumer，`/health` 返回 503。

自动恢复：

```text
config-sync 读取 /health 的 binary_commit
→ 自动把 release 固定到该 commit
→ 继续同步账号
→ 换上新 runtime 镜像后 health ready
→ 自动清除 pin，重新跟随最新源码
```

更新 runtime 和 config-sync（必须成对）：

```bash
cd /opt/deploy

docker compose pull \
  official-cpa-runtime \
  cpa2sub2api-config-sync

docker compose --profile official-cpa up -d --force-recreate \
  official-cpa-runtime \
  cpa2sub2api-config-sync
```

验证：

```bash
docker exec -it official-cpa-runtime \
  /CLIProxyAPI/CLIProxyAPI -h | head -1

docker exec -it official-cpa-runtime python -c '
import json, urllib.request
print(json.load(urllib.request.urlopen("http://127.0.0.1:8381/health", timeout=10)))
'

docker compose --profile official-cpa exec -T cpa2sub2api-config-sync \
  sh -c 'cat /app/state/config-sync-status.json'
```

只改 config.yaml 时不要执行 pull/recreate。

## 2026-12-17 677 日志修复部署要求

- 2026-12-17 现场核对只有 `deploy` project；日志里的 `cpa2sub2api-config-sync-1` 是旧容器历史日志。
- `/opt/deploy/config.yaml` 当前已核对为普通文件（532341 字节，SHA b1b965...），保持该状态；若以后变成目录，先移走目录再上传真实文件。Compose 的 config.yaml 绑定已加 `create_host_path:false`，updater 预检也会先检查文件类型。
- config-sync 传入 `CPA2SUB2API_AUTO_SYNC=1` 与 `CPA2SUB2API_EXPECTED_TARGETS=2`；runtime 传入 `CPA2SUB2API_OFFICIAL_RUNTIME_SOURCE_WATCH=0`，由 config-sync 单独构建和激活。
- `.env` 使用 `SUB2API_MAX_ACCOUNT_SWITCHES=120`、`SUB2API_MAX_ACCOUNT_SWITCHES_GEMINI=40`，并传给 config-sync/release；改后重建 Sub2API。
- 完整复盘：[docs/677日志分析与修复-20261217.md](docs/677日志分析与修复-20261217.md)。
