from __future__ import annotations

from google import genai

from ..config import PUNCTUATION_MODEL, GEMINI_PUNCTUATION_PROMPT_TEMPLATE


def _call_gemini_punctuation(
    text: str,
    gemini_client: genai.Client,
    model: str = PUNCTUATION_MODEL,
) -> str:
    """實際呼叫 Gemini API 的同步函式，供 async wrapper 使用。"""
    prompt = GEMINI_PUNCTUATION_PROMPT_TEMPLATE.format(text=text)
    response = gemini_client.models.generate_content(
        model=model,
        contents=prompt,
    )
    # 安全取得文字：Google GenAI SDK 在無文字/被 block 時可能拋出或回傳 None
    try:
        result = response.text
    except (AttributeError, ValueError) as e:
        raise ValueError(f"Failed to retrieve text from response: {e}") from e

    if not result or not result.strip():
        raise ValueError("Gemini returned empty or invalid text response")

    return result.strip()
