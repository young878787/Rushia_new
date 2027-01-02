"""全專案共用的語言模型：一個 vLLM（OpenAI 相容）端點、一把 API key、一個模型名。

標點、翻譯、記憶整理與出題都走這裡；ASR 與 LightRAG 另有自己的設定。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any

import requests
from dotenv import load_dotenv

MODEL_PROVIDER = "vllm"

# Muse Glimmer 1.5 的官方建議取樣值（https://dev.meta.ai/docs/muse-glimmer/settings）
MODEL_TEMPERATURE = 1.0
MODEL_TOP_P = 0.95
MODEL_TOP_K = 64
# 思考也算在 max_tokens 裡；在答案上限之外另外保留，避免思考用光後正文是空的
THINKING_MAX_TOKENS = 32768

_THINK_BLOCK = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_THINK_OPEN = re.compile(r"<think>.*\Z", flags=re.DOTALL | re.IGNORECASE)
_THINK_CLOSE = re.compile(r"\A.*</think>", flags=re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ModelSettings:
    url: str
    api_key: str
    model: str


def load_model_settings() -> ModelSettings:
    """讀取 MODEL_BASE_URL、MODEL_API_KEY、MODEL_NAME；vLLM 沒有設 --api-key 時 key 可留空。"""
    load_dotenv()
    base_url = os.getenv("MODEL_BASE_URL", "").strip().rstrip("/")
    model = os.getenv("MODEL_NAME", "").strip()
    missing = [name for name, value in (("MODEL_BASE_URL", base_url), ("MODEL_NAME", model)) if not value]
    if missing:
        raise ValueError(f"{', '.join(missing)} is required; set it in .env")
    if not base_url.endswith("/v1"):
        base_url += "/v1"
    return ModelSettings(
        url=f"{base_url}/chat/completions",
        api_key=os.getenv("MODEL_API_KEY", "").strip(),
        model=model,
    )


def post_chat(
    *,
    url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    timeout: float,
) -> dict[str, Any]:
    """送出一次 chat completion，回傳與非串流相同格式的 JSON；重試與否由呼叫端決定。

    max_tokens 只算答案。思考強度不指定，用模型預設值。
    用串流接收：端點前的 Cloudflare 約 125 秒沒收到資料就會切斷（524），長思考會超過。
    timeout 是整次請求的時間上限。
    """
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    deadline = time.monotonic() + timeout
    with requests.post(
        url,
        headers=headers,
        json={
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "top_p": MODEL_TOP_P,
            "top_k": MODEL_TOP_K,
            "max_tokens": max_tokens + THINKING_MAX_TOKENS,
            "stream": True,
            "stream_options": {"include_usage": True},
        },
        timeout=timeout,
        stream=True,
    ) as response:
        response.raise_for_status()
        return _collect_stream(response, deadline)


def _collect_stream(response: requests.Response, deadline: float) -> dict[str, Any]:
    """把串流片段組回一份完整回應；中途斷線、逾時或端點回報錯誤都算失敗，不回傳半截內容。"""
    result: dict[str, Any] = {}
    message = {"role": "assistant", "content": ""}
    finish_reason = None
    for line in response.iter_lines():
        if time.monotonic() > deadline:
            raise requests.exceptions.Timeout("Model stream exceeded the total timeout")
        if not line.startswith(b"data:"):
            continue
        data = line[len(b"data:") :].strip()
        if data == b"[DONE]":
            break
        chunk = json.loads(data)
        if "error" in chunk:
            raise requests.exceptions.ConnectionError(f"Model stream returned an error: {chunk['error']}")
        result.update({key: chunk[key] for key in ("id", "model", "usage") if chunk.get(key)})
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            for key in ("content", "reasoning_content", "reasoning"):
                if delta.get(key):
                    message[key] = message.get(key, "") + delta[key]
            finish_reason = choice.get("finish_reason") or finish_reason
    if finish_reason is None:
        raise requests.exceptions.ConnectionError("Model stream ended before the response was complete")
    return {**result, "choices": [{"message": message, "finish_reason": finish_reason}]}


def strip_thinking(text: str) -> str:
    """移除混在正文裡的 <think>；未閉合時後面全是思考，視為沒有正文。"""
    text = _THINK_BLOCK.sub("", text)
    text = _THINK_CLOSE.sub("", text)
    return _THINK_OPEN.sub("", text).strip()
