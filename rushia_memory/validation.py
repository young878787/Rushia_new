from __future__ import annotations

from datetime import datetime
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


def validate_translation_memory_outputs(
    *,
    report_path: str | Path = "reports/translation_memory_sample_report.json",
    translated_dir: str | Path = "data/translated",
    memory_dir: str | Path = "data/memory",
    index_dir: str | Path = "data/memory/index",
    review_highlights_path: str | Path = "reports/review_highlights.json",
) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    report = _read_required_json(report_path, issues, "translation_memory_pipeline_report")
    if report:
        if report.get("schema_version") == 2 and report.get("artifact_type") == "translation_memory_pipeline_report":
            _validate_v2_pipeline_report(report, Path(report_path), issues)
        else:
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
    memory_root = Path(memory_dir)
    for path in sorted(memory_root.rglob("*.memory.json")):
        if "work" in path.relative_to(memory_root).parts:
            continue
        data = read_json(path)
        if data.get("schema_version") == 2 and isinstance(data.get("items"), list):
            _validate_v2_stream_memory(data, str(path), issues)
        else:
            _validate_stream_memory(data, str(path), issues)
        memories.append((path, data))

    work_root = Path(memory_dir) / "work"
    if work_root.exists():
        for path in sorted(work_root.rglob("*.json")):
            _validate_memory_window_work(read_json(path), str(path), issues)

    _validate_summary_memory_alignment(
        summaries,
        [(path, data) for path, data in memories if not (data.get("schema_version") == 2 and isinstance(data.get("items"), list))],
        issues,
    )

    _validate_index_artifacts(Path(index_dir), issues, memory_dir=Path(memory_dir))

    if not (report and report.get("schema_version") == 2):
        review_highlights = _read_required_json(review_highlights_path, issues, "review_highlights")
        if review_highlights:
            _validate_root(review_highlights, "review_highlights", str(review_highlights_path), issues)

    return {
        "ok": not issues,
        "issue_count": len(issues),
        "issues": issues,
    }


def _validate_v2_pipeline_report(data: dict[str, Any], path: Path, issues: list[dict[str, str]]) -> None:
    if data.get("status") not in {"completed", "dry_run", "failed"}:
        _issue(issues, str(path), "invalid pipeline status")
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    required = (
        "input_file_count", "processed_file_count", "failed_file_count", "eligible_segment_count",
        "selected_segment_count", "translated_ok_segment_count", "memory_source_item_count",
        "l0_count", "l1_count", "l2_count", "l3_count", "confirmed_memory_count",
        "retrieval_memory_count", "classification_issue_count", "unexplained_loss_count",
    )
    for field in required:
        if not isinstance(counts.get(field), int) or isinstance(counts.get(field), bool) or counts[field] < 0:
            _issue(issues, str(path), f"invalid counts.{field}")
    if counts and counts.get("processed_file_count", 0) + counts.get("failed_file_count", 0) != counts.get("input_file_count", 0):
        _issue(issues, str(path), "processed and failed file counts must equal inputs")
    if counts and sum(counts.get(field, 0) for field in ("l0_count", "l1_count", "l2_count", "l3_count")) != counts.get("memory_source_item_count", 0):
        _issue(issues, str(path), "memory level counts must equal source count")
    if counts and counts.get("confirmed_memory_count") != counts.get("l3_count"):
        _issue(issues, str(path), "confirmed_memory_count must equal l3_count")
    if counts and counts.get("retrieval_memory_count") != sum(counts.get(field, 0) for field in ("l1_count", "l2_count", "l3_count")):
        _issue(issues, str(path), "retrieval_memory_count mismatch")
    if data.get("status") == "completed" and counts.get("unexplained_loss_count") != 0:
        _issue(issues, str(path), "completed report cannot have unexplained loss")
    if data.get("status") == "completed":
        for index, output in enumerate(_dict_list(data.get("outputs"))):
            output_path = f"{path}#outputs[{index}]"
            output_counts = output.get("counts") if isinstance(output.get("counts"), dict) else {}
            if output.get("memory_status") != "ok":
                _issue(issues, output_path, "completed pipeline output must have memory_status=ok")
            if output_counts.get("selected_segment_count") != output_counts.get("eligible_segment_count"):
                _issue(issues, output_path, "completed output must fully cover eligible segments")
            if output_counts.get("unprocessed_segment_count") != 0:
                _issue(issues, output_path, "completed output has unprocessed segments")
    artifacts = data.get("artifacts") if isinstance(data.get("artifacts"), dict) else {}
    for field in ("memory_index", "source_index", "index_manifest"):
        if not str(artifacts.get(field) or "").strip():
            _issue(issues, str(path), f"missing artifacts.{field}")


