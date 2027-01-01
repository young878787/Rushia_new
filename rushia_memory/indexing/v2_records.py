"""schema v2 的來源紀錄與檢索 item 轉換。"""

from __future__ import annotations

import re
from typing import Any

from rushia_memory.io import stable_text_id

from .common import _canonical_entity_id, _dict_list, _norm_key, _string_list

V2_MEMORY_LEVELS = ("L0", "L1", "L2", "L3")
V2_RETRIEVAL_LEVELS = ("L1", "L2", "L3")
V2_CONTENT_TYPES = (
    "external_content",
    "interaction_episode",
    "autobiographical_episode",
    "persona_fact",
    "preference",
    "affective_state",
    "social_relation",
    "procedural_style",
)
V2_CLASSIFICATION_STATUSES = ("ok", "normalized", "missing", "ambiguous", "invalid", "outlier", "need_review")
V2_TEMPORAL_SCOPES = ("this_stream", "current_period", "past", "historical", "long_term", "unknown")
_V2_LEGACY_CATEGORY_MAP = {
    "special_event": ("interaction_episode", "L1"),
    "quote": ("interaction_episode", "L1"),
    "preference": ("preference", "L2"),
    "trait": ("procedural_style", "L2"),
    "habit": ("procedural_style", "L2"),
    "relationship": ("social_relation", "L2"),
    "stable_profile": ("persona_fact", "L2"),
}


def _build_v2_source_record(
    artifact: dict[str, Any],
    memory: dict[str, Any],
    *,
    memory_artifact_path: str,
    input_fingerprint: str,
) -> dict[str, Any]:
    source_memory_id = str(memory.get("memory_id") or "").strip()
    source_id = f"src-{stable_text_id(memory_artifact_path, source_memory_id, length=16)}"
    output_memory_id = f"mem-{stable_text_id(memory_artifact_path, source_memory_id, length=16)}" if source_memory_id else None
    notes_by_id = {
        str(note.get("note_id") or "").strip(): note
        for note in _dict_list(artifact.get("atomic_notes"))
        if str(note.get("note_id") or "").strip()
    }
    atomic_note_ids = _string_list(memory.get("atomic_note_ids"))
    missing_note_ids = [note_id for note_id in atomic_note_ids if note_id not in notes_by_id]
    evidence_refs: list[dict[str, Any]] = []
    for note_id in atomic_note_ids:
        note = notes_by_id.get(note_id)
        if note is None:
            continue
        for ref in _dict_list(note.get("evidence_refs")):
            segment_index = ref.get("segment_index")
            if not isinstance(segment_index, int) or segment_index < 0:
                continue
            evidence_refs.append(
                {
                    "note_id": note_id,
                    "segment_index": segment_index,
                    "field": str(ref.get("field") or "text"),
                }
            )
    event_ids = _string_list(memory.get("related_event_ids"))
    source_paths = _v2_source_paths(artifact)
    record: dict[str, Any] = {
        "source_id": source_id,
        "output_memory_id": output_memory_id,
        "memory_level": "L0",
        "classification_status": "normalized",
        "memory_artifact_path": memory_artifact_path,
        "source_memory_id": source_memory_id,
        "input_fingerprint": input_fingerprint,
        "source_paths": source_paths,
        "atomic_note_ids": atomic_note_ids,
        "event_ids": event_ids,
        "evidence_refs": evidence_refs,
    }
    _v2_attach_source_audit_fields(record, memory)
    if not source_memory_id:
        return _v2_exclude(record, "invalid", "missing_source_memory_id", status="invalid")
    if not atomic_note_ids or missing_note_ids or not evidence_refs:
        return _v2_exclude(record, "missing_evidence", "missing_or_unresolvable_evidence", status="need_review")

    subjects = {_canonical_entity_id(notes_by_id[note_id].get("subject")) for note_id in atomic_note_ids}
    subjects.discard("")
    if subjects and "uruha_rushia" not in subjects:
        return _v2_exclude(record, "external_subject", "all_evidence_subjects_are_external")

    content_type, level = _v2_classification(memory)
    if content_type == "external_content":
        return _v2_exclude(record, "external_subject", "external_content")
    if content_type is None or level is None:
        return _v2_exclude(record, "ambiguous_classification", "content_type_or_memory_level_not_safe", status="need_review")
    if level == "L0":
        return _v2_exclude(record, "source_marked_l0", "source_classified_as_l0")
    if level == "L3":
        # The plan explicitly requires initial L3 semantic sampling; do not
        # publish an unreviewed L3 as a model-readable fact.
        return _v2_exclude(record, "l3_requires_semantic_review", "l3_requires_semantic_review", status="need_review")
    summary = str(memory.get("summary_zh_tw") or memory.get("title") or "").strip()
    if not summary:
        return _v2_exclude(record, "missing_summary", "missing_summary_zh_tw", status="invalid")
    record.update(
        {
            "memory_level": level,
            "content_type": content_type,
            "classification_status": "normalized",
            "summary_zh_tw": summary,
            "subject_id": "uruha_rushia",
            "temporal_scope": _v2_temporal_scope(memory),
        }
    )
    context_scope = _normalize_context_scope(memory.get("context_scope"))
    if context_scope:
        record["context_scope"] = context_scope
    inference_type = str(memory.get("inference_type") or "").strip()
    if inference_type:
        record["inference_type"] = inference_type
    return record


