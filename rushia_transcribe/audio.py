from __future__ import annotations

import base64
import wave
from pathlib import Path
from typing import Any

from .config import ASR_MAX_TOKENS


def get_audio_duration(wav_path: Path) -> float:
    """回傳音檔總秒數（使用 wave 讀取標頭，不載入整個音檔）。"""
    with wave.open(str(wav_path), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        return frames / rate


def build_audio_content(audio_path: Path) -> dict:
    """
    讀取本地 wav 音檔並進行 base64 編碼，回傳 input_audio content dict。
    """
    audio_bytes = Path(audio_path).read_bytes()
    audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")

    return {
        "type": "input_audio",
        "input_audio": {
            "data": audio_b64,
            "format": "wav",
        },
    }


def build_asr_request_payload(
    audio_content: dict[str, Any],
    system_prompt: str,
    temperature: float,
) -> dict[str, Any]:
    """建立 vLLM OpenAI-compatible chat completions payload。"""
    return {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": [audio_content]},
        ],
        "temperature": temperature,
        "max_tokens": ASR_MAX_TOKENS,
    }
