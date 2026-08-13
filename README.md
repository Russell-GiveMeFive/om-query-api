# hw-om-api

> MiniMax-M3 模型性能指标查询接口（hw-om-api = hardware observability API）。
>
> 规格：见 [`MiniMax-M3-模型性能指标查询接口-PRD.md`](./MiniMax-M3-模型性能指标查询接口-PRD.md)

---

## 现状（v0.1.1 production-ready）

| 模块 | 状态 | 备注 |
|------|------|------|
| Django 项目骨架 | ✅ | `m3_observability/` + `model_metrics/` |
| POST `/v1/model-metrics/query` | ✅ | 唯一端点 |
| 入参校验（R001-R009） | ✅ | `validators.validate_request` |
| 14 个指标枚举 | ✅ | `constants.MetricName` |
| 统一响应结构 + 错误码 | ✅ | `exceptions.BizException` + 8 个 BizCode |
| Admin Key 鉴权中间件 | ✅ | `middleware.AdminKeyAuthMiddleware` |
| QPS + 并发限流 | ✅ | 进程内滑动窗口（多实例需换 Redis） |
| 审计日志中间件 | ✅ | stdout / 后续接 ES |
| 数据源抽象层 | ✅ | `datasources.base.DataSource` + noop / prometheus 双实现 |
| **真实数据源接入** | ✅ | **VictoriaMetrics / Prometheus 已接入**（接 amadeus-open-platform 指标） |
| 14 个指标覆盖 | ✅ 7 + 🟡 3 + ❌ 4 | 详见 [`docs/datasource-prometheus.md`](./docs/datasource-prometheus.md) |
| 单测 | ✅ 19/19 | `python manage.py test model_metrics` |
| 生产加固（DEBUG/ALLOWED_HOSTS/SCRIPT_NAME） | ✅ | v0.1.1 引入；`.env.example` 默认安全值 |
| Docker 镜像（amd64） | ✅ | `txharbor.xaminim.com/minimax-pub/bedrock/hw-om-api:<tag>` |

---

## 目录结构

```
hw-om-api/
├── MiniMax-M3-模型性能指标查询接口-PRD.md   # 产品 PRD
├── README.md
├── requirements.txt
├── .env.example
├── manage.py
├── m3_observability/                # Django project
│   ├── settings.py                  # 配置（含 MODEL_METRICS dict）
│   ├── urls.py                      # /v1/model-metrics/ 路由
│   └── wsgi.py
└── model_metrics/                   # 业务 app
    ├── constants.py                 # 指标枚举 + 业务码 + 硬约束
    ├── exceptions.py                # BizException + 统一响应工厂
    ├── validators.py                # R001-R009 入参校验
    ├── middleware.py                # 鉴权 / 限流 / 审计
    ├── views.py                     # POST /v1/model-metrics/query
    ├── urls.py
    ├── apps.py
    └── datasources/                 # 数据源抽象（待接真数据源）
        ├── base.py                  # DataSource 协议
        ├── noop.py                  # 默认空实现（联调期用）
        └── __init__.py
```

---

## 本地启动

```bash
# 1. 装依赖（Python 3.9+/3.10+ 推荐 3.10，Django 4.2 LTS）
pip install -r requirements.txt

# 2. 拷一份 .env
cp .env.example .env
# 编辑 ADMIN_API_KEYS 填一个 sk-mmx-admin-xxx 测试值

# 3. 跑迁移（虽然没 model 但 sqlite 要建）
python manage.py migrate

# 4. 启服务
#    开发期：runserver 0.0.0.0:8000
#    容器化（gunicorn）：0.0.0.0:8777（对齐 K8s Service tcp-thrift-ttheader-registry-8777）
python manage.py runserver 0.0.0.0:8000
```

### curl 试调

