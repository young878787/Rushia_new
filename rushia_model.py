"""全專案共用的語言模型：一個 vLLM（OpenAI 相容）端點、一把 API key、一個模型名。

標點、翻譯、記憶整理與出題都走這裡；ASR 與 LightRAG 另有自己的設定。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

import requests
from dotenv import load_dotenv

MODEL_PROVIDER = "vllm"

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
    """送出一次 chat completion 並回傳原始 JSON；重試與否由呼叫端決定。"""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    response = requests.post(
        url,
        headers=headers,
        json={
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            # vLLM 會轉交給 chat template；不支援思考的模型會忽略。
            "chat_template_kwargs": {"enable_thinking": False},
        },
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def strip_thinking(text: str) -> str:
    """移除混在正文裡的 <think>；未閉合時後面全是思考，視為沒有正文。"""
    text = _THINK_BLOCK.sub("", text)
    text = _THINK_CLOSE.sub("", text)
    return _THINK_OPEN.sub("", text).strip()
