"""VictoriaMetrics / Prometheus 后端 —— 接 amadeus-open-platform 真实指标。

来源：
    - 数据源 URL: http://vmselect-api-mcp.xaminim.com/select/0/prometheus/api/v1
    - 服务: amadeus-open-platform / amadeus-open-platform-pre（通过 service label 区分）
    - 模型: 默认 MiniMax-M3（可用 MODEL_METRICS_MODEL 覆盖）

⚠️ 2026-12-12 数据源迁移（对外指标名不变，只换底层 series）：
    已下线：token_count_v2_count/sum/bucket、op_first_reply_latency_v2_sum/count/bucket
    替代：  op_text_downstream_sla_*_gid 新族 + op_first_reply_latency_*（v1）
    同时修掉三处静默错误：
      1) 成功/失败不再用 route_downstream_qps + endpoint 正则（会把 M3.1-Flash 误当 M3），
         改用 op_text_downstream_sla_status_total_gid 的 status_code；
         且 daodao 协议成功时 status_code=0，必须计入成功。
      2) per-token 时延 p99 的分位方向（旧实现 1/tps_p99 会得到 p99 < p50）。
      3) 缓存命中率不再用 cache_hit_rate_*（与 token 口径严重矛盾），改用 cache_read / input。

PRD §接口说明 14 个指标当前覆盖：✅ 12 直采 + 🟡 2 derived（per-token p50/p99）+ ❌ 0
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


# ===========================================================================
# 状态码口径（2026-12-12 实测）
# ===========================================================================
# op_text_downstream_sla_status_total_gid 用 status_code label 区分结果，但两个协议的
# 成功写法不同（protocol x status_code 交叉表实测）：
#   protocol=openai -> 成功写 status_code="200"，失败写 4xx/5xx/-2
#   protocol=daodao -> 成功**不写状态码**（status_code="0"），只有异常才写错误码
# 若按"非 200 即失败"统计，daodao 占比高的模型会被误判成大面积失败
# （实测本 gid 的 MiniMax-M4 有 69.3% 的请求是 daodao + status_code=0）。
SUCCESS_STATUS_CODES = "200|0"

# PRD §失败指标口径：只统计**模型调用失败**（网络错误 / 内部异常 / 推理资源过载），
# 参数校验失败、鉴权失败、限流拒绝不计入。据此排除：
#   400  客户端参数错误            2013 参数校验失败
#   2064 下游 QoS admission 拒绝   2066 同类拒绝
# 计入：5xx（内部异常 / 推理资源过载）、1000、-2（内部错误 / 超时）。
# 注意：1000 / -2 / 2066 的确切含义未与 amadeus 侧确认，实测占比极小（本 gid 累计 <0.02%）。
FAILURE_STATUS_CODES = "500|502|503|504|1000|-2"

# 时延与成功/失败统一用 5m 滑窗（与原实现一致，见 docs §6.2）
RATE_WINDOW = "5m"


# ===========================================================================
# PromQL 模板
# ===========================================================================
# 关键 label 语义（2026-12-12 实测，**每个 metric 单独处理**）：
#
#   op_text_downstream_sla_*_gid  新族（替代已下线的 token_count_v2_* /
#                                 op_first_reply_latency_v2_*）
#       -> group_id + model 都是真实值，可直接过滤
#       -> token 用量用 token_kind 区分：cache_read / input / output / reasoning
#          （旧 token_count_v2_sum 用的是 type label，取值更多，含 route_* 变体）
#       -> token_kind="input" 是**含缓存命中的总输入**；缓存命中部分是 cache_read。
#          验证：同一 gid 旧文档记 input 12.8 亿 / cache 12.1 亿（命中率 95.4%），
#          新值 input 45.86 亿 / cache_read 43.89 亿（95.71%），比例一致。
#       -> 因此「总 token」= input + output + reasoning，**不含**再单独加 cache_read。
#       -> 请求结果用 status_code 区分，成功口径见上面的 SUCCESS_STATUS_CODES
#
#   op_first_reply_latency_*      v1 仍在，但 v2 已下线；首 token 时延改用
#                                 op_text_downstream_sla_e2e_ttft_ms_gid_*（端到端）
#
#   route_downstream_qps          仍在，但 model label 已变成
#                                 "endpoint:模型路径"（如 inferact-m31f:MiniMaxAI/...），
#                                 旧的 M3_ENDPOINT_REGEX 会把 M3.1-Flash 误当成 M3，
#                                 因此成功/失败不再用它。
#
#   text_tps_* / cache_hit_rate_* 仍在，但已不用于本接口：
#                                 cache_hit_rate 对本 gid 的 M3 给出 0.78%，
#                                 与 token 口径的 95.7% 严重矛盾，不可用。
PROMQL_TEMPLATES: dict[str, dict] = {
    # ---------- 调用次数（累计） ----------
    MetricName.CALL_COUNT: {
        "expr": 'sum(op_text_downstream_sla_status_total_gid{group_id="$gid", model="$model"})',
        "kind": "instant_value",
        "note": "累计调用次数（所有 status_code 合计）",
    },

    # ---------- 调用成功数（5m 滑窗） ----------
    MetricName.CALL_COUNT_SUCCESS: {
        "expr": (
            'sum(rate(op_text_downstream_sla_status_total_gid'
            '{group_id="$gid", model="$model", status_code=~"__SUCCESS__"}[__W__])) * 300'
        ),
        "kind": "instant_value",
        "note": "5m 滑窗成功调用次数（openai=200 + daodao=0）",
    },

    # ---------- 调用失败数（5m 滑窗） ----------
    MetricName.CALL_COUNT_FAILURE: {
        "expr": (
            'sum(rate(op_text_downstream_sla_status_total_gid'
            '{group_id="$gid", model="$model", status_code=~"__FAILURE__"}[__W__])) * 300'
        ),
        "kind": "instant_value",
        "note": "5m 滑窗失败调用次数（PRD 口径：仅模型调用失败）",
    },

    # ---------- 失败率 ----------
    MetricName.CALL_COUNT_FAILURE_PERCENT: {
        "expr": (
            'sum(rate(op_text_downstream_sla_status_total_gid'
            '{group_id="$gid", model="$model", status_code=~"__FAILURE__"}[__W__])) '
            '/ '
            'sum(rate(op_text_downstream_sla_status_total_gid'
            '{group_id="$gid", model="$model"}[__W__]))'
        ),
        "kind": "instant_value",
        "unit_hint": "百分比",
        "note": "失败率（分子分母同为 5m 滑窗）",
    },

    # ---------- 首 token 时延（端到端，单位毫秒） ----------
    # le 单位已是毫秒（实测 le 含 1000 / 10000 / 120000），不需要再换算。
    MetricName.FIRST_TOKEN_DURATION: {
        "expr": (
            'sum(rate(op_text_downstream_sla_e2e_ttft_ms_gid_sum{group_id="$gid", model="$model"}[__W__])) '
            '/ '
            'sum(rate(op_text_downstream_sla_e2e_ttft_ms_gid_count{group_id="$gid", model="$model"}[__W__]))'
        ),
        "kind": "instant_value",
        "unit_hint": "毫秒",
        "note": "首 token 时延均值（端到端，5m 滑窗，单位毫秒）",
    },
    MetricName.FIRST_TOKEN_DURATION_P50: {
        "expr": (
            'histogram_quantile(0.5, sum by(le) (rate('
            'op_text_downstream_sla_e2e_ttft_ms_gid_bucket{group_id="$gid", model="$model"}[__W__])))'
        ),
        "kind": "instant_value",
        "unit_hint": "毫秒",
        "note": "首 token 时延 p50（端到端，5m 滑窗，单位毫秒）",
    },
    MetricName.FIRST_TOKEN_DURATION_P99: {
        "expr": (
            'histogram_quantile(0.99, sum by(le) (rate('
            'op_text_downstream_sla_e2e_ttft_ms_gid_bucket{group_id="$gid", model="$model"}[__W__])))'
        ),
        "kind": "instant_value",
        "unit_hint": "毫秒",
        "note": "首 token 时延 p99（端到端，5m 滑窗，单位毫秒）",
    },

    # ---------- 增量 token 时延（per-token，单位毫秒/token） ----------
    # 均值：output_tps_v2 的 duration / tokens 两个 counter 相除（5m 滑窗），* 1000 转毫秒。
    MetricName.GEN_DURATION_PER_TOKEN: {
        "expr": (
            'sum(rate(op_text_downstream_sla_output_tps_v2_duration_seconds_total_gid'
            '{group_id="$gid", model="$model"}[__W__])) '
            '/ '
            'sum(rate(op_text_downstream_sla_output_tps_v2_tokens_total_gid'
            '{group_id="$gid", model="$model"}[__W__])) * 1000'
        ),
        "kind": "instant_value",
        "unit_hint": "毫秒/token",
        "note": "每 token 生成时延均值（duration/tokens，5m 滑窗，毫秒/token）",
    },
    # 分位数：只能从 output_tps 直方图（单位 token/s，le ∈ 1..1000）取倒数。
    # ⚠️ 时延与 tps 单调反向，所以 **时延 p99 = 1 / tps p01**，不是 1 / tps p99。
    # 旧实现写成 1/histogram_quantile(0.99, text_tps)，方向反了，
    # 会得到 p99 < p50 的荒谬结果（docs 里的二次验证数据 p50=100000 / p99=4098 就是证据）。
    MetricName.GEN_DURATION_PER_TOKEN_P50: {
        "expr": (
            '1000 / histogram_quantile(0.5, sum by(le) (rate('
            'op_text_downstream_sla_output_tps_v2_gid_bucket{group_id="$gid", model="$model"}[__W__])))'
        ),
        "kind": "instant_value",
        "unit_hint": "毫秒/token",
        "derived": True,
        "caveat": "由 output_tps 直方图 p50 取倒数推导，非直采",
        "note": "每 token 生成时延 p50（tps p50 倒数，毫秒/token）",
    },
    MetricName.GEN_DURATION_PER_TOKEN_P99: {
        "expr": (
            '1000 / histogram_quantile(0.01, sum by(le) (rate('
            'op_text_downstream_sla_output_tps_v2_gid_bucket{group_id="$gid", model="$model"}[__W__])))'
        ),
        "kind": "instant_value",
        "unit_hint": "毫秒/token",
        "derived": True,
        "caveat": "由 output_tps 直方图 p01 取倒数推导（时延与 tps 单调反向），非直采",
        "note": "每 token 生成时延 p99（tps p01 倒数，毫秒/token）",
    },

    # ---------- token 用量（累计） ----------
    MetricName.USAGE_INPUT_TOKENS: {
        "expr": (
            'sum(op_text_downstream_sla_token_count_total_gid'
            '{group_id="$gid", model="$model", token_kind="input"})'
        ),
        "kind": "instant_value",
        "note": "输入 token 数（token_kind=input，含缓存命中部分）",
    },

    MetricName.USAGE_CACHED_TOKENS: {
        "expr": (
            'sum(op_text_downstream_sla_token_count_total_gid'
            '{group_id="$gid", model="$model", token_kind="cache_read"})'
        ),
        "kind": "instant_value",
        "note": "缓存命中 token 数（token_kind=cache_read）",
    },

    # 总 token：**不能**简单把所有 token_kind 求和 —— input 已含缓存命中，
    # 再加一次 cache_read 会重复计算（实测 M3 虚高 94%、M4 虚高 95%）。
    # 口径取 input + output + reasoning，与自建看板「全量 TPM」定义一致，
    # 也符合 PRD「输入 + 输出总 token 数」。
    MetricName.USAGE_TOTAL_TOKENS: {
        "expr": (
            'sum(op_text_downstream_sla_token_count_total_gid'
            '{group_id="$gid", model="$model", token_kind=~"input|output|reasoning"})'
        ),
        "kind": "instant_value",
        "note": "总 token 数（input + output + reasoning；input 已含缓存命中，不重复加 cache_read）",
    },

    # ---------- 缓存命中率 ----------
    # 用 token 口径算：cache_read / input（input 含缓存命中）。
    # 不再用 cache_hit_rate_*：该 series 对本 gid 的 M3 给出 0.78%，与 token 口径的
    # 95.7% 严重矛盾，判定为不可用。
    MetricName.USAGE_CACHED_TOKENS_PERCENT: {
        "expr": (
            'sum(op_text_downstream_sla_token_count_total_gid'
            '{group_id="$gid", model="$model", token_kind="cache_read"}) '
            '/ '
            'sum(op_text_downstream_sla_token_count_total_gid'
            '{group_id="$gid", model="$model", token_kind="input"})'
        ),
        "kind": "instant_value",
        "unit_hint": "百分比",
        "note": "缓存命中率（cache_read / input，累计 token 口径）",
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
        # PRD 表格里的硬约束：本期固定 MiniMax-M3。
        # 允许用 MODEL_METRICS_MODEL 覆盖（只影响查询哪个模型，不影响对外指标名）。
        self.model: str = cfg.get("MODEL") or MODEL_FIXED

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
                    .replace("__SUCCESS__", SUCCESS_STATUS_CODES)
                    .replace("__FAILURE__", FAILURE_STATUS_CODES)
                    .replace("__W__", RATE_WINDOW)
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
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv in (float("inf"), float("-inf")):
                # 分母为 0 时 Prometheus 返回 ±Inf（失败率最常见），不当成有效值
                continue
            total += fv
            any_valid = True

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