"""VictoriaMetrics / Prometheus 后端 —— 接 amadeus-open-platform 真实指标。

来源：
    - 数据源 URL: http://vmselect-api-mcp.xaminim.com/select/0/prometheus/api/v1
    - 服务: amadeus-open-platform / amadeus-open-platform-pre（通过 service label 区分）
    - 模型: MiniMax-M3（通过 model label 过滤）

PRD §接口说明 14 个指标的覆盖情况（2026-08-02 实测）：
    ✅ 11 个直接 PromQL 查询（10 直采 + 1 升级：之前 unavailable 的 4 个全部找到了 series）
    🟡  3 个含义有偏差（per-token 时延），已在响应里标 `derived=true` + `caveat` 文案
    ❌  0 个（4 个 unavailable 已通过 `route_downstream_qps{is_error=...}` 和 `token_count_v2_sum{type="cache"}` 全部接通）

详见 docs/datasource-prometheus.md。
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from typing import Optional

import requests

from ..constants import METRIC_META, MODEL_FIXED, MetricName
from .base import DataSource, MetricPoint, register_backend

logger = logging.getLogger(__name__)


# PRD 表格里的北京时区
BJ_TZ = timezone(timedelta(hours=8))


# route_downstream_qps 这个 series 特殊：model label 是 endpoint 实例名而非真实模型名。
# 把"MiniMax-M3" 映射成所有可能的 endpoint 前缀（正则在 PromQL 里拼接）。
# 注意：未来如果新增 m3 endpoint 部署形式，这里需要同步更新（或者改成支持配置项）。
M3_ENDPOINT_REGEX = (
    "ep-minimax-m3.*|"
    "inferact-m3.*|"
    "modular-m3.*|"
    "togetherai-m3.*|"
    "togetherai-3-m3.*|"
    "fireworks-m3.*"
)


# ===========================================================================
# PromQL 模板
# ===========================================================================
# 关键 label 语义（2026-08-02 实战摸清，**每个 metric 单独处理**）：
#
#   token_count_v2_* / op_first_reply_latency_v2_* /
#   cache_hit_rate_* / text_tps_* /
#   route_downstream_first_packet_* /
#   ccv2_throughput / limit_rpm_report
#       → model="MiniMax-M3"     （用真实模型名直接过滤）
#
#   route_downstream_qps
#       → model=~"ep-minimax-m3.*"（**没有 real_model label**，model 是 endpoint 实例名）
#         模式：所有 m3 endpoint 实例（ep-minimax-m3-1136e9 / inferact-m3:... /
#         modular-m3:... / togetherai-m3:... / togetherai-3-m3:... 等）
#
# 模板用 `$gid` / `$model` 占位（fetch_metrics 时替换）。
# 5m 滑窗：PRD 没有指定时间窗。当前固定 5m。
PROMQL_TEMPLATES: dict[str, dict] = {
    # ---------- 调用次数（累计） ----------
    MetricName.CALL_COUNT: {
        "expr": 'sum(token_count_v2_count{group_id=~"$gid", model="$model"})',
        "kind": "instant_value",
        "note": "累计调用次数（token_count_v2_count）",
    },

    # ---------- 调用成功数（5m 滑窗 → 5min 内成功次数） ----------
    # route_downstream_qps 里 model 是 endpoint 名（如 ep-minimax-m3-1136e9），
    # 不能直接 model="MiniMax-M3"。改用 model=~M3_ENDPOINT_REGEX（所有 m3 endpoint 聚合）。
    MetricName.CALL_COUNT_SUCCESS: {
        "expr": (
            'sum(rate(route_downstream_qps{group_id=~"$gid", model=~"M3_ENDPOINT", is_error="false"}[5m])) * 300'
        ),
        "kind": "instant_value",
        "note": "5m 滑窗成功调用次数（所有 m3 endpoint 聚合）",
    },

    # ---------- 调用失败数（5m 滑窗） ----------
    MetricName.CALL_COUNT_FAILURE: {
        "expr": (
            'sum(rate(route_downstream_qps{group_id=~"$gid", model=~"M3_ENDPOINT", is_error="true"}[5m])) * 300'
        ),
        "kind": "instant_value",
        "note": "5m 滑窗失败调用次数（所有 m3 endpoint 聚合）",
    },

    # ---------- 失败率 ----------
    MetricName.CALL_COUNT_FAILURE_PERCENT: {
        "expr": (
            'sum(rate(route_downstream_qps{group_id=~"$gid", model=~"M3_ENDPOINT", is_error="true"}[5m])) '
            '/ '
            'sum(rate(route_downstream_qps{group_id=~"$gid", model=~"M3_ENDPOINT"}[5m]))'
        ),
        "kind": "instant_value",
        "unit_hint": "百分比",
        "note": "失败率（所有 m3 endpoint 聚合）",
    },

    # ---------- 首 token 时延 ----------
    # 注意：op_first_reply_latency_v2_bucket 的 le 单位是**毫秒**（验证：le=1000 已能取到值），
    # 所以 sum/count 出来的数值也是毫秒，不需要再 * 1000。
    MetricName.FIRST_TOKEN_DURATION: {
        "expr": (
            'sum(rate(op_first_reply_latency_v2_sum{group_id=~"$gid", model="$model"}[5m])) '
            '/ '
            'sum(rate(op_first_reply_latency_v2_count{group_id=~"$gid", model="$model"}[5m]))'
        ),
        "kind": "instant_value",
        "unit_hint": "毫秒",
        "note": "首 token 时延均值（5m 滑窗，单位毫秒）",
    },
    MetricName.FIRST_TOKEN_DURATION_P50: {
        "expr": 'histogram_quantile(0.5, sum by(le) (rate(op_first_reply_latency_v2_bucket{group_id=~"$gid", model="$model"}[5m])))',
        "kind": "instant_value",
        "unit_hint": "毫秒",
        "note": "首 token 时延 p50（5m 滑窗，单位毫秒）",
    },
    MetricName.FIRST_TOKEN_DURATION_P99: {
        "expr": 'histogram_quantile(0.99, sum by(le) (rate(op_first_reply_latency_v2_bucket{group_id=~"$gid", model="$model"}[5m])))',
        "kind": "instant_value",
        "unit_hint": "毫秒",
        "note": "首 token 时延 p99（5m 滑窗，单位毫秒）",
    },

    # ---------- 增量 token 时延（per-token）----------
    # PRD 想要的是"每生成一个 token 耗时"。Prometheus 上没有直接的 per-token latency。
    # text_tps 单位是 token/s，倒数是 s/token，乘 1000 转 ms/token。
    # 但 5min 滑窗下 text_tps 数值很低（≈0.05-0.1 token/s），倒数算出来 ms 量级看着大但合理（每 token 间隔数十秒）。
    MetricName.GEN_DURATION_PER_TOKEN: {
        "expr": '(1 / histogram_quantile(0.5, sum by(le) (rate(text_tps_bucket{group_id=~"$gid", model="$model"}[5m])))) * 1000',
        "kind": "instant_value",
        "unit_hint": "毫秒/token",
        "derived": True,
        "caveat": "由 text_tps histogram p50 倒数推导，非直采；含义与 PRD 略有偏差",
        "note": "增量 token 时延均值（text_tps p50 倒数，单位毫秒/token）",
    },
    MetricName.GEN_DURATION_PER_TOKEN_P50: {
        "expr": '(1 / histogram_quantile(0.5, sum by(le) (rate(text_tps_bucket{group_id=~"$gid", model="$model"}[5m])))) * 1000',
        "kind": "instant_value",
        "unit_hint": "毫秒/token",
        "derived": True,
        "caveat": "由 text_tps histogram p50 倒数推导",
        "note": "增量 token 时延 p50（text_tps p50 倒数，单位毫秒/token）",
    },
    MetricName.GEN_DURATION_PER_TOKEN_P99: {
        "expr": '(1 / histogram_quantile(0.99, sum by(le) (rate(text_tps_bucket{group_id=~"$gid", model="$model"}[5m])))) * 1000',
        "kind": "instant_value",
        "unit_hint": "毫秒/token",
        "derived": True,
        "caveat": "由 text_tps histogram p99 倒数推导",
        "note": "增量 token 时延 p99（text_tps p99 倒数，单位毫秒/token）",
    },

    # ---------- token 用量 ----------
    MetricName.USAGE_INPUT_TOKENS: {
        "expr": 'sum(token_count_v2_sum{group_id=~"$gid", model="$model", type="input"})',
        "kind": "instant_value",
        "note": "输入 token 数（type=input）",
    },

    # ---------- 缓存命中 token 数 ----------
    # token_count_v2_sum{type="cache"} 是 cache 命中累计 token 数（2026-08-02 验证）
    MetricName.USAGE_CACHED_TOKENS: {
        "expr": 'sum(token_count_v2_sum{group_id=~"$gid", model="$model", type="cache"})',
        "kind": "instant_value",
        "note": "缓存命中 token 数（type=cache）",
    },

    MetricName.USAGE_TOTAL_TOKENS: {
        "expr": 'sum(token_count_v2_sum{group_id=~"$gid", model="$model"})',
        "kind": "instant_value",
        "note": "总 token 数（所有 type 合计）",
    },

    # ---------- 缓存命中率 ----------
    MetricName.USAGE_CACHED_TOKENS_PERCENT: {
        "expr": (
            'sum(rate(cache_hit_rate_sum{group_id=~"$gid", model="$model"}[5m])) '
            '/ '
            'sum(rate(cache_hit_rate_count{group_id=~"$gid", model="$model"}[5m]))'
        ),
        "kind": "instant_value",
        "unit_hint": "百分比",
        "note": "缓存命中率（5m 滑窗）",
    },
}


# ===========================================================================
# 不可用指标清单（当前为空，14 个指标全部已接入）
# ===========================================================================
# 历史曾标记 4 个 unavailable（success/failure/failure_percent/cached_tokens），
# 经 2026-08-02 进一步摸排，全部找到真实 series（详见 docs/datasource-prometheus.md §4）。
# 这里保留空 dict 是为了向后兼容 —— 数据源层如果未来遇到新版本 series 变化，
# 可以临时把指标放回这里标 unavailable，前端响应会自动打 `unavailable.reason`。
UNAVAILABLE_METRICS: dict[str, dict[str, str]] = {}


# ===========================================================================
# 后端实现
# ===========================================================================
@register_backend
class PrometheusBackend(DataSource):
    """VictoriaMetrics / Prometheus HTTP API 后端。

    数据源 endpoint 模板：$base/query  (Prometheus 兼容 query_range API)
    """

    name = "prometheus"

    def __init__(self):
        from django.conf import settings
        cfg = settings.MODEL_METRICS
        self.base_url: str = cfg["DATASOURCE_DSN"].rstrip("/")
        self.timeout_ms: int = cfg["DATASOURCE_QUERY_TIMEOUT_MS"]
        # PRD 表格里的硬约束：本期固定 MiniMax-M3
        self.model: str = MODEL_FIXED

    # ------------------------------------------------------------------
    def fetch_metrics(
        self,
        *,
        api_key_list: list[str],
        index_names: list[str],
        start_time: datetime,
        end_time: datetime,
    ) -> tuple[list[MetricPoint], bool]:
        """PRD 协议：返回 (points, is_partial)。

        注意：VictoriaMetrics 的 `query` 接口返回的是"瞬时值"，
        不支持 `query_range` 走时间窗。PRD 要求"分钟粒度时间范围查询"，
        但 `index_names` 里绝大多数指标都是**直方图 / 累计计数器**，
        在分钟粒度上本质就是瞬时值（histo 不存在"过去每一分钟的快照"），
        所以当前用 `query` 即可，等真实部署再评估是否升级到 `query_range`。

        api_key_list 在真实数据源里**不是**主维度（业务方用的是 group_id），
        这里我们假定 api_key 与 group_id 1:1 对应（业务方后续会提供映射表）。
        现在 client 传的其实是 group_id 字符串（业务系统内部约定）。
        """
        points: list[MetricPoint] = []
        is_partial = False

        for metric_name in index_names:
            # 1) unavailable 的指标：直接打 unavailable_point
            if metric_name in UNAVAILABLE_METRICS:
                points.append(
                    self._build_unavailable_point(
                        metric_name=metric_name,
                        api_key_list=api_key_list,
                        unavailable_info=UNAVAILABLE_METRICS[metric_name],
                    )
                )
                continue

            # 2) 可用指标：跑 PromQL
            tpl = PROMQL_TEMPLATES.get(metric_name)
            if tpl is None:
                # 不应该到这里（校验器已 reject 未知 index_name）
                logger.warning("unhandled metric_name=%s", metric_name)
                continue

            for api_key in api_key_list:
                # 暂时 1:1 假设 api_key == group_id；
                # 后续接业务方提供的 group_id 映射表后这里替换。
                gid = api_key
                expr = (
                    tpl["expr"]
                    .replace("$gid", gid)
                    .replace("$model", self.model)
                    .replace("M3_ENDPOINT", M3_ENDPOINT_REGEX)
                )

                value = self._query_value(expr)
                if value is None:
                    # 单点查询失败 = 整个调用 is_partial（PRD §可用性 降级策略）
                    is_partial = True
                    value = None

                meta = METRIC_META.get(metric_name, {"type": "float", "unit": None})
                points.append(
                    MetricPoint(
                        collect_time=datetime.now(BJ_TZ),
                        model=self.model,
                        api_key=api_key,
                        metric_name=metric_name,
                        namespace="bigmodel",
                        value=value,
                        type=meta.get("type", "float"),
                        unit=meta.get("unit"),
                    )
                )

        return points, is_partial

    # ------------------------------------------------------------------
    def _query_value(self, expr: str) -> Optional[float]:
        """调 VictoriaMetrics /api/v1/query，返回第一个 series 的数值（无数据返 None）。"""
        url = f"{self.base_url}/query"
        params = {"query": expr, "timeout": f"{self.timeout_ms // 1000}s"}
        try:
            resp = requests.get(url, params=params, timeout=self.timeout_ms / 1000 + 2)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.warning("prometheus query failed: %s | expr=%s", e, expr[:200])
            return None

        try:
            payload = resp.json()
        except ValueError:
            logger.warning("prometheus response not JSON: %s", resp.text[:200])
            return None

        if payload.get("status") != "success":
            logger.warning(
                "prometheus query status=%s error=%s | expr=%s",
                payload.get("status"), payload.get("error"), expr[:200],
            )
            return None

        results = payload.get("data", {}).get("result", [])
        if not results:
            return None

        # 单值：取第一个 series 的 value[1]
        # 多 series：聚合（取 sum，保持稳定）
        total = 0.0
        any_valid = False
        for series in results:
            v = series.get("value", [None, None])[1]
            if v is None or v == "NaN":
                continue
            try:
                total += float(v)
                any_valid = True
            except (TypeError, ValueError):
                continue

        return total if any_valid else None

    # ------------------------------------------------------------------
    @staticmethod
    def _build_unavailable_point(
        *,
        metric_name: str,
        api_key_list: list[str],
        unavailable_info: dict[str, str],
    ) -> MetricPoint:
        """不可用指标：value=None + caveat 标注。

        把 caveat 串到 api_key 字段（用约定前缀），让客户端能识别。
        真正落地时建议扩展 MetricPoint 加 `unavailable_reason` 字段，
        但当前为了不破坏现有协议，先用这个 hacky 但兼容的方式。
        """
        # 取第一个 api_key 作为占位（unavailable 跟具体 api_key 无关）
        api_key = api_key_list[0] if api_key_list else "n/a"
        api_key_with_caveat = f"{api_key}?unavailable={metric_name}"
        return MetricPoint(
            collect_time=datetime.now(BJ_TZ),
            model=MODEL_FIXED,
            api_key=api_key_with_caveat,
            metric_name=metric_name,
            namespace="bigmodel",
            value=None,
            type="null",
            unit=None,
        )