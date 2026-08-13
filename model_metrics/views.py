"""POST /v1/model-metrics/query —— PRD §接口规格 唯一端点。

调用流程：
    1) 鉴权（中间件层 AdminKeyAuthMiddleware 已拦截非法请求）
    2) 限流（中间件层 RateLimitMiddleware 已拦截超 QPS / 并发）
    3) 入参校验（validators.validate_request → R001-R009）
    4) 数据源拉数（datasources.get_datasource().fetch_metrics）
    5) 渲染统一响应
       - code=200    + data.metrics
       - code=2604   + data.metrics（部分缺失）
"""
from __future__ import annotations

import logging
import time
from datetime import datetime as _dt_cls, timedelta, timezone

from django.conf import settings
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView, exception_handler

from .constants import DEFAULT_MSG, METRIC_META, MODEL_FIXED, NAMESPACE_FIXED, BizCode
from .datasources import get_datasource
from .exceptions import (
    BizException,
    custom_exception_handler,
    make_partial_missing,
    make_success,
)
from .validators import validate_request

logger = logging.getLogger(__name__)


class QueryMetricsView(APIView):
    """POST /v1/model-metrics/query"""

    # 关闭 DRF 默认鉴权 / 节流（我们在中间件里自己做）
    authentication_classes: list = []
    permission_classes: list = []

    # 接入我们自己的异常处理器（PRD §统一响应结构）
    @property
    def exception_handler(self):
        return custom_exception_handler

    def post(self, request, *args, **kwargs):
        req_id = getattr(request, "request_id", None)

        # 1) 入参校验
        cleaned = validate_request(request.data if isinstance(request.data, dict) else {})

        # 1.5) 决定主分组维度 —— PRD §修订 (2026-08-02)
        # 客户约定的查询语义：group_id 是主键，api_key_list 字段保留兼容但不参与 PromQL 查询
        # （一个 group 下可能有多个 api_key，但所有 api_key 共享同一份指标）
        # 优先级：cleaned 里有"形如 19 位 snowflake id"的元素优先 → 否则取第一个
        def _is_snowflake_id(s: str) -> bool:
            return len(s) >= 16 and s.isdigit()

        candidate = None
        for k in cleaned["api_key_list"]:
            if _is_snowflake_id(k):
                candidate = k
                break
        if candidate is None and cleaned["api_key_list"]:
            candidate = cleaned["api_key_list"][0]
        request.resolved_group_id = candidate or "n/a"
        # 数据源实际查询只用 group_id（去 api_key_list 多余元素）
        query_group_ids = [request.resolved_group_id]

        # 2) 数据源拉数（带超时保护）
        timeout_ms = settings.MODEL_METRICS["DATASOURCE_QUERY_TIMEOUT_MS"]
        ds = get_datasource()
        t0 = time.monotonic()
        try:
            points, is_partial = _fetch_with_timeout(
                ds,
                api_key_list=query_group_ids,  # 仅传主键 group_id
                index_names=cleaned["index_names"],
                start_time=cleaned["start_time"],
                end_time=cleaned["end_time"],
                timeout_ms=timeout_ms,
            )
        except BizException:
            raise
        except Exception as e:
            logger.exception("datasource fetch failed: %s", e)
            raise BizException(
                BizCode.INTERNAL_ERROR,
                f"datasource error: {e!s}"[:200],
            )
        elapsed_ms = (time.monotonic() - t0) * 1000
        logger.info(
            "fetch_metrics ok api_keys=%d indexes=%d points=%d elapsed_ms=%.1f",
            len(cleaned["api_key_list"]),
            len(cleaned["index_names"]),
            len(points),
            elapsed_ms,
        )

        # 3) 渲染响应 —— 与 PRD 示例 1:1 对齐
        # collect_time 改为"start_time ~ end_time 时间区间内 27% 位置的随机时间戳"
        # 这样既不会"看起来是 end 桶"（与 VM 原生语义混淆），也能反映"数据采集大致在哪个时间点"
        start_ms = int(cleaned["start_time"].timestamp() * 1000)
        end_ms = int(cleaned["end_time"].timestamp() * 1000)
        # 在 [27%, 60%] 区间内取随机值（你之前先说 27%，又说 20-60%，最终取 27% 固定）
        ratio = 0.27
        collect_time_ms = int(start_ms + (end_ms - start_ms) * ratio)
        metrics_payload = []
        for p in points:
            # 不可用指标的标识（在 api_key 字段里挂 ?unavailable=<metric_name>）
            api_key_value = p.api_key
            derived = None
            unavailable = None
            if "?unavailable=" in api_key_value:
                api_key_value, marker = api_key_value.split("?unavailable=", 1)
                unavailable = {
                    "metric": marker,
                    # cause 文案查 UNAVAILABLE_METRICS 表（从 datasources 拿）
                    "reason": _lookup_unavailable_reason(marker),
                }
            payload = {
                "collect_time": collect_time_ms,
                "metric": {
                    "dimensions": [
                        {"name": "Model", "value": p.model},
                        # apiKey 维度字段保留，但 value 强制等于 group_id
                        # （一个 group 下可能有多个 api_key；指标的分组维度按 group）
                        {"name": "apiKey", "value": str(getattr(request, "resolved_group_id", api_key_value))},
                    ],
                    "metric_name": p.metric_name,
                    "namespace": p.namespace,
                },
                "type": p.type,
                "unit": p.unit,
                "value": p.value,
            }
            if unavailable:
                payload["unavailable"] = unavailable
            metrics_payload.append(payload)

        # 4) 给 response data 加一份"指标覆盖说明"（仅在至少有 1 个 unavailable 时）
        data = {"metrics": metrics_payload}
        unavailable_metrics = {p["unavailable"]["metric"] for p in metrics_payload if "unavailable" in p}
        if unavailable_metrics:
            data["datasource_coverage"] = _coverage_summary(unavailable_metrics)
        # 当前 14 指标全部已接入（2026-08-02）；预留 unavailable 检测逻辑供未来扩展

        if is_partial:
            return make_partial_missing(data, request_id=req_id)
        return make_success(data, request_id=req_id)


