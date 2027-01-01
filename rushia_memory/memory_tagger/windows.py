"""記憶滾動視窗：規劃、prompt 與 work artifact。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rushia_memory.io import read_json, stable_text_id
from rushia_memory.schemas.constants import (
    MEMORY_CONTENT_TYPES,
    MEMORY_LEVELS,
    MEMORY_SPEECH_MODES,
    MEMORY_SUBJECT_ROLES,
    MEMORY_TEMPORAL_SCOPES,
    PRIMARY_ENTITY_ID,
)
from rushia_memory.translation.opencode import TranslationMemoryClient

MEMORY_WINDOW_SIZE = 15
MEMORY_WINDOW_STRIDE = 10
MAX_MEMORY_SUMMARY_CHARS = 360
MEMORY_EVIDENCE_FIELD = "text"
MEMORY_WINDOW_PROMPT_VERSION = "memory-rolling-window-v2-detail-guard"


def _configured_max_tokens(client: TranslationMemoryClient) -> int:
    value = getattr(client, "max_tokens", 3072)
    try:
        configured = int(value)
    except (TypeError, ValueError):
        configured = 3072
    return configured if configured > 0 else 3072


def select_memory_prompt_segments(bilingual_artifact: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    eligible: list[dict[str, Any]] = []
    for segment in bilingual_artifact.get("segments", []):
        if not isinstance(segment, dict) or segment.get("translation_status") != "ok":
            continue
        source_cleaning = segment.get("source_cleaning")
        guard = segment.get("memory_guard") or (
            source_cleaning.get("memory_guard") if isinstance(source_cleaning, dict) else None
        )
        if isinstance(guard, dict) and guard.get("skip_for_memory") is True:
            continue
        segment_index = segment.get("segment_index")
        if not _is_segment_index(segment_index):
            continue
        ja_text = str(segment.get("ja_text") or "")
        ja_raw_text = str(segment.get("ja_raw_text") or "")
        zh_tw_text = str(segment.get("zh_tw_text") or "")
        eligible.append(
            {
                "segment_index": segment_index,
                "timestamp": segment.get("timestamp"),
                "ja_text": ja_text,
                "ja_raw_text": ja_raw_text,
                "zh_tw_text": zh_tw_text,
                "truncation": {
                    "segment_index": segment_index,
                    "ja_text_original_chars": len(ja_text),
                    "ja_text_sent_chars": len(ja_text),
                    "ja_text_truncated": False,
                    "ja_raw_text_original_chars": len(ja_raw_text),
                    "ja_raw_text_sent_chars": len(ja_raw_text),
                    "ja_raw_text_truncated": False,
                    "zh_tw_text_original_chars": len(zh_tw_text),
                    "zh_tw_text_sent_chars": len(zh_tw_text),
                    "zh_tw_text_truncated": False,
                },
            }
        )
    indexes = [segment["segment_index"] for segment in eligible]
    if len(indexes) != len(set(indexes)):
        raise ValueError("eligible segments contain duplicate segment_index")
    return eligible, {
        "eligible_segment_count": len(eligible),
        "selected_segment_count": len(eligible),
        "unprocessed_segment_count": 0,
    }


def plan_memory_windows(eligible_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Plan full-coverage 15/10 windows by eligible-sequence position."""
    if not eligible_segments:
        return []
    windows: list[list[dict[str, Any]]] = []
    start = 0
    while True:
        end = min(start + MEMORY_WINDOW_SIZE, len(eligible_segments))
        current = eligible_segments[start:end]
        if not current:
            break
        windows.append(current)
        if end == len(eligible_segments):
            break
        start += MEMORY_WINDOW_STRIDE
    return [
        {
            "window_id": f"window-{ordinal:04d}",
            "eligible_start": (ordinal - 1) * MEMORY_WINDOW_STRIDE,
            "eligible_end": (ordinal - 1) * MEMORY_WINDOW_STRIDE + len(window),
            "segment_indexes": [segment["segment_index"] for segment in window],
            "segments": window,
        }
        for ordinal, window in enumerate(windows, start=1)
    ]


