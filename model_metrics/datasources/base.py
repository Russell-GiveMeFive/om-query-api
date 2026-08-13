"""数据源抽象层。

业务侧只需要关心 DataSource 协议 —— 真接入 MySQL/ClickHouse/自研时序库时，
只要实现 fetch_metrics() 这一种方法即可。

数据源后端由 settings.MODEL_METRICS['DATASOURCE_BACKEND'] 决定；
当前实现：noop（返回空数据，便于前后端联调）；
接入真实数据源时，新增一个 .py + 在 __init__.py 里注册。
"""
from __future__ import annotations

import abc
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from django.conf import settings


@dataclass(frozen=True)
class MetricPoint:
    """时序数据点 —— 与 PRD 响应里 metric 项 1:1 对应。"""

    collect_time: datetime                # 北京时间
    model: str                            # 固定 MiniMax-M3
    api_key: str                          # 业务 sk-api-xxx
    metric_name: str                      # 枚举值
    namespace: str                        # 固定 bigmodel
    value: float | int | None             # 允许 null
    type: str                             # "int" / "float"
    unit: str | None                      # "次" / "秒" / "百分比" / "token" / None


class DataSource(abc.ABC):
    """数据源抽象协议。"""

    name: str = "abstract"

    @abc.abstractmethod
    def fetch_metrics(
        self,
        *,
        api_key_list: list[str],
        index_names: list[str],
        start_time: datetime,
        end_time: datetime,
    ) -> tuple[list[MetricPoint], bool]:
        """拉取指标。

        Returns:
            (points, is_partial):
              - points: 时序数据点（可能为空）
              - is_partial: True 表示底层抖动、返回了部分数据（→ 顶层 code=2604）
        """
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 工厂：根据 settings 选后端
# ---------------------------------------------------------------------------
_BACKEND_REGISTRY: dict[str, type[DataSource]] = {}


def register_backend(cls: type[DataSource]) -> type[DataSource]:
    """类装饰器 —— 把数据源实现注册到 _BACKEND_REGISTRY。"""
    _BACKEND_REGISTRY[cls.name] = cls
    return cls


def get_datasource() -> DataSource:
    """根据 settings 选后端（单例懒加载）。"""
    backend_name = settings.MODEL_METRICS["DATASOURCE_BACKEND"]
    if backend_name not in _BACKEND_REGISTRY:
        raise RuntimeError(
            f"unknown DATASOURCE_BACKEND={backend_name!r}; "
            f"available: {list(_BACKEND_REGISTRY)}"
        )
    global _instance
    try:
        inst = _instance
    except NameError:
        inst = None
    if inst is None or inst.name != backend_name:
        cls = _BACKEND_REGISTRY[backend_name]
        inst = cls()
        globals()["_instance"] = inst
    return inst