"""业务异常 → 顶层响应统一结构。

PRD §统一响应结构：HTTP 永远 200，业务错误通过 code != 200 表达。
错误响应 **不** 返回 data 字段。
"""
from __future__ import annotations

import uuid

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler

from .constants import DEFAULT_MSG, BizCode


class BizException(Exception):
    """业务异常 —— middleware/view 层主动 raise，统一被 exception_handler 转成 JSON。"""

    def __init__(
        self,
        code: BizCode,
        msg: str | None = None,
        http_status: int = status.HTTP_200_OK,
    ) -> None:
        self.code = code
        self.msg = msg or DEFAULT_MSG.get(int(code), "Error")
        self.http_status = http_status
        super().__init__(self.msg)


def make_success(data: dict | list | None = None, request_id: str | None = None) -> Response:
    """构造成功响应：顶层 4 字段 + 业务对象 data。"""
    return Response(
        {
            "code": int(BizCode.SUCCESS),
            "msg": DEFAULT_MSG[BizCode.SUCCESS],
            "request_id": request_id or str(uuid.uuid4()),
            "data": data if data is not None else {},
        },
        status=status.HTTP_200_OK,
    )


def make_partial_missing(data: dict, request_id: str | None = None) -> Response:
    """构造降级响应：code=2604，但 data 仍带可用部分（PRD §可用性 降级策略）。"""
    return Response(
        {
            "code": int(BizCode.PARTIAL_MISSING),
            "msg": DEFAULT_MSG[BizCode.PARTIAL_MISSING],
            "request_id": request_id or str(uuid.uuid4()),
            "data": data,
        },
        status=status.HTTP_200_OK,
    )


def custom_exception_handler(exc, context):
    """DRF 异常处理器 —— 把 BizException 转成统一响应格式。

    其他未捕获异常走兜底 1013。
    """
    if isinstance(exc, BizException):
        return Response(
            {
                "code": int(exc.code),
                "msg": exc.msg,
                "request_id": str(uuid.uuid4()),
            },
            status=exc.http_status,
        )

    # 兜底 —— 其它未捕获异常
    response = exception_handler(exc, context)
    if response is not None:
        # 把 DRF 默认的 4xx/5xx 包装成业务错误码格式
        # 401 → 1004 / 403 → 2502 / 429 → 1009 / 5xx → 1013
        code_map = {
            400: BizCode.INVALID_PARAM,
            401: BizCode.AUTH_FAILED,
            403: BizCode.PERMISSION_DENIED,
            404: BizCode.INVALID_PARAM,
            405: BizCode.INVALID_PARAM,
            429: BizCode.RATE_LIMITED,
        }
        sc = response.status_code
        biz = code_map.get(sc, BizCode.INTERNAL_ERROR if sc >= 500 else BizCode.INVALID_PARAM)
        detail = response.data if isinstance(response.data, dict) else {}
        msg = (
            detail.get("detail")
            or detail.get("msg")
            or DEFAULT_MSG[biz]
        )
        if isinstance(msg, list):
            msg = "; ".join(str(m) for m in msg)
        response.data = {
            "code": int(biz),
            "msg": msg,
            "request_id": str(uuid.uuid4()),
        }
        return response

    # 没有任何处理 —— 兜底 1013
    return Response(
        {
            "code": int(BizCode.INTERNAL_ERROR),
            "msg": DEFAULT_MSG[BizCode.INTERNAL_ERROR],
            "request_id": str(uuid.uuid4()),
        },
        status=status.HTTP_200_OK,
    )