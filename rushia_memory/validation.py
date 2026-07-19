from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import read_json
from rushia_memory.schemas import SCHEMA_VERSION


CANONICAL_DISPLAY_NAME_ZH = "潤羽露西亞"
NON_CANONICAL_PRIMARY_ENTITY_NAMES = ("潤羽露西婭", "露西婭")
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


def validate_translation_memory_outputs(
    *,
    report_path: str | Path = "reports/translation_memory_sample_report.json",
    translated_dir: str | Path = "data/translated",
    memory_dir: str | Path = "data/memory",
    index_dir: str | Path = "data/memory/index",
    review_highlights_path: str | Path = "reports/review_highlights.json",
) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    report = _read_required_json(report_path, issues, "translation_memory_sample_report")
    if report:
        _validate_root(report, "translation_memory_sample_report", str(report_path), issues)
        _validate_report(report, Path(report_path), issues)

    summaries: dict[str, dict[str, Any]] = {}
    for path in sorted(Path(translated_dir).rglob("*.bilingual.json")):
        _validate_bilingual(read_json(path), str(path), issues)

    for path in sorted(Path(memory_dir).rglob("*.stream_summary.json")):
        data = read_json(path)
        _validate_stream_summary(data, str(path), issues)
        summaries[str(path.resolve())] = data

    memories: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(Path(memory_dir).rglob("*.memory.json")):
        data = read_json(path)
        _validate_stream_memory(data, str(path), issues)
        memories.append((path, data))

    _validate_summary_memory_alignment(summaries, memories, issues)

    _validate_index_artifacts(Path(index_dir), issues)

    review_highlights = _read_required_json(review_highlights_path, issues, "review_highlights")
    if review_highlights:
        _validate_root(review_highlights, "review_highlights", str(review_highlights_path), issues)

    return {
        "ok": not issues,
        "issue_count": len(issues),
        "issues": issues,
    }


def _read_required_json(path: str | Path, issues: list[dict[str, str]], artifact_type: str) -> dict[str, Any] | None:
    input_path = Path(path)
    if not input_path.exists():
        _issue(issues, str(input_path), f"missing {artifact_type} artifact")
        return None
    data = read_json(input_path)
    if not isinstance(data, dict):
        _issue(issues, str(input_path), "artifact must be a JSON object")
        return None
    return data


def _validate_root(data: dict[str, Any], artifact_type: str, path: str, issues: list[dict[str, str]]) -> None:
    if data.get("schema_version") != SCHEMA_VERSION:
        _issue(issues, path, f"schema_version must be {SCHEMA_VERSION}")
    if data.get("artifact_type") != artifact_type:
        _issue(issues, path, f"artifact_type must be {artifact_type}")