```bash
# 缺鉴权 → 1004
curl -X POST http://127.0.0.1:8000/v1/model-metrics/query  # dev 8000; 容器化/生产为 8777 \
  -H 'Content-Type: application/json' \
  -d '{}'

# 用业务 sk-api-xxx → 1004（PRD §安全）
curl -X POST http://127.0.0.1:8000/v1/model-metrics/query  # dev 8000; 容器化/生产为 8777 \
  -H 'Authorization: Bearer sk-api-fake' \
  -H 'Content-Type: application/json' \
  -d '{}'

# 用 Admin Key + 合法请求 → 200 + 空 metrics
curl -X POST http://127.0.0.1:8000/v1/model-metrics/query  # dev 8000; 容器化/生产为 8777 \
  -H 'Authorization: Bearer sk-mmx-admin-dev-001' \
  -H 'Content-Type: application/json' \
  -d '{
    "api_key_list": ["sk-api-test-001"],
    "index_names": ["model_call_count"],
    "start_time": "2026-08-02 11:00:00",
    "end_time":   "2026-08-02 11:10:00"
  }'

# 时间跨度 > 10 分钟 → 2013
curl -X POST http://127.0.0.1:8000/v1/model-metrics/query  # dev 8000; 容器化/生产为 8777 \
  -H 'Authorization: Bearer sk-mmx-admin-dev-001' \
  -H 'Content-Type: application/json' \
  -d '{
    "api_key_list": ["sk-api-test-001"],
    "index_names": ["model_call_count"],
    "start_time": "2026-08-02 11:00:00",
    "end_time":   "2026-08-02 11:11:00"
  }'

# 指标不在枚举 → 2013
curl -X POST http://127.0.0.1:8000/v1/model-metrics/query  # dev 8000; 容器化/生产为 8777 \
  -H 'Authorization: Bearer sk-mmx-admin-dev-001' \
  -H 'Content-Type: application/json' \
  -d '{
    "api_key_list": ["sk-api-test-001"],
    "index_names": ["model_call_countXXX"],
    "start_time": "2026-08-02 11:00:00",
    "end_time":   "2026-08-02 11:10:00"
  }'

# api_key_list > 100 → 2603
```

---

## 数据源接入（✅ Prometheus 已接入）

后端：`http://vmselect-api-mcp.xaminim.com/select/0/prometheus/api/v1`
接 amadeus-open-platform 服务指标。

切换数据源后端：
1. 在 `model_metrics/datasources/` 下新建 `<name>_backend.py`
2. 继承 `DataSource` 并实现 `fetch_metrics(...)`
3. 用 `@register_backend` 装饰器注册
4. 在 `datasources/__init__.py` 里 import 一行触发注册
5. 把 `.env` 里 `DATASOURCE_BACKEND=<name>` + `DATASOURCE_DSN=...` 切过来

**当前可用后端**：
- `noop` — 占位 / 联调期
- `prometheus` — VictoriaMetrics（已在生产路径上，14 个指标里 ✅7 / 🟡3 / ❌4，详见 [docs/datasource-prometheus.md](./docs/datasource-prometheus.md)）

**响应里如何识别 unavailable 指标**：每条 metric 都有 `value` 字段，**`value=null` + `unavailable.reason` 同时存在**即代表数据源未支持。响应顶层还有 `data.datasource_coverage` 汇总。

---

## 生产部署检查清单

部署到 K8s / 网关前请确认：

- [ ] `DJANGO_DEBUG=0`（默认已是 0）
- [ ] `DJANGO_SECRET_KEY` 已替换为 64 字节随机串（**不要用 `.env.example` 里的占位值**）
- [ ] `DJANGO_ALLOWED_HOSTS` 收敛到 `solution.minimaxi.com`
- [ ] `ADMIN_API_KEYS` 已替换为堡垒机签发的 `sk-mmx-admin-*`（**业务 `sk-api-*` 不能混用**）
- [ ] `DATASOURCE_DSN` 指向允许的 VictoriaMetrics / Prometheus 入口
- [ ] 网关/ingress 已经做了 `/hw-om-api/(.*)` → `/v1/$1` 的 path rewrite（或已通过 `DJANGO_SCRIPT_NAME` 配置生效）
- [ ] `docker push` 已推到 `txharbor.xaminim.com/minimax-pub/bedrock/hw-om-api:<YYYYMMDD-HHMMSS>`

---

## 后续工作

- [ ] OpenAPI/Swagger（建议 `drf-spectacular`）
- [ ] Redis 集中限流（多实例部署必备）
- [ ] 跨账号越权校验（view 层校验 `api_key` 是否属于调用方 admin_key 的 group）
- [ ] 凭据轮换流程自动化（避免业务 `sk-api-*` 与管理 `sk-mmx-admin-*` 互用 / 误泄露）
- [ ] 接入 K8s HPA + Prometheus exporter（中间件已有 `audit` 日志结构）