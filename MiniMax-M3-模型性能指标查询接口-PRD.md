# 模型性能指标查询运维接口建设（MiniMax-M3）

> 文档来源：飞书 docx `AHhwdVxECoiwcwxdcHOcvPB7nuc`
> 导出时间：2026-08-02

---

## 背景与目标

MiniMax Platform 已对外提供 `MiniMax-M3` 等模型的推理服务。外部客户在业务系统中调用 `MiniMax-M3` 后，需要一组**标准化、可编程的指标查询接口**用于运维监控、故障排查、容量评估与成本分析；当前能力仅有控制台视图，不满足**按 API Key 聚合 + 分钟粒度 + 多指标批量**的查询诉求。

### 本期目标

提供一个覆盖客户侧运维场景的**模型性能指标查询接口**，使客户可以通过编程方式：

1. **按 API Key 列表批量查询** `MiniMax-M3` 的调用性能与用量指标
2. **按指标枚举批量查询**，支持调用量、成败次数、失败率、首/增量 token 时延（含 p50/p99）、输入/缓存/总 token 用量、缓存命中率
3. **按分钟粒度时间范围查询**，单次跨度 ≤ 10 分钟，最早可追溯当前时间往前 3 天
4. **返回结构化指标数据**，可直接对接客户侧运维看板、告警系统与 SRE 排障流程

> **范围**：支持国内 / 海外双站点；当前期仅支持 `MiniMax-M3` 模型，后续可平滑扩展其他模型；**只读查询**，不涉及任何写操作

### 非目标

1. 本接口**不**承载模型推理请求本身
2. 本接口**不**管理 API Key 的创建 / 变更 / 禁用 / 权限（属 API Keys 管理接口职责）
3. 本接口**不**提供长期报表聚合（日 / 月 / 季度经营报表）
4. 本接口**不**承担告警规则配置，仅提供告警系统可消费的原始指标数据

---

## 名词说明

| 名词 | 定义 |
|------|------|
| **Account（账号）** | MiniMax Platform 的用户主体，对应客户在平台上的开发者身份 |
| **API Key** | 调用 MiniMax Platform 业务接口的鉴权凭证，明文形如 `sk-api-xxxxxx…`，是本接口的**核心查询维度** |
| **Group ID** | 客户在开放平台的租户级唯一标识（19 位 snowflake id），与 API Key 是 1:N 关系；本接口支持以 `group_id` 替代 `api_key_list` 作为客户过滤维度 |
| **Model** | 被调用的大模型名称，本期固定为 `MiniMax-M3`，作为返回结构的固定维度之一 |
| **Metric（指标）** | 一次采集点的可观测量，由 `metric_name` + `dimensions` + `value` + `unit` 组成 |
| **采集时间（collect_time）** | 指标数据点的产生时间，**毫秒级 Unix 时间戳**，分钟粒度对齐 |
| **指标维度（dimensions）** | 指标的标签集合，本期固定包含 `Model` 与 `apiKey`，后续可扩展 |

---

## 接口说明

### 查询模型性能指标（Query Model Metrics）P0

**输入字段**（HTTP Request body）：

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `api_key_list` | `List<String>` | 否¹ | 兼容字段：与 `group_id` 合并后取主键查询；不再独立作为 PromQL 维度 |
| `group_id` | `String` | 否¹ | **主键**：实际的客户过滤维度，单独查询 Prometheus |
| `index_names` | `List<String>` | 是 | 指标枚举（详见下方枚举表） |
| `start_time` | `String` | 是 | 开始时间，分钟粒度，格式 `yyyy-MM-dd HH:MM:SS` |
| `end_time` | `String` | 是 | 结束时间，分钟粒度，格式 `yyyy-MM-dd HH:MM:SS` |

> ¹ **客户维度约束**：请求中必须至少提供 `api_key_list` 或 `group_id` 之一；两者皆为空 → `2013 Invalid parameter`。
> - **主键是 `group_id`**（2026-08-02 修订）：服务端取第一个非空值作为实际查询主键
> - `api_key_list` 字段保留兼容性（合并去重），但不参与 PromQL 查询
> - **响应里 `dimensions[].apiKey` 的 value 直接等于 `group_id`**（一个 group 下所有 api_key 共享指标数据）
> - 客户端建议**只用 `group_id`**，避免混淆