def _organize_system_prompt() -> str:
    return "\n".join(
        [
            "你是直播逐字稿的記憶整理器。只根據輸入 segments 回傳 JSON object。",
            "先判斷誰說、內容描述誰，以及是否為朗讀、轉述、玩笑、反諷、假設或角色扮演。",
            "逐一檢查每個 segment；不可因為只擷取重點而遺失任何具記憶價值的獨立細節。",
            "一個 item 只保留一個主要主張；不可把不同事實、偏好、情緒、事件、對象或時間壓成模糊泛稱。",
            "summary_zh_tw 必須保留主體、行為或狀態、對象、時間、條件、數量或程度等原文已明示的細節；只省略純口頭填充，不得省略改變語意的細節。",
            "若同一 segment 含有多個互相獨立的記憶主張，請分成多個 items；不要為了少輸出而合併。",
            "先判 content_type，再判 memory_level；語氣強烈或自信不等於 L3。",
            "觀眾、遊戲角色與第三方內容固定 L0；單次事件或當下情緒固定 L1。",
            "單次偏好、習慣、關係、目標與人格或風格暗示最高 L2。",
            "procedural_style 不得由單一來源輸出 L3。",
            "L3 只允許清楚直接自述的客觀人物事實或完整歷史事件；跨場門檻交由程式驗證。",
            "subject_role 只能是 primary、external、unknown；本直播的主講者潤羽露西亞一律是 primary。",
            "speech_mode 只能是 direct_self_report、direct_statement、quoted_external_statement、paraphrase、joke_or_irony、hypothetical、roleplay、unknown。",
            "temporal_scope 只能是 this_stream、current_period、past、historical、long_term、unknown。",
            "每個 item 必須引用輸入中的真實 segment_index；沒有證據時不要輸出人物記憶，可輸出 L0 並說明原因。",
            "人物關係是高風險資訊：只有來源明確說出兩個人物的關係、合作、親屬、交往或衝突時才可記錄；稱呼、語氣、送禮、同框、提到名字、觀眾留言或常識都不是關係證據。",
            "不可捏造人物關係、親密程度、戀愛、家人、朋友、同事、敵對或合作關係；代詞或對象不明時使用 unknown/L0，不能猜測人物。",
            "content_type=social_relation 必須由 evidence_segment_indexes 指向明示關係的原文；若沒有明示證據，改成 L0 exclusion_reason，不得輸出關係主張。",
            "不要合併相似主張、不要解決矛盾、不要覆寫過去狀態、不要新增原文沒有的因果。",
            "不要把 ja_raw_text、ja_text 或 zh_tw_text 以外的知識帶入結果；完整文字都必須視為可用證據，不可假定未送入模型的段落內容。",
            "valid_from、valid_to 只有在 evidence 原文明示日期或時間時才可輸出；不得填入今天日期、推定日期或預設日期，沒有明示就省略。",
            "context_scope 只能是一句繁體中文情境描述（例如『直播中對特定觀眾的即時感謝與道別』），描述這筆記憶在什麼脈絡下產生；不可使用英文短標籤（如 live_streaming、career_history）、單一英文詞、分類代號或 enum 值。",
            "回應只能有 stream_summary_zh_tw 和 items。items 欄位只可使用 summary_zh_tw、content_type、memory_level、subject_role、speech_mode、temporal_scope、evidence_segment_indexes、context_scope、valid_from、valid_to、inference_type、exclusion_reason、classification_reason。",
            "不可輸出 ID、source、evidence_refs、field、title、predicate、object、分數、tag、entity、graph、review、persona、merge 或 conflict 欄位，也不要輸出 chain-of-thought 或說明文字。",
        ]
    )


