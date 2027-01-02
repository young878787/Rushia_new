from __future__ import annotations

from typing import Any

from rushia_model import MODEL_PROVIDER
from rushia_memory.io import now_taipei_iso, stable_text_id
from rushia_memory.schemas import (
    ARTIFACT_STREAM_MEMORY,
    ARTIFACT_STREAM_SUMMARY,
    CONTEXT_PACK_VERSION,
    PROMPT_VERSION_STREAM_SUMMARY,
    SCHEMA_VERSION,
)


PRIMARY_ENTITY = {
    "primary_entity": "uruha_rushia",
    "display_name_zh": "潤羽露西亞",
    "display_name_ja": "潤羽るしあ",
}


def build_stream_summary_artifact(
    bilingual_artifact: dict[str, Any],
    *,
    output_path: str,
    dry_run: bool = False,
    summary_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    source_stem = _source_stem(bilingual_artifact)
    selected_segments = [segment for segment in bilingual_artifact.get("segments", []) if isinstance(segment, dict)]
    translated_segments = [segment for segment in selected_segments if segment.get("translation_status") == "ok"]
    summary_payload = summary_payload or {}
    event_candidates = summary_payload.get("event_candidates") or []
    event_candidate_ids = [
        f"{stable_text_id(source_stem, 'summary-event', index, item.get('title', ''))}-e{index:04d}"
        for index, item in enumerate(event_candidates)
        if isinstance(item, dict)
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_STREAM_SUMMARY,
        "source_path": bilingual_artifact.get("source_path"),
        "bilingual_path": output_path,
        "input_fingerprint": bilingual_artifact.get("input_fingerprint"),
        **PRIMARY_ENTITY,
        "generated_at": now_taipei_iso(),
        "provider": "dry_run" if dry_run else bilingual_artifact.get("provider", MODEL_PROVIDER),
        "model": bilingual_artifact.get("model"),
        "reasoning_mode": "disabled" if dry_run else bilingual_artifact.get("reasoning_mode"),
        "prompt_version": PROMPT_VERSION_STREAM_SUMMARY,
        "context_pack_version": bilingual_artifact.get("context_pack_version", CONTEXT_PACK_VERSION),
        "summary_id": f"{stable_text_id(source_stem, 'summary')}-summary",
        "title": str(summary_payload.get("title") or source_stem),
        "summary_zh_tw": str(summary_payload.get("summary_zh_tw") or ""),
        "key_topics": [str(item) for item in summary_payload.get("key_topics", []) if str(item).strip()],
        "event_candidate_ids": event_candidate_ids,
        "selected_segment_count": len(selected_segments),
        "translated_ok_segment_count": len(translated_segments),
        "translated_segment_count": len(translated_segments),
        "needs_review": bool(summary_payload.get("needs_review", not translated_segments)),
        "review_status": "pending",
    }


def build_stream_memory_artifact(
    bilingual_artifact: dict[str, Any],
    stream_summary_path: str | None = None,
    *,
    dry_run: bool = False,
    memory_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    memory_payload = memory_payload or {}
    items = memory_payload.get("items") or []
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("memory_payload items must be a list of objects")
    level_counts = {
        level: sum(1 for item in items if item.get("memory_level") == level)
        for level in ("L0", "L1", "L2", "L3")
    }
    eligible_segment_count = _non_negative_count(memory_payload, "eligible_segment_count")
    selected_segment_count = _non_negative_count(memory_payload, "selected_segment_count")
    unprocessed_segment_count = _non_negative_count(memory_payload, "unprocessed_segment_count")
    if eligible_segment_count != selected_segment_count + unprocessed_segment_count:
        raise ValueError("memory segment counts must satisfy eligible = selected + unprocessed")
    return {
        "schema_version": 2,
        "artifact_type": ARTIFACT_STREAM_MEMORY,
        "source_path": bilingual_artifact.get("source_path"),
        "bilingual_path": bilingual_artifact.get("bilingual_path"),
        "input_fingerprint": bilingual_artifact.get("input_fingerprint"),
        "generated_at": now_taipei_iso(),
        "stream_summary_zh_tw": str(memory_payload.get("stream_summary_zh_tw") or ""),
        "counts": {
            "eligible_segment_count": eligible_segment_count,
            "selected_segment_count": selected_segment_count,
            "unprocessed_segment_count": unprocessed_segment_count,
            "item_count": len(items),
            "l0_count": level_counts["L0"],
            "l1_count": level_counts["L1"],
            "l2_count": level_counts["L2"],
            "l3_count": level_counts["L3"],
            "confirmed_memory_count": level_counts["L3"],
        },
        "items": items,
    }


def _non_negative_count(payload: dict[str, Any], field: str) -> int:
    value = payload.get(field, 0)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"memory_payload {field} must be a non-negative integer")
    return value


def _source_stem(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "")
    if not source_path:
        return "stream"
    return source_path.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".json")


def _review_metadata(
    *,
    dry_run: bool,
    atomic_notes: list[dict[str, Any]],
    event_items: list[dict[str, Any]],
    memory_items: list[dict[str, Any]],
) -> dict[str, list[str]]:
    content_reasons: list[str] = []
    persona_reasons: list[str] = []
    review_flags: list[str] = []
    if dry_run:
        _append_unique(content_reasons, "dry_run")
        _append_unique(review_flags, "dry_run")
    for item in atomic_notes + event_items + memory_items:
        if not isinstance(item, dict):
            continue
        item_flags = _string_list(item.get("review_flags"))
        if item.get("support_level") == "inferred":
            item_flags.append("inferred")
        if item.get("needs_review") is True:
            for flag in _fallback_review_flags(item):
                _append_unique(item_flags, flag)
            if not item_flags:
                item_flags.append("content_review")
        for flag in item_flags:
            _append_unique(review_flags, flag)
            if flag in {"health", "mental_state", "possessiveness", "relationship", "speculation", "persona_sensitive"}:
                _append_unique(persona_reasons, flag)
            else:
                _append_unique(content_reasons, flag)
    review_scope: list[str] = []
    if content_reasons:
        review_scope.append("content")
    if persona_reasons:
        review_scope.append("persona")
    return {
        "review_scope": review_scope,
        "review_flags": review_flags,
        "content_review_reasons": content_reasons,
        "persona_review_reasons": persona_reasons,
    }


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _fallback_review_flags(item: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    if item.get("category") == "relationship":
        flags.append("relationship")
    text = " ".join(
        [
            str(item.get("title") or ""),
            str(item.get("summary_zh_tw") or ""),
            " ".join(_string_list(item.get("tags"))),
        ]
    )
    token_flags = {
        "health": ("健康", "醫療", "病", "逆流性食道炎", "health"),
        "mental_state": ("心理", "焦慮", "不安", "寂寞", "anxiety"),
        "possessiveness": ("粉絲", "獨佔", "佔有", "possessiveness"),
        "relationship": ("關係", "relationship"),
        "speculation": ("轉生", "猜測", "可能", "speculation"),
    }
    for flag, tokens in token_flags.items():
        if any(token in text for token in tokens):
            _append_unique(flags, flag)
    return flags


def _append_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)