def _build_v2_source_record_from_v2_item(
    artifact: dict[str, Any],
    memory: dict[str, Any],
    *,
    memory_artifact_path: str,
    input_fingerprint: str,
) -> dict[str, Any]:
    source_memory_id = str(memory.get("memory_id") or "").strip()
    source_id = f"src-{stable_text_id(memory_artifact_path, source_memory_id, length=16)}"
    evidence_refs = [dict(ref) for ref in _dict_list(memory.get("evidence_refs"))]
    record: dict[str, Any] = {
        "source_id": source_id,
        "output_memory_id": source_memory_id or None,
        "memory_level": str(memory.get("memory_level") or "L0").upper(),
        "classification_status": str(memory.get("classification_status") or "normalized"),
        "memory_artifact_path": memory_artifact_path,
        "source_memory_id": source_memory_id,
        "input_fingerprint": input_fingerprint,
        "source_paths": _v2_source_paths(artifact),
        "atomic_note_ids": [],
        "event_ids": [],
        "evidence_refs": evidence_refs,
    }
    _v2_attach_source_audit_fields(record, memory)
    content_type = str(memory.get("content_type") or "").strip()
    subject_role = str(memory.get("subject_role") or "").strip()
    if not source_memory_id or not evidence_refs:
        return _v2_exclude(record, "missing_evidence", "missing_memory_id_or_evidence", status="invalid")
    if subject_role != "primary" or record["memory_level"] == "L0" or content_type == "external_content":
        return _v2_exclude(
            record,
            str(memory.get("exclusion_reason") or "external_subject"),
            str(memory.get("classification_reason") or "non_primary_subject"),
            status=record["classification_status"] if record["classification_status"] in V2_CLASSIFICATION_STATUSES else "normalized",
        )
    if record["memory_level"] not in V2_RETRIEVAL_LEVELS or content_type not in V2_CONTENT_TYPES:
        return _v2_exclude(record, "ambiguous_classification", "invalid_normalized_v2_classification", status="invalid")
    summary = str(memory.get("summary_zh_tw") or "").strip()
    if not summary:
        return _v2_exclude(record, "missing_summary", "missing_summary_zh_tw", status="invalid")
    record.update(
        {
            "content_type": content_type,
            "summary_zh_tw": summary,
            "subject_id": str(memory.get("subject_id") or "uruha_rushia"),
            "temporal_scope": _v2_temporal_scope(memory),
        }
    )
    for field in ("context_scope", "valid_from", "valid_to", "inference_type"):
        if memory.get(field):
            record[field] = memory[field]
    return record


