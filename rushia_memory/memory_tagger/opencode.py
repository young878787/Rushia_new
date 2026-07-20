from __future__ import annotations

import json
from typing import Any

from rushia_memory.io import stable_text_id
from rushia_memory.schemas.constants import (
    MEMORY_CONTENT_TYPES,
    MEMORY_LEVELS,
    MEMORY_SPEECH_MODES,
    MEMORY_SUBJECT_ROLES,
    MEMORY_TEMPORAL_SCOPES,
    PRIMARY_ENTITY_ID,
)
from rushia_memory.translation.opencode import TranslationMemoryClient


MAX_MEMORY_ITEMS = 5
MAX_MEMORY_PROMPT_SEGMENTS = 12
MAX_MEMORY_PROMPT_TEXT_CHARS = 500
MAX_MEMORY_SUMMARY_CHARS = 180
MEMORY_EVIDENCE_FIELD = "text"

_TOP_LEVEL_FIELDS = frozenset({"stream_summary_zh_tw", "items"})
_REQUIRED_ITEM_FIELDS = frozenset(
    {
        "summary_zh_tw",
        "memory_level",
        "subject_role",
        "speech_mode",
        "temporal_scope",
        "evidence_segment_indexes",
    }
)
_OPTIONAL_ITEM_FIELDS = frozenset(
    {
        "content_type",
        "context_scope",
        "valid_from",
        "valid_to",
        "inference_type",
        "exclusion_reason",
        "classification_reason",
    }
)
_ITEM_FIELDS = _REQUIRED_ITEM_FIELDS | _OPTIONAL_ITEM_FIELDS

# The model occasionally uses conversational labels even though the persisted
# contract uses the three canonical role values.  Keep this mapping deliberately
# small: it repairs unambiguous aliases without turning arbitrary model output
# into a retrieval-eligible primary claim.
_SUBJECT_ROLE_ALIASES = {
    "self": "primary",
    "speaker": "primary",
    "host": "primary",
    "streamer": "primary",
    "primary_subject": "primary",
    "主播": "primary",
    "本人": "primary",
    "露西亞": "primary",
    "潤羽露西亞": "primary",
    "潤羽るしあ": "primary",
    "viewer": "external",
    "audience": "external",
    "third_party": "external",
    "third-party": "external",
    "觀眾": "external",
    "第三方": "external",
    "unclear": "unknown",
    "unsure": "unknown",
    "未知": "unknown",
    "不明": "unknown",
}


def organize_stream_memory(
    client: TranslationMemoryClient,
    bilingual_artifact: dict[str, Any],
    context_pack: dict[str, Any] | None = None,
    *,
    memory_artifact_path: str | None = None,
) -> dict[str, Any]:
    """Organize one stream with a single, evidence-bound model request."""
    del context_pack  # The v2 request deliberately excludes prior memory/persona context.
    selected_segments, selection_counts = select_memory_prompt_segments(bilingual_artifact)
    source_key = _source_key(bilingual_artifact)
    artifact_key = memory_artifact_path or _default_memory_artifact_key(bilingual_artifact)
    result = client.chat_json(
        [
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
                        "output_limits": {
                            "max_items": MAX_MEMORY_ITEMS,
                            "summary_chars": MAX_MEMORY_SUMMARY_CHARS,
                        },
                        "deterministic_defaults": {
                            "primary_subject_id": PRIMARY_ENTITY_ID,
                            "evidence_field": MEMORY_EVIDENCE_FIELD,
                            "retrieval_subject_id": PRIMARY_ENTITY_ID,
                        },
                        "segments": selected_segments,
                    },
                    ensure_ascii=False,
                ),
            },
        ],
        max_tokens=3072,
    )
    normalized = normalize_memory_payload(
        result,
        source_key=source_key,
        memory_artifact_path=artifact_key,
        selected_segments=selected_segments,
    )
    return {**normalized, **selection_counts}


def tag_stream_memory(
    client: TranslationMemoryClient,
    bilingual_artifact: dict[str, Any],
    stream_summary: dict[str, Any],
    context_pack: dict[str, Any],
) -> dict[str, Any]:
    """Deprecated compatibility name; v2 never consumes ``stream_summary``."""
    del stream_summary
    return organize_stream_memory(client, bilingual_artifact, context_pack)


