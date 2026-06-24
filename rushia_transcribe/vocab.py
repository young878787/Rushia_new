from __future__ import annotations

import json
from pathlib import Path

from .config import ASR_SYSTEM_PROMPT


def load_asr_vocab_terms(vocab_path: Path, limit: int) -> list[str]:
    """
    從 ja/zh 詞彙對照表讀取 ASR 用日文詞彙。
    ASR 只使用 ja 欄位，避免 zh 對照污染「輸出日文原文」的任務。
    """
    if limit <= 0:
        return []

    if not vocab_path.exists():
        print(f"⚠️ ASR 詞彙表不存在，略過：{vocab_path}")
        return []

    try:
        data = json.loads(vocab_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"⚠️ ASR 詞彙表 JSON 格式錯誤，略過：{exc}")
        return []

    if not isinstance(data, list):
        print("⚠️ ASR 詞彙表格式不是 list，略過")
        return []

    terms: list[str] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        term = str(item.get("ja", "")).strip()
        if not term or term in seen:
            continue
        terms.append(term)
        seen.add(term)
        if len(terms) >= limit:
            break

    return terms


def build_asr_system_prompt(vocab_terms: list[str]) -> str:
    """依詞彙表建立 ASR system prompt。"""
    if not vocab_terms:
        return ASR_SYSTEM_PROMPT

    vocab_lines = "\n".join(vocab_terms)
    return (
        f"{ASR_SYSTEM_PROMPT}\n"
        "以下は認識精度を上げるための候補表記です。"
        "候補表記そのもの、見出し、リストは出力しないでください。\n"
        f"{vocab_lines}"
    )