def _validate_v2_stream_memory(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    _validate_v2_root(data, "stream_memory", path, issues)
    for field in ("source_path", "bilingual_path", "input_fingerprint", "counts"):
        if field not in data or data.get(field) in (None, ""):
            _issue(issues, path, f"missing {field}")
    if "stream_summary_zh_tw" not in data:
        _issue(issues, path, "missing stream_summary_zh_tw")
    items = _dict_list(data.get("items"))
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    for field in ("eligible_segment_count", "selected_segment_count", "unprocessed_segment_count", "item_count", "l0_count", "l1_count", "l2_count", "l3_count", "confirmed_memory_count"):
        if not isinstance(counts.get(field), int) or isinstance(counts.get(field), bool) or counts[field] < 0:
            _issue(issues, path, f"invalid counts.{field}")
    if counts and counts.get("eligible_segment_count") != counts.get("selected_segment_count", 0) + counts.get("unprocessed_segment_count", 0):
        _issue(issues, path, "eligible segment count mismatch")
    if counts and counts.get("item_count") != len(items):
        _issue(issues, path, "item_count mismatch")
    for index, item in enumerate(items):
        item_path = f"{path}#items[{index}]"
        for field in ("memory_id", "summary_zh_tw", "memory_level", "subject_role", "speech_mode", "temporal_scope", "evidence_refs"):
            if field not in item or item.get(field) in (None, ""):
                _issue(issues, item_path, f"missing {field}")
        if item.get("memory_level") not in {"L0", *V2_RETRIEVAL_LEVELS}:
            _issue(issues, item_path, "invalid memory_level")
        if item.get("memory_level") != "L0" and item.get("content_type") not in V2_CONTENT_TYPES:
            _issue(issues, item_path, "missing or invalid content_type")


def _validate_memory_window_work(data: Any, path: str, issues: list[dict[str, str]]) -> None:
    if not isinstance(data, dict):
        _issue(issues, path, "work artifact must be a JSON object")
        return
    if data.get("artifact_type") != "memory_window_work":
        _issue(issues, path, "invalid work artifact_type")
    if data.get("status") not in {"success", "failed"}:
        _issue(issues, path, "invalid work status")
    if not isinstance(data.get("contract"), dict):
        _issue(issues, path, "missing work contract")
    if not str(data.get("window_id") or "").strip():
        _issue(issues, path, "missing window_id")
    segment_indexes = data.get("segment_indexes")
    if not isinstance(segment_indexes, list) or not segment_indexes or any(
        not isinstance(index, int) or isinstance(index, bool) or index < 0 for index in segment_indexes
    ):
        _issue(issues, path, "invalid segment_indexes")
    truncation = _dict_list(data.get("truncation"))
    expected_truncated = sum(
        any(
            item.get(field) is True
            for field in ("ja_text_truncated", "ja_raw_text_truncated", "zh_tw_text_truncated")
        )
        for item in truncation
    )
    if data.get("truncated_segment_count") != expected_truncated:
        _issue(issues, path, "truncated_segment_count mismatch")
    if data.get("status") != "success":
        return
    accepted = _dict_list(data.get("accepted_items"))
    rejected = _dict_list(data.get("rejected_items"))
    if data.get("accepted_item_count") != len(accepted) or data.get("rejected_item_count") != len(rejected):
        _issue(issues, path, "candidate count mismatch")
    if data.get("raw_candidate_count") != len(accepted) + len(rejected):
        _issue(issues, path, "candidate reconciliation mismatch")
    for index, item in enumerate(rejected):
        if not isinstance(item.get("ordinal"), int) or not str(item.get("reason_code") or "").strip():
            _issue(issues, f"{path}#rejected_items[{index}]", "invalid rejected candidate")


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
    # v1 artifacts remain readable during the additive v2 migration.  New v2
    # formal index files use _validate_v2_root and therefore still require 2.
    if data.get("schema_version") not in {1, SCHEMA_VERSION}:
        _issue(issues, path, f"schema_version must be 1 or {SCHEMA_VERSION}")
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
    if data.get("schema_version") == 2:
        _validate_stream_memory_v2(data, path, issues)
        return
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
            [("title", event.get("title")), ("summary_zh_tw", event.get("summary_zh_tw"))],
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
        _validate_generated_text_fields(data, memory_path, [("title", memory.get("title"))], issues)


def _validate_stream_memory_v2(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    _validate_v2_root(data, "stream_memory", path, issues)
    for field in ("source_path", "bilingual_path", "input_fingerprint", "stream_summary_zh_tw", "counts", "items"):
        if field not in data or data.get(field) in (None, ""):
            _issue(issues, path, f"missing {field}")
    items = _dict_list(data.get("items"))
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    if counts.get("item_count") != len(items):
        _issue(issues, path, "counts.item_count mismatch")
    observed = {level: sum(item.get("memory_level") == level for item in items) for level in ("L0", "L1", "L2", "L3")}
    for level, count in observed.items():
        if counts.get(f"{level.lower()}_count") != count:
            _issue(issues, path, f"counts.{level.lower()}_count mismatch")
    if counts.get("confirmed_memory_count") != observed["L3"]:
        _issue(issues, path, "confirmed_memory_count must equal L3 count")
    seen_ids: set[str] = set()
    for index, item in enumerate(items):
        item_path = f"{path}#items[{index}]"
        memory_id = str(item.get("memory_id") or "").strip()
        if not memory_id or memory_id in seen_ids:
            _issue(issues, item_path, "memory_id must be unique and non-empty")
        seen_ids.add(memory_id)
        for field in ("summary_zh_tw", "memory_level", "subject_role", "speech_mode", "temporal_scope", "evidence_refs"):
            if field not in item or item.get(field) in (None, "", []):
                _issue(issues, item_path, f"missing {field}")
        if item.get("memory_level") not in {"L0", "L1", "L2", "L3"}:
            _issue(issues, item_path, "invalid memory_level")
        if item.get("subject_role") not in {"primary", "external", "unknown"}:
            _issue(issues, item_path, "invalid subject_role")
        if item.get("memory_level") in {"L1", "L2", "L3"} and item.get("subject_role") != "primary":
            _issue(issues, item_path, "retrieval memory must have primary subject_role")
        if item.get("memory_level") in {"L1", "L2", "L3"} and item.get("content_type") not in V2_CONTENT_TYPES:
            _issue(issues, item_path, "retrieval memory requires valid content_type")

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
