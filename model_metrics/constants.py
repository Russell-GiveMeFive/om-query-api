"""统一业务码 / 错误码 — 对齐 PRD §错误码 章节。

HTTP 永远 200，业务错误通过 code != 200 表达。
错误响应 **不** 返回 data 字段。
"""
from __future__ import annotations

from enum import IntEnum
from typing import Final


class BizCode(IntEnum):
    """业务返回码（顶层响应 `code` 字段）。"""

    SUCCESS = 200

    # 通用错误（复用 MiniMax 开放平台现有码）
    AUTH_FAILED = 1004       # Authentication failed
    RATE_LIMITED = 1009      # Rate limit exceeded
    INTERNAL_ERROR = 1013    # Internal server error

    # 本接口业务码
    INVALID_PARAM = 2013     # Invalid parameter（必填缺失 / 时间格式错 / 时间跨度超限 / 指标枚举非法）
    PERMISSION_DENIED = 2502 # Permission denied（跨账号越权）
    QUOTA_EXHAUSTED = 2603   # Quota exhausted（api_key_list > 100）
    PARTIAL_MISSING = 2604   # Partial data missing（底层时序存储抖动，仍返回可用数据）


# 默认消息文案（仅在 view 层没自定义时使用）
DEFAULT_MSG: Final[dict[int, str]] = {
    BizCode.SUCCESS: "成功",
    BizCode.AUTH_FAILED: "Authentication failed",
    BizCode.RATE_LIMITED: "Rate limit exceeded",
    BizCode.INTERNAL_ERROR: "Internal server error",
    BizCode.INVALID_PARAM: "Invalid parameter",
    BizCode.PERMISSION_DENIED: "Permission denied",
    BizCode.QUOTA_EXHAUSTED: "Quota exhausted",
    BizCode.PARTIAL_MISSING: "Partial data missing",
}


class MetricName:
    """指标枚举 — 对齐 PRD §接口说明 表格。

    每个指标携带：
      - `value`: 入参 / 返回里的 metric_name 字符串
      - `unit`:  默认单位（部分指标可能为 None）
      - `value_type`: int / float（默认类型）
    """

    # 调用次数
    CALL_COUNT = "model_call_count"
    CALL_COUNT_SUCCESS = "model_call_count_status_success"
    CALL_COUNT_FAILURE = "model_call_count_status_failure"
    CALL_COUNT_FAILURE_PERCENT = "model_call_count_status_failure_percent"

    # 首 token 时延
    FIRST_TOKEN_DURATION = "model_first_token_duration"
    FIRST_TOKEN_DURATION_P50 = "model_first_token_duration_p50"
    FIRST_TOKEN_DURATION_P99 = "model_first_token_duration_p99"

    # 增量 token 时延
    GEN_DURATION_PER_TOKEN = "model_generation_duration_per_token"
    GEN_DURATION_PER_TOKEN_P50 = "model_generation_duration_per_token_p50"
    GEN_DURATION_PER_TOKEN_P99 = "model_generation_duration_per_token_p99"

    # token 用量
    USAGE_INPUT_TOKENS = "model_usage_input_tokens"
    USAGE_CACHED_TOKENS = "model_usage_cached_tokens"
    USAGE_TOTAL_TOKENS = "model_usage_total_tokens"
    USAGE_CACHED_TOKENS_PERCENT = "model_usage_cached_tokens_percent"

    @classmethod
    def all(cls) -> frozenset[str]:
        return frozenset(
            v for k, v in vars(cls).items()
            if not k.startswith("_") and isinstance(v, str) and v.startswith("model_")
        )


# 指标的默认 type / unit（与 PRD 响应示例对齐）
# 单位统一约定（2026-08-02 定稿）：
#   - 时延类（first_token / generation_per_token）：毫秒（PromQL 内部 * 1000 转 ms 输出）
#   - 次数类（call_count / success / failure）：次
#   - 比率类（failure_percent / cached_percent）：百分比
#   - token 用量类：token
METRIC_META: Final[dict[str, dict]] = {
    MetricName.CALL_COUNT:                    {"type": "int",   "unit": "次"},
    MetricName.CALL_COUNT_SUCCESS:            {"type": "int",   "unit": "次"},
    MetricName.CALL_COUNT_FAILURE:            {"type": "int",   "unit": "次"},
    MetricName.CALL_COUNT_FAILURE_PERCENT:    {"type": "float", "unit": "百分比"},
    MetricName.FIRST_TOKEN_DURATION:          {"type": "float", "unit": "毫秒"},
    MetricName.FIRST_TOKEN_DURATION_P50:      {"type": "float", "unit": "毫秒"},
    MetricName.FIRST_TOKEN_DURATION_P99:      {"type": "float", "unit": "毫秒"},
    MetricName.GEN_DURATION_PER_TOKEN:        {"type": "float", "unit": "毫秒/token"},
    MetricName.GEN_DURATION_PER_TOKEN_P50:    {"type": "float", "unit": "毫秒/token"},
    MetricName.GEN_DURATION_PER_TOKEN_P99:    {"type": "float", "unit": "毫秒/token"},
    MetricName.USAGE_INPUT_TOKENS:            {"type": "int",   "unit": "token"},
    MetricName.USAGE_CACHED_TOKENS:           {"type": "int",   "unit": "token"},
    MetricName.USAGE_TOTAL_TOKENS:            {"type": "int",   "unit": "token"},
    MetricName.USAGE_CACHED_TOKENS_PERCENT:   {"type": "float", "unit": "百分比"},
}


# PRD §接口规格：固定模型维度
MODEL_FIXED: Final[str] = "MiniMax-M3"
NAMESPACE_FIXED: Final[str] = "bigmodel"

# PRD §校验规则
MAX_API_KEYS_PER_REQ: Final[int] = 100
MAX_TIME_SPAN_SECONDS: Final[int] = 10 * 60           # 10 分钟
HISTORY_WINDOW_SECONDS: Final[int] = 3 * 24 * 3600    # 3 天
TIME_FMT: Final[str] = "%Y-%m-%d %H:%M:%S"