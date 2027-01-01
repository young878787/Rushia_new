"""pipeline 產物的驗證入口。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import read_json

from .common import (
    _dict_list,
    _issue,
    _read_required_json,
    _resolve_reference_path,
    _string_list,
    _validate_root,
)
from .index_v2 import V2_CONTENT_TYPES, V2_RETRIEVAL_LEVELS, _validate_v2_root
from .index_views import _validate_index_artifacts

CANONICAL_DISPLAY_NAME_ZH = "潤羽露西亞"
NON_CANONICAL_PRIMARY_ENTITY_NAMES = ("潤羽露西婭", "露西婭")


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
