from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from rushia_memory.io import stable_text_id, write_json
from rushia_memory.schemas.constants import (
    MEMORY_CONTENT_TYPES,
    MEMORY_LEVELS,
    MEMORY_SPEECH_MODES,
    MEMORY_SUBJECT_ROLES,
    MEMORY_TEMPORAL_SCOPES,
    PRIMARY_ENTITY_ID,
)
from rushia_memory.translation.opencode import TranslationMemoryClient

from .windows import (
    MAX_MEMORY_SUMMARY_CHARS,
    MEMORY_EVIDENCE_FIELD,
    RollingWindowMemoryError,
    _build_failed_window_work_artifact,
    _build_window_work_artifact,
    _build_work_report,
    _configured_max_tokens,
    _default_memory_artifact_key,
    _default_work_root,
    _is_segment_index,
    _read_reusable_window,
    _source_key,
    _window_contract,
    _window_messages,
    _work_source_key,
    plan_memory_windows,
    select_memory_prompt_segments,
)

_RELATIONSHIP_CLAIM_MARKERS = (
    "關係",
    "朋友",
    "好友",
    "家人",
    "親人",
    "妹妹",
    "姊姊",
    "姐姐",
    "哥哥",
    "弟弟",
    "媽媽",
    "母親",
    "爸爸",
    "父親",
    "同事",
    "前輩",
    "後輩",
    "隊友",
    "搭檔",
    "夥伴",
    "戀人",
    "男友",
    "女友",
    "丈夫",
    "妻子",
    "夫妻",
    "結婚",
    "交往",
    "合作",
    "組合",
    "共演",
    "友達",
    "家族",
    "姉",
    "妹",
    "兄",
    "弟",
    "母",
    "父",
    "同僚",
    "先輩",
    "後輩",
    "仲間",
    "相方",
    "恋人",
    "彼氏",
    "彼女",
    "夫",
    "妻",
    "結婚",
    "付き合",
    "関係",
    "コラボ",
    "一緒に",
)
_RELATIONSHIP_NEGATION_MARKERS = (
    "關係不明",
    "關係未明",
    "未明示關係",
    "沒有明示",
    "無法確認",
    "不能確認",
    "無法判定",
    "不能判定",
    "不確定",
    "未知",
)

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
    work_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Organize every eligible segment through independent rolling windows."""
    del context_pack  # The v2 request deliberately excludes prior memory/persona context.
    eligible_segments, selection_counts = select_memory_prompt_segments(bilingual_artifact)
    windows = plan_memory_windows(eligible_segments)
    source_key = _source_key(bilingual_artifact)
    artifact_key = memory_artifact_path or _default_memory_artifact_key(bilingual_artifact)
    work_root = Path(work_dir) if work_dir is not None else _default_work_root(memory_artifact_path, bilingual_artifact)
    contract = _window_contract(bilingual_artifact, eligible_segments, client)
    all_items: list[dict[str, Any]] = []
    work_windows: list[dict[str, Any]] = []
    successful_indexes: set[int] = set()
    failed_windows: list[str] = []
    request_max_tokens = _configured_max_tokens(client)

    for window in windows:
        window_id = window["window_id"]
        work_path = work_root / _work_source_key(bilingual_artifact) / f"{window_id}.json"
        reusable = _read_reusable_window(work_path, contract=contract, window=window)
        if reusable is None:
            try:
                result = client.chat_json(_window_messages(window["segments"]), max_tokens=request_max_tokens)
                normalized = normalize_memory_payload(
                    result,
                    source_key=source_key,
                    memory_artifact_path=artifact_key,
                    selected_segments=window["segments"],
                    window_id=window_id,
                    reject_invalid_items=True,
                )
                reusable = _build_window_work_artifact(
                    bilingual_artifact,
                    contract=contract,
                    window=window,
                    normalized=normalized,
                )
                write_json(work_path, reusable)
            except Exception as exc:  # noqa: BLE001 - a failed window must never produce partial canonical output.
                failed_windows.append(window_id)
                failure = _build_failed_window_work_artifact(bilingual_artifact, contract=contract, window=window, exc=exc)
                write_json(work_path, failure)
                continue
        all_items.extend(reusable["accepted_items"])
        work_windows.append(reusable)
        successful_indexes.update(window["segment_indexes"])

    expected_indexes = {segment["segment_index"] for segment in eligible_segments}
    uncovered = sorted(expected_indexes - successful_indexes)
    if failed_windows or uncovered:
        raise RollingWindowMemoryError(
            "rolling memory windows did not complete",
            work_report=_build_work_report(work_windows, failed_windows=failed_windows, uncovered_segment_indexes=uncovered),
        )
    return {
        "stream_summary_zh_tw": "已完成所有 eligible segments 的滾動窗口重點擷取；完整重點請以 items 為準。",
        "items": all_items,
        **selection_counts,
        "work_report": _build_work_report(work_windows, failed_windows=[], uncovered_segment_indexes=[]),
    }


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
    window_id: str | None = None,
    reject_invalid_items: bool = False,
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
    selected_indexes = {
        segment["segment_index"]
        for segment in selected_segments
        if isinstance(segment, dict) and _is_segment_index(segment.get("segment_index"))
    }
    if not selected_indexes and raw_items:
        raise ValueError("memory response contains items without selected segments")
    selected_segment_map = {
        segment["segment_index"]: segment
        for segment in selected_segments
        if isinstance(segment, dict) and _is_segment_index(segment.get("segment_index"))
    }
    selected_order = {segment_index: ordinal for ordinal, segment_index in enumerate(selected_segment_map)}

    items: list[dict[str, Any]] = []
    rejected_items: list[dict[str, Any]] = []
    for index, item in enumerate(raw_items):
        try:
            items.append(
                _normalize_item(
                    item,
                    item_index=index,
                    memory_artifact_path=memory_artifact_path,
                    selected_indexes=selected_indexes,
                    selected_segment_map=selected_segment_map,
                    selected_order=selected_order,
                    window_id=window_id,
                )
            )
        except ValueError as exc:
            if not reject_invalid_items:
                raise
            rejected_items.append({"ordinal": index, "reason_code": _reason_code(exc)})
    items.sort(key=_item_sort_key)
    for ordinal, item in enumerate(items):
        evidence_indexes = [
            ref["segment_index"]
            for ref in item.get("evidence_refs", [])
            if isinstance(ref, dict) and _is_segment_index(ref.get("segment_index"))
        ]
        item["memory_id"] = _stable_memory_id(
            memory_artifact_path,
            window_id=window_id,
            ordinal=ordinal,
            evidence_indexes=evidence_indexes,
            content_type=item.get("content_type"),
        )
    return {
        "stream_summary_zh_tw": summary,
        "items": items,
        "raw_candidate_count": len(raw_items),
        "rejected_items": rejected_items,
    }


def _item_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    evidence_indexes = tuple(
        ref["segment_index"]
        for ref in item.get("evidence_refs", [])
        if isinstance(ref, dict) and _is_segment_index(ref.get("segment_index"))
    )
    return (
        evidence_indexes[0] if evidence_indexes else 2**31,
        evidence_indexes,
        str(item.get("content_type") or ""),
        str(item.get("subject_role") or ""),
        str(item.get("speech_mode") or ""),
        str(item.get("temporal_scope") or ""),
        str(item.get("summary_zh_tw") or ""),
    )


def _stable_memory_id(
    memory_artifact_path: str,
    *,
    window_id: str | None,
    ordinal: int,
    evidence_indexes: list[int],
    content_type: Any,
) -> str:
    return (
        f"{stable_text_id(memory_artifact_path, window_id or 'single', 'memory-item', ordinal, content_type or 'unknown', *evidence_indexes)}"
        f"-m{ordinal:04d}"
    )


def _requires_explicit_relationship_evidence(summary: str, content_type: str | None) -> bool:
    if content_type == "social_relation":
        return True
    normalized = summary.casefold()
    if any(marker.casefold() in normalized for marker in _RELATIONSHIP_NEGATION_MARKERS):
        return False
    return any(marker.casefold() in normalized for marker in _RELATIONSHIP_CLAIM_MARKERS)


def _has_explicit_relationship_evidence(
    evidence_indexes: list[int], selected_segment_map: dict[int, dict[str, Any]]
) -> bool:
    source_text = " ".join(
        str(selected_segment_map.get(segment_index, {}).get(field) or "")
        for segment_index in evidence_indexes
        for field in ("ja_text", "ja_raw_text", "zh_tw_text")
    ).casefold()
    return any(marker.casefold() in source_text for marker in _RELATIONSHIP_CLAIM_MARKERS)


def _temporal_value_supported(
    value: str, evidence_indexes: list[int], selected_segment_map: dict[int, dict[str, Any]]
) -> bool:
    source_text = " ".join(
        str(selected_segment_map.get(segment_index, {}).get(field) or "")
        for segment_index in evidence_indexes
        for field in ("ja_text", "ja_raw_text", "zh_tw_text")
    )
    value_year = re.search(r"\b(?:19|20)\d{2}\b", value)
    if value_year is None:
        return False
    return value_year.group(0) in source_text


def _normalize_item(
    raw_item: Any,
    *,
    item_index: int,
    memory_artifact_path: str,
    selected_indexes: set[int],
    selected_segment_map: dict[int, dict[str, Any]],
    selected_order: dict[int, int],
    window_id: str | None,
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

    evidence_indexes = _normalize_evidence_indexes(
        raw_item.get("evidence_segment_indexes"),
        selected_indexes,
        item_index,
        selected_order=selected_order,
    )
    if _requires_explicit_relationship_evidence(summary, content_type) and not _has_explicit_relationship_evidence(
        evidence_indexes, selected_segment_map
    ):
        raise ValueError(f"memory item relationship evidence missing explicit source claim: index={item_index}")
    memory_level, needs_review = _gate_memory_level(
        requested_level,
        content_type=content_type,
        subject_role=subject_role,
        speech_mode=speech_mode,
    )
    normalized: dict[str, Any] = {
        "memory_id": (
            f"{stable_text_id(memory_artifact_path, window_id or 'single', item_index, *evidence_indexes)}-m{item_index:04d}"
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
            if field in {"valid_from", "valid_to"} and not _temporal_value_supported(
                value, evidence_indexes, selected_segment_map
            ):
                normalized["needs_review"] = True
                continue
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


def _reason_code(exc: ValueError) -> str:
    message = str(exc)
    if "relationship evidence" in message:
        return "relationship_evidence_missing"
    if "evidence" in message:
        return "evidence_invalid"
    if "unknown fields" in message:
        return "unknown_field"
    if "missing required" in message or "missing" in message:
        return "missing_required_field"
    if "invalid" in message or "must be" in message or "exceeds" in message:
        return "schema_invalid"
    return "normalization_invalid"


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


def _normalize_evidence_indexes(
    value: Any,
    selected_indexes: set[int],
    item_index: int,
    *,
    selected_order: dict[int, int] | None = None,
) -> list[int]:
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
    if selected_order:
        indexes.sort(key=lambda segment_index: selected_order.get(segment_index, 2**31))
    return indexes
