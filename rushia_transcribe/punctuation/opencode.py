from __future__ import annotations

import os
import re

import requests

from ..config import (
    PUNCTUATION_MODEL,
    OPENCODE_GO_THINKING,
    OPENCODE_GO_MAX_TOKENS,
    OPENCODE_GO_TIMEOUT,
    OPENCODE_GO_TEMPERATURE,
)

from .client import PunctuationClient


def _build_opencode_punctuation_messages(text: str) -> list[dict[str, str]]:
    """建立 OpenCode Go 專用 prompt，讓模型只做日文 ASR 標點後處理。"""
    return [
        {
            "role": "system",
            "content": (
                "あなたは日本語ASRテキスト専用の句読点復元エンジンです。\n"
                "入力はVTuber配信・歌枠・雑談の音声書き起こしです。"
                "聞こえた語句を保ったまま、読みやすくなる最小限の句読点だけを挿入してください。\n\n"
                "【厳守するルール】\n"
                "・入力の文字、語順、表記、言い淀み、名前、固有名詞を変更しない\n"
                "・語句の追加、削除、置換、誤字修正、漢字変換、かな変換をしない\n"
                "・翻訳、要約、説明、注釈、前置き、見出し、タグ、ラベルを出力しない\n"
                "・改行を追加しない。1行のテキストとして返す\n"
                "・出力は句読点を付けた本文のみ\n\n"
                "【追加してよい文字】\n"
                "・句点: 。\n"
                "・読点: 、\n"
                "・疑問符: ？\n"
                "・感嘆符: ！\n"
                "・省略記号: …\n\n"
                "【句読点の付け方】\n"
                "・文末、強い感情、疑問、呼びかけ、話題転換に自然な句読点を入れる\n"
                "・読点（、）は息継ぎ、並列、呼びかけ、長い修飾の切れ目にだけ入れる\n"
                "・短い文節ごとに読点を機械的に入れすぎない\n"
                "・名前や『ありがとう』が連続する箇所は、列挙として自然に区切る\n\n"
                "【例1】\n"
                "入力: 今日は天気がいいから公園に行こうと思ったけど結局家にいることにした\n"
                "出力: 今日は天気がいいから、公園に行こうと思ったけど、結局家にいることにした。\n\n"
                "【例2】\n"
                "入力: あとありがとうつぼめちゃんちょっと待ってねよしアクトちゃんありがとうエンキちゃんありがとう\n"
                "出力: あと、ありがとう、つぼめちゃん。ちょっと待ってね。よし、アクトちゃんありがとう、エンキちゃんありがとう。"
            ),
        },
        {
            "role": "user",
            "content": (
                "以下のASRテキストに日本語の句読点（。、！？…）だけを必要最小限で追加してください。\n"
                "文字・語順・表記は変更せず、改行・説明・ラベルは出力しないでください。\n"
                "句読点を付けた本文のみを返してください。\n\n"
                "<input>\n"
                f"{text}\n"
                "</input>"
            ),
        },
    ]


def _clean_opencode_punctuation_output(result: str) -> str:
    """清理模型偶爾附帶的 label、tag 或 fenced block。"""
    cleaned = result.strip()

    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    output_match = re.search(r"<output>\s*(.*?)\s*</output>", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if output_match:
        cleaned = output_match.group(1).strip()

    label_patterns = (
        r"^【出力】\s*",
        r"^出力[:：]\s*",
        r"^Output[:：]\s*",
        r"^Result[:：]\s*",
    )
    for pattern in label_patterns:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE).strip()

    if "【出力】" in cleaned:
        cleaned = cleaned.rsplit("【出力】", 1)[-1].strip()

    return cleaned


def _call_opencode_punctuation(
    text: str,
    punctuation_client: PunctuationClient,
    model: str = PUNCTUATION_MODEL,
) -> str:
    """呼叫 OpenCode Go 的 OpenAI-compatible chat completions API。"""
    if not punctuation_client.opencode_api_key:
        raise ValueError("OPENCODE_GO_API_KEY is required for opencode punctuation")

    max_tokens = max(256, min(OPENCODE_GO_MAX_TOKENS, int(len(text) * 2.5) + 256))
    response = requests.post(
        punctuation_client.opencode_url,
        headers={
            "Authorization": f"Bearer {punctuation_client.opencode_api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": _build_opencode_punctuation_messages(text),
            "temperature": OPENCODE_GO_TEMPERATURE,
            "max_tokens": max_tokens,
            "thinking": {"type": OPENCODE_GO_THINKING},
        },
        timeout=OPENCODE_GO_TIMEOUT,
    )
    response.raise_for_status()
    data = response.json()

    try:
        result = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"OpenCode returned unexpected response shape: {data}") from exc

    if not result or not str(result).strip():
        raise ValueError("OpenCode returned empty or invalid text response")

    cleaned_result = _clean_opencode_punctuation_output(str(result))
    if not cleaned_result:
        raise ValueError("OpenCode returned empty text after cleanup")

    return cleaned_result
