from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from rushia_memory.io import read_json, stable_text_id, write_json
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


def _configured_max_tokens(client: TranslationMemoryClient) -> int:
    value = getattr(client, "max_tokens", 3072)
    try:
        configured = int(value)
    except (TypeError, ValueError):
        configured = 3072
    return configured if configured > 0 else 3072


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


def _is_segment_index(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _source_key(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "").replace("\\", "/")
    input_fingerprint = str(bilingual_artifact.get("input_fingerprint") or "")
    return "|".join(part for part in (source_path, input_fingerprint) if part) or "stream"


def _default_memory_artifact_key(bilingual_artifact: dict[str, Any]) -> str:
    source_path = str(bilingual_artifact.get("source_path") or "stream.json").replace("\\", "/")
    return source_path.removesuffix(".json") + ".memory.json"