def summarize_stream(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """The v1 standalone summary call is intentionally unavailable in v2."""
    del args, kwargs
    raise RuntimeError("stream summaries are produced by organize_stream_memory")


def normalize_memory_payload(
    payload: dict[str, Any],
    *,
    source_key: str,
    memory_artifact_path: str,
    selected_segments: list[dict[str, Any]],
) -> dict[str, Any]:
    """Validate a minimal v2 LLM response and build deterministic item records."""
    if not isinstance(payload, dict):
        raise ValueError("memory response must be a JSON object")
    _reject_unknown_fields(payload, _TOP_LEVEL_FIELDS, "memory response")
    summary = _required_text(payload, "stream_summary_zh_tw", "memory response")
    if len(summary) > MAX_MEMORY_SUMMARY_CHARS:
        raise ValueError("stream_summary_zh_tw exceeds configured length")
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("memory response items must be a list")
    if len(raw_items) > MAX_MEMORY_ITEMS:
        raise ValueError(f"memory response items exceeds max_items={MAX_MEMORY_ITEMS}")

    selected_indexes = {
        segment["segment_index"]
        for segment in selected_segments
        if isinstance(segment, dict) and _is_segment_index(segment.get("segment_index"))
    }
    if not selected_indexes and raw_items:
        raise ValueError("memory response contains items without selected segments")

    items = [
        _normalize_item(
            item,
            item_index=index,
            memory_artifact_path=memory_artifact_path,
            selected_indexes=selected_indexes,
        )
        for index, item in enumerate(raw_items)
    ]
    return {"stream_summary_zh_tw": summary, "items": items}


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
        eligible.append(
            {
                "segment_index": segment_index,
                "timestamp": segment.get("timestamp"),
                "ja_text": _truncate_text(str(segment.get("ja_text") or ""), MAX_MEMORY_PROMPT_TEXT_CHARS),
                "zh_tw_text": _truncate_text(str(segment.get("zh_tw_text") or ""), MAX_MEMORY_PROMPT_TEXT_CHARS),
            }
        )
    selected = eligible[:MAX_MEMORY_PROMPT_SEGMENTS]
    return selected, {
        "eligible_segment_count": len(eligible),
        "selected_segment_count": len(selected),
        "unprocessed_segment_count": len(eligible) - len(selected),
    }


def _normalize_item(
    raw_item: Any,
    *,
    item_index: int,
    memory_artifact_path: str,
    selected_indexes: set[int],
) -> dict[str, Any]:
    if not isinstance(raw_item, dict):
        raise ValueError(f"memory item must be an object: index={item_index}")
    _reject_unknown_fields(raw_item, _ITEM_FIELDS, f"memory item index={item_index}")
    missing = sorted(_REQUIRED_ITEM_FIELDS - raw_item.keys())
    if missing:
        raise ValueError(f"memory item missing required fields: index={item_index} fields={','.join(missing)}")

    summary = _required_text(raw_item, "summary_zh_tw", f"memory item index={item_index}")
    if len(summary) > MAX_MEMORY_SUMMARY_CHARS:
        raise ValueError(f"memory item summary_zh_tw exceeds configured length: index={item_index}")
    subject_role = _subject_role_value(raw_item.get("subject_role"), item_index)
    speech_mode = _enum_value(raw_item.get("speech_mode"), MEMORY_SPEECH_MODES, "speech_mode", item_index)
    temporal_scope = _enum_value(raw_item.get("temporal_scope"), MEMORY_TEMPORAL_SCOPES, "temporal_scope", item_index)
    requested_level = _enum_value(raw_item.get("memory_level"), MEMORY_LEVELS, "memory_level", item_index)
    content_type = _optional_enum_value(raw_item.get("content_type"), MEMORY_CONTENT_TYPES, "content_type", item_index)
    if requested_level != "L0" and content_type is None:
        raise ValueError(f"memory item content_type is required above L0: index={item_index}")
    if requested_level == "L0" and content_type is None and not (
        _optional_text(raw_item.get("exclusion_reason"))
        or _optional_text(raw_item.get("classification_reason"))
    ):
        raise ValueError(f"memory item L0 without content_type needs a reason: index={item_index}")

    evidence_indexes = _normalize_evidence_indexes(raw_item.get("evidence_segment_indexes"), selected_indexes, item_index)
    memory_level, needs_review = _gate_memory_level(
        requested_level,
        content_type=content_type,
        subject_role=subject_role,
        speech_mode=speech_mode,
    )
    normalized: dict[str, Any] = {
        "memory_id": (
            f"{stable_text_id(memory_artifact_path, item_index, summary, *evidence_indexes)}-m{item_index:04d}"
        ),
        "summary_zh_tw": summary,
        "memory_level": memory_level,
        "subject_role": subject_role,
        "speech_mode": speech_mode,
        "temporal_scope": temporal_scope,
        "evidence_refs": [
            {"segment_index": segment_index, "field": MEMORY_EVIDENCE_FIELD}
            for segment_index in evidence_indexes
        ],
        "needs_review": needs_review,
    }
    if content_type is not None:
        normalized["content_type"] = content_type
    if subject_role == "primary" and memory_level != "L0":
        normalized["subject_id"] = PRIMARY_ENTITY_ID
    for field in _OPTIONAL_ITEM_FIELDS - {"content_type"}:
        value = _optional_text(raw_item.get(field))
        if value:
            normalized[field] = value
    return normalized


def _gate_memory_level(
    requested_level: str,
    *,
    content_type: str | None,
    subject_role: str,
    speech_mode: str,
) -> tuple[str, bool]:
    if subject_role != "primary" or content_type == "external_content":
        return "L0", False
    level = requested_level
    if content_type in {"interaction_episode", "affective_state"} and level in {"L2", "L3"}:
        level = "L1"
    if content_type in {"preference", "social_relation", "procedural_style"} and level == "L3":
        level = "L2"
    if level == "L3" and (
        speech_mode != "direct_self_report"
        or content_type not in {"persona_fact", "autobiographical_episode"}
    ):
        return "L2", True
    return level, False


def _organize_system_prompt() -> str:
    return "\n".join(
        [
            "你是直播逐字稿的記憶整理器。只根據輸入 segments 回傳 JSON object。",
            "先判斷誰說、內容描述誰，以及是否為朗讀、轉述、玩笑、反諷、假設或角色扮演。",
            "一個 item 只保留一個主要重點；不可混合事實、偏好、情緒、事件或因果。",
            "先判 content_type，再判 memory_level；語氣強烈或自信不等於 L3。",
            "觀眾、遊戲角色與第三方內容固定 L0；單次事件或當下情緒固定 L1。",
            "單次偏好、習慣、關係、目標與人格或風格暗示最高 L2。",
            "procedural_style 不得由單一來源輸出 L3。",
            "L3 只允許清楚直接自述的客觀人物事實或完整歷史事件；跨場門檻交由程式驗證。",
            "subject_role 只能是 primary、external、unknown；本直播的主講者潤羽露西亞一律是 primary。",
            "speech_mode 只能是 direct_self_report、direct_statement、quoted_external_statement、paraphrase、joke_or_irony、hypothetical、roleplay、unknown。",
            "temporal_scope 只能是 this_stream、current_period、past、historical、long_term、unknown。",
            "每個 item 必須引用輸入中的真實 segment_index；沒有證據時不要輸出人物記憶，可輸出 L0 並說明原因。",
            "不要合併相似主張、不要解決矛盾、不要覆寫過去狀態、不要新增原文沒有的因果。",
            "回應只能有 stream_summary_zh_tw 和 items。items 欄位只可使用 summary_zh_tw、content_type、memory_level、subject_role、speech_mode、temporal_scope、evidence_segment_indexes、context_scope、valid_from、valid_to、inference_type、exclusion_reason、classification_reason。",
            "不可輸出 ID、source、evidence_refs、field、title、predicate、object、分數、tag、entity、graph、review、persona、merge 或 conflict 欄位，也不要輸出 chain-of-thought 或說明文字。",
        ]
    )


def _reject_unknown_fields(value: dict[str, Any], allowed: frozenset[str], label: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError(f"{label} contains unknown fields: {','.join(unknown)}")


def _required_text(payload: dict[str, Any], field: str, label: str) -> str:
    value = _optional_text(payload.get(field))
    if not value:
        raise ValueError(f"{label} missing {field}")
    return value


def _optional_text(value: Any) -> str:
    return " ".join(str(value or "").strip().split())


def _enum_value(value: Any, allowed: tuple[str, ...], field: str, item_index: int) -> str:
    text = _optional_text(value)
    if text not in allowed:
        raise ValueError(f"memory item invalid {field}: index={item_index} value={text!r}")
    return text


def _subject_role_value(value: Any, item_index: int) -> str:
    text = _optional_text(value)
    canonical = _SUBJECT_ROLE_ALIASES.get(text.casefold(), text)
    if canonical not in MEMORY_SUBJECT_ROLES:
        raise ValueError(f"memory item invalid subject_role: index={item_index} value={text!r}")
    return canonical


def _optional_enum_value(
    value: Any, allowed: tuple[str, ...], field: str, item_index: int
) -> str | None:
    if value is None:
        return None
    return _enum_value(value, allowed, field, item_index)


def _normalize_evidence_indexes(value: Any, selected_indexes: set[int], item_index: int) -> list[int]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"memory item evidence_segment_indexes must be non-empty: index={item_index}")
    indexes: list[int] = []
    for segment_index in value:
        if not _is_segment_index(segment_index):
            raise ValueError(f"memory item evidence segment index must be an integer: index={item_index}")
        if segment_index not in selected_indexes:
            raise ValueError(f"memory item evidence segment was not selected: index={item_index} segment_index={segment_index}")
        if segment_index not in indexes:
            indexes.append(segment_index)
    return indexes


def _is_segment_index(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _source_key(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "").replace("\\", "/")
    input_fingerprint = str(bilingual_artifact.get("input_fingerprint") or "")
    return "|".join(part for part in (source_path, input_fingerprint) if part) or "stream"


def _default_memory_artifact_key(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "stream.json").replace("\\", "/")
    return source_path.removesuffix(".json") + ".memory.json"


def _truncate_text(text: str, limit: int) -> str:
    return text[:limit].rstrip() if len(text) > limit else text