def _v2_attach_source_audit_fields(record: dict[str, Any], memory: dict[str, Any]) -> None:
    """Copy source-side audit fields onto ``record`` so excluded L0 entries stay traceable.

    The retrieval layer (memory_index.json) is gated by ``memory_level in V2_RETRIEVAL_LEVELS``,
    so adding these fields to excluded records does not leak them into the retrieval set.
    """
    for field in ("content_type", "summary_zh_tw", "classification_reason", "context_scope",
                  "inference_type", "valid_from", "valid_to", "subject_id"):
        value = memory.get(field)
        if value not in (None, ""):
            record[field] = value
    temporal_scope = _v2_temporal_scope(memory)
    if temporal_scope != "unknown":
        record["temporal_scope"] = temporal_scope


def _v2_exclude(record: dict[str, Any], exclusion_reason: str, classification_reason: str, *, status: str = "normalized") -> dict[str, Any]:
    record["output_memory_id"] = None
    record["memory_level"] = "L0"
    record["classification_status"] = status
    record["exclusion_reason"] = exclusion_reason
    # Keep classification_reason unconditionally for audit so a downstream operator
    # can see why the source item was demoted to L0 without re-opening the artifact.
    if classification_reason:
        record["classification_reason"] = classification_reason
    return record


def _v2_classification(memory: dict[str, Any]) -> tuple[str | None, str | None]:
    content_type = str(memory.get("content_type") or "").strip()
    memory_level = str(memory.get("memory_level") or "").strip().upper()
    if content_type in V2_CONTENT_TYPES:
        if memory_level in V2_MEMORY_LEVELS:
            return content_type, memory_level
        if content_type == "external_content":
            return content_type, "L0"
        return content_type, "L1" if content_type in {"interaction_episode", "autobiographical_episode", "affective_state"} else "L2"
    legacy_category = _norm_key(memory.get("category"))
    return _V2_LEGACY_CATEGORY_MAP.get(legacy_category, (None, None))


def _v2_source_paths(artifact: dict[str, Any]) -> dict[str, str]:
    paths: dict[str, str] = {}
    transcript = str(artifact.get("source_path") or "").strip()
    bilingual = str(artifact.get("bilingual_path") or "").strip()
    if transcript:
        paths["transcript"] = transcript.replace("\\", "/")
    if bilingual:
        paths["bilingual"] = bilingual.replace("\\", "/")
    return paths


def _v2_temporal_scope(memory: dict[str, Any]) -> str:
    value = str(memory.get("temporal_scope") or "").strip()
    return value if value in V2_TEMPORAL_SCOPES else "unknown"


_CJK_CHAR_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _normalize_context_scope(value: Any) -> str:
    """Return a Chinese context description or empty string.

    The contract is: ``context_scope`` is a single 繁體中文情境描述.  Model
    outputs that look like English short labels (e.g. ``live_streaming``,
    ``career_history``) are rejected by returning an empty string so the
    field is omitted from the persisted record.  We never translate or
    rewrite the value, because doing so risks silently mutating the
    description.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if not _CJK_CHAR_RE.search(text):
        # No CJK characters at all → treat as English label / enum value.
        return ""
    return text


def _v2_retrieval_item(source: dict[str, Any]) -> dict[str, Any]:
    item = {
        "memory_id": source["output_memory_id"],
        "summary_zh_tw": source["summary_zh_tw"],
        "content_type": source["content_type"],
        "memory_level": source["memory_level"],
        "subject_id": source["subject_id"],
        "temporal_scope": source["temporal_scope"],
        "source_id": source["source_id"],
    }
    for field in ("context_scope", "valid_from", "valid_to", "inference_type"):
        if source.get(field):
            item[field] = source[field]
    return item
