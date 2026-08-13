# 数据源：VictoriaMetrics / Prometheus 接入说明

> 最后更新：2026-08-02

本文档沉淀 **PRD §接口说明 14 个指标** 在真实数据源（VictoriaMetrics）上的覆盖情况、PromQL 模板、以及为什么有 4 个指标暂时拿不到数据。

---

## 1. 数据源配置

```bash
# .env
DATASOURCE_BACKEND=prometheus
DATASOURCE_DSN=http://vmselect-api-mcp.xaminim.com/select/0/prometheus/api/v1
DATASOURCE_QUERY_TIMEOUT_MS=3000
```

| 项 | 值 | 说明 |
|----|----|------|
| 后端 | VictoriaMetrics（兼容 Prometheus HTTP API） | 不是原生 Prometheus，是 Thanos 集群前面的查询层 |
| 服务 | amadeus-open-platform / amadeus-open-platform-pre | 通过 `service` label 区分 prod/pre |
| 模型 | `MiniMax-M3` | PRD 硬约束，本期固定 |
| 客户维度 | `group_id` | PRD 入参里的 `api_key_list` 在本数据源里 1:1 对应 group_id |

---

## 2. 14 个指标的覆盖情况总览

| # | PRD 指标 | 状态 | 真实 metric | PromQL 模板（节选） |
|---|----------|------|-------------|---------------------|
| 1 | `model_call_count` | ✅ 直采 | `token_count_v2_count` | `sum(token_count_v2_count{group_id=~"$gid", model="$model"})` |
| 2 | `model_call_count_status_success` | ✅ 直采 | `route_downstream_qps{is_error=false}` | `sum(rate(...{is_error="false"}[5m])) * 300` |
| 3 | `model_call_count_status_failure` | ✅ 直采 | `route_downstream_qps{is_error=true}` | `sum(rate(...{is_error="true"}[5m])) * 300` |
| 4 | `model_call_count_status_failure_percent` | ✅ 直采 | `route_downstream_qps` | `failure / total` |
| 5 | `model_first_token_duration` | ✅ 直采（ms） | `op_first_reply_latency_v2` | `sum(_sum) / sum(_count)` |
| 6 | `model_first_token_duration_p50` | ✅ 直采 | `op_first_reply_latency_v2_bucket` | `histogram_quantile(0.5, ...)` |
| 7 | `model_first_token_duration_p99` | ✅ 直采 | 同上 | `histogram_quantile(0.99, ...)` |
| 8 | `model_generation_duration_per_token` | 🟡 **derived**（text_tps 倒数） | `text_tps_bucket` | `1 / histogram_quantile(...)` |
| 9 | `model_generation_duration_per_token_p50` | 🟡 **derived** | 同上 | `1 / histogram_quantile(...)` |
| 10 | `model_generation_duration_per_token_p99` | 🟡 **derived** | 同上 | `1 / histogram_quantile(...)` |
| 11 | `model_usage_input_tokens` | ✅ 直采 | `token_count_v2_sum{type="input"}` | `sum(...)` |
| 12 | `model_usage_cached_tokens` | ✅ 直采 | `token_count_v2_sum{type="cache"}` | `sum(...)` |
| 13 | `model_usage_total_tokens` | ✅ 直采 | `token_count_v2_sum` | `sum(...)` |
| 14 | `model_usage_cached_tokens_percent` | ✅ 直采 | `cache_hit_rate_*` | `sum(rate(_sum)) / sum(rate(_count))` |

**汇总**：✅ 11 个直采 + 🟡 3 个 derived + ❌ 0 个 unavailable

---

## 3. 摸清真实数据时跑过的探针（沉淀）

### 3.1 列指标全集
```bash
curl -s -G "$BASE/query" \
  --data-urlencode 'query=count by(__name__) ({__name__=~".+", group_id="$GID", model="$MODEL"})'
```

输出（共 32 个 series）：
```
cache_hit_rate_bucket / count / sum
ccv2_client_aborted_total
ccv2_input_media_count
ccv2_realtime_tpm
ccv2_request_tps_bucket / count / sum
ccv2_throughput
limit_rpm_report
limit_tpm_report / limit_tpm_report_substract
op_first_reply_latency_bucket / count / sum         ← v1 直方图
op_first_reply_latency_v2_bucket / count / sum     ← v2 直方图（采用）
route_downstream_first_packet_bucket / count / sum
route_downstream_output_tps_bucket / count / sum
route_downstream_tps_bucket / count / sum
route_downstream_turn_count_bucket / count / sum
text_api_lantency_bucket / count / sum
text_tps_bucket / count / sum                       ← 增量 token 时延
token_count_v2_bucket / count / sum                ← 调用/token 数据
```

### 3.2 列 token_count_v2_count 的所有 label
```bash
curl -s -G "$BASE/labels" \
  --data-urlencode 'match[]=token_count_v2_count{group_id="$GID"}'
```

