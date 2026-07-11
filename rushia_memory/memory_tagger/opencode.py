from __future__ import annotations

import json
import logging
from typing import Any

from rushia_memory.io import stable_text_id
from rushia_memory.schemas.constants import ENTITY_ALIAS_TO_ID, MEMORY_CATEGORIES, STABILITY_LEVELS
from rushia_memory.translation.opencode import TranslationMemoryClient

logger = logging.getLogger(__name__)
CANONICAL_DISPLAY_NAME_ZH = "潤羽露西亞"
NON_CANONICAL_DISPLAY_NAME_ZH = ("潤羽露西婭", "露西婭")
MAX_MEMORY_ATOMIC_NOTES = 8
MAX_MEMORY_EVENTS = 3
MAX_MEMORY_ITEMS = 5
MAX_MEMORY_PROMPT_SEGMENTS = 12
MAX_MEMORY_PROMPT_TEXT_CHARS = 500
MAX_MEMORY_TITLE_CHARS = 48
MAX_MEMORY_CLAIM_CHARS = 120
MAX_MEMORY_SUMMARY_CHARS = 180
ALLOWED_MEMORY_CATEGORIES = {category.casefold(): category for category in MEMORY_CATEGORIES}
ALLOWED_STABILITY_LEVELS = {level.casefold(): level for level in STABILITY_LEVELS}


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
        "title": _normalize_generated_text(str(result.get("title") or _source_stem(bilingual_artifact))),
        "summary_zh_tw": _normalize_generated_text(str(result.get("summary_zh_tw") or "").strip()),
        "key_topics": [_normalize_generated_text(item) for item in _string_list(result.get("key_topics"))],
        "event_candidates": [_normalize_event_candidate(item) for item in _dict_list(result.get("event_candidates"))],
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
                    "只整理與潤羽露西亞相關內容。\n"
                    "\n"
                    "【必填欄位，缺一整批視為無效】\n"
                    "- 每個 atomic_note 必須有 subject / predicate / object / claim_zh_tw\n"
                    "- 每個 atomic_note 必須有 evidence_refs（至少 1 個 segment 引用，否則整批 fail）\n"
                    "- 每個 memory_item 必須有 atomic_note_ids（至少 1 個 note id，否則整批 fail）\n"
                    '- evidence_refs[*] 格式：{"segment_index": <int>}，必須對應輸入 segments[] 內的真實 index\n'
                    "- event_items[*].participant_entity_ids 必須列出事件中的主要參與 entity machine IDs\n"
                    "- atomic_notes[*].object 若是已知人物/entity，object 保留文字，並另外填 object_entity_id machine ID\n"
                    "\n"
                    "【support_level 與 needs_review】\n"
                    "- 區分 explicit / contextual / inferred\n"
                    "- inferred 必須 needs_review=true\n"
                    "- 單場事件、猜測、健康/心理狀態、關係記憶、粉絲獨佔性敘述必須 needs_review=true\n"
                    "- related_entities 不可代替 provenance（必須用 evidence_refs）\n"
                    "\n"
                    "【輸出格式】\n"
                    "- 不要輸出 chain-of-thought\n"
                    "- 只回傳 JSON object\n"
                    "- 嚴格遵守 required_schema 的欄位結構\n"
                    f"- memory_items[*].category 只能使用：{', '.join(MEMORY_CATEGORIES)}\n"
                    f"- memory_items[*].stability_level 只能使用：{', '.join(STABILITY_LEVELS)}\n"
                    "- entity ID 使用 machine ID，例如 uruha_rushia、houshou_marine；顯示名只放在文字欄位\n"
                    "\n"
                    "【輸出上限，必須嚴格遵守】\n"
                    f"- atomic_notes 最多 {MAX_MEMORY_ATOMIC_NOTES} 筆\n"
                    f"- event_items 最多 {MAX_MEMORY_EVENTS} 筆\n"
                    f"- memory_items 最多 {MAX_MEMORY_ITEMS} 筆\n"
                    f"- title 最多 {MAX_MEMORY_TITLE_CHARS} 字\n"
                    f"- claim_zh_tw 最多 {MAX_MEMORY_CLAIM_CHARS} 字\n"
                    f"- summary_zh_tw 最多 {MAX_MEMORY_SUMMARY_CHARS} 字\n"
                    "- 只保留最重要、可跨場復用、且 evidence 最清楚的內容\n"
                    "- 感謝名單、tag/glossary dump、重複寒暄若沒有可復用記憶，直接省略"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "output_limits": {
                            "atomic_notes": MAX_MEMORY_ATOMIC_NOTES,
                            "event_items": MAX_MEMORY_EVENTS,
                            "memory_items": MAX_MEMORY_ITEMS,
                            "title_chars": MAX_MEMORY_TITLE_CHARS,
                            "claim_zh_tw_chars": MAX_MEMORY_CLAIM_CHARS,
                            "summary_zh_tw_chars": MAX_MEMORY_SUMMARY_CHARS,
                        },
                        "required_schema": {
                            "atomic_notes": [
                                {
                                    "note_id": "model-note-0",
                                    "subject": "uruha_rushia",
                                    "predicate": "提到",
                                    "object": "死靈法師設定",
                                    "object_entity_id": "",
                                    "claim_zh_tw": "露西亞說自己是死靈法師。",
                                    "support_level": "explicit",
                                    "confidence_score": 0.9,
                                    "evidence_refs": [{"segment_index": 0, "field": "text"}],
                                    "related_entities": ["uruha_rushia"],
                                    "needs_review": False,
                                }
                            ],
                            "event_items": [
                                {
                                    "event_id": "model-event-0",
                                    "title": "雜談開場自介",
                                    "summary_zh_tw": "露西亞在直播開頭自我介紹。",
                                    "support_level": "explicit",
                                    "confidence_score": 0.85,
                                    "related_note_ids": ["model-note-0"],
                                    "participant_entity_ids": ["uruha_rushia"],
                                    "related_entities": ["uruha_rushia"],
                                    "needs_review": False,
                                }
                            ],
                            "memory_items": [
                                {
                                    "title": "露西亞的自我介紹",
                                    "summary_zh_tw": "本場直播中露西亞自我介紹的內容。",
                                    "category": "stable_profile",
                                    "support_level": "explicit",
                                    "confidence_score": 0.9,
                                    "atomic_note_ids": ["model-note-0"],
                                    "related_entities": ["uruha_rushia"],
                                    "related_event_ids": ["model-event-0"],
                                    "tags": ["self_intro"],
                                    "stability_level": "stable",
                                    "graph_ready": True,
                                    "needs_review": False,
                                }
                            ],
                        },
                        "primary_entity": "uruha_rushia",
                        "stream_summary": {
                            "summary_zh_tw": stream_summary.get("summary_zh_tw", ""),
                            "key_topics": stream_summary.get("key_topics", []),
                            "event_candidates": stream_summary.get("event_candidate_ids", []),
                        },
                        "context_pack_excerpt": _context_excerpt(context_pack),
                        "segments": _prompt_segments_for_memory(bilingual_artifact),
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
    for index, item in enumerate(_dict_list(payload.get("atomic_notes"))[:MAX_MEMORY_ATOMIC_NOTES]):
        note = dict(item)
        model_note_id = str(note.get("note_id") or "").strip()
        if not str(note.get("subject") or "").strip():
            logger.error(
                "atomic_note missing subject: source_key=%s index=%d note=%s",
                source_key,
                index,
                json.dumps(note, ensure_ascii=False),
            )
            raise ValueError(f"atomic_note missing subject: index={index}")
        note["subject"] = _canonical_entity_id(note.get("subject") or "uruha_rushia")
        for field in ("predicate", "object", "claim_zh_tw"):
            if not str(note.get(field) or "").strip():
                logger.error(
                    "atomic_note missing %s: source_key=%s index=%d note=%s",
                    field,
                    source_key,
                    index,
                    json.dumps(note, ensure_ascii=False),
                )
                raise ValueError(f"atomic_note missing {field}: index={index}")
        note["note_id"] = (
            f"{stable_text_id(source_key, 'note', index, note.get('subject', ''), note.get('predicate', ''), note.get('object', ''), note.get('claim_zh_tw', ''))}-n{index:04d}"
        )
        if model_note_id:
            note_id_map[model_note_id] = note["note_id"]
        note["claim_zh_tw"] = _truncate_text(
            _normalize_generated_text(str(note.get("claim_zh_tw") or "")),
            MAX_MEMORY_CLAIM_CHARS,
        )
        note["object_entity_id"] = (
            _canonical_entity_id(note.get("object_entity_id"))
            if str(note.get("object_entity_id") or "").strip()
            else ""
        )
        note["related_entities"] = _canonical_entity_ids(note.get("related_entities"))
        note["support_level"] = _support_level(note.get("support_level"))
        note["confidence_score"] = _confidence_score(note.get("confidence_score"))
        note["confidence_label"] = _confidence_label(note["confidence_score"])
        note["evidence_refs"] = _dict_list(note.get("evidence_refs"))
        if not note["evidence_refs"]:
            logger.error(
                "atomic_note missing evidence_refs: source_key=%s index=%d note=%s",
                source_key,
                index,
                json.dumps(note, ensure_ascii=False),
            )
            raise ValueError(f"atomic_note missing evidence_refs: index={index}")
        if note["support_level"] == "inferred":
            note["needs_review"] = True
        else:
            note["needs_review"] = bool(note.get("needs_review", False))
        atomic_notes.append(note)

    event_items = []
    event_id_map: dict[str, str] = {}
    for index, item in enumerate(_dict_list(payload.get("event_items"))[:MAX_MEMORY_EVENTS]):
        event = dict(item)
        model_event_id = str(event.get("event_id") or "").strip()
        event["title"] = _truncate_text(
            _normalize_generated_text(str(event.get("title") or "")),
            MAX_MEMORY_TITLE_CHARS,
        )
        event["summary_zh_tw"] = _truncate_text(
            _normalize_generated_text(str(event.get("summary_zh_tw") or "")),
            MAX_MEMORY_SUMMARY_CHARS,
        )
        event["event_id"] = (
            f"{stable_text_id(source_key, 'event', index, event.get('title', ''), event.get('summary_zh_tw', ''))}-e{index:04d}"
        )
        if model_event_id:
            event_id_map[model_event_id] = event["event_id"]
        event["support_level"] = _support_level(event.get("support_level"))
        event["confidence_score"] = _confidence_score(event.get("confidence_score"))
        event["confidence_label"] = _confidence_label(event["confidence_score"])
        event["related_entities"] = _canonical_entity_ids(event.get("related_entities"))
        event["participant_entity_ids"] = _merge_entity_ids(
            _canonical_entity_ids(event.get("participant_entity_ids")),
            event["related_entities"],
            ["uruha_rushia"],
        )
        event["related_note_ids"] = _remap_known_ids(_string_list(event.get("related_note_ids")), note_id_map)
        if event["support_level"] == "inferred":
            event["needs_review"] = True
        else:
            event["needs_review"] = bool(event.get("needs_review", False))
        event_items.append(event)

    memory_items = []
    for index, item in enumerate(_dict_list(payload.get("memory_items"))[:MAX_MEMORY_ITEMS]):
        memory = dict(item)
        original_category = str(memory.get("category") or "")
        normalized_category = _normalize_memory_category(original_category)
        memory["title"] = _truncate_text(
            _normalize_generated_text(str(memory.get("title") or "")),
            MAX_MEMORY_TITLE_CHARS,
        )
        memory["summary_zh_tw"] = _truncate_text(
            _normalize_generated_text(str(memory.get("summary_zh_tw") or "")),
            MAX_MEMORY_SUMMARY_CHARS,
        )
        memory["category"] = normalized_category
        memory["memory_id"] = (
            f"{stable_text_id(source_key, 'memory', index, normalized_category, memory.get('title', ''), memory.get('summary_zh_tw', ''))}-m{index:04d}"
        )
        memory["source_type"] = str(memory.get("source_type") or "transcript")
        memory["support_level"] = _support_level(memory.get("support_level"))
        memory["confidence_score"] = _confidence_score(memory.get("confidence_score"))
        memory["confidence_label"] = _confidence_label(memory["confidence_score"])
        model_atomic_note_ids = _string_list(memory.get("atomic_note_ids"))
        memory["atomic_note_ids"] = _remap_known_ids(model_atomic_note_ids, note_id_map)
        if not memory["atomic_note_ids"]:
            if model_atomic_note_ids:
                logger.warning(
                    "memory_item only referenced clipped atomic_note_ids: source_key=%s index=%d ids=%s",
                    source_key,
                    index,
                    model_atomic_note_ids,
                )
                continue
            logger.error(
                "memory_item missing atomic_note_ids: source_key=%s index=%d memory=%s available_note_ids=%s",
                source_key,
                index,
                json.dumps(memory, ensure_ascii=False),
                sorted(note_id_map.keys()),
            )
            raise ValueError(f"memory_item missing atomic_note_ids: index={index}")
        memory["related_entities"] = _canonical_entity_ids(memory.get("related_entities"))
        memory["related_event_ids"] = _remap_known_ids(_string_list(memory.get("related_event_ids")), event_id_map)
        memory["tags"] = _string_list(memory.get("tags"))
        memory["stability_level"] = _stability_level(memory, normalized_category)
        memory["graph_ready"] = _graph_ready(memory)
        if memory["support_level"] == "inferred":
            memory["needs_review"] = True
        else:
            memory["needs_review"] = bool(memory.get("needs_review", False))
        review_flags = _memory_review_flags(memory, original_category=original_category)
        if (
            normalized_category == "uncertain"
            and original_category.strip()
            and original_category.casefold() not in ALLOWED_MEMORY_CATEGORIES
        ):
            memory["needs_review"] = True
            if "unknown_category" not in review_flags:
                review_flags.append("unknown_category")
        if _needs_persona_review(memory):
            memory["needs_review"] = True
            memory["graph_ready"] = False
            if "persona_sensitive" not in review_flags:
                review_flags.append("persona_sensitive")
        memory["review_flags"] = review_flags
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


