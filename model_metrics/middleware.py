"""中间件层 —— PRD §非功能需求-安全 / 配额与限流 / 审计。

中间件按 settings.MIDDLEWARE 顺序执行：
    AuditLogMiddleware        → 整条链路落审计日志
    AdminKeyAuthMiddleware    → 鉴权（白名单 + sk-mmx-admin-*）
    RateLimitMiddleware       → QPS + 并发限流
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from collections import defaultdict, deque
from threading import Lock
from typing import Deque

from django.conf import settings
from django.http import JsonResponse

from .constants import DEFAULT_MSG, BizCode

logger = logging.getLogger("model_metrics.audit")


# ===========================================================================
# 1. 审计日志中间件
# ===========================================================================
class AuditLogMiddleware:
    """每个请求打一条结构化审计日志（落到 stdout / 配置决定）。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        request._audit_t0 = time.monotonic()
        response = self.get_response(request)
        elapsed_ms = (time.monotonic() - request._audit_t0) * 1000

        # 仅审计 model_metrics 路径
        if request.path.startswith("/v1/model-metrics/"):
            self._emit(request, response, elapsed_ms)
        return response

    def _emit(self, request, response, elapsed_ms):
        body_summary = ""
        try:
            if request.body and request.content_type == "application/json":
                body = json.loads(request.body)
                # 仅截取关键字段，避免 PII / 大 payload
                body_summary = json.dumps(
                    {
                        k: (
                            f"<list of {len(v)}>"
                            if isinstance(v, list)
                            else (v if isinstance(v, (str, int, float)) and len(str(v)) < 64 else "<truncated>")
                        )
                        for k, v in body.items()
                    },
                    ensure_ascii=False,
                )
        except Exception:  # noqa: BLE001
            body_summary = "<unparseable>"

        target = settings.MODEL_METRICS.get("AUDIT_LOG_TARGET", "stdout")
        log_line = (
            f"[audit] req_id={request.request_id} "
            f"method={request.method} path={request.path} "
            f"status={response.status_code} elapsed_ms={elapsed_ms:.1f} "
            f"caller_key={(request.META.get('HTTP_AUTHORIZATION') or '')[7:23]}... "  # 仅前 16 位
            f"body={body_summary}"
        )
        if target == "stdout":
            logger.info(log_line)
        else:
            # TODO: 接入 ES / Kafka
            logger.info(log_line)


# ===========================================================================
# 2. Admin Key 鉴权中间件
# ===========================================================================
class AdminKeyAuthMiddleware:
    """PRD §安全：调用方需通过 Admin Key（sk-mmx-admin-xxx）鉴权。

    业务 sk-api-xxx 调本接口 → 1004 Authentication failed。
    跨账号越权 → 2502 Permission denied（在 view 层校验 api_key 是否属于调用方）。
    """

    AUTH_REQUIRED_PATHS = ("/v1/model-metrics/",)
    ADMIN_KEY_PREFIX = "sk-mmx-admin-"

    def __init__(self, get_response):
        self.get_response = get_response
        self._allowed = settings.MODEL_METRICS["ADMIN_API_KEYS"]
        # 开白环境开关（默认 True）：MiniMax 内网开白 + 部署在目标企业内网时，
        # AdminKeyAuthMiddleware 接受任意非空 Bearer token（含业务 sk-api-*）。
        # 需要严格鉴权（仅放行 sk-mmx-admin-*）时，设 DEBUG_OPEN_ALLOW_ANY_KEY=False。
        self._debug_open = bool(
            getattr(settings, "DEBUG_OPEN_ALLOW_ANY_KEY", True)
        )
        if not self._debug_open:
            logger.info(
                "AdminKeyAuthMiddleware is in STRICT mode: only sk-mmx-admin-* keys are accepted."
            )

    def __call__(self, request):
        if not any(request.path.startswith(p) for p in self.AUTH_REQUIRED_PATHS):
            return self.get_response(request)

        cred = self._extract_bearer(request)
        if not cred:
            return self._reject(BizCode.AUTH_FAILED, "missing Authorization header")

        # 开白模式：任意 Bearer token 都放行
        if self._debug_open:
            request.admin_key = f"OPEN-WHITELIST:{cred[:16]}"
            logger.warning(
                "[open-whitelist] accepted non-admin key caller=%s path=%s",
                cred[:16] + ("..." if len(cred) > 16 else ""),
                request.path,
            )
            return self.get_response(request)

        if not cred.startswith(self.ADMIN_KEY_PREFIX):
            return self._reject(
                BizCode.AUTH_FAILED,
                "business sk-api-* is not allowed to call observability endpoints",
            )

        if self._allowed and cred not in self._allowed:
            return self._reject(BizCode.AUTH_FAILED, "invalid admin key")

        request.admin_key = cred
        return self.get_response(request)

    @staticmethod
    def _extract_bearer(request) -> str | None:
        auth = request.META.get("HTTP_AUTHORIZATION", "")
        if not auth.startswith("Bearer "):
            return None
        return auth[7:].strip() or None

    @staticmethod
    def _reject(code: BizCode, msg: str) -> JsonResponse:
        return JsonResponse(
            {
                "code": int(code),
                "msg": msg or DEFAULT_MSG[code],
                "request_id": "n/a",
            },
            status=200,
        )


# ===========================================================================
# 3. QPS + 并发限流中间件（PRD §配额与限流）
# ===========================================================================
class RateLimitMiddleware:
    """进程内滑动窗口 QPS + 并发限制。

    - QPS 默认 10 / 调用方：以 admin_key 为 key，最近 1s 内请求数 ≥ 阈值 → 1009
    - 并发默认 5 / group_id：当前在跑的请求数 ≥ 阈值 → 1009
      （本期 group_id 暂用 admin_key 替代，等真实 group_id 字段出来再切换）

    ⚠️ 进程内限流仅适用于单实例；多实例部署请接 Redis 集中限流。
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self._qps_limit = settings.MODEL_METRICS["QPS_LIMIT_PER_CALLER"]
        self._conc_limit = settings.MODEL_METRICS["CONCURRENT_LIMIT_PER_GROUP"]

        # sliding window：key → deque[timestamp]
        self._hits: dict[str, Deque[float]] = defaultdict(deque)
        # in-flight：key → count
        self._inflight: dict[str, int] = defaultdict(int)
        self._lock = Lock()

    def __call__(self, request):
        if not request.path.startswith("/v1/model-metrics/"):
            return self.get_response(request)

        caller = getattr(request, "admin_key", None) or "anonymous"
        now = time.monotonic()

        with self._lock:
            # ① 并发检查
            if self._inflight[caller] >= self._conc_limit:
                return self._reject(
                    BizCode.RATE_LIMITED,
                    f"concurrent limit {self._conc_limit} reached for caller {caller[:16]}...",
                )

            # ② QPS 滑动窗口（最近 1s）
            window = self._hits[caller]
            # 弹出超过 1s 的旧样本
            while window and now - window[0] > 1.0:
                window.popleft()
            if len(window) >= self._qps_limit:
                return self._reject(
                    BizCode.RATE_LIMITED,
                    f"QPS limit {self._qps_limit} exceeded for caller {caller[:16]}...",
                )
            window.append(now)
            self._inflight[caller] += 1

        try:
            response = self.get_response(request)
        finally:
            with self._lock:
                self._inflight[caller] -= 1
        return response

    @staticmethod
    def _reject(code: BizCode, msg: str) -> JsonResponse:
        return JsonResponse(
            {
                "code": int(code),
                "msg": msg or DEFAULT_MSG[code],
                "request_id": "n/a",
            },
            status=200,
        )