from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from dotenv import load_dotenv
from google import genai
from google.api_core import exceptions as google_exceptions
import requests

from ..config import (
    PUNCTUATION_PROVIDER,
    PUNCTUATION_MODEL,
    GOOGLE_PUNCTUATION_MODEL,
    OPENCODE_GO_PUNCTUATION_MODEL,
    OPENCODE_GO_CHAT_COMPLETIONS_URL,
    OPENCODE_GO_THINKING,
    OPENCODE_GO_MAX_TOKENS,
    OPENCODE_GO_TIMEOUT,
    PUNCTUATION_RETRY_WAITS,
)


@dataclass(frozen=True)
class PunctuationClient:
    """標點 provider 的最小執行設定。"""
    provider: str
    google_client: genai.Client | None = None
    opencode_api_key: str | None = None
    opencode_url: str = OPENCODE_GO_CHAT_COMPLETIONS_URL


def load_env(provider: str = PUNCTUATION_PROVIDER) -> None:
    """載入 .env。依標點 provider 檢查必要 API key。"""
    load_dotenv()
    provider = provider.strip().lower()
    if provider not in {"google", "opencode"}:
        print(
            "❌ 錯誤：PUNCTUATION_PROVIDER 只支援 google 或 opencode。",
            file=sys.stderr,
        )
        sys.exit(1)

    if provider == "google" and not os.getenv("GEMINI_API_KEY"):
        print(
            "❌ 錯誤：找不到 GEMINI_API_KEY，請確認 .env 檔案已設定正確。",
            file=sys.stderr,
        )
        sys.exit(1)

    if provider == "opencode" and not os.getenv("OPENCODE_GO_API_KEY"):
        print(
            "❌ 錯誤：找不到 OPENCODE_GO_API_KEY，請確認 .env 檔案已設定正確。",
            file=sys.stderr,
        )
        sys.exit(1)


def create_punctuation_client(provider: str) -> PunctuationClient:
    """依 provider 建立標點 client/config。"""
    if provider == "google":
        return PunctuationClient(
            provider=provider,
            google_client=genai.Client(api_key=os.getenv("GEMINI_API_KEY")),
        )

    if provider == "opencode":
        return PunctuationClient(
            provider=provider,
            opencode_api_key=os.getenv("OPENCODE_GO_API_KEY"),
            opencode_url=os.getenv(
                "OPENCODE_GO_CHAT_COMPLETIONS_URL",
                OPENCODE_GO_CHAT_COMPLETIONS_URL,
            ),
        )

    raise ValueError(f"Unsupported punctuation provider: {provider}")


def create_gemini_client() -> genai.Client:
    """保留舊外部腳本相容：從環境變數建立 Gemini client。"""
    return genai.Client(api_key=os.getenv("GEMINI_API_KEY"))


# 可重試的錯誤類型
_RETRYABLE_EXCEPTIONS = (
    google_exceptions.TooManyRequests,        # 429
    google_exceptions.ResourceExhausted,      # 429 (gRPC equivalent)
    google_exceptions.InternalServerError,    # 500
    google_exceptions.ServiceUnavailable,     # 503
    google_exceptions.DeadlineExceeded,       # 504 / timeout
    google_exceptions.Aborted,               # 連線中斷
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.HTTPError,
    ConnectionError,
    TimeoutError,
    ValueError,                               # 補標點長度或內容不符預期之邏輯錯誤，亦進行重試
)

# 不可重試的錯誤（立即放棄，不浪費重試配額）
_NON_RETRYABLE_GOOGLE_EXCEPTIONS = (
    google_exceptions.BadRequest,            # 400
    google_exceptions.Forbidden,             # 403
    google_exceptions.Unauthenticated,       # 401
    google_exceptions.NotFound,              # 404
    google_exceptions.InvalidArgument,       # 400 (gRPC equivalent)
    google_exceptions.PermissionDenied,      # 403 (gRPC equivalent)
)

_NON_RETRYABLE_HTTP_STATUSES = {400, 401, 403, 404}


def _coerce_punctuation_client(
    punctuation_client: PunctuationClient | genai.Client,
) -> PunctuationClient:
    """讓舊呼叫端傳入 genai.Client 時仍可走 Google 標點。"""
    if isinstance(punctuation_client, PunctuationClient):
        return punctuation_client
    return PunctuationClient(provider="google", google_client=punctuation_client)


def _get_error_code(exc: Exception) -> object:
    """從 provider exception 取出適合記錄的錯誤碼或類型名稱。"""
    if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None:
        return exc.response.status_code
    return getattr(exc, "code", type(exc).__name__)


def _is_non_retryable_error(exc: Exception) -> bool:
    """判斷是否為不應重試的 provider 錯誤。"""
    if isinstance(exc, _NON_RETRYABLE_GOOGLE_EXCEPTIONS):
        return True

    if isinstance(exc, requests.exceptions.HTTPError):
        response = exc.response
        return response is not None and response.status_code in _NON_RETRYABLE_HTTP_STATUSES

    return False


def _is_rate_limit_error(exc: Exception) -> bool:
    """判斷例外是否為速率限制（429）錯誤，需要較長的退避等待。"""
    if isinstance(exc, (
        google_exceptions.TooManyRequests,
        google_exceptions.ResourceExhausted,
    )):
        return True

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
