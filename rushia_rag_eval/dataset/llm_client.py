from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

import requests

from rushia_model import MODEL_TEMPERATURE, load_model_settings, post_chat, strip_thinking


class QuestionResponseError(ValueError):
    """模型回應不符合 benchmark candidate contract。"""

    def __init__(self, message: str, *, diagnostics: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics or {}


@dataclass(frozen=True)
class QuestionClient:
    """只供產生候選題目與翻譯草稿；任何輸出仍須人工 freeze。"""

    api_key: str
    url: str
    model: str
    timeout: float = 600.0
    temperature: float = MODEL_TEMPERATURE

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 4096) -> dict[str, Any]:
        try:
            payload = post_chat(
                url=self.url,
                api_key=self.api_key,
                model=self.model,
                messages=messages,
                temperature=self.temperature,
                max_tokens=max_tokens,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise QuestionResponseError(
                f"Model request failed: {exc.__class__.__name__}",
                diagnostics={
                    "failure_kind": "request_error",
                    "exception_type": exc.__class__.__name__,
                    "model": self.model,
                },
            ) from exc

        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise QuestionResponseError(
                "Model returned an unexpected response shape",
                diagnostics={
                    "failure_kind": "unexpected_response_shape",
                    "model": self.model,
                },
            ) from exc
        return parse_single_json_object(strip_thinking(str(content or "")))


def create_question_client_from_env() -> QuestionClient:
    """以全專案共用的模型建立出題 client。"""

    settings = load_model_settings()
    return QuestionClient(api_key=settings.api_key, url=settings.url, model=settings.model)


def parse_single_json_object(content: str) -> dict[str, Any]:
    """只接受一個 JSON object；不從雜訊或多個 object 中猜答案。"""

    cleaned = content.strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        first_newline = cleaned.find("\n")
        if first_newline < 0:
            raise QuestionResponseError("Model fenced response has no JSON payload")
        cleaned = cleaned[first_newline + 1 : -3].strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise QuestionResponseError(
            "Model response must contain exactly one JSON object",
            diagnostics={"failure_kind": "json_decode_error", "json_error": str(exc)},
        ) from exc
    if not isinstance(parsed, dict):
        raise QuestionResponseError(
            "Model response JSON must be an object",
            diagnostics={"failure_kind": "non_object_json", "parsed_type": type(parsed).__name__},
        )
    return parsed
