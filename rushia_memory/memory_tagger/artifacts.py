from __future__ import annotations

from typing import Any

from rushia_memory.io import now_taipei_iso, stable_text_id
from rushia_memory.schemas import (
    ARTIFACT_STREAM_MEMORY,
    ARTIFACT_STREAM_SUMMARY,
    CONTEXT_PACK_VERSION,
    PROMPT_VERSION_MEMORY_TAGGER,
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
        "provider": "dry_run" if dry_run else bilingual_artifact.get("provider", "opencode"),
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
    stream_summary_path: str,
    *,
    dry_run: bool = False,
    memory_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    memory_payload = memory_payload or {}
    atomic_notes = memory_payload.get("atomic_notes") or []
    event_items = memory_payload.get("event_items") or []
    memory_items = memory_payload.get("memory_items") or []
    review_metadata = _review_metadata(
        dry_run=dry_run,
        atomic_notes=atomic_notes,
        event_items=event_items,
        memory_items=memory_items,
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_STREAM_MEMORY,
        "source_path": bilingual_artifact.get("source_path"),
        "bilingual_path": bilingual_artifact.get("bilingual_path"),
        "stream_summary_path": stream_summary_path,
        "input_fingerprint": bilingual_artifact.get("input_fingerprint"),
        **PRIMARY_ENTITY,
        "generated_at": now_taipei_iso(),
        "provider": "dry_run" if dry_run else bilingual_artifact.get("provider", "opencode"),
        "model": bilingual_artifact.get("model"),
        "prompt_version": PROMPT_VERSION_MEMORY_TAGGER,
        "context_pack_version": bilingual_artifact.get("context_pack_version", CONTEXT_PACK_VERSION),
        "reasoning_mode": "disabled" if dry_run else bilingual_artifact.get("reasoning_mode"),
        "provenance_refs": [
            {"source_type": "transcript", "path": bilingual_artifact.get("source_path")},
            {
                "source_type": "wiki",
                "path": "rushia_wiki/rushia_wiki_zh.json",
                "context_pack_version": bilingual_artifact.get("context_pack_version"),
            },
        ],
        "atomic_notes": atomic_notes,
        "event_items": event_items,
        "memory_items": memory_items,
        "needs_review": bool(
            dry_run or any(item.get("needs_review") for item in atomic_notes + event_items + memory_items)
        ),
        "review_status": "pending",
        **review_metadata,
    }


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
