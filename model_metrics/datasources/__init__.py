"""数据源后端集合 —— 新接入一个数据源时，在这里 import 一下注册。

可用后端：
    - noop        ：占位 / 联调期，返空数据
    - prometheus  ：VictoriaMetrics / Thanos 真实数据源（接 amadeus-open-platform 指标）
"""
from .base import DataSource, MetricPoint, get_datasource
from .noop import NoopDataSource  # noqa: F401
from .prometheus_backend import (  # noqa: F401
    PrometheusBackend,
    PROMQL_TEMPLATES,
    UNAVAILABLE_METRICS,
)

__all__ = [
    "DataSource",
    "MetricPoint",
    "get_datasource",
    "NoopDataSource",
    "PrometheusBackend",
    "PROMQL_TEMPLATES",
    "UNAVAILABLE_METRICS",
]