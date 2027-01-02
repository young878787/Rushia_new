from __future__ import annotations

import requests

from ..config import PUNCTUATION_RETRY_WAITS

# 可重試的錯誤類型
_RETRYABLE_EXCEPTIONS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.HTTPError,
    ConnectionError,
    TimeoutError,
    ValueError,  # 補標點長度或內容不符預期之邏輯錯誤，亦進行重試
)

# 不可重試的錯誤（立即放棄，不浪費重試配額）
_NON_RETRYABLE_HTTP_STATUSES = {400, 401, 403, 404}


def _get_error_code(exc: Exception) -> object:
    """從例外取出適合記錄的錯誤碼或類型名稱。"""
    if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None:
        return exc.response.status_code
    return getattr(exc, "code", type(exc).__name__)


def _is_non_retryable_error(exc: Exception) -> bool:
    """判斷是否為不應重試的錯誤。"""
    if isinstance(exc, requests.exceptions.HTTPError):
        response = exc.response
        return response is not None and response.status_code in _NON_RETRYABLE_HTTP_STATUSES

    return False


def _is_rate_limit_error(exc: Exception) -> bool:
    """判斷例外是否為速率限制（429）錯誤，需要較長的退避等待。"""
    if isinstance(exc, requests.exceptions.HTTPError):
        response = exc.response
        return response is not None and response.status_code == 429

    return False


def _compute_retry_wait(attempt: int, is_rate_limit: bool) -> float:
    """
    計算重試等待秒數。
    標點階段採固定等待：5, 10, 15 秒，避免短時間重送相同長文本。
    """
    if attempt < len(PUNCTUATION_RETRY_WAITS):
        return PUNCTUATION_RETRY_WAITS[attempt]
    return PUNCTUATION_RETRY_WAITS[-1]
