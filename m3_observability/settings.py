"""
Django settings for m3_observability.

MiniMax-M3 模型性能指标查询接口（hw-om-api）。
"""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(key: str, default: bool = False) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def _env_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    try:
        return int(raw) if raw is not None else default
    except ValueError:
        return default


# --- 安全基线（PRD §安全 + 生产加固）---
# SECRET_KEY 缺失时不直接 raise —— fail-fast 会让 gunicorn worker 全挂，
# K8s 上会让 pod 启动失败、把"运维忘注 Secret"放大成"线上事故"。
# 这里兜底成一个显式标记值，启动期打 WARNING，由部署平台/审计去抓。
_raw_secret = os.getenv("DJANGO_SECRET_KEY", "")
if not _raw_secret:
    import warnings
    SECRET_KEY = "dev-insecure-DO-NOT-USE-IN-PROD"
    warnings.warn(
        "DJANGO_SECRET_KEY is not set; using insecure default. "
        "Production deployment MUST inject DJANGO_SECRET_KEY via env "
        "(K8s Secret / ConfigMap / vault) before exposing traffic.",
        RuntimeWarning,
        stacklevel=2,
    )
else:
    SECRET_KEY = _raw_secret

# 生产默认 DEBUG=False；仅当 env 显式打开才允许 True
DEBUG = _env_bool("DJANGO_DEBUG", False)

# ALLOWED_HOSTS 生产默认收敛到 solution.minimaxi.com；
# 仅 DEBUG 模式下放宽到 *
_default_hosts = "*" if DEBUG else "solution.minimaxi.com,localhost,127.0.0.1"
ALLOWED_HOSTS = [h.strip() for h in os.getenv("DJANGO_ALLOWED_HOSTS", _default_hosts).split(",") if h.strip()]

# --- 开白环境开关（默认 True） ---
# 默认开白：AdminKeyAuthMiddleware 接受任意非空 Bearer token（包括业务 sk-api-*），
# 适用于 MiniMax 内网开白环境 + 部署在目标企业内网的对外实例。
# 严格要求 sk-mmx-admin-* 鉴权时，设 DEBUG_OPEN_ALLOW_ANY_KEY=False。
DEBUG_OPEN_ALLOW_ANY_KEY = _env_bool("DEBUG_OPEN_ALLOW_ANY_KEY", True)

# 反向代理路径前缀 —— 网关会把 /hw-om-api/(.*) 转发过来
# 设置后 DRF/Django 的 reverse() 生成的 URL 会自动加上前缀，
# 也让 admin/404 页面等内部跳转不出错。
SCRIPT_NAME = os.getenv("DJANGO_SCRIPT_NAME", "/hw-om-api")
# Django 4.x 在 django.setup() 里会读 settings.FORCE_SCRIPT_NAME；
# 留 None 让 Django 用 "/" 而不是被 bool 污染。
# 生产想让 reverse() 强制带 SCRIPT_NAME 时，再设 DJANGO_FORCE_SCRIPT_NAME=/hw-om-api
FORCE_SCRIPT_NAME = os.getenv("DJANGO_FORCE_SCRIPT_NAME") or None

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "rest_framework",
    "model_metrics.apps.ModelMetricsConfig",
]

MIDDLEWARE = [
    "django.middleware.common.CommonMiddleware",
    # 自定义中间件（顺序：审计 → 鉴权 → 限流 → 视图）
    "model_metrics.middleware.AuditLogMiddleware",
    "model_metrics.middleware.AdminKeyAuthMiddleware",
    "model_metrics.middleware.RateLimitMiddleware",
]

ROOT_URLCONF = "m3_observability.urls"
WSGI_APPLICATION = "m3_observability.wsgi.application"

# 开发期用 sqlite 占位 —— 真实部署由 MySQL/PostgreSQL 接管
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"  # PRD §通用约定：北京时间 / UTC+8
USE_I18N = True
USE_TZ = True

# 网关层（nginx/ingress）转发的请求默认带 X-Forwarded-Proto=https 与 X-Forwarded-Host，
# 这里告诉 Django 信任这些 header，避免 redirect / CSRF 把 https 当 http。
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# DRF：关闭默认的 browsable API、HTML 渲染，纯 JSON
REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "UNAUTHENTICATED_USER": None,
    "UNAUTHENTICATED_TOKEN": None,
    "EXCEPTION_HANDLER": "model_metrics.exceptions.custom_exception_handler",
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "model_metrics": {"level": "INFO", "propagate": True},
        "model_metrics.audit": {"level": "INFO", "propagate": True},
    },
}

# 模型指标模块配置
MODEL_METRICS = {
    # Admin Key 白名单（用于 §安全 鉴权）
    "ADMIN_API_KEYS": frozenset(
        k.strip() for k in os.getenv("ADMIN_API_KEYS", "").split(",") if k.strip()
    ),
    # QPS / 并发限额
    "QPS_LIMIT_PER_CALLER": _env_int("QPS_LIMIT_PER_CALLER", 10),
    "CONCURRENT_LIMIT_PER_GROUP": _env_int("CONCURRENT_LIMIT_PER_GROUP", 5),
    # 查询哪个模型（只影响底层 PromQL 的 model label，不影响对外指标名）
    # 留空则用 constants.MODEL_FIXED（PRD 本期固定的 MiniMax-M3）
    "MODEL": os.getenv("MODEL_METRICS_MODEL", ""),
    # 数据源（先预留配置入口，详见 model_metrics/datasources/）
    "DATASOURCE_BACKEND": os.getenv("DATASOURCE_BACKEND", "noop"),
    "DATASOURCE_DSN": os.getenv("DATASOURCE_DSN", ""),
    "DATASOURCE_QUERY_TIMEOUT_MS": _env_int("DATASOURCE_QUERY_TIMEOUT_MS", 3000),
    # 审计日志
    "AUDIT_LOG_TARGET": os.getenv("AUDIT_LOG_TARGET", "stdout"),
}