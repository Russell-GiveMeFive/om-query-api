"""入参校验器 —— PRD §入参校验规则 (R001-R009)。

返回 (cleaned_dict, None) 或 raise BizException(INVALID_PARAM)。
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta

from .constants import (
    HISTORY_WINDOW_SECONDS,
    MAX_API_KEYS_PER_REQ,
    MAX_TIME_SPAN_SECONDS,
    MetricName,
    TIME_FMT,
)
from .exceptions import BizException, BizCode


# 北京时间 UTC+8 —— PRD §通用约定
BJ_TZ = timezone(timedelta(hours=8))


def _parse_bj_time(raw: str, field: str) -> datetime:
    """R005/R006: 必填，格式 `yyyy-MM-dd HH:MM:SS`，按北京时间解析。"""
    if not isinstance(raw, str):
        raise BizException(BizCode.INVALID_PARAM, f"{field} must be a string")
    try:
        # 用 %Y-%m-%d %H:%M:%S 解析无时区 → 显式标 BJ_TZ
        naive = datetime.strptime(raw, TIME_FMT)
    except (ValueError, TypeError):
        raise BizException(
            BizCode.INVALID_PARAM,
            f"{field} format must be '{TIME_FMT}' (Beijing time)",
        )
    return naive.replace(tzinfo=BJ_TZ)


def validate_request(body: dict) -> dict:
    """校验请求体，返回清洗后的 dict：

        {
            "api_key_list": list[str],
            "index_names": list[str],
            "start_time": datetime (BJ_TZ),
            "end_time":   datetime (BJ_TZ),
        }
    """
    if not isinstance(body, dict):
        raise BizException(BizCode.INVALID_PARAM, "request body must be a JSON object")

    # R001 / R002 / R010 / R011: 客户维度（api_key_list 与 group_id 二选一或合并）
    raw_keys = body.get("api_key_list")
    raw_group_id = body.get("group_id")

    # 类型预校验
    if raw_keys is not None and (not isinstance(raw_keys, list) or not all(isinstance(k, str) for k in raw_keys)):
        raise BizException(BizCode.INVALID_PARAM, "api_key_list must be a list of strings")
    if raw_group_id is not None and not isinstance(raw_group_id, str):
        raise BizException(BizCode.INVALID_PARAM, "group_id must be a string")

    # R010: 至少一个非空
    api_key_list = [str(k) for k in raw_keys] if raw_keys else []
    has_group_id = bool(raw_group_id and raw_group_id.strip())
    if not api_key_list and not has_group_id:
        raise BizException(
            BizCode.INVALID_PARAM,
            "at least one of api_key_list or group_id must be non-empty",
        )

    # R011: 合并去重后 ≤ 100
    effective_keys = list(api_key_list)
    if has_group_id:
        effective_keys.append(raw_group_id.strip())
    seen = set()
    merged = []
    for k in effective_keys:
        if k not in seen:
            seen.add(k)
            merged.append(k)
    if len(merged) > MAX_API_KEYS_PER_REQ:
        raise BizException(
            BizCode.QUOTA_EXHAUSTED,
            f"merged customer scope size {len(merged)} exceeds limit {MAX_API_KEYS_PER_REQ}",
        )
    api_key_list = merged

    # R003: index_names 必填，非空（PRD 文档说"否"，但 R003 写"必填"——这里以校验表为准）
    raw_indexes = body.get("index_names")
    if raw_indexes is None:
        raise BizException(BizCode.INVALID_PARAM, "index_names is required")
    if not isinstance(raw_indexes, list) or len(raw_indexes) == 0:
        raise BizException(BizCode.INVALID_PARAM, "index_names must be a non-empty list")
    # R004: 每个指标必须属于指标枚举
    allowed = MetricName.all()
    bad = [m for m in raw_indexes if not isinstance(m, str) or m not in allowed]
    if bad:
        raise BizException(
            BizCode.INVALID_PARAM,
            f"unknown index_names: {bad}; allowed: {sorted(allowed)}",
        )
    index_names = list(raw_indexes)

    # R005/R006: 时间格式
    start_time = _parse_bj_time(body.get("start_time", ""), "start_time")
    end_time = _parse_bj_time(body.get("end_time", ""), "end_time")

    # R007: end_time >= start_time
    if end_time < start_time:
        raise BizException(
            BizCode.INVALID_PARAM,
            "end_time must be greater than or equal to start_time",
        )

    # R008: end_time - start_time ≤ 10 分钟
    span = (end_time - start_time).total_seconds()
    if span > MAX_TIME_SPAN_SECONDS:
        raise BizException(
            BizCode.INVALID_PARAM,
            f"time span {span:.0f}s exceeds limit {MAX_TIME_SPAN_SECONDS}s (10 minutes)",
        )

    # R009: start_time >= now - 3 天
    now_bj = datetime.now(BJ_TZ)
    if start_time < now_bj - timedelta(seconds=HISTORY_WINDOW_SECONDS):
        raise BizException(
            BizCode.INVALID_PARAM,
            f"start_time {start_time.strftime(TIME_FMT)} is older than 3 days",
        )

    # 同一时间上下界再做一次端点对齐到分钟
    return {
        "api_key_list": api_key_list,
        "index_names": index_names,
        "start_time": start_time,
        "end_time": end_time,
    }