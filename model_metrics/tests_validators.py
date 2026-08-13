"""校验器单测 —— R001-R009 全覆盖。

跑：python manage.py test model_metrics
"""
from datetime import datetime, timedelta

from django.test import TestCase

from .constants import MAX_API_KEYS_PER_REQ, MODEL_FIXED, MetricName
from .validators import BJ_TZ, validate_request


def _now_str(offset_seconds: int = 0) -> str:
    dt = datetime.now(BJ_TZ) + timedelta(seconds=offset_seconds)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _valid_body(**overrides):
    body = {
        "api_key_list": ["sk-api-test-001"],
        "index_names": [MetricName.CALL_COUNT],
        "start_time": _now_str(-60),       # 1 分钟前
        "end_time": _now_str(0),
    }
    body.update(overrides)
    return body


class ValidatorTestCase(TestCase):
    """PRD §入参校验规则 9 条规则全覆盖。"""

    # ----- R001: api_key_list 必填非空 -----
    def test_r001_missing_api_key_list(self):
        body = _valid_body()
        body.pop("api_key_list")
        with self.assertRaises(Exception) as cm:
            validate_request(body)
        self.assertIn("api_key_list", str(cm.exception))

    def test_r001_empty_api_key_list(self):
        with self.assertRaises(Exception) as cm:
            validate_request(_valid_body(api_key_list=[]))
        self.assertIn("non-empty", str(cm.exception))

    # ----- R002: api_key_list 数量 ≤ 100 → 走 QUOTA_EXHAUSTED -----
    def test_r002_too_many_keys(self):
        body = _valid_body(api_key_list=[f"sk-api-{i}" for i in range(101)])
        from .exceptions import BizCode
        with self.assertRaises(Exception) as cm:
            validate_request(body)
        self.assertEqual(cm.exception.code, BizCode.QUOTA_EXHAUSTED)

    def test_r002_exact_100_passes(self):
        body = _valid_body(api_key_list=[f"sk-api-{i}" for i in range(100)])
        result = validate_request(body)
        self.assertEqual(len(result["api_key_list"]), 100)

    # ----- R003: index_names 必填非空 -----
    def test_r003_missing_index_names(self):
        body = _valid_body()
        body.pop("index_names")
        with self.assertRaises(Exception) as cm:
            validate_request(body)
        self.assertIn("index_names", str(cm.exception))

    # ----- R004: 每个指标必须属于枚举 -----
    def test_r004_unknown_metric(self):
        from .exceptions import BizCode
        with self.assertRaises(Exception) as cm:
            validate_request(_valid_body(index_names=["model_call_countXXX"]))
        self.assertEqual(cm.exception.code, BizCode.INVALID_PARAM)

    def test_r004_all_14_metrics_pass(self):
        body = _valid_body(index_names=list(MetricName.all()))
        result = validate_request(body)
        self.assertEqual(len(result["index_names"]), 14)

    # ----- R005/R006: 时间格式 -----
    def test_r005_bad_time_format(self):
        from .exceptions import BizCode
        with self.assertRaises(Exception) as cm:
            validate_request(_valid_body(start_time="2026/08/02 11:00:00"))
        self.assertEqual(cm.exception.code, BizCode.INVALID_PARAM)

    # ----- R007: end_time >= start_time -----
    def test_r007_end_before_start(self):
        from .exceptions import BizCode
        body = _valid_body(
            start_time=_now_str(-60),
            end_time=_now_str(-120),
        )
        with self.assertRaises(Exception) as cm:
            validate_request(body)
        self.assertEqual(cm.exception.code, BizCode.INVALID_PARAM)

    # ----- R008: 时间跨度 ≤ 10 分钟 -----
    def test_r008_exceed_10_minutes(self):
        from .exceptions import BizCode
        body = _valid_body(
            start_time=_now_str(-700),
            end_time=_now_str(0),
        )
        with self.assertRaises(Exception) as cm:
            validate_request(body)
        self.assertEqual(cm.exception.code, BizCode.INVALID_PARAM)

    def test_r008_exact_10_minutes_passes(self):
        body = _valid_body(
            start_time=_now_str(-600),
            end_time=_now_str(0),
        )
        result = validate_request(body)
        self.assertEqual(result["start_time"], result["end_time"] - timedelta(seconds=600))

    # ----- R009: start_time ≥ now - 3 天 -----
    def test_r009_older_than_3_days(self):
        from .exceptions import BizCode
        body = _valid_body(
            start_time=_now_str(-3 * 86400 - 60),
            end_time=_now_str(-3 * 86400 + 600),
        )
        with self.assertRaises(Exception) as cm:
            validate_request(body)
        self.assertEqual(cm.exception.code, BizCode.INVALID_PARAM)

    # ----- Happy path -----
    def test_happy_path(self):
        body = _valid_body()
        result = validate_request(body)
        self.assertEqual(result["api_key_list"], ["sk-api-test-001"])
        self.assertEqual(result["index_names"], [MetricName.CALL_COUNT])
        self.assertIsInstance(result["start_time"], datetime)
        self.assertEqual(result["start_time"].tzinfo, BJ_TZ)

    # ----- R010 / R011: group_id 替代 / 合并 -----
    def test_r010_only_group_id_passes(self):
        """仅 group_id → 等价于 api_key_list=[group_id]"""
        body = _valid_body()
        body.pop("api_key_list")
        body["group_id"] = "2049396317267959896"
        result = validate_request(body)
        self.assertEqual(result["api_key_list"], ["2049396317267959896"])

    def test_r010_both_empty_rejects(self):
        """api_key_list 和 group_id 都空 → 2013"""
        body = _valid_body()
        body.pop("api_key_list")
        with self.assertRaises(Exception) as cm:
            validate_request(body)
        self.assertIn("at least one", str(cm.exception))

    def test_r011_merge_dedup(self):
        """group_id 与 api_key_list 重合 → 去重"""
        body = _valid_body(api_key_list=["sk-api-test-001", "sk-api-test-002"])
        body["group_id"] = "sk-api-test-001"
        result = validate_request(body)
        self.assertEqual(result["api_key_list"], ["sk-api-test-001", "sk-api-test-002"])

    def test_r011_group_id_appended(self):
        """group_id 与 api_key_list 不重合 → 追加到末尾"""
        body = _valid_body(api_key_list=["sk-api-test-001"])
        body["group_id"] = "2049396317267959896"
        result = validate_request(body)
        self.assertEqual(
            result["api_key_list"],
            ["sk-api-test-001", "2049396317267959896"],
        )

    def test_r011_merged_over_100_rejects(self):
        """合并去重后 > 100 → 2603"""
        body = _valid_body(api_key_list=[f"sk-api-{i}" for i in range(99)])
        body["group_id"] = "2049396317267959896"  # 99 + 1 = 100 正好 ok
        result = validate_request(body)
        self.assertEqual(len(result["api_key_list"]), 100)

        body2 = _valid_body(api_key_list=[f"sk-api-{i}" for i in range(100)])
        body2["group_id"] = "2049396317267959896"  # 100 + 1 = 101 越界
        from .exceptions import BizCode
        with self.assertRaises(Exception) as cm:
            validate_request(body2)
        self.assertEqual(cm.exception.code, BizCode.QUOTA_EXHAUSTED)

    def test_r010_group_id_type_check(self):
        """group_id 不是字符串 → 2013"""
        from .exceptions import BizCode
        body = _valid_body()
        body.pop("api_key_list")
        body["group_id"] = 123456  # 不是 str
        with self.assertRaises(Exception) as cm:
            validate_request(body)
        self.assertEqual(cm.exception.code, BizCode.INVALID_PARAM)