"""正式 v2 三份索引的驗證。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from .common import _dict_list, _issue, _read_required_json, _string_list

V2_INDEX_FILENAMES = {
    "memory_index": "memory_index.json",
    "source_index": "source_index.json",
    "index_manifest": "index_manifest.json",
}
V2_CONTENT_TYPES = {
    "external_content", "interaction_episode", "autobiographical_episode", "persona_fact",
    "preference", "affective_state", "social_relation", "procedural_style",
}
V2_RETRIEVAL_LEVELS = {"L1", "L2", "L3"}
V2_CLASSIFICATION_STATUSES = {"ok", "normalized", "missing", "ambiguous", "invalid", "outlier", "need_review"}
V2_MODEL_FORBIDDEN_FIELDS = {
    "graph_ready", "graph_publishable", "persona_ready", "persona_gate", "needs_review",
    "human_review", "merge_group_key", "canonical_memory_id", "confidence_score", "tags",
    "atomic_note_ids", "event_ids", "evidence_refs", "predicate", "object", "raw_text",
}


def _validate_v2_index_artifacts(index_dir: Path, memory_dir: Path, issues: list[dict[str, str]]) -> None:
    payloads: dict[str, dict[str, Any]] = {}
    expected_types = {
        "memory_index": "memory_index",
        "source_index": "memory_source_index",
        "index_manifest": "memory_index_manifest",
    }
    for key, filename in V2_INDEX_FILENAMES.items():
        path = index_dir / filename
        data = _read_required_json(path, issues, expected_types[key])
        if data is None:
            continue
        payloads[key] = data
        _validate_v2_root(data, expected_types[key], str(path), issues)
    if len(payloads) != len(V2_INDEX_FILENAMES):
        return
    source_items = _validate_v2_source_index(
        payloads["source_index"], index_dir / V2_INDEX_FILENAMES["source_index"], memory_dir, issues
    )
    _validate_v2_memory_index(payloads["memory_index"], index_dir / V2_INDEX_FILENAMES["memory_index"], source_items, issues)
    _validate_v2_manifest(payloads["index_manifest"], index_dir / V2_INDEX_FILENAMES["index_manifest"], source_items, memory_dir, issues)


def _validate_v2_root(data: dict[str, Any], artifact_type: str, path: str, issues: list[dict[str, str]]) -> None:
    if data.get("schema_version") != 2:
        _issue(issues, path, "schema_version must be 2")
    if data.get("artifact_type") != artifact_type:
        _issue(issues, path, f"artifact_type must be {artifact_type}")
    _validate_v2_timestamp(data.get("generated_at"), path, issues)


def _validate_v2_timestamp(value: Any, path: str, issues: list[dict[str, str]]) -> None:
    if not isinstance(value, str) or not value.strip():
        _issue(issues, path, "missing generated_at")
        return
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        _issue(issues, path, "generated_at must be ISO 8601")
        return
    if parsed.tzinfo is None:
        _issue(issues, path, "generated_at must be timezone-aware")


def _validate_v2_memory_index(
    data: dict[str, Any], path: Path, source_items: list[dict[str, Any]], issues: list[dict[str, str]]
) -> None:
    items = _dict_list(data.get("items"))
    location = str(path)
    if data.get("source_artifact") != V2_INDEX_FILENAMES["source_index"]:
        _issue(issues, location, "source_artifact must reference source_index.json")
    if data.get("item_count") != len(items):
        _issue(issues, location, "item_count mismatch")
    level_counts = data.get("level_counts")
    content_type_counts = data.get("content_type_counts")
    if not isinstance(level_counts, dict):
        _issue(issues, location, "missing level_counts")
    if not isinstance(content_type_counts, dict):
        _issue(issues, location, "missing content_type_counts")
    source_by_id = {str(item.get("source_id") or ""): item for item in source_items}
    seen_memory_ids: set[str] = set()
    actual_levels: dict[str, int] = {level: 0 for level in V2_RETRIEVAL_LEVELS}
    actual_types: dict[str, int] = {}
    for index, item in enumerate(items):
        item_path = f"{location}#items[{index}]"
        memory_id = str(item.get("memory_id") or "").strip()
        if not memory_id or memory_id in seen_memory_ids:
            _issue(issues, item_path, "memory_id must be unique and non-empty")
        seen_memory_ids.add(memory_id)
        for field in ("summary_zh_tw", "content_type", "memory_level", "subject_id", "temporal_scope", "source_id"):
            if not str(item.get(field) or "").strip():
                _issue(issues, item_path, f"missing {field}")
        level = str(item.get("memory_level") or "")
        content_type = str(item.get("content_type") or "")
        if level not in V2_RETRIEVAL_LEVELS:
            _issue(issues, item_path, "memory_level must be L1, L2, or L3")
        else:
            actual_levels[level] += 1
        if content_type not in V2_CONTENT_TYPES or content_type == "external_content":
            _issue(issues, item_path, "content_type is not model-retrievable")
        else:
            actual_types[content_type] = actual_types.get(content_type, 0) + 1
        source = source_by_id.get(str(item.get("source_id") or ""))
        if source is None:
            _issue(issues, item_path, "source_id not found in source_index")
        elif source.get("output_memory_id") != memory_id:
            _issue(issues, item_path, "memory_id must match source_index output_memory_id")
        forbidden = sorted(V2_MODEL_FORBIDDEN_FIELDS.intersection(item))
        if forbidden:
            _issue(issues, item_path, f"model index contains forbidden fields: {', '.join(forbidden)}")
    if isinstance(level_counts, dict) and level_counts != actual_levels:
        _issue(issues, location, "level_counts mismatch")
    if isinstance(content_type_counts, dict) and content_type_counts != actual_types:
        _issue(issues, location, "content_type_counts mismatch")


def _validate_v2_source_index(
    data: dict[str, Any], path: Path, memory_dir: Path, issues: list[dict[str, str]]
) -> list[dict[str, Any]]:
    items = _dict_list(data.get("items"))
    location = str(path)
    if data.get("item_count") != len(items):
        _issue(issues, location, "item_count mismatch")
    repo_root = _infer_v2_repo_root(memory_dir)
    seen_source_ids: set[str] = set()
    for index, item in enumerate(items):
        item_path = f"{location}#items[{index}]"
        source_id = str(item.get("source_id") or "").strip()
        if not source_id or source_id in seen_source_ids:
            _issue(issues, item_path, "source_id must be unique and non-empty")
        seen_source_ids.add(source_id)
        for field in ("memory_level", "classification_status", "memory_artifact_path", "source_memory_id", "input_fingerprint", "source_paths", "atomic_note_ids", "evidence_refs"):
            if field not in item or item.get(field) in (None, ""):
                _issue(issues, item_path, f"missing {field}")
        level = str(item.get("memory_level") or "")
        if level not in {"L0", *V2_RETRIEVAL_LEVELS}:
            _issue(issues, item_path, "memory_level must be L0 through L3")
        if item.get("classification_status") not in V2_CLASSIFICATION_STATUSES:
            _issue(issues, item_path, "invalid classification_status")
        artifact_path = _v2_repo_path(repo_root, item.get("memory_artifact_path"), item_path, issues)
        artifact = _read_required_json(artifact_path, issues, "source stream_memory") if artifact_path else None
        if artifact is not None and artifact.get("input_fingerprint") != item.get("input_fingerprint"):
            _issue(issues, item_path, "input_fingerprint does not match memory artifact")
        if level == "L0":
            if item.get("output_memory_id") is not None:
                _issue(issues, item_path, "L0 output_memory_id must be null")
            if not str(item.get("exclusion_reason") or "").strip() and not str(item.get("classification_reason") or "").strip():
                _issue(issues, item_path, "L0 requires exclusion_reason or classification_reason")
        else:
            if not str(item.get("output_memory_id") or "").strip():
                _issue(issues, item_path, "retrieval source requires output_memory_id")
            if str(item.get("content_type") or "") not in V2_CONTENT_TYPES:
                _issue(issues, item_path, "retrieval source requires valid content_type")
            _validate_v2_source_lineage(item, artifact or {}, repo_root, item_path, issues)
    return items


def _validate_v2_source_lineage(
    item: dict[str, Any], artifact: dict[str, Any], repo_root: Path, path: str, issues: list[dict[str, str]]
) -> None:
    is_v2_memory = artifact.get("schema_version") == 2 and isinstance(artifact.get("items"), list)
    if is_v2_memory:
        memory_ids = {str(memory.get("memory_id") or "") for memory in _dict_list(artifact.get("items"))}
        if item.get("source_memory_id") not in memory_ids:
            _issue(issues, path, "source_memory_id not found in memory artifact")
        atomic_notes: dict[str, dict[str, Any]] = {}
    else:
        atomic_notes = {
        str(note.get("note_id") or ""): note
        for note in _dict_list(artifact.get("atomic_notes"))
        if str(note.get("note_id") or "")
        }
    for note_id in _string_list(item.get("atomic_note_ids")):
        if not is_v2_memory and note_id not in atomic_notes:
            _issue(issues, path, f"atomic_note_id not found in memory artifact: {note_id}")
    source_paths = item.get("source_paths") if isinstance(item.get("source_paths"), dict) else {}
    bilingual_path = _v2_repo_path(repo_root, source_paths.get("bilingual"), path, issues, required=False)
    bilingual = _read_required_json(bilingual_path, issues, "bilingual transcript") if bilingual_path else None
    available_segments = {
        segment.get("segment_index") for segment in _dict_list((bilingual or {}).get("segments"))
    }
    for ref in _dict_list(item.get("evidence_refs")):
        note_id = str(ref.get("note_id") or "")
        segment_index = ref.get("segment_index")
        if not is_v2_memory and note_id not in atomic_notes:
            _issue(issues, path, "evidence_ref note_id not found in memory artifact")
        if not isinstance(segment_index, int) or segment_index < 0:
            _issue(issues, path, "evidence_ref segment_index must be non-negative int")
        elif bilingual is None or segment_index not in available_segments:
            _issue(issues, path, "evidence_ref segment_index not found in bilingual transcript")


def _validate_v2_manifest(
    data: dict[str, Any], path: Path, source_items: list[dict[str, Any]], memory_dir: Path, issues: list[dict[str, str]]
) -> None:
    location = str(path)
    inputs = data.get("inputs") if isinstance(data.get("inputs"), dict) else {}
    outputs = data.get("outputs") if isinstance(data.get("outputs"), dict) else {}
    reconciliation = data.get("reconciliation") if isinstance(data.get("reconciliation"), dict) else {}
    source_count = len(source_items)
    retrieval_count = sum(item.get("memory_level") in V2_RETRIEVAL_LEVELS for item in source_items)
    l0_count = sum(item.get("memory_level") == "L0" for item in source_items)
    for field in ("input_memory_items", "source_records", "l0_records", "retrieval_records", "unexplained_loss_count"):
        if field not in reconciliation:
            _issue(issues, location, f"missing reconciliation.{field}")
    if inputs.get("memory_item_count") != source_count or reconciliation.get("input_memory_items") != source_count:
        _issue(issues, location, "input_memory_items must equal source records")
    if outputs.get("source_index_count") != source_count or reconciliation.get("source_records") != source_count:
        _issue(issues, location, "source_records mismatch")
    if outputs.get("memory_index_count") != retrieval_count or reconciliation.get("retrieval_records") != retrieval_count:
        _issue(issues, location, "retrieval_records mismatch")
    if reconciliation.get("l0_records") != l0_count:
        _issue(issues, location, "l0_records mismatch")
    if retrieval_count + l0_count != source_count or reconciliation.get("unexplained_loss_count") != 0:
        _issue(issues, location, "unexplained source record loss")
    validation = data.get("validation") if isinstance(data.get("validation"), dict) else {}
    if validation.get("status") != "passed" or validation.get("issue_count") != 0:
        _issue(issues, location, "manifest validation must be passed with zero issues")
    repo_root = _infer_v2_repo_root(memory_dir)
    source_artifacts = _dict_list(data.get("source_artifacts"))
    if inputs.get("memory_artifact_count") != len(source_artifacts):
        _issue(issues, location, "memory_artifact_count mismatch")
    for artifact in source_artifacts:
        artifact_path = _v2_repo_path(repo_root, artifact.get("path"), location, issues)
        loaded = _read_required_json(artifact_path, issues, "source stream_memory") if artifact_path else None
        if loaded is not None:
            if loaded.get("input_fingerprint") != artifact.get("input_fingerprint"):
                _issue(issues, location, "manifest input_fingerprint does not match source artifact")
            item_key = "items" if loaded.get("schema_version") == 2 else "memory_items"
            if artifact.get("memory_item_count") != len(_dict_list(loaded.get(item_key))):
                _issue(issues, location, "manifest memory_item_count does not match source artifact")


def _infer_v2_repo_root(memory_dir: Path) -> Path:
    resolved = memory_dir.resolve()
    return resolved.parent.parent if resolved.name == "memory" else resolved.parent


def _v2_repo_path(repo_root: Path, value: Any, path: str, issues: list[dict[str, str]], *, required: bool = True) -> Path | None:
    raw = str(value or "").strip()
    if not raw:
        if required:
            _issue(issues, path, "missing repo-relative path")
        return None
    candidate = Path(raw)
    if candidate.is_absolute() or "\\" in raw:
        _issue(issues, path, "path must be repo-relative POSIX")
        return None
    resolved = (repo_root / candidate).resolve()
    try:
        resolved.relative_to(repo_root)
    except ValueError:
        _issue(issues, path, "path escapes repo root")
        return None
    if not resolved.exists():
        _issue(issues, path, f"referenced path does not exist: {raw}")
        return None
    return resolved