**约束**：

- `api_key_list` / `group_id` 合并去重后数量上限 **100**，超限返回 `2603 Quota exhausted`

**指标枚举**（`index_names` 可选值）：

| `index_name` | 说明 |
|--------------|------|
| `model_call_count` | 模型调用次数 |
| `model_call_count_status_success` | 模型调用成功次数 |
| `model_call_count_status_failure` | 模型调用失败次数（含网络错误 / 内部异常 / 推理资源过载） |
| `model_call_count_status_failure_percent` | 模型调用失败率 |
| `model_first_token_duration` | 首 token 时延 |
| `model_first_token_duration_p50` | 首 token 时延 p50 |
| `model_first_token_duration_p99` | 首 token 时延 p99 |
| `model_generation_duration_per_token` | 增量 token 时延 |
| `model_generation_duration_per_token_p50` | 增量 token 时延 p50 |
| `model_generation_duration_per_token_p99` | 增量 token 时延 p99 |
| `model_usage_input_tokens` | 输入 token 数量 |
| `model_usage_cached_tokens` | 缓存命中的 token 数 |
| `model_usage_total_tokens` | 总 token 数（输入 + 输出） |
| `model_usage_cached_tokens_percent` | 缓存命中率 |

**约束**：

- `api_key_list` / `group_id` 合并去重后数量上限 **100**（兼容性保留，**实际只查 1 个主键 group_id**），超限返回 `2603 Quota exhausted`
- `index_names` 中任一指标不在枚举范围内返回 `2013 Invalid parameter`
- `end_time - start_time` 必须 ≤ **10 分钟**
- `start_time` 不得早于**当前时间 3 天前**，否则返回 `2013 Invalid parameter`
- `end_time` 必须 ≥ `start_time`

**返回值（Response Body）**：顶层 5 个公共字段 + `data.metrics` 数组。

**`metrics` 数组每项字段**：

| 字段 | 类型 | 说明 |
|------|------|------|
| `collect_time` | `long` | 采集时间，**毫秒级** Unix 时间戳 |
| `metric.dimensions[].name` | `string` | 维度名称，本期固定为 `Model` / `apiKey` |
| `metric.dimensions[].value` | `string` | 维度值，例 `MiniMax-M3` / `sk-api-xxx` |
| `metric.metric_name` | `string` | 指标名称，枚举同入参 `index_names` |
| `metric.namespace` | `string` | 指标命名空间，固定 `bigmodel` |
| `metric.value` | `double` | 指标数值，无数据时可能为 `null` |
| `metric.type` | `string` | 指标的类型，如 `int` / `float` |
| `metric.unit` | `string` | 指标的单位，如 `秒` / `token` / `百分比`，部分指标可能为 `null` |

**响应示例**：

```json
{
  "code": 200,
  "msg": "成功",
  "data": {
    "metrics": [
      {
        "collect_time": 1766109668816,
        "metric": {
          "dimensions": [
            { "name": "Model",  "value": "MiniMax-M3" },
            { "name": "apiKey", "value": "sk-api-xxx" }
          ],
          "metric_name": "model_first_token_duration",
          "namespace": "bigmodel"
        },
        "type": "float",
        "unit": "秒",
        "value": 90
      },
      {
        "collect_time": 1766109668816,
        "metric": {
          "dimensions": [
            { "name": "Model",  "value": "MiniMax-M3" },
            { "name": "apiKey", "value": "sk-api-xxx" }
          ],
          "metric_name": "model_call_count",
          "namespace": "bigmodel"
        },
        "type": "int",
        "unit": null,
        "value": null
      }
    ]
  }
}
```

> 💡 当 `value` 为 `null` 时表示该指标在该采集点无可用数据；客户端应跳过该点而不是当作 0 处理。

### 入参校验规则

