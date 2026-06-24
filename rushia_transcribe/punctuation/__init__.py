from __future__ import annotations

import asyncio
import logging
import time

from google import genai
from google.api_core import exceptions as google_exceptions
import requests

from ..config import PUNCTUATION_MODEL
from .client import (
    PunctuationClient,
    _coerce_punctuation_client,
    _RETRYABLE_EXCEPTIONS,
    _get_error_code,
    _is_non_retryable_error,
    _is_rate_limit_error,
    _compute_retry_wait,
)
from .google import _call_gemini_punctuation
from .opencode import _call_opencode_punctuation


def _call_punctuation(
    text: str,
    punctuation_client: PunctuationClient | genai.Client,
    model: str = PUNCTUATION_MODEL,
) -> str:
    """依 provider 呼叫實際標點 API。"""
    client = _coerce_punctuation_client(punctuation_client)

    if client.provider == "google":
        if client.google_client is None:
            raise ValueError("Google punctuation client is not initialized")
        return _call_gemini_punctuation(text, client.google_client, model)

    if client.provider == "opencode":
        return _call_opencode_punctuation(text, client, model)

    raise ValueError(f"Unsupported punctuation provider: {client.provider}")


def _validate_punctuation_length(text: str, punctuated: str, provider: str) -> None:
    """避免標點模型改寫內容太多。"""
    length_diff_ratio = abs(len(punctuated) - len(text)) / max(len(text), 1)
    if length_diff_ratio > 0.25:
        raise ValueError(
            f"{provider} punctuation text length diff ratio too large "
            f"({length_diff_ratio * 100:.1f}%)"
        )


def add_punctuation(
    text: str,
    punctuation_client: PunctuationClient | genai.Client,
    model: str = PUNCTUATION_MODEL,
    max_retries: int = 3,
) -> str:
    """
    呼叫指定 provider 為日文補標點。
    若回傳與原文長度差異 >25%，或原文為空，則回傳原文。
    若 API 失敗或結果不符預期，會進行指數退避重試，重試等待固定為 5、10、15 秒。
    遇到不可重試的錯誤（400/401/403/404）會立即 raise（不浪費重試配額）。
    所有重試耗盡或非可重試錯誤時會 raise 最後一個例外，由呼叫端決定如何 fallback。
    pipeline 會在 except 區塊中以原文寫入並標記 punctuation_failed=True。

    保留此同步版本供單次呼叫或外部腳本使用；pipeline 內部改走 async 批次。
    """
    if not text:
        return text

    client = _coerce_punctuation_client(punctuation_client)
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            punctuated = _call_punctuation(text, client, model)
            _validate_punctuation_length(text, punctuated, client.provider)
            return punctuated
        except Exception as exc:
            last_exc = exc
            if _is_non_retryable_error(exc):
                # 不可重試的錯誤：立即拋出，不浪費重試配額
                err_code = _get_error_code(exc)
                logging.warning(
                    "⚠️ %s 標點 API 不可重試的錯誤（%s: %s），拋出例外。",
                    client.provider,
                    err_code,
                    exc,
                )
                raise

            err_code = _get_error_code(exc)
            is_retryable = isinstance(exc, _RETRYABLE_EXCEPTIONS)
            rate_limited = _is_rate_limit_error(exc)

            if attempt == max_retries or not is_retryable:
                logging.warning(
                    "⚠️ %s 標點 API 呼叫失敗或結果不符預期（%s: %s），已達最大重試次數，拋出例外。",
                    client.provider,
                    err_code,
                    exc,
                )
                raise

            wait = _compute_retry_wait(attempt, rate_limited)
            logging.warning(
                "⚠️ %s 標點 API 失敗（%s%s），%s 秒後重試（第 %d/%d 次）...",
                client.provider,
                err_code,
                "，速率限制" if rate_limited else "",
                wait,
                attempt + 1,
                max_retries,
            )
            time.sleep(wait)

    # 防禦性：若迴圈意外結束，拋出最後一次例外
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("add_punctuation: 未知失敗")


async def add_punctuation_async(
    text: str,
    punctuation_client: PunctuationClient | genai.Client,
    semaphore: asyncio.Semaphore,
    model: str = PUNCTUATION_MODEL,
    max_retries: int = 3,
    verbose: bool = True,
) -> str:
    """
    非同步為單段文字補標點，配合 Semaphore 控制併發數。
    使用 asyncio.to_thread 將同步 provider 呼叫放到背景執行緒執行。
    重試等待固定為 5、10、15 秒。
    遇到不可重試的錯誤（400/401/403/404）會立即 raise。
    所有重試耗盡或非可重試錯誤時會 raise 最後一個例外，由呼叫端決定如何 fallback。
    pipeline 會在 except 區塊中以原文寫入並標記 punctuation_failed=True。
    """
    if not text:
        return text

    client = _coerce_punctuation_client(punctuation_client)
    async with semaphore:
        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                punctuated = await asyncio.to_thread(
                    _call_punctuation,
                    text,
                    client,
                    model,
                )
                _validate_punctuation_length(text, punctuated, client.provider)
                return punctuated
            except Exception as exc:
                last_exc = exc
                if _is_non_retryable_error(exc):
                    # 不可重試的錯誤：立即拋出，釋放 semaphore 給其他任務
                    err_code = _get_error_code(exc)
                    if verbose:
                        logging.warning(
                            "⚠️ %s 標點 API 不可重試的錯誤（%s: %s），拋出例外。",
                            client.provider,
                            err_code,
                            exc,
                        )
                    raise

                err_code = _get_error_code(exc)
                is_retryable = isinstance(exc, _RETRYABLE_EXCEPTIONS)
                rate_limited = _is_rate_limit_error(exc)

                if attempt == max_retries or not is_retryable:
                    if verbose:
                        logging.warning(
                            "⚠️ %s 標點 API 呼叫失敗或結果不符預期（%s: %s），已達最大重試次數，拋出例外。",
                            client.provider,
                            err_code,
                            exc,
                        )
                    raise

                wait = _compute_retry_wait(attempt, rate_limited)
                if verbose:
                    logging.warning(
                        "⚠️ %s 標點 API 失敗（%s%s），%s 秒後重試（第 %d/%d 次）...",
                        client.provider,
                        err_code,
                        "，速率限制" if rate_limited else "",
                        wait,
                        attempt + 1,
                        max_retries,
                    )
                await asyncio.sleep(wait)

    # 防禦性：若迴圈意外結束，拋出最後一次例外
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("add_punctuation_async: 未知失敗")
