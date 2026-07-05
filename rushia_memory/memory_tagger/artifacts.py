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
    translated_segments = [
        segment for segment in selected_segments if segment.get("translation_status") == "ok"
    ]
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
        "needs_review": bool(dry_run or any(item.get("needs_review") for item in atomic_notes + event_items + memory_items)),
        "review_status": "pending",
    }


def _source_stem(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "")
    if not source_path:
        return "stream"
    return source_path.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".json")
