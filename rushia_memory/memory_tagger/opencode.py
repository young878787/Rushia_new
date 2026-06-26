from __future__ import annotations

import json
from typing import Any

from rushia_memory.io import stable_text_id
from rushia_memory.translation.opencode import TranslationMemoryClient


def summarize_stream(
    client: TranslationMemoryClient,
    bilingual_artifact: dict[str, Any],
    context_pack: dict[str, Any],
) -> dict[str, Any]:
    segments = _prompt_segments(bilingual_artifact, include_ja=True)
    result = client.chat_json(
        [
            {
                "role": "system",
                "content": (
                    "你是 VTuber 直播 transcript 的繁體中文摘要器。\n"
                    "只根據輸入的雙語 segments 和 wiki context 產生單場直播短摘要。\n"
                    "不要產生無 evidence 的人物設定，不要輸出 chain-of-thought，只回傳 JSON object。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "required_schema": {
                            "title": "短標題",
                            "summary_zh_tw": "單場直播摘要",
                            "key_topics": ["topic"],
                            "event_candidates": [
                                {
                                    "title": "候選事件",
                                    "start_segment_index": 0,
                                    "end_segment_index": 1,
                                    "summary_zh_tw": "事件摘要",
                                }
                            ],
                            "needs_review": False,
                        },
                        "primary_entity": "uruha_rushia",
                        "context_pack_excerpt": _context_excerpt(context_pack),
                        "segments": segments,
                    },
                    ensure_ascii=False,
                ),
            },
        ],
        max_tokens=3072,
    )
    return {
        "title": str(result.get("title") or _source_stem(bilingual_artifact)),
        "summary_zh_tw": str(result.get("summary_zh_tw") or "").strip(),
        "key_topics": _string_list(result.get("key_topics")),
        "event_candidates": _dict_list(result.get("event_candidates")),
        "needs_review": bool(result.get("needs_review", False)),
    }


def tag_stream_memory(
    client: TranslationMemoryClient,
    bilingual_artifact: dict[str, Any],
    stream_summary: dict[str, Any],
    context_pack: dict[str, Any],
) -> dict[str, Any]:
    source_key = _source_key(bilingual_artifact)
    result = client.chat_json(
        [
            {
                "role": "system",
                "content": (
                    "你是潤羽露西亞 transcript 的統一記憶標記器。\n"
                    "只整理與潤羽露西亞相關內容。必須保留 evidence_refs，區分 explicit/contextual/inferred。\n"
                    "inferred 必須 needs_review=true。related_entities 不可代替 provenance。\n"
                    "不要輸出 chain-of-thought，只回傳 JSON object。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "required_schema": {
                            "atomic_notes": [],
                            "event_items": [],
                            "memory_items": [],
                        },
                        "primary_entity": "uruha_rushia",
                        "stream_summary": {
                            "summary_zh_tw": stream_summary.get("summary_zh_tw", ""),
                            "key_topics": stream_summary.get("key_topics", []),
                            "event_candidates": stream_summary.get("event_candidate_ids", []),
                        },
                        "context_pack_excerpt": _context_excerpt(context_pack),
                        "segments": _prompt_segments(bilingual_artifact, include_ja=True),
                    },
                    ensure_ascii=False,
                ),
            },
        ],
        max_tokens=4096,
    )
    return normalize_memory_payload(result, source_key)


