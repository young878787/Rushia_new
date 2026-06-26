from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import read_json
from rushia_memory.schemas import SCHEMA_VERSION


REQUIRED_INDEX_ARTIFACTS = {
    "entity_index": "entity_index.json",
    "event_index": "event_index.json",
    "global_memory_index": "memory_index.json",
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
    translated_dir: str | Path = "data_translated/雜談",
    memory_dir: str | Path = "data_memory/雜談",
    index_dir: str | Path = "data_memory/index",
    review_highlights_path: str | Path = "reports/review_highlights.json",
) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    report = _read_required_json(report_path, issues, "translation_memory_sample_report")
    if report:
        _validate_root(report, "translation_memory_sample_report", str(report_path), issues)
        if "overall_status" not in report:
            _issue(issues, str(report_path), "missing overall_status")

    for path in sorted(Path(translated_dir).glob("*.bilingual.json")):
        _validate_bilingual(read_json(path), str(path), issues)

    for path in sorted(Path(memory_dir).glob("*.stream_summary.json")):
        _validate_stream_summary(read_json(path), str(path), issues)

    for path in sorted(Path(memory_dir).glob("*.memory.json")):
        _validate_stream_memory(read_json(path), str(path), issues)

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


def _validate_stream_summary(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    _validate_root(data, "stream_summary", path, issues)
    for field in ("source_path", "bilingual_path", "input_fingerprint", "summary_id", "prompt_version"):
        if not data.get(field):
            _issue(issues, path, f"missing {field}")


def _validate_stream_memory(data: dict[str, Any], path: str, issues: list[dict[str, str]]) -> None:
    _validate_root(data, "stream_memory", path, issues)
    for field in ("source_path", "bilingual_path", "stream_summary_path", "input_fingerprint", "prompt_version"):
        if not data.get(field):
            _issue(issues, path, f"missing {field}")
    if not _dict_list(data.get("provenance_refs")):
        _issue(issues, path, "missing provenance_refs")

    note_ids = set()
    for index, note in enumerate(_dict_list(data.get("atomic_notes"))):
        note_path = f"{path}#atomic_notes[{index}]"
        note_id = str(note.get("note_id") or "").strip()
        if not note_id:
            _issue(issues, note_path, "missing note_id")
        else:
            note_ids.add(note_id)
        if not _dict_list(note.get("evidence_refs")):
            _issue(issues, note_path, "missing evidence_refs")
        if note.get("support_level") == "inferred" and note.get("needs_review") is not True:
            _issue(issues, note_path, "inferred note must need review")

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


def _validate_index_artifacts(index_dir: Path, issues: list[dict[str, str]]) -> None:
    for artifact_type, filename in REQUIRED_INDEX_ARTIFACTS.items():
        path = index_dir / filename
        data = _read_required_json(path, issues, artifact_type)
        if data:
            _validate_root(data, artifact_type, str(path), issues)
    merge_decisions = index_dir / "merge_decisions.json"
    if merge_decisions.exists():
        data = read_json(merge_decisions)
        for index, decision in enumerate(_dict_list(data.get("decisions"))):
            if decision.get("resolver") != "deterministic":
                _issue(issues, f"{merge_decisions}#decisions[{index}]", "resolver must be deterministic")


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _issue(issues: list[dict[str, str]], path: str, message: str) -> None:
    issues.append({"path": path, "message": message})
