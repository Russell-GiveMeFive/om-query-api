# API 调用示例（v0.1 骨架）

> 配套 `../README.md`。
> 服务启起来后，5 个场景的请求/响应样例。

---

## 场景 1: Happy Path 🟢

### Request

```http
POST /v1/model-metrics/query HTTP/1.1
Host: 127.0.0.1:8777
Authorization: Bearer sk-mmx-admin-dev-001
Content-Type: application/json
```

```json
{
  "api_key_list": ["sk-api-test-001", "sk-api-test-002"],
  "index_names": [
    "model_call_count",
    "model_call_count_status_failure_percent",
    "model_first_token_duration_p99",
    "model_usage_total_tokens"
  ],
  "start_time": "2026-08-02 11:00:00",
  "end_time":   "2026-08-02 11:10:00"
}
```

### Response (`HTTP 200`, 101 bytes)

```json
{
    "code": 200,
    "msg": "成功",
    "request_id": "249442a2-f1f3-4281-8999-8f0661e4ed71",
    "data": {
        "metrics": []
    }
}
```

> `metrics: []` 是因为数据源接的是 `noop`，真实数据源接入后这里会有内容。

---

## 场景 2: 缺鉴权 → `1004` 🔴

### Request

```http
POST /v1/model-metrics/query HTTP/1.1
Host: 127.0.0.1:8777
Content-Type: application/json
```

```json
{}
```

### Response

```json
{
    "code": 1004,
    "msg": "missing Authorization header",
    "request_id": "n/a"
}
```

---

## 场景 3: 业务 sk-api 调管理类接口 → `1004` 🔴

### Request

```http
POST /v1/model-metrics/query HTTP/1.1
Host: 127.0.0.1:8777
Authorization: Bearer sk-api-fake-001
Content-Type: application/json
```

```json
{
  "api_key_list": ["sk-api-test-001"],
  "index_names": ["model_call_count"],
  "start_time": "2026-08-02 11:00:00",
  "end_time":   "2026-08-02 11:10:00"
}
```

### Response

```json
{
    "code": 1004,
    "msg": "business sk-api-* is not allowed to call observability endpoints",
    "request_id": "n/a"
}
```

> 验证了 PRD §安全 硬约束：**业务 sk-api-xxx 不能调本管理类接口**，即便参数全对。

---

## 场景 4: 多重校验失败 → `2013`（fail-fast on R001）🔴

### Request

```http
POST /v1/model-metrics/query HTTP/1.1
Host: 127.0.0.1:8777
Authorization: Bearer sk-mmx-admin-dev-001
Content-Type: application/json
```

```json
{
  "api_key_list": [],
  "index_names": ["model_call_countXXX", "model_call_count"],
  "start_time": "2026-08-02 11:00:00",
  "end_time":   "2026-08-02 12:30:00"
}
```

### Response

```json
{
    "code": 2013,
    "msg": "api_key_list must be a non-empty list",
    "request_id": "b26d3def-f39e-46b5-921f-196d21e1b281"
}
```

> 这个请求里同时有 3 处违规：`api_key_list` 空、`index_names` 包含未知指标、时间跨度 90 分钟。
> 校验器按 R001 → R009 顺序 fail-fast，第一个挂的就 raise，**不会把全部错误都堆在响应里**。

---

## 场景 5: API Key 数量超限 → `2603` 🟡

### Request

```http
POST /v1/model-metrics/query HTTP/1.1
Host: 127.0.0.1:8777
Authorization: Bearer sk-mmx-admin-dev-001
Content-Type: application/json
```

```json
{
  "api_key_list": ["sk-api-000", "sk-api-001", "...", "sk-api-100"],
  "index_names": ["model_call_count"],
  "start_time": "2026-08-02 11:00:00",
  "end_time":   "2026-08-02 11:10:00"
}
```

（实际请求体里 `api_key_list` 包含 101 个 key：`sk-api-000` 到 `sk-api-100`）

### Response

```json
{
    "code": 2603,
    "msg": "api_key_list size 101 exceeds limit 100",
    "request_id": "3007d7f2-562c-475d-951f-f3066f07871e"
}
```