| 规则编号 | 校验项 | 校验规则 | 不通过 |
|----------|--------|----------|--------|
| R001 | `api_key_list` | 必填，不能为空数组 | `2013` |
| R002 | `api_key_list` | 数量 ≤ 100 | `2603` |
| R003 | `index_names` | 必填，不能为空数组 | `2013` |
| R004 | `index_names` | 每个指标必须属于指标枚举 | `2013` |
| R005 | `start_time` | 必填，格式 `yyyy-MM-dd HH:MM:SS` | `2013` |
| R006 | `end_time` | 必填，格式 `yyyy-MM-dd HH:MM:SS` | `2013` |
| R007 | 时间顺序 | `end_time` ≥ `start_time` | `2013` |
| R008 | 时间跨度 | `end_time - start_time` ≤ 10 分钟 | `2013` |
| R009 | 时间下界 | `start_time` ≥ 当前时间 - 3 天 | `2013` |
| R010 | 客户维度 | `api_key_list` 与 `group_id` 至少一个非空 | `2013` |
| R011 | 客户维度合并 | `api_key_list ∪ [group_id]` 去重后 ≤ 100 | `2603` |

### 失败指标口径

`model_call_count_status_failure` 统计**模型调用失败**的请求数。失败场景包括但不限于：

1. **网络错误** — 客户端到模型网关之间的链路问题
2. **内部异常** — 模型服务自身异常（超时 / panic / 配置错误）
3. **推理资源过载** — 模型实例 GPU / 显存 / 推理队列饱和

> ⚠️ 仅"业务失败"计入此指标；**参数校验失败、鉴权失败、限流拒绝**不计入此口径，避免与运维层故障定位混淆。

---

## 采集质量要求应答

| 质量维度 | 要求说明 | 目标值 | 需求应答 |
|----------|----------|--------|----------|
| 数据完整性 | 指标数据连续采集，无断点 | ≥99%/天 | 满足 |
| 数据准确性 | 采集数据与实际值误差 | ≤±5% | 满足 |
| 数据及时性 | 数据上报延迟 | ≤60秒 | 满足，按15～60秒的采集频率，可满足数据上报延迟≤60秒 |
| 数据一致性 | 多节点数据格式统一 | 100% | 满足 |

---

## 非功能需求详情

### 安全

- 调用方需通过**身份凭证**鉴权（推荐 Admin Key / Service Token），禁止用业务 `sk-api-xxx` 调用本管理类接口
- **越权防护**：调用方仅能查询自身账号 / 团队下的 API Key 指标，跨账号查询返回 `2502 Permission denied`
- **审计**：每次查询请求落审计日志，包含调用方身份、请求参数、命中 / 未命中、耗时

### 性能

- **典型场景 SLA**：1 API Key × 1 指标 × 10 分钟范围，P99 ≤ **500 ms**
- **最大场景 SLA**：100 API Key × 14 指标 × 10 分钟范围，P99 ≤ **3 s**
- 接口为**只读**，相同参数重复请求幂等

### 可用性

- 单接口可用性目标 **≥ 99.9 %**
- 故障降级：底层时序存储抖动时，允许返回**部分指标 + 部分时间点缺失**，并通过 `msg` 提示"部分数据缺失"

### 兼容性

- 新增指标时，`index_names` 枚举**只增不减**；老客户端忽略未知指标
- 返回结构 `metric.dimensions` 可扩展新维度（如 `region` / `cluster`），老客户端按 name 过滤即可

### 配额与限流

- **单调用方 QPS** 默认 **10**，超限返回 `1009 Rate limit exceeded`
- **单 group_id 并发查询数** ≤ 5

---

## 接口规格

### 通用约定

| 项 | 约定 |
|----|------|
| 协议 | HTTPS |
| Base URL | `https://api.minimaxi.com`（与 MiniMax 开放平台现有接口同根） |
| 资源命名 | `model-metrics` |
| 鉴权 | `Authorization: Bearer <CRED>`，`<CRED>` 为 Admin Key `sk-mmx-admin-xxxxxx` |
| 数据格式 | 请求 / 响应均为 JSON（`Content-Type: application/json`） |
| 时间格式（入参） | `yyyy-MM-dd HH:MM:SS`，分钟粒度，**北京时间 / UTC+8** |
| 时间格式（返回 `collect_time`） | Unix **毫秒级**时间戳 integer |
| HTTP 状态 | 业务错误统一返回 **HTTP 200**，通过 `code != 200` 表示失败 |