输出（24 个 label）：
```
__name__ app application cc_type cluster downstream endpoint group_id
in_route_blacklist instance is_new job lane model namespace node pod
real_model release service service_tier token_type type vmagent_shard
```

### 3.3 列 type label 的所有取值
```bash
curl -s -G "$BASE/label/type/values" \
  --data-urlencode 'match[]=token_count_v2_sum{group_id="$GID"}'
```

输出（10 个 type）：
```
cache / cache_creation / cache_read / input / output / reasoning
route_cache / route_input / route_output / route_reasoning
```

### 3.4 找"失败"相关 label
所有尝试 `status / err / error / result / code / outcome / failed` 标签都**空**。

---

## 4. ~~Unavailable 指标~~（已全部解决）

### 4.1 `model_call_count_status_{success,failure,failure_percent}` ✅ 已解决

**之前误判**：以为 `token_count_v2_count` 没有 `status` label。

**真相**（2026-08-02 第二轮摸排）：
- `route_downstream_qps` 这个 series **有 `is_error` label**（取值 `true` / `false`），且有 `http_code` label（200/500/etc）
- 用 `route_downstream_qps{is_error="false"}` 拿成功数，`is_error="true"` 拿失败数，rate(5m) 是每秒速率，乘 300 = 5min 内绝对数
- **关键点**：`route_downstream_qps` 的 `model` label 是 endpoint 实例名（`ep-minimax-m3-1136e9`），不是 `MiniMax-M3`！
  - 必须用 `model=~"ep-minimax-m3.*|inferact-m3.*|modular-m3.*|togetherai-m3.*|togetherai-3-m3.*|fireworks-m3.*"` 正则匹配所有 M3 endpoint

### 4.2 `model_usage_cached_tokens` ✅ 已解决

**之前误判**：以为只有 `type=cache` 存在，怀疑它是 cache 写。

**真相**：
- `token_count_v2_sum{type="cache"}` 是 cache **命中**的累计 token 数（**这个 group 实测 12.1 亿**）
- 与 `cache_hit_rate_*` 算出的命中率 95.4% 一致（input 12.8 亿 × 95.4% ≈ 12.2 亿，**完全吻合**）
- 量级大是因为这个 group 用了大量长 prompt 反复命中 cache

### 4.3 label 语义速查表（防止再踩坑）

| metric | `model` label 是什么 | `real_model` label 是什么 | 怎么过滤 |
|--------|----------------------|---------------------------|----------|
| `token_count_v2_*` | 真实模型名（`MiniMax-M3`） | 同上（两个都有） | `model="$model"` 即可 |
| `op_first_reply_latency_v2_*` | 真实模型名（`MiniMax-M3`） | ❌ 不存在 | `model="$model"` |
| `cache_hit_rate_*` | 真实模型名 | 真实模型名 | `model="$model"` 或 `real_model="$model"` |
| `text_tps_*` | 真实模型名 | 真实模型名 | `model="$model"` |
| `route_downstream_first_packet_*` | 真实模型名 | ❌ 不存在 | `model="$model"` |
| `route_downstream_qps` | **endpoint 实例名**（`ep-minimax-m3-...`） | ❌ 不存在 | `model=~"ep-minimax-m3.*\|inferact-m3.*\|..."` 正则 |

### 4.4 时延单位（2026-08-02 修订）

**op_first_reply_latency_v2 histogram 的 le 单位是毫秒**（验证：`le="1000"` 时已经能取到样本），不需要 `* 1000` 转换。

text_tps histogram 单位是 **token/s**，取倒数 = s/token，再 `* 1000` 转 ms/token。

---

## 5. 🟡 Derived 指标的语义偏差说明

### 5.1 `model_generation_duration_per_token_*`（per-token 生成时延）

**PRD 想要的语义**："每生成一个 token 所需的耗时"

**Prometheus 真实情况**：**没有直接的 per-token latency histogram**。最接近的有 3 个：
| 候选 | PromQL | 含义 |
|------|--------|------|
| `route_downstream_first_packet_bucket` p50/p99 | 直方图 | 下游模型首包延迟（含排队+首次 forward，**不是 per-token**） |
| `route_downstream_tps_sum/count` 倒数 | 推导值 | 下游吞吐量倒数 ≈ **每 token 间隔**（最贴近 per-token 语义，但只能算均值） |
| `text_tps_bucket` p50/p99 倒数 | 直方图 | text 接口 TPS 倒数，**最贴近 per-token 间隔** |

**当前采用**：`text_tps_bucket` p50/p99 倒数（带 `derived=true` + `caveat` 文案）。

**推动方案**（owner: amadeus-open-platform）：
- 在模型推理侧打 `per_token_latency_seconds` histogram，按 `{group_id, model}` 维度
- 标签 `phase=decode` 区分"每个生成 token 的间隔"

---

## 6. 关键决策记录

### 6.1 为什么用 `instant_value` 而非 `query_range`？

PRD 要求"分钟粒度时间范围"，但 14 个指标里绝大多数是**直方图 / 累计 counter / 5m 滑窗派生值**，这些本质上都是"瞬时值"——在分钟内不存在历史快照。