def _validate_bilingual(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    _validate_root(data, "bilingual_transcript", path, issues)
    for field in ("source_path", "input_fingerprint", "prompt_version", "context_pack_version"):
        if not data.get(field):
            _issue(issues, path, f"missing {field}")
    for index, segment in enumerate(_dict_list(data.get("segments"))):
        segment_path = f"{path}#segments[{index}]"
        for field in ("segment_index", "segment_uid", "timestamp", "ja_text", "ja_raw_text", "translation_status"):
            if field not in segment:
                _issue(issues, segment_path, f"missing {field}")
        if segment.get("translation_status") == "ok" and not str(segment.get("zh_tw_text") or "").strip():
            _issue(issues, segment_path, "ok translation requires zh_tw_text")


def _validate_report(data: dict[str, Any], path: Path, issues: list[dict[str, str]]) -> None:
    for field in ("overall_status", "ready_for_downstream", "retry_recommended", "retry_candidates_path"):
        if field not in data:
            _issue(issues, str(path), f"missing {field}")
    if data.get("overall_status") == "ready" and data.get("ready_for_downstream") is not True:
        _issue(issues, str(path), "ready report must be ready_for_downstream")
    if data.get("dry_run") is True and data.get("ready_for_downstream") is True:
        _issue(issues, str(path), "dry_run report cannot be ready_for_downstream")
    retry_candidates_ref = str(data.get("retry_candidates_path") or "").strip()
    if not retry_candidates_ref:
        return
    retry_candidates_path = Path(_resolve_reference_path(path, retry_candidates_ref))
    retry_candidates = _read_required_json(retry_candidates_path, issues, "translation_memory_retry_candidates")
    if not retry_candidates:
        return
    _validate_root(retry_candidates, "translation_memory_retry_candidates", str(retry_candidates_path), issues)
    items = _dict_list(retry_candidates.get("items"))
    if retry_candidates.get("retry_candidate_count") != len(items):
        _issue(issues, str(retry_candidates_path), "retry_candidate_count mismatch")
    if data.get("retry_recommended") is True and not items:
        _issue(issues, str(retry_candidates_path), "retry_recommended report requires retry candidates")
    for index, item in enumerate(items):
        item_path = f"{retry_candidates_path}#items[{index}]"
        for field in (
            "source_path",
            "failed_stages",
            "reason",
            "translation_status_counts",
            "summary_status",
            "memory_status",
            "stage_errors",
        ):
            if field not in item:
                _issue(issues, item_path, f"missing {field}")
        if not _string_list(item.get("failed_stages")):
            _issue(issues, item_path, "missing failed_stages")


def _validate_stream_summary(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    _validate_root(data, "stream_summary", path, issues)
    for field in (
        "source_path",
        "bilingual_path",
        "input_fingerprint",
        "summary_id",
        "prompt_version",
        "review_status",
    ):
        if not data.get(field):
            _issue(issues, path, f"missing {field}")
    translated_segment_count = data.get("translated_segment_count")
    translated_ok_segment_count = data.get("translated_ok_segment_count")
    selected_segment_count = data.get("selected_segment_count")
    if translated_ok_segment_count is not None and translated_ok_segment_count != translated_segment_count:
        _issue(issues, path, "translated_ok_segment_count must match translated_segment_count")
    if (
        isinstance(selected_segment_count, int)
        and isinstance(translated_segment_count, int)
        and selected_segment_count < translated_segment_count
    ):
        _issue(issues, path, "selected_segment_count cannot be smaller than translated_segment_count")
    _validate_stage_errors(data, path, issues)
    _validate_generated_text_fields(
        data,
        path,
        [
            ("title", data.get("title")),
            ("summary_zh_tw", data.get("summary_zh_tw")),
            ("key_topics", data.get("key_topics")),
        ],
        issues,
    )


def _validate_stream_memory(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    _validate_root(data, "stream_memory", path, issues)
    for field in ("source_path", "bilingual_path", "stream_summary_path", "input_fingerprint", "prompt_version"):
        if not data.get(field):
            _issue(issues, path, f"missing {field}")
    if not _dict_list(data.get("provenance_refs")):
        _issue(issues, path, "missing provenance_refs")
    _validate_stage_errors(data, path, issues)

    note_ids = set()
    for index, note in enumerate(_dict_list(data.get("atomic_notes"))):
        note_path = f"{path}#atomic_notes[{index}]"
        note_id = str(note.get("note_id") or "").strip()
        if not note_id:
            _issue(issues, note_path, "missing note_id")
        else:
            note_ids.add(note_id)
        for field in ("subject", "predicate", "object", "claim_zh_tw"):
            if not str(note.get(field) or "").strip():
                _issue(issues, note_path, f"missing {field}")
        if not _dict_list(note.get("evidence_refs")):
            _issue(issues, note_path, "missing evidence_refs")
        if note.get("support_level") == "inferred" and note.get("needs_review") is not True:
            _issue(issues, note_path, "inferred note must need review")
        _validate_generated_text_fields(
            data,
            note_path,
            [("claim_zh_tw", note.get("claim_zh_tw"))],
            issues,
        )

    event_ids = set()
    for index, event in enumerate(_dict_list(data.get("event_items"))):
        event_path = f"{path}#event_items[{index}]"
        event_id = str(event.get("event_id") or "").strip()
        if event_id:
            event_ids.add(event_id)
        _validate_generated_text_fields(
            data,
            event_path,
            [
                ("title", event.get("title")),
                ("summary_zh_tw", event.get("summary_zh_tw")),
            ],
            issues,
        )

    for index, memory in enumerate(_dict_list(data.get("memory_items"))):
        memory_path = f"{path}#memory_items[{index}]"
        atomic_note_ids = [str(item) for item in memory.get("atomic_note_ids", [])]
        if not atomic_note_ids:
            _issue(issues, memory_path, "missing atomic_note_ids")
        for note_id in atomic_note_ids:
            if note_id not in note_ids:
                _issue(issues, memory_path, f"atomic_note_id not found: {note_id}")
        if memory.get("support_level") == "inferred" and memory.get("needs_review") is not True:
            _issue(issues, memory_path, "inferred memory must need review")
        for event_id in _string_list(memory.get("related_event_ids")):
            if event_id not in event_ids:
                _issue(issues, memory_path, f"related_event_id not found: {event_id}")
        _validate_generated_text_fields(
            data,
            memory_path,
            [("title", memory.get("title"))],
            issues,
        )


def _validate_summary_memory_alignment(
    summaries: dict[str, dict[str, Any]],
    memories: list[tuple[Path, dict[str, Any]]],
    issues: list[dict[str, str]],
) -> None:
    for memory_path, memory in memories:
        summary_ref = str(memory.get("stream_summary_path") or "").strip()
        if not summary_ref:
            continue
        summary_path = _resolve_reference_path(memory_path, summary_ref)
        summary = summaries.get(summary_path)
        if summary is None:
            _issue(issues, str(memory_path), f"stream_summary_path not found: {summary_ref}")
            continue
        summary_event_ids = _string_list(summary.get("event_candidate_ids"))
        memory_event_ids = [
            str(item.get("event_id") or "").strip()
            for item in _dict_list(memory.get("event_items"))
            if str(item.get("event_id") or "").strip()
        ]
        if not memory_event_ids:
            continue
        if summary_event_ids != memory_event_ids:
            _issue(
                issues,
                str(memory_path),
                f"event_candidate_ids mismatch: summary={summary_event_ids} memory={memory_event_ids}",
            )


def _validate_index_artifacts(index_dir: Path, issues: list[dict[str, str]]) -> None:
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


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _resolve_reference_path(base_path: Path, reference: str) -> str:
    reference_path = Path(reference)
    if reference_path.is_absolute():
        return str(reference_path.resolve())
    if reference_path.exists():
        return str(reference_path.resolve())
    return str((base_path.parent / reference_path).resolve())


def _validate_stage_errors(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    stage_errors = _string_list(data.get("stage_errors"))
    if any("memory_tagger_failed" in item for item in stage_errors):
        _issue(issues, path, "memory_tagger_failed stage error present")


def _validate_generated_text_fields(
    data: dict[str, Any],
    path: str,
    fields: list[tuple[str, Any]],
    issues: list[dict[str, str]],
) -> None:
    if str(data.get("display_name_zh") or "").strip() != CANONICAL_DISPLAY_NAME_ZH:
        return
    for field_name, value in fields:
        for text in _text_values(value):
            for alias in NON_CANONICAL_PRIMARY_ENTITY_NAMES:
                if alias in text:
                    _issue(issues, path, f"non-canonical primary entity name in {field_name}: {alias}")
                    break


def _text_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return []


def _issue(issues: list[dict[str, str]], path: str, message: str) -> None:
    issues.append({"path": path, "message": message})