### 统一响应结构

顶层 4 个公共字段 + `data` 业务对象嵌套：

| 字段 | 类型 | 说明 |
|------|------|------|
| `code` | `int` | 业务码，`200` 表示成功，非 200 表示业务错误（详见错误码章节） |
| `msg` | `string` | 业务信息描述 |
| `data` | `object` | 业务对象嵌套，本接口为 `{ metrics: [...] }`，见**返回值（Response Body）部分** |
| `request_id` | `string` | 本次请求全局唯一 ID，用于排障定位（建议落响应头与 body） |

**统一成功响应示例**：

```json
{
  "code": 200,
  "msg": "成功",
  "request_id": "C0CDC72E-52D7-5BC8-9396-9276B4FDF6B3",
  "data": {
    "metrics": []
  }
}
```

> 🔑 错误响应时不返回 `data` 字段，只返回 `code` / `msg` / `request_id` 三项。

### 资源模型

```
POST   /v1/model-metrics/query     按 API Key / 指标 / 时间范围查询指标
```

> 本期仅一个写法清晰的查询端点，避免 GET querystring 装不下 100 个 API Key 的列表参数。

### 接口字段表

#### POST `/v1/model-metrics/query` — 查询模型性能指标

**Request Header**：

```http
POST /v1/model-metrics/query HTTP/1.1
Host: api.minimaxi.com
Authorization: Bearer sk-mmx-admin-xxxxxx
Content-Type: application/json
```

**Request Body**：

```json
{
  "api_key_list": [
    "sk-api-xxx",
    "sk-api-yyy"
  ],
  "index_names": [
    "model_call_count",
    "model_call_count_status_failure_percent",
    "model_first_token_duration_p99"
  ],
  "start_time": "2026-06-30 16:00:00",
  "end_time":   "2026-06-30 16:10:00"
}
```

**示例 2：仅用 `group_id` 单客户查询**

```json
{
  "group_id": "2049396317267959896",
  "index_names": [
    "model_call_count",
    "model_usage_total_tokens"
  ],
  "start_time": "2026-06-30 16:00:00",
  "end_time":   "2026-06-30 16:10:00
}
```

**示例 3：`api_key_list` 与 `group_id` 并存（合并去重）**

```json
{
  "api_key_list": ["sk-api-xxx", "sk-api-yyy"],
  "group_id": "2049396317267959896",
  "index_names": ["model_call_count"],
  "start_time": "2026-06-30 16:00:00",
  "end_time":   "2026-06-30 16:10:00"
}
```

**Response 200 — 有数据**：

```json
{
  "code": 200,
  "msg": "成功",
  "request_id": "C0CDC72E-52D7-5BC8-9396-9276B4FDF6B3",
  "data": {
    "metrics": [
      {
        "collect_time": 1766109668816,
        "metric": {
          "dimensions": [
            { "name": "Model",  "value": "MiniMax-M3" },
            { "name": "apiKey", "value": "sk-api-xxx" }
          ],
          "metric_name": "model_call_count",
          "namespace": "bigmodel"
        },
        "type": "int",
        "unit": "次",
        "value": 1248
      },
      {
        "collect_time": 1766109668816,
        "metric": {
          "dimensions": [
            { "name": "Model",  "value": "MiniMax-M3" },
            { "name": "apiKey", "value": "sk-api-xxx" }
          ],
          "metric_name": "model_call_count_status_failure_percent",
          "namespace": "bigmodel"
        },
        "type": "float",
        "unit": "百分比",
        "value": 0.32
      },
      {
        "collect_time": 1766109668816,
        "metric": {
          "dimensions": [
            { "name": "Model",  "value": "MiniMax-M3" },
            { "name": "apiKey", "value": "sk-api-xxx" }
          ],
          "metric_name": "model_first_token_duration_p99",
          "namespace": "bigmodel"
        },
        "type": "float",
        "unit": "秒",
        "value": 1.82
      }
    ]
  }
}
```