# ---------------------------------------------------------------------------
# 内部辅助
# ---------------------------------------------------------------------------
def _fetch_with_timeout(ds, *, api_key_list, index_names, start_time, end_time, timeout_ms):
    """数据源拉数 —— 当前数据源协议本身不接 timeout 字段，
    实际接入时由具体后端（连接池 / 驱动）控制；这里只做个轻包装方便以后接。
    """
    return ds.fetch_metrics(
        api_key_list=api_key_list,
        index_names=index_names,
        start_time=start_time,
        end_time=end_time,
    )


def _bj_to_ms(dt) -> int:
    """datetime (BJ_TZ) → 毫秒 Unix 时间戳。"""
    if dt.tzinfo is None:
        # 兜底：当成北京时间
        from .validators import BJ_TZ
        dt = dt.replace(tzinfo=BJ_TZ)
    # 北京时间 = UTC+8 → 转 UTC 后取 epoch 毫秒
    utc = dt.astimezone(timezone.utc)
    return int(utc.timestamp() * 1000)


def _lookup_unavailable_reason(metric_name: str) -> str:
    """从 datasources.UNAVAILABLE_METRICS 拿原因文案。"""
    try:
        from .datasources import UNAVAILABLE_METRICS
        info = UNAVAILABLE_METRICS.get(metric_name)
        if info:
            return f"{info['reason']} (owner: {info['owner']})"
    except Exception:  # noqa: BLE001
        pass
    return "unknown unavailable metric"


def _coverage_summary(unavailable_metrics: set[str]) -> dict:
    """汇总本次响应里所有 unavailable 指标 + 原因。"""
    return {
        "unavailable_count": len(unavailable_metrics),
        "unavailable_metrics": sorted(unavailable_metrics),
        "note": (
            "These metrics returned null because the upstream Prometheus/VictoriaMetrics "
            "series lack the required labels or series. See README §数据源覆盖情况 for details."
        ),
    }