def normalize_memory_payload(payload: dict[str, Any], source_key: str) -> dict[str, Any]:
    atomic_notes = []
    note_id_map: dict[str, str] = {}
    for index, item in enumerate(_dict_list(payload.get("atomic_notes"))):
        note = dict(item)
        model_note_id = str(note.get("note_id") or "").strip()
        note["note_id"] = f"{stable_text_id(source_key, 'note', index, note.get('subject', ''), note.get('predicate', ''), note.get('object', ''), note.get('claim_zh_tw', ''))}-n{index:04d}"
        if model_note_id:
            note_id_map[model_note_id] = note["note_id"]
        note["subject"] = str(note.get("subject") or "uruha_rushia")
        note["support_level"] = _support_level(note.get("support_level"))
        note["confidence_score"] = _confidence_score(note.get("confidence_score"))
        note["confidence_label"] = _confidence_label(note["confidence_score"])
        note["evidence_refs"] = _dict_list(note.get("evidence_refs"))
        if not note["evidence_refs"]:
            raise ValueError(f"atomic_note missing evidence_refs: index={index}")
        if note["support_level"] == "inferred":
            note["needs_review"] = True
        else:
            note["needs_review"] = bool(note.get("needs_review", False))
        atomic_notes.append(note)

    event_items = []
    event_id_map: dict[str, str] = {}
    for index, item in enumerate(_dict_list(payload.get("event_items"))):
        event = dict(item)
        model_event_id = str(event.get("event_id") or "").strip()
        event["event_id"] = f"{stable_text_id(source_key, 'event', index, event.get('title', ''), event.get('summary_zh_tw', ''))}-e{index:04d}"
        if model_event_id:
            event_id_map[model_event_id] = event["event_id"]
        event["support_level"] = _support_level(event.get("support_level"))
        event["confidence_score"] = _confidence_score(event.get("confidence_score"))
        event["confidence_label"] = _confidence_label(event["confidence_score"])
        event["participant_entity_ids"] = _string_list(event.get("participant_entity_ids")) or ["uruha_rushia"]
        event["related_note_ids"] = _remap_ids(_string_list(event.get("related_note_ids")), note_id_map)
        event["related_entities"] = _string_list(event.get("related_entities"))
        if event["support_level"] == "inferred":
            event["needs_review"] = True
        else:
            event["needs_review"] = bool(event.get("needs_review", False))
        event_items.append(event)

    memory_items = []
    for index, item in enumerate(_dict_list(payload.get("memory_items"))):
        memory = dict(item)
        memory["memory_id"] = f"{stable_text_id(source_key, 'memory', index, memory.get('category', ''), memory.get('title', ''), memory.get('summary_zh_tw', ''))}-m{index:04d}"
        memory["source_type"] = str(memory.get("source_type") or "transcript")
        memory["support_level"] = _support_level(memory.get("support_level"))
        memory["confidence_score"] = _confidence_score(memory.get("confidence_score"))
        memory["confidence_label"] = _confidence_label(memory["confidence_score"])
        memory["atomic_note_ids"] = _remap_ids(_string_list(memory.get("atomic_note_ids")), note_id_map)
        if not memory["atomic_note_ids"]:
            raise ValueError(f"memory_item missing atomic_note_ids: index={index}")
        memory["related_entities"] = _string_list(memory.get("related_entities"))
        memory["related_event_ids"] = _remap_ids(_string_list(memory.get("related_event_ids")), event_id_map)
        memory["tags"] = _string_list(memory.get("tags"))
        if memory["support_level"] == "inferred":
            memory["needs_review"] = True
        else:
            memory["needs_review"] = bool(memory.get("needs_review", False))
        memory_items.append(memory)

    return {
        "atomic_notes": atomic_notes,
        "event_items": event_items,
        "memory_items": memory_items,
    }


def _prompt_segments(bilingual_artifact: dict[str, Any], *, include_ja: bool) -> list[dict[str, Any]]:
    segments = []
    for segment in bilingual_artifact.get("segments", []):
        if segment.get("translation_status") != "ok":
            continue
        item = {
            "segment_index": segment.get("segment_index"),
            "timestamp": segment.get("timestamp"),
            "zh_tw_text": segment.get("zh_tw_text", ""),
        }
        if include_ja:
            item["ja_text"] = segment.get("ja_text", "")
            item["ja_raw_text"] = segment.get("ja_raw_text", "")
        segments.append(item)
    return segments


def _context_excerpt(context_pack: dict[str, Any]) -> dict[str, Any]:
    return {
        "context_pack_version": context_pack.get("context_pack_version"),
        "glossary": (context_pack.get("glossary") or [])[:40],
        "canonical_entities": context_pack.get("canonical_entities") or [],
        "known_events": (context_pack.get("known_events") or [])[:20],
        "known_traits": (context_pack.get("known_traits") or [])[:20],
        "alias_map": context_pack.get("alias_map") or {},
    }


def _source_stem(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "")
    if not source_path:
        return "stream"
    return source_path.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".json")


def _source_key(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "").replace("\\", "/")
    input_fingerprint = str(bilingual_artifact.get("input_fingerprint") or "")
    return "|".join(part for part in (source_path, input_fingerprint) if part) or _source_stem(bilingual_artifact)


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _remap_ids(values: list[str], id_map: dict[str, str]) -> list[str]:
    return [id_map.get(value, value) for value in values]


def _support_level(value: Any) -> str:
    text = str(value or "contextual")
    if text not in {"explicit", "contextual", "inferred"}:
        return "contextual"
    return text


def _confidence_score(value: Any) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.5
    return min(1.0, max(0.0, score))


def _confidence_label(score: float) -> str:
    if score >= 0.8:
        return "high"
    if score >= 0.5:
        return "medium"
    return "low"