**Response 200 — 无数据**（参数合法但时间范围内无指标）：

```json
{
  "code": 200,
  "msg": "成功",
  "request_id": "C0CDC72E-52D7-5BC8-9396-9276B4FDF6B3",
  "data": {
    "metrics": []
  }
}
```

**Response — 参数错误**：

```json
{
  "code": 2013,
  "msg": "Invalid parameter: end_time - start_time exceeds 10 minutes",
  "request_id": "C0CDC72E-52D7-5BC8-9396-9276B4FDF6B3"
}
```

---

## 错误码

错误码遵循 MiniMax 开放平台统一码表。HTTP 永远 200，业务错误通过 `code != 200` 表示。

| code | msg 示例 | 说明 |
|------|----------|------|
| `200` | `成功` | 查询成功 |
| `1004` | `Authentication failed` | 鉴权凭证缺失 / 失效（复用现有码） |
| `1009` | `Rate limit exceeded` | 触发限流（复用现有码） |
| `1013` | `Internal server error` | 服务内部错误兜底（复用现有码） |
| `2013` | `Invalid parameter` | 必填缺失 / 时间格式错 / 时间跨度超限 / 指标枚举非法 |
| `2502` | `Permission denied` | 调用方无权查询指定 API Key 的指标（跨账号越权） |
| `2603` | `Quota exhausted` | `api_key_list` 数量超过单次上限 100 |
| `2604` | `Partial data missing` | 底层时序存储抖动，部分指标 / 时间点缺失（仍返回可用数据） |

**错误响应示例**：

```json
{
  "code": 2502,
  "msg": "Permission denied: caller is not authorized to query apiKey=sk-api-xxx",
  "request_id": "C0CDC72E-52D7-5BC8-9396-9276B4FDF6B3"
}
```

> 💡 错误时**不返回业务对象**（无 `data` 字段），只返回 `code` / `msg` / `request_id`。

---

## 数据展示建议

客户侧运维平台可基于本接口构建以下视图：

1. **API Key 维度调用趋势** — `model_call_count` 时序折线，按 apiKey 分组
2. **模型成功率 / 失败率监控** — `model_call_count_status_failure_percent` 时序折线 + 阈值告警线
3. **首 token 时延 P50 / P99** — 双线对比，定位长尾抖动
4. **增量 token 时延 P50 / P99** — 同上，识别生成阶段瓶颈
5. **Token 用量与缓存效果** — `model_usage_input_tokens` / `model_usage_total_tokens` / `model_usage_cached_tokens_percent` 堆叠面积图
6. **失败场景聚合** — 按 `网络错误 / 内部异常 / 推理资源过载` 三类聚合（依赖二期返回 `failure_reason` 维度）

---

## 需要确认

1. **接口路径与版本前缀**：`/v1/model-metrics/query` 是否需要按命名空间下沉到 `/v1/observability/...`
2. **鉴权模型**：本接口使用 Admin Key 还是单独的 `sk-mmx-observe-xxx` 凭证
3. **`model_usage_total_tokens` 业务口径** — 接口说明截图中描述为"缓存命中数"，本 PRD 按指标名修正为"输入 + 输出总 token 数"，需业务方确认
4. **维度集合**：返回 `metric.dimensions` 是否固定为 `Model` + `apiKey`，是否本期就预留 `region` / `model_version` / `failure_reason`
5. **时间边界**：`start_time` 与 `end_time` 是否**双闭区间**，分钟对齐时是否包含 `end_time` 所在分钟
6. **`type` / `unit` 枚举**：`type` 可选值（`int` / `float` / `double`）、`unit` 可选值（`秒` / `毫秒` / `百分比` / `次` / `token`）是否需要标准化
7. **跨站点差异**：国内 / 海外站点的指标采集链路是否一致，是否需要拆分两个域名
8. ✅ **客户维度字段（2026-08-02 已闭环）**：请求体新增 `group_id` 字段（19 位 snowflake），与 `api_key_list` 二选一或合并去重，受 100 上限约束；详见 §接口说明 表格 / R010-R011 / Request Body 示例 2-3