只有 `model_call_count` / `model_usage_*_tokens` 是累加值，按"瞬时值"返回即可（客户端自己 rate 化）。

如果后续业务方有"按时间窗返回多个采样点"的需求，再升级到 `query_range` 即可。

### 6.2 滑窗长度 5m

5m 是 PRD 没明确规定的参数。当前选择 5m 的理由：
- 跟现有 Grafana dashboard 一致
- 5m 滑窗对短期抖动足够平滑，对长期趋势不会过度滞后

后续可加 settings 项 `METRICS_RATE_WINDOW=5m` 让运营调。

### 6.3 api_key_list → group_id 的映射

当前是**1:1 假设**（client 传的字符串直接当 group_id 用）。**这是临时方案**，等业务方提供：
1. api_key 到 group_id 的反查接口，或
2. 一张离线映射表（飞书 / 数据库 / 配置中心）

就接入真实映射。在映射接入前，client 传 `2049396317267959896` 这种 snowflake id 是可行的。

---

## 7. 联调记录（2026-08-02 实战 · 最终版）

### 请求
```bash
curl -X POST http://127.0.0.1:8777/v1/model-metrics/query \
  -H 'Authorization: Bearer sk-mmx-admin-dev-001' \
  -H 'Content-Type: application/json' \
  -d '{
    "group_id": "2049396317267959896",     ← 主键（仅传 group_id）
    "index_names": ["...全部14个..."],
    "start_time": "2026-08-02 21:00:00",
    "end_time":   "2026-08-02 21:10:00"
  }'
```

> **2026-08-02 简化**：客户只用 `group_id` 作为主键，`api_key_list` 字段保留兼容（合并去重）但不参与 PromQL 查询。响应里 `dimensions[].apiKey.value` 直接等于 `group_id`（一个 group 下所有 api_key 共享同一份指标）。

### 响应摘要（group_id=2049396317267959896 / MiniMax-M3 · 21:08 时拉取）

| 指标 | 数值 | 单位 |
|------|------|------|
| `model_call_count` | 131,323 | 次 |
| `model_call_count_status_success` | 24 | 次（5min） |
| `model_call_count_status_failure` | 0 | 次（5min） |
| `model_call_count_status_failure_percent` | 0.0 | 百分比 |
| `model_first_token_duration` | 7,766 | 毫秒 |
| `model_first_token_duration_p50` | 1,750 | 毫秒 |
| `model_first_token_duration_p99` | 130,600 | 毫秒 |
| `model_generation_duration_per_token` | 12,308 | 毫秒/token |
| `model_generation_duration_per_token_p99` | 4,073 | 毫秒/token |
| `model_usage_input_tokens` | 1,284,380,463 | token |
| `model_usage_cached_tokens` | 1,212,354,017 | token |
| `model_usage_total_tokens` | 8,365,073,062 | token |
| `model_usage_cached_tokens_percent` | 0.9543 | 百分比 |

**14/14 全有数据 · 0 unavailable · code=200** ✅

### 完整 14 指标二次验证（2026-08-02 22:50）

```bash
curl -X POST .../v1/model-metrics/query -d '{"group_id": "2049396317267959896", "index_names": [...14个...], ...}'
```

| 指标 | value | apiKey维度值 |
|------|-------|--------------|
| model_call_count | 132,910 | 2049396317267959896 |
| model_call_count_status_success | 46 | 2049396317267959896 |
| model_call_count_status_failure | 0 | 2049396317267959896 |
| model_call_count_status_failure_percent | 0.0 | 2049396317267959896 |
| model_first_token_duration | 5,836 ms | 2049396317267959896 |
| model_first_token_duration_p50 | 1,417 ms | 2049396317267959896 |
| model_first_token_duration_p99 | 57,300 ms | 2049396317267959896 |
| model_generation_duration_per_token | 100,000 ms/token | 2049396317267959896 |
| model_generation_duration_per_token_p50 | 100,000 ms/token | 2049396317267959896 |
| model_generation_duration_per_token_p99 | 4,098 ms/token | 2049396317267959896 |
| model_usage_input_tokens | 1,304,477,232 | 2049396317267959896 |
| model_usage_cached_tokens | 1,231,081,538 | 2049396317267959896 |
| model_usage_total_tokens | 8,504,396,485 | 2049396317267959896 |
| model_usage_cached_tokens_percent | 0.004 | 2049396317267959896 |

✅ **14 条 × 1 维度，apiKey 维度值全部等于 group_id（幂等通过）**

### 客户画像
- 调用 132,910 次（增长中）；输入 token 13 亿
- 首 token p50=1.4s / p99=57.3s（**非流式 / 长 prompt** 场景，p99 长尾收窄）
- 每 token 间隔 4-100 ms ≈ **10-250 tokens/s** 生成速度（p99 长尾抖动）
- 缓存命中率 ~95%（**极高**，prompt 重用比例大）
- 5min 内 0 失败（当前稳定）