def _window_messages(segments: list[dict[str, Any]]) -> list[dict[str, str]]:
    prompt_segments = [
        {
            key: value
            for key, value in segment.items()
            if key in {"segment_index", "timestamp", "ja_raw_text", "ja_text", "zh_tw_text"}
        }
        for segment in segments
    ]
    return [
        {"role": "system", "content": _organize_system_prompt()},
        {
            "role": "user",
            "content": json.dumps(
                {
                    "primary_entity": PRIMARY_ENTITY_ID,
                    "allowed_content_types": list(MEMORY_CONTENT_TYPES),
                    "allowed_memory_levels": list(MEMORY_LEVELS),
                    "allowed_subject_roles": list(MEMORY_SUBJECT_ROLES),
                    "allowed_speech_modes": list(MEMORY_SPEECH_MODES),
                    "allowed_temporal_scopes": list(MEMORY_TEMPORAL_SCOPES),
                    "output_limits": {"summary_chars": MAX_MEMORY_SUMMARY_CHARS},
                    "input_text_policy": "完整傳送 ja_raw_text、ja_text、zh_tw_text，不截斷",
                    "relationship_policy": "人物關係必須由同一 evidence segment 的原文明示，不可推測",
                    "deterministic_defaults": {
                        "primary_subject_id": PRIMARY_ENTITY_ID,
                        "evidence_field": MEMORY_EVIDENCE_FIELD,
                        "retrieval_subject_id": PRIMARY_ENTITY_ID,
                    },
                    "segments": prompt_segments,
                },
                ensure_ascii=False,
            ),
        },
    ]


class RollingWindowMemoryError(RuntimeError):
    def __init__(self, message: str, *, work_report: dict[str, Any]) -> None:
        super().__init__(message)
        self.work_report = work_report


def _default_work_root(memory_artifact_path: str | None, bilingual_artifact: dict[str, Any]) -> Path:
    if memory_artifact_path:
        path = Path(memory_artifact_path)
        parts = path.parts
        if "memory" in parts:
            memory_index = parts.index("memory")
            return Path(*parts[: memory_index + 1]) / "work"
    bilingual_path = Path(str(bilingual_artifact.get("bilingual_path") or "data/translated/stream.bilingual.json"))
    return bilingual_path.parent.parent / "memory" / "work"


def _work_source_key(bilingual_artifact: dict[str, Any]) -> str:
    return f"source-{stable_text_id(_source_key(bilingual_artifact), length=20)}"


def _window_contract(
    bilingual_artifact: dict[str, Any], eligible_segments: list[dict[str, Any]], client: TranslationMemoryClient
) -> dict[str, Any]:
    eligible_fingerprint = stable_text_id(
        *(
            f"{segment['segment_index']}:{segment.get('ja_raw_text', '')}:{segment['ja_text']}:{segment['zh_tw_text']}"
            for segment in eligible_segments
        ),
        length=24,
    )
    return {
        "source_path": bilingual_artifact.get("source_path"),
        "input_fingerprint": bilingual_artifact.get("input_fingerprint"),
        "eligible_segment_fingerprint": eligible_fingerprint,
        "window_size": MEMORY_WINDOW_SIZE,
        "stride": MEMORY_WINDOW_STRIDE,
        "overlap": MEMORY_WINDOW_SIZE - MEMORY_WINDOW_STRIDE,
        "prompt_version": MEMORY_WINDOW_PROMPT_VERSION,
        "prompt_fingerprint": stable_text_id(_organize_system_prompt(), length=24),
        "prompt_text_policy": "full_source_text_v1",
        "provider_model_contract": {
            "client_type": f"{type(client).__module__}.{type(client).__qualname__}",
            "url": str(getattr(client, "url", "")),
            "model": str(getattr(client, "model", "")),
            "thinking": str(getattr(client, "thinking", "")),
            "temperature": str(getattr(client, "temperature", "")),
            "max_tokens": _configured_max_tokens(client),
        },
    }


def _read_reusable_window(path: Path, *, contract: dict[str, Any], window: dict[str, Any]) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = read_json(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("status") != "success":
        return None
    if data.get("contract") != contract or data.get("window_id") != window["window_id"]:
        return None
    if data.get("segment_indexes") != window["segment_indexes"]:
        return None
    accepted = data.get("accepted_items")
    if not isinstance(accepted, list) or not all(isinstance(item, dict) for item in accepted):
        return None
    return data


def _build_window_work_artifact(
    bilingual_artifact: dict[str, Any], *, contract: dict[str, Any], window: dict[str, Any], normalized: dict[str, Any]
) -> dict[str, Any]:
    truncation = [segment["truncation"] for segment in window["segments"]]
    rejected = normalized["rejected_items"]
    return {
        "schema_version": 1,
        "artifact_type": "memory_window_work",
        "status": "success",
        "source_path": bilingual_artifact.get("source_path"),
        "input_fingerprint": bilingual_artifact.get("input_fingerprint"),
        "contract": contract,
        "window_id": window["window_id"],
        "segment_indexes": window["segment_indexes"],
        "truncation": truncation,
        "truncated_segment_count": sum(
            any(item.get(field) is True for field in ("ja_text_truncated", "ja_raw_text_truncated", "zh_tw_text_truncated"))
            for item in truncation
        ),
        "stream_summary_zh_tw": normalized["stream_summary_zh_tw"],
        "raw_candidate_count": normalized["raw_candidate_count"],
        "accepted_item_count": len(normalized["items"]),
        "rejected_item_count": len(rejected),
        "rejected_items": rejected,
        "response_truncated": False,
        "schema_valid": True,
        "evidence_valid": not any(
            item["reason_code"] in {"evidence_invalid", "relationship_evidence_missing"} for item in rejected
        ),
        "accepted_items": normalized["items"],
    }


def _build_failed_window_work_artifact(
    bilingual_artifact: dict[str, Any], *, contract: dict[str, Any], window: dict[str, Any], exc: Exception
) -> dict[str, Any]:
    truncation = [segment["truncation"] for segment in window["segments"]]
    return {
        "schema_version": 1,
        "artifact_type": "memory_window_work",
        "status": "failed",
        "source_path": bilingual_artifact.get("source_path"),
        "input_fingerprint": bilingual_artifact.get("input_fingerprint"),
        "contract": contract,
        "window_id": window["window_id"],
        "segment_indexes": window["segment_indexes"],
        "truncation": truncation,
        "truncated_segment_count": sum(
            any(item.get(field) is True for field in ("ja_text_truncated", "ja_raw_text_truncated", "zh_tw_text_truncated"))
            for item in truncation
        ),
        "error_type": type(exc).__name__,
        "error": str(exc),
        "response_truncated": False,
        "schema_valid": False,
        "evidence_valid": False,
    }


def _build_work_report(
    windows: list[dict[str, Any]], *, failed_windows: list[str], uncovered_segment_indexes: list[int]
) -> dict[str, Any]:
    return {
        "window_count": len(windows) + len(failed_windows),
        "successful_window_count": len(windows),
        "failed_window_ids": failed_windows,
        "uncovered_segment_indexes": uncovered_segment_indexes,
        "truncated_segment_count": sum(int(window.get("truncated_segment_count") or 0) for window in windows),
        "raw_candidate_count": sum(int(window.get("raw_candidate_count") or 0) for window in windows),
        "accepted_item_count": sum(int(window.get("accepted_item_count") or 0) for window in windows),
        "rejected_item_count": sum(int(window.get("rejected_item_count") or 0) for window in windows),
    }


def _is_segment_index(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _source_key(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "").replace("\\", "/")
    input_fingerprint = str(bilingual_artifact.get("input_fingerprint") or "")
    return "|".join(part for part in (source_path, input_fingerprint) if part) or "stream"


def _default_memory_artifact_key(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "stream.json").replace("\\", "/")
    return source_path.removesuffix(".json") + ".memory.json"
