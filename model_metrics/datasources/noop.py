"""默认 noop 数据源 —— 不接真实库时，返回空数据用于联调。"""
from __future__ import annotations

from datetime import datetime

from .base import DataSource, MetricPoint, register_backend


@register_backend
class NoopDataSource(DataSource):
    """默认实现：永远返回空 + is_partial=False。

    当 settings.MODEL_METRICS['DATASOURCE_BACKEND']='noop' 时启用。
    用于前后端联调、或数据源尚未接入时跑通整个调用链路。
    """

    name = "noop"

    def fetch_metrics(
        self,
        *,
        api_key_list: list[str],
        index_names: list[str],
        start_time: datetime,
        end_time: datetime,
    ) -> tuple[list[MetricPoint], bool]:
        # TODO: 等数据源接入后，这里换成真查询。
        # 当前联调阶段返空，方便客户端验证 response 结构 / 错误码路径。
        return [], False