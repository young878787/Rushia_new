from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

import requests
from dotenv import load_dotenv


@dataclass(frozen=True)
class TranslationMemoryClient:
    api_key: str
    url: str
    model: str
    thinking: str = "disabled"
    timeout: float = 180.0
    max_tokens: int = 4096
    temperature: float = 0.1

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 2048) -> dict[str, Any]:
        response = requests.post(
            self.url,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "messages": messages,
                "temperature": self.temperature,
                "max_tokens": max_tokens,
                "thinking": {"type": self.thinking},
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"OpenCode returned unexpected response shape: {data}") from exc
        return parse_json_response(str(content))


def create_client_from_env() -> TranslationMemoryClient:
    load_dotenv()
    api_key = os.getenv("OPENCODE_GO_API_KEY")
    if not api_key:
        raise ValueError("OPENCODE_GO_API_KEY is required")
    return TranslationMemoryClient(
        api_key=api_key,
        url=os.getenv("OPENCODE_GO_CHAT_COMPLETIONS_URL", "https://opencode.ai/zen/go/v1/chat/completions"),
        model=os.getenv(
            "TRANSLATION_MODEL",
            os.getenv(
                "OPENCODE_TRANSLATION_MODEL",
                os.getenv("PUNCTUATION_MODEL", os.getenv("OPENCODE_GO_PUNCTUATION_MODEL", "deepseek-v4-flash")),
            ),
        ),
        thinking=os.getenv("TRANSLATION_THINKING", os.getenv("OPENCODE_GO_THINKING", "disabled")),
        timeout=float(os.getenv("TRANSLATION_TIMEOUT", os.getenv("OPENCODE_GO_TIMEOUT", "180"))),
        max_tokens=int(os.getenv("TRANSLATION_MAX_TOKENS", os.getenv("OPENCODE_GO_MAX_TOKENS", "4096"))),
        temperature=0.1,
    )


def parse_json_response(content: str) -> dict[str, Any]:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if match:
        cleaned = match.group(0)
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("OpenCode JSON response must be an object")
    return data


def translate_segment(
    client: TranslationMemoryClient,
    segment: dict[str, Any],
    *,
    glossary_hits: list[dict[str, str]],
) -> dict[str, Any]:
    messages = [
        {
            "role": "system",
            "content": (
                "你是日文 VTuber 直播轉錄的繁體中文翻譯器。\n"
                "只做忠實翻譯，不摘要、不補充、不評論、不修正事實。\n"
                "優先採用 glossary 的固定譯名。只回傳 JSON object。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "required_schema": {
                        "zh_tw_text": "繁體中文翻譯",
                        "translation_status": "ok|needs_review",
                    },
                    "glossary_hits": glossary_hits,
                    "ja_text": segment.get("text", ""),
                    "ja_raw_text": segment.get("raw_text", ""),
                },
                ensure_ascii=False,
            ),
        },
    ]
    requested_max_tokens = max(512, len(segment.get("text", "")) * 3)
    result = client.chat_json(messages, max_tokens=min(client.max_tokens, requested_max_tokens))
    zh_tw_text = str(result.get("zh_tw_text") or "").strip()
    if not zh_tw_text:
        raise ValueError("Translation response missing zh_tw_text")
    status = str(result.get("translation_status") or "ok")
    if status not in {"ok", "needs_review"}:
        status = "needs_review"
    return {"zh_tw_text": zh_tw_text, "translation_status": status}
