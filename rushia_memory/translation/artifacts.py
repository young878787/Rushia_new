from __future__ import annotations

from collections.abc import Callable
from typing import Any

from rushia_model import MODEL_PROVIDER
from rushia_memory.io import now_taipei_iso
from rushia_memory.schemas import (
    ARTIFACT_BILINGUAL_TRANSCRIPT,
    CONTEXT_PACK_VERSION,
    PROMPT_VERSION_TRANSLATION,
    SCHEMA_VERSION,
)
from rushia_memory.wiki_context import find_glossary_hits

from .llm import TranslationMemoryClient, translate_segment


TRANSLATION_CONTEXT_RADIUS = 2


def build_bilingual_artifact(
    file_item: dict[str, Any],
    context_pack: dict[str, Any],
    *,
    client: TranslationMemoryClient | None = None,
    dry_run: bool = False,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    segments = []
    glossary = context_pack.get("glossary") or []

    selected_segments = list(file_item.get("selected_segments", []))
    for position, segment in enumerate(selected_segments):
        glossary_hits = find_glossary_hits(segment.get("text", ""), glossary)
        translation_status = "skipped"
        zh_tw_text = ""
        error = None

        if not dry_run:
            if client is None:
                raise ValueError("client is required when dry_run is false")
            try:
                translated = translate_segment(
                    client,
                    segment,
                    glossary_hits=glossary_hits,
                    context_segments=_translation_context_segments(selected_segments, position),
                )
                zh_tw_text = translated["zh_tw_text"]
                translation_status = translated["translation_status"]
            except Exception as exc:  # noqa: BLE001 - artifact records provider failure per segment.
                translation_status = "failed"
                error = f"{type(exc).__name__}: {exc}"

        output_segment = {
            "segment_index": segment["segment_index"],
            "segment_uid": segment["segment_uid"],
            "timestamp": segment.get("timestamp") or {},
            "ja_text": segment.get("text", ""),
            "ja_raw_text": segment.get("raw_text", ""),
            "zh_tw_text": zh_tw_text,
            "translation_status": translation_status,
            "source_cleaning": segment.get("source_cleaning") or {},
            "glossary_hits": glossary_hits,
        }
        memory_guard = segment.get("memory_guard")
        if isinstance(memory_guard, dict) and memory_guard.get("markers"):
            output_segment["memory_guard"] = memory_guard
        if error:
            output_segment["error"] = error
        segments.append(output_segment)
        if progress_callback is not None:
            progress_callback(
                {
                    "stage": "translation",
                    "segment_index": output_segment["segment_index"],
                    "translation_status": translation_status,
                }
            )

    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_BILINGUAL_TRANSCRIPT,
        "source_path": file_item["source_path"],
        "input_fingerprint": file_item["input_fingerprint"],
        "generated_at": now_taipei_iso(),
        "provider": MODEL_PROVIDER if not dry_run else "dry_run",
        "model": getattr(client, "model", None) if client else None,
        "reasoning_mode": "disabled" if dry_run else getattr(client, "thinking", None),
        "temperature": None if dry_run else getattr(client, "temperature", None),
        "prompt_version": PROMPT_VERSION_TRANSLATION,
        "context_pack_version": context_pack.get("context_pack_version", CONTEXT_PACK_VERSION),
        "segments": segments,
    }


def _translation_context_segments(selected_segments: list[dict[str, Any]], position: int) -> list[dict[str, Any]]:
    start = max(0, position - TRANSLATION_CONTEXT_RADIUS)
    end = min(len(selected_segments), position + TRANSLATION_CONTEXT_RADIUS + 1)
    return selected_segments[start:end]
