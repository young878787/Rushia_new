from __future__ import annotations

from dataclasses import dataclass
import json
import os
from typing import Any

import requests
from dotenv import load_dotenv


class OpenCodeQuestionResponseError(ValueError):
    """OpenCode 回應不符合 benchmark candidate contract。"""

    def __init__(self, message: str, *, diagnostics: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics or {}


@dataclass(frozen=True)
class OpenCodeQuestionClient:
    """只供產生候選題目與翻譯草稿；任何輸出仍須人工 freeze。"""

    api_key: str
    url: str
    model: str = "deepseek-v4-pro"
    thinking: str = "disabled"
    timeout: float = 180.0
    temperature: float = 0.1

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 4096) -> dict[str, Any]:
        try:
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
        except requests.RequestException as exc:
            raise OpenCodeQuestionResponseError(
                f"OpenCode request failed: {exc.__class__.__name__}",
                diagnostics={
                    "failure_kind": "request_error",
                    "exception_type": exc.__class__.__name__,
                    "model": self.model,
                },
            ) from exc

        try:
            payload = response.json()
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise OpenCodeQuestionResponseError(
                "OpenCode returned an unexpected response shape",
                diagnostics={
                    "failure_kind": "unexpected_response_shape",
                    "model": self.model,
                    "status_code": response.status_code,
                },
            ) from exc
        return parse_single_json_object(str(content or ""))


def create_question_client_from_env() -> OpenCodeQuestionClient:
    """建立 benchmark 專用 OpenCode client，預設使用使用者指定的 deepseek-v4-pro。"""

    load_dotenv()
    api_key = os.getenv("OPENCODE_GO_API_KEY")
    if not api_key:
        raise ValueError("OPENCODE_GO_API_KEY is required for candidate generation")
    return OpenCodeQuestionClient(
        api_key=api_key,
        url=os.getenv("OPENCODE_GO_CHAT_COMPLETIONS_URL", "https://opencode.ai/zen/go/v1/chat/completions"),
        model=os.getenv("RAG_EVAL_MODEL", os.getenv("OPENCODE_RAG_EVAL_MODEL", "deepseek-v4-pro")),
        thinking=os.getenv("RAG_EVAL_THINKING", os.getenv("OPENCODE_GO_THINKING", "disabled")),
        timeout=float(os.getenv("RAG_EVAL_TIMEOUT", os.getenv("OPENCODE_GO_TIMEOUT", "180"))),
        temperature=0.1,
    )


def parse_single_json_object(content: str) -> dict[str, Any]:
    """只接受一個 JSON object；不從雜訊或多個 object 中猜答案。"""

    cleaned = content.strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        first_newline = cleaned.find("\n")
        if first_newline < 0:
            raise OpenCodeQuestionResponseError("OpenCode fenced response has no JSON payload")
        cleaned = cleaned[first_newline + 1 : -3].strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise OpenCodeQuestionResponseError(
            "OpenCode response must contain exactly one JSON object",
            diagnostics={"failure_kind": "json_decode_error", "json_error": str(exc)},
        ) from exc
    if not isinstance(parsed, dict):
        raise OpenCodeQuestionResponseError(
            "OpenCode response JSON must be an object",
            diagnostics={"failure_kind": "non_object_json", "parsed_type": type(parsed).__name__},
        )
    return parsed
