"""索引驗證入口與 graph／審查檢視的驗證。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import read_json

from .common import _dict_list, _issue, _read_required_json, _string_list, _validate_root
from .index_v2 import V2_INDEX_FILENAMES, _validate_v2_index_artifacts

REQUIRED_INDEX_ARTIFACTS = {
    "entity_index": "entity_index.json",
    "event_index": "event_index.json",
    "global_memory_index": "memory_index.json",
    "graph_memory_publishable": "graph_memory_publishable.json",
    "persona_memory_candidates": "persona_memory_candidates.json",
    "persona_memory_publishable": "persona_memory_publishable.json",
    "kg_triples_preview": "kg_triples_preview.json",
    "merge_decisions": "merge_decisions.json",
    "conflict_queue": "conflict_queue.json",
    "review_queue": "review_queue.json",
    "human_review_log": "human_review_log.json",
    "wiki_context_pack": "wiki_context_pack.json",
}


def _validate_index_artifacts(
    index_dir: Path, issues: list[dict[str, str]], *, memory_dir: Path | None = None
) -> None:
    v2_paths = [index_dir / filename for filename in V2_INDEX_FILENAMES.values()]
    if any(path.exists() for path in v2_paths):
        _validate_v2_index_artifacts(index_dir, memory_dir or Path("data/memory"), issues)
        return
    loaded_artifacts: dict[str, dict[str, Any]] = {}
    for artifact_type, filename in REQUIRED_INDEX_ARTIFACTS.items():
        path = index_dir / filename
        data = _read_required_json(path, issues, artifact_type)
        if data:
            loaded_artifacts[artifact_type] = data
            _validate_root(data, artifact_type, str(path), issues)
            if artifact_type == "entity_index":
                _validate_entity_index(data, str(path), issues)
            if artifact_type in {"graph_memory_publishable", "persona_memory_candidates", "persona_memory_publishable"}:
                _validate_memory_view(data, artifact_type, str(path), issues)
            if artifact_type == "kg_triples_preview":
                _validate_kg_triples_preview(data, str(path), issues)
    _validate_graph_publishable_cross_artifacts(index_dir, loaded_artifacts, issues)
    merge_decisions = index_dir / "merge_decisions.json"
    if merge_decisions.exists():
        data = read_json(merge_decisions)
        for index, decision in enumerate(_dict_list(data.get("decisions"))):
            if decision.get("resolver") != "deterministic":
                _issue(issues, f"{merge_decisions}#decisions[{index}]", "resolver must be deterministic")


def _validate_entity_index(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    for index, entity in enumerate(_dict_list(data.get("entities"))):
        entity_path = f"{path}#entities[{index}]"
        if not str(entity.get("entity_id") or "").strip():
            _issue(issues, entity_path, "missing entity_id")
        if _string_list(entity.get("source_paths")) and not any(
            _string_list(entity.get(field)) for field in ("atomic_note_ids", "event_ids", "memory_ids")
        ):
            _issue(issues, entity_path, "entity has no linked note/event/memory ids")


def _validate_kg_triples_preview(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    for index, item in enumerate(_dict_list(data.get("items"))):
        item_path = f"{path}#items[{index}]"
        object_kind = str(item.get("object_kind") or "").strip()
        object_text = str(item.get("object_text") or "").strip()
        object_entity_id = str(item.get("object_entity_id") or "").strip()
        if object_kind and object_kind not in {"entity", "text"}:
            _issue(issues, item_path, "object_kind must be entity or text")
        if object_kind == "entity" and not object_entity_id:
            _issue(issues, item_path, "entity object requires object_entity_id")
        if object_entity_id and object_kind != "entity":
            _issue(issues, item_path, "object_entity_id requires object_kind=entity")
        if object_kind and not object_text:
            _issue(issues, item_path, "object_text required when object_kind is set")

    skipped = data.get("skipped_atomic_notes")
    if not isinstance(skipped, dict):
        _issue(issues, path, "missing skipped_atomic_notes")
        return
    items = _dict_list(skipped.get("items"))
    if skipped.get("count") != len(items):
        _issue(issues, path, "skipped_atomic_notes count mismatch")
    if not isinstance(skipped.get("reason_counts"), dict):
        _issue(issues, path, "missing skipped_atomic_notes reason_counts")
    if not isinstance(skipped.get("missing_field_counts"), dict):
        _issue(issues, path, "missing skipped_atomic_notes missing_field_counts")
    for index, item in enumerate(items):
        item_path = f"{path}#skipped_atomic_notes.items[{index}]"
        if not str(item.get("reason") or "").strip():
            _issue(issues, item_path, "missing skipped reason")
        if not str(item.get("source_path") or "").strip():
            _issue(issues, item_path, "missing skipped source_path")


def _validate_memory_view(data: dict[str, Any], artifact_type: str, path: str, issues: list[dict[str, str]]) -> None:
    if data.get("source_artifact_type") != "global_memory_index":
        _issue(issues, path, "source_artifact_type must be global_memory_index")
    items = _dict_list(data.get("items"))
    if data.get("item_count") != len(items):
        _issue(issues, path, "item_count mismatch")
    graph_quality_blockers = _string_list(data.get("graph_quality_blockers"))
    if artifact_type == "graph_memory_publishable" and graph_quality_blockers and items:
        _issue(issues, path, "graph publishable view cannot contain items while graph quality blockers exist")
    coverage_summary = data.get("translation_coverage_summary")
    if artifact_type == "graph_memory_publishable" and coverage_summary is not None:
        if not isinstance(coverage_summary, dict):
            _issue(issues, path, "translation_coverage_summary must be an object")
        else:
            if (
                int(coverage_summary.get("non_ok_segment_count") or 0) > 0
                and "translation_coverage_loss" not in graph_quality_blockers
            ):
                _issue(issues, path, "translation coverage loss must be a graph quality blocker")
            if not isinstance(coverage_summary.get("memory_coverage_loss_reasons", {}), dict):
                _issue(issues, path, "memory_coverage_loss_reasons must be an object")
            if not isinstance(coverage_summary.get("source_files_with_translation_gaps", []), list):
                _issue(issues, path, "source_files_with_translation_gaps must be a list")
    for index, item in enumerate(items):
        item_path = f"{path}#items[{index}]"
        if not str(item.get("canonical_memory_id") or "").strip():
            _issue(issues, item_path, "missing canonical_memory_id")
        if artifact_type == "graph_memory_publishable":
            if item.get("graph_ready") is not True:
                _issue(issues, item_path, "graph publishable item must have graph_ready=true")
            if item.get("graph_publishable") is not True:
                _issue(issues, item_path, "graph publishable item must have graph_publishable=true")
            if item.get("needs_review") is True:
                _issue(issues, item_path, "graph publishable item cannot need review")
            if int(item.get("source_count") or 0) < 2:
                stability_levels = set(_string_list(item.get("stability_levels")))
                if item.get("related_event_ids") or "event_scoped" in stability_levels:
                    _issue(issues, item_path, "graph publishable item cannot be single-source event-scoped")
        if artifact_type == "persona_memory_publishable":
            if item.get("persona_ready") is not True:
                _issue(issues, item_path, "persona publishable item must have persona_ready=true")
            if item.get("needs_review") is True:
                _issue(issues, item_path, "persona publishable item cannot need review")


def _validate_graph_publishable_cross_artifacts(
    index_dir: Path,
    artifacts: dict[str, dict[str, Any]],
    issues: list[dict[str, str]],
) -> None:
    memory_by_id = {
        str(item.get("canonical_memory_id") or "").strip(): item
        for item in _dict_list((artifacts.get("global_memory_index") or {}).get("memory_index"))
        if str(item.get("canonical_memory_id") or "").strip()
    }
    for artifact_type in (
        "graph_memory_publishable",
        "persona_memory_candidates",
        "persona_memory_publishable",
    ):
        _validate_memory_view_references(
            index_dir, artifact_type, artifacts.get(artifact_type) or {}, memory_by_id, issues
        )

    graph_view = artifacts.get("graph_memory_publishable") or {}
    items = _dict_list(graph_view.get("items"))
    if not items:
        return
    graph_path = str(index_dir / REQUIRED_INDEX_ARTIFACTS["graph_memory_publishable"])
    kg_triples = _dict_list((artifacts.get("kg_triples_preview") or {}).get("items"))
    if not kg_triples:
        _issue(issues, graph_path, "graph publishable view cannot contain items while kg triples are empty")
    entities = _dict_list((artifacts.get("entity_index") or {}).get("entities"))
    if not entities:
        _issue(issues, graph_path, "graph publishable view cannot contain items while entity index is empty")


def _validate_memory_view_references(
    index_dir: Path,
    artifact_type: str,
    data: dict[str, Any],
    memory_by_id: dict[str, dict[str, Any]],
    issues: list[dict[str, str]],
) -> None:
    path = str(index_dir / REQUIRED_INDEX_ARTIFACTS[artifact_type])
    for index, item in enumerate(_dict_list(data.get("items"))):
        item_path = f"{path}#items[{index}]"
        memory_id = str(item.get("canonical_memory_id") or "").strip()
        source_memory = memory_by_id.get(memory_id)
        if source_memory is None:
            _issue(issues, item_path, "memory view item must exist in memory_index")
            continue
        if artifact_type == "graph_memory_publishable" and source_memory.get("graph_publishable") is not True:
            _issue(issues, item_path, "graph publishable item must match memory_index graph_publishable=true")
        if artifact_type == "persona_memory_publishable" and source_memory.get("persona_ready") is not True:
            _issue(issues, item_path, "persona publishable item must match memory_index persona_ready=true")