def _prompt_segments_for_memory(bilingual_artifact: dict[str, Any]) -> list[dict[str, Any]]:
    segments = []
    for segment in bilingual_artifact.get("segments", []):
        if segment.get("translation_status") != "ok":
            continue
        source_cleaning = segment.get("source_cleaning") or {}
        memory_guard = segment.get("memory_guard") or source_cleaning.get("memory_guard") or {}
        if isinstance(memory_guard, dict) and memory_guard.get("skip_for_memory") is True:
            continue
        item = {
            "segment_index": segment.get("segment_index"),
            "timestamp": segment.get("timestamp"),
            "zh_tw_text": _truncate_text(str(segment.get("zh_tw_text") or ""), MAX_MEMORY_PROMPT_TEXT_CHARS),
            "ja_text": _truncate_text(str(segment.get("ja_text") or ""), MAX_MEMORY_PROMPT_TEXT_CHARS),
        }
        if isinstance(memory_guard, dict) and memory_guard.get("markers"):
            item["memory_guard_markers"] = _string_list(memory_guard.get("markers"))
        segments.append(item)
        if len(segments) >= MAX_MEMORY_PROMPT_SEGMENTS:
            break
    return segments


def _context_excerpt(context_pack: dict[str, Any]) -> dict[str, Any]:
    return {
        "context_pack_version": context_pack.get("context_pack_version"),
        "glossary": (context_pack.get("glossary") or [])[:40],
        "canonical_entities": context_pack.get("canonical_entities") or [],
        "known_events": (context_pack.get("known_events") or [])[:20],
        "known_traits": (context_pack.get("known_traits") or [])[:20],
        "known_relationships": (context_pack.get("known_relationships") or [])[:20],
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


def _remap_known_ids(values: list[str], id_map: dict[str, str]) -> list[str]:
    return [id_map[value] for value in values if value in id_map]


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


def _canonical_entity_ids(value: Any) -> list[str]:
    entity_ids: list[str] = []
    for entity_id in _string_list(value):
        normalized = _canonical_entity_id(entity_id)
        if normalized and normalized not in entity_ids:
            entity_ids.append(normalized)
    return entity_ids


def _merge_entity_ids(*groups: list[str]) -> list[str]:
    merged: list[str] = []
    for group in groups:
        for entity_id in group:
            normalized = _canonical_entity_id(entity_id)
            if normalized and normalized not in merged:
                merged.append(normalized)
    return merged


def _canonical_entity_id(value: Any) -> str:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return ""
    alias = ENTITY_ALIAS_TO_ID.get(text) or ENTITY_ALIAS_TO_ID.get(text.casefold())
    if alias:
        return alias
    normalized = text.casefold().replace("-", "_")
    if normalized.replace("_", "").isalnum() and normalized.isascii():
        return normalized
    return f"entity-{stable_text_id(text, length=12)}"


def _stability_level(memory: dict[str, Any], category: str) -> str:
    explicit = str(memory.get("stability_level") or memory.get("stability") or "").strip().casefold()
    if explicit:
        return ALLOWED_STABILITY_LEVELS.get(explicit, "session_scoped")
    if _string_list(memory.get("related_event_ids")):
        return "event_scoped"
    if category in {"stable_profile", "preference", "trait", "habit", "relationship"}:
        return "stable"
    return "session_scoped"


def _graph_ready(memory: dict[str, Any]) -> bool:
    if memory.get("needs_review") is True:
        return False
    if memory.get("support_level") == "inferred":
        return False
    if _confidence_score(memory.get("confidence_score")) < 0.75:
        return False
    return memory.get("stability_level") == "stable"


def _needs_persona_review(memory: dict[str, Any]) -> bool:
    category = str(memory.get("category") or "")
    if category == "relationship":
        return True
    text = " ".join(
        [
            str(memory.get("title") or ""),
            str(memory.get("summary_zh_tw") or ""),
            " ".join(_string_list(memory.get("tags"))),
        ]
    )
    sensitive_tokens = (
        "健康",
        "醫療",
        "病",
        "逆流性食道炎",
        "心理",
        "焦慮",
        "不安",
        "寂寞",
        "粉絲",
        "獨佔",
        "關係",
        "轉生",
        "猜測",
        "可能",
    )
    return any(token in text for token in sensitive_tokens)


def _memory_review_flags(memory: dict[str, Any], *, original_category: str = "") -> list[str]:
    flags: list[str] = []
    if memory.get("support_level") == "inferred":
        flags.append("inferred")
    if original_category.strip() and original_category.casefold() not in ALLOWED_MEMORY_CATEGORIES:
        flags.append("unknown_category")
    if memory.get("category") == "relationship":
        flags.append("relationship")
    text = " ".join(
        [
            str(memory.get("title") or ""),
            str(memory.get("summary_zh_tw") or ""),
            " ".join(_string_list(memory.get("tags"))),
        ]
    )
    token_flags = {
        "health": ("健康", "醫療", "病", "逆流性食道炎"),
        "mental_state": ("心理", "焦慮", "不安", "寂寞"),
        "possessiveness": ("粉絲", "獨佔", "佔有"),
        "relationship": ("關係", "relationship"),
        "speculation": ("轉生", "猜測", "可能"),
    }
    for flag, tokens in token_flags.items():
        if any(token in text for token in tokens) and flag not in flags:
            flags.append(flag)
    return flags


def _normalize_generated_text(text: str) -> str:
    normalized = text
    for alias in NON_CANONICAL_DISPLAY_NAME_ZH:
        normalized = normalized.replace(alias, CANONICAL_DISPLAY_NAME_ZH)
    return normalized


def _normalize_memory_category(value: Any) -> str:
    normalized = str(value or "").strip().casefold()
    if not normalized:
        return "uncertain"
    return ALLOWED_MEMORY_CATEGORIES.get(normalized, "uncertain")


def _normalize_event_candidate(item: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(item)
    normalized["title"] = _normalize_generated_text(str(normalized.get("title") or ""))
    normalized["summary_zh_tw"] = _normalize_generated_text(str(normalized.get("summary_zh_tw") or ""))
    return normalized


def _truncate_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip()
