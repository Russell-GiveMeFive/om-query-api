# hw-om-api Dockerfile
# Multi-stage build: builder 安装依赖 → runtime 只拷贝 site-packages
# 镜像: hw-om-api:0.1.0 (Python 3.11 slim, Django 4.2 LTS, gunicorn)

# ============================================================
# Stage 1: builder —— 装依赖（含 C 编译工具，编译期产生 .o 文件）
# ============================================================
FROM python:3.11-slim AS builder

# ARG 编译期可变（CI/CD 镜像构建时 --build-arg 注入）
ARG PYPI_INDEX=https://pypi.org/simple

# 1. 系统依赖：gcc / libpq-dev 是部分 Python 包（psycopg2-binary 不需要，但保险起见留）
#    用 --no-install-recommends 控体积
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
        libpq-dev \
        curl \
    && rm -rf /var/lib/apt/lists/*

# 2. 装依赖到独立目录（不污染系统 Python）
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir \
        --index-url "${PYPI_INDEX}" \
        --prefix=/install \
        -r requirements.txt \
        gunicorn==21.2.0

# ============================================================
# Stage 2: runtime —— 最小镜像，只拷贝编译好的 site-packages
# ============================================================
FROM python:3.11-slim AS runtime

# 标准实践：用非 root 用户跑 web 进程
RUN groupadd --gid 1000 hwom && \
    useradd --uid 1000 --gid hwom --create-home --shell /bin/bash hwom

# 装运行时最小依赖（curl 用于 HEALTHCHECK）
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
        libpq5 \
    && rm -rf /var/lib/apt/lists/*

# 拷贝编译好的 site-packages
COPY --from=builder /install /usr/local

# 应用代码
WORKDIR /app
COPY --chown=hwom:hwom . /app

# 数据库 / 静态文件目录
RUN mkdir -p /app/logs && chown -R hwom:hwom /app

# 切到非 root
USER hwom

# 端口（对齐 K8s Service "tcp-thrift-ttheader-registry-8777:8777"）
# 8777 = Thrift service mesh 标准端口，platform Ingress 默认转这个端口
EXPOSE 8777

# 健康检查（每 30s 探一次 /v1/model-metrics/query 应返回 1004/200/2013 任一）
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS -X POST http://127.0.0.1:8777/v1/model-metrics/query \
        -H "Content-Type: application/json" \
        -d '{"index_names":["model_call_count"],"start_time":"2099-01-01 00:00:00","end_time":"2099-01-01 00:00:10"}' \
        | grep -q '"code"' || exit 1

# 启动 gunicorn
# - 2 worker × 4 threads = 8 并发，足以覆盖典型 M3 观测查询负载
# - 60s timeout 对应 PRD §性能 SLA "P99 ≤ 3s" 留 20 倍缓冲
# - access/error log 走 stdout（容器编排平台统一收）
# - --graceful-timeout 给 Prometheus 慢查询 30s 优雅关闭
CMD ["gunicorn", \
     "m3_observability.wsgi:application", \
     "--bind", "0.0.0.0:8777", \
     "--workers", "2", \
     "--threads", "4", \
     "--timeout", "60", \
     "--graceful-timeout", "30", \
     "--keep-alive", "5", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "--log-level", "info", \
     "--max-requests", "1000", \
     "--max-requests-jitter", "100"]
