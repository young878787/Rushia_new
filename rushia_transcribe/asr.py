from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

import aiohttp
import requests

from .audio import build_audio_content, build_asr_request_payload
from .config import ASR_SYSTEM_PROMPT, VLLM_RETRY_WAITS

ASR_PROMPT_LEAK_MARKERS = (
    "常見專有名詞",
    "常見専有名詞",
    "常見専有名詞与用語",
    "常見専有名詞と用語",
    "聽到相近發音",
    "請優先使用以下日文表記",
    "認識精度を上げるための候補表記",
    "<asr_text>",
    "language Japanese",
)

ASR_WRAPPER_PREFIX_RE = re.compile(
    r"\A\s*(?:language\s*[:：]?\s*[^<]+?\s*)?(?:<asr_text>\s*)",
    re.IGNORECASE,
)
ASR_LANGUAGE_PREFIX_RE = re.compile(
    r"\A\s*language\s*[:：]?\s*(?:Japanese|日本語)\s*",
    re.IGNORECASE,
)
ASR_WRAPPER_SUFFIX_RE = re.compile(r"\s*</asr_text>\s*\Z", re.IGNORECASE)


def _vllm_retry_wait(attempt: int) -> float:
    """依重試次數（1-based）回傳固定等待秒數，預設為 5/10/15。"""
    if attempt - 1 < len(VLLM_RETRY_WAITS):
        return VLLM_RETRY_WAITS[attempt - 1]
    return VLLM_RETRY_WAITS[-1]


def _classify_clean_failure(raw_text: str | None, cleaned: str, lowered: str) -> str | None:
    """依序判斷清理後文字為何被視為無效，回傳原因字串。"""
    if raw_text is None:
        return "vllm_returned_null"
    if not cleaned:
        return "empty_after_cleanup"
    if any(marker in cleaned or marker.lower() in lowered for marker in ASR_PROMPT_LEAK_MARKERS):
        return "prompt_leak_detected"
    return None


def _summarize_text_for_detail(text: str | None, limit: int = 240) -> str:
    """壓縮文字摘要，避免失敗 detail 把整段 log 撐爆。"""
    if text is None:
        return "None"

    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return f"{normalized[:limit]}..."


def _build_clean_failure_detail(
    raw_text: str | None,
    cleaned: str,
) -> str:
    """整理清理失敗時的原文/清理後摘要，便於後續統計與過濾。"""
    raw_length = len(raw_text) if raw_text is not None else 0
    return (
        f"raw_len={raw_length}; "
        f"raw_excerpt={_summarize_text_for_detail(raw_text)!r}; "
        f"cleaned_len={len(cleaned)}; "
        f"cleaned_excerpt={_summarize_text_for_detail(cleaned)!r}"
    )


def clean_asr_text(text: str | None) -> str | None:
    """清理 vLLM ASR 回傳，避免 prompt leak 寫入轉譯結果。"""
    cleaned, _, _ = clean_asr_text_with_reason(text)
    return cleaned


def clean_asr_text_with_reason(
    text: str | None,
) -> tuple[str | None, str | None, str | None]:
    """清理 vLLM ASR 回傳並回傳失敗原因；成功時 reason 為 None。"""
    if text is None:
        return None, "vllm_returned_null", _build_clean_failure_detail(None, "")

    cleaned = ASR_WRAPPER_SUFFIX_RE.sub("", text.strip())
    cleaned = ASR_WRAPPER_PREFIX_RE.sub("", cleaned, count=1).strip()
    cleaned = ASR_LANGUAGE_PREFIX_RE.sub("", cleaned, count=1).strip()
    lowered = cleaned.lower()

    reason = _classify_clean_failure(text, cleaned, lowered)
    if reason is not None:
        return None, reason, _build_clean_failure_detail(text, cleaned)
    return cleaned, None, None


def transcribe_chunk(
    audio_path: Path,
    base_url: str = "http://localhost:8000",
    max_retries: int = 3,
    timeout: int = 300,
    system_prompt: str = ASR_SYSTEM_PROMPT,
    api_key: str | None = None,
    model: str | None = None,
) -> str | None:
    """
    呼叫 vLLM /v1/chat/completions 轉譯單一音檔片段。
    使用 system message 注入 ASR prompt。
    發生 HTTPError、ConnectionError、Timeout 時會進行重試，
    重試間隔固定為 5 / 10 / 15 秒，最多重試 max_retries 次（共 max_retries + 1 次嘗試）。

    ``api_key``：vLLM 啟動時若用 ``--api-key`` 強制認證，於此帶入；留空時不送 Authorization header。
    ``model``：vLLM 端掛載的模型 id；多模型時必填，單一模型可留空。

    保留此同步版本供單次呼叫或外部腳本使用；pipeline 內部改走 async 批次。
    """
    url = f"{base_url}/v1/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    data = build_asr_request_payload(
        build_audio_content(audio_path),
        system_prompt,
        temperature=0.1,
        model=model,
    )

    retry_exceptions = (
        requests.exceptions.HTTPError,
        requests.exceptions.ConnectionError,
        requests.exceptions.Timeout,
    )

    for attempt in range(max_retries + 1):
        if attempt > 0:
            wait = _vllm_retry_wait(attempt)
            print(f"⏳ 第 {attempt} 次重試，等待 {wait} 秒...")
            time.sleep(wait)

        try:
            response = requests.post(url, headers=headers, json=data, timeout=timeout)
            response.raise_for_status()
            result = response.json()
            return clean_asr_text(result["choices"][0]["message"]["content"])
        except retry_exceptions as exc:
            print(f"⚠️ 轉譯請求失敗：{exc}")
            if attempt == max_retries:
                return None

    return None


async def transcribe_chunk_async(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    audio_path: Path,
    base_url: str = "http://localhost:8000",
    max_retries: int = 3,
    timeout: int = 300,
    system_prompt: str = ASR_SYSTEM_PROMPT,
    verbose: bool = True,
    api_key: str | None = None,
    model: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """
    非同步轉譯單一音檔片段，配合 Semaphore 控制併發數。
    發生 ClientError、ResponseError、Server 端錯誤、Timeout 或回應無法解析時會進行重試，
    重試間隔固定為 5 / 10 / 15 秒。

    ``api_key``：vLLM 啟動時若用 ``--api-key`` 強制認證，於此帶入；留空時不送 Authorization header。
    ``model``：vLLM 端掛載的模型 id；多模型時必填，單一模型可留空。

    回傳 (text, reason, detail)：成功時 (cleaned_text, None, None)；
    失敗時 (None, reason, detail)，reason 為診斷分類字串，例如
    "http_500"、"timeout"、"json_decode_error"、"prompt_leak_detected" 等，
    detail 會附帶原始回應摘要，方便寫入 log 追查。
    """
    chunk_name = audio_path.name

    timeout_obj = aiohttp.ClientTimeout(total=timeout)

    async with semaphore:
        url = f"{base_url}/v1/chat/completions"
        data = build_asr_request_payload(
            build_audio_content(audio_path),
            system_prompt,
            temperature=0.0,
            model=model,
        )
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        for attempt in range(max_retries + 1):
            if attempt > 0:
                wait = _vllm_retry_wait(attempt)
                if verbose:
                    print(f"⏳ chunk {chunk_name} 第 {attempt} 次重試，等待 {wait} 秒...")
                await asyncio.sleep(wait)

            try:
                async with session.post(
                    url,
                    json=data,
                    headers=headers,
                    timeout=timeout_obj,
                ) as response:
                    response.raise_for_status()
                    raw_body = await response.text()
            except aiohttp.ClientResponseError as exc:
                reason = f"http_{exc.status}"
                if verbose:
                    print(f"⚠️ chunk {chunk_name} HTTP {exc.status}：{exc.message}")
                if attempt == max_retries:
                    return None, reason, None
                continue
            except asyncio.TimeoutError:
                reason = "timeout"
                if verbose:
                    print(f"⚠️ chunk {chunk_name} 請求逾時")
                if attempt == max_retries:
                    return None, reason, None
                continue
            except (
                aiohttp.ClientConnectionError,
                aiohttp.ServerConnectionError,
                aiohttp.ServerDisconnectedError,
                aiohttp.ServerTimeoutError,
                aiohttp.ClientPayloadError,
                aiohttp.ClientError,
            ) as exc:
                reason = f"network_{type(exc).__name__}"
                if verbose:
                    print(f"⚠️ chunk {chunk_name} 網路錯誤：{exc}")
                if attempt == max_retries:
                    return None, reason, None
                continue

            try:
                result = json.loads(raw_body)
                content = result["choices"][0]["message"]["content"]
            except (json.JSONDecodeError, KeyError, TypeError, IndexError) as exc:
                reason = "json_decode_error"
                detail = f"{type(exc).__name__}: {exc}; raw[:200]={raw_body[:200]!r}"
                if verbose:
                    print(f"⚠️ chunk {chunk_name} 回應內容無法解析：{detail}")
                if attempt == max_retries:
                    return None, reason, detail
                continue

            cleaned, clean_reason, clean_detail = clean_asr_text_with_reason(content)
            if cleaned is not None:
                return cleaned, None, None
            if attempt == max_retries:
                return None, clean_reason or "invalid_text", clean_detail
            continue

    return None, "exhausted_retries", None


def check_vllm_server(base_url: str) -> bool:
    """檢查 vLLM 伺服器健康狀態。"""
    try:
        response = requests.get(f"{base_url}/health", timeout=5)
        return response.status_code == 200
    except requests.exceptions.RequestException:
        return False
