from __future__ import annotations

import filecmp
import json
import shutil
from pathlib import Path
from typing import Any

from .paths import get_audio_relative_stem, get_chunk_log_path, get_json_output_path


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _parse_timestamp(timestamp_text: str) -> float:
    hours_text, minutes_text, seconds_text = timestamp_text.split(":")
    seconds_whole, millis_text = seconds_text.split(".")
    return (
        int(hours_text) * 3600
        + int(minutes_text) * 60
        + int(seconds_whole)
        + int(millis_text) / 1000.0
    )


def _move_file(source: Path, target: Path) -> str:
    if not source.exists():
        return "missing"

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if filecmp.cmp(source, target, shallow=False):
            source.unlink()
            return "deduped"
        return "conflict"

    shutil.move(str(source), str(target))
    return "moved"


def _infer_relative_stem(
    audio_record: dict[str, Any],
    wav_dir: Path,
    legacy_output_dir: Path,
    data_dir: Path,
) -> Path:
    audio_path_text = str(audio_record.get("audio_path", "")).strip()
    if audio_path_text:
        return get_audio_relative_stem(Path(audio_path_text), wav_dir)

    output_path_text = str(audio_record.get("output_path", "")).strip()
    if output_path_text:
        output_path = Path(output_path_text)
        for root_dir in (legacy_output_dir, data_dir):
            try:
                return output_path.relative_to(root_dir).with_suffix("")
            except ValueError:
                continue
        return output_path.with_suffix("")

    raise ValueError("audio record missing both audio_path and output_path")


def _synthesize_chunk_log_from_output(
    output_path: Path,
    chunk_log_path: Path,
    audio_record: dict[str, Any],
) -> bool:
    if not output_path.exists():
        return False

    output_data = _load_json(output_path)
    segments = output_data.get("segments")
    if not isinstance(segments, list):
        return False

    failed_chunk_indices = {
        int(issue.get("chunk_index", -1))
        for issue in audio_record.get("errors", {}).get("asr_failed_chunks", [])
    }
    chunk_log_path.parent.mkdir(parents=True, exist_ok=True)
    with chunk_log_path.open("w", encoding="utf-8") as fh:
        for idx, segment in enumerate(segments):
            timestamp = segment.get("timestamp", {})
            start_text = str(timestamp.get("start", "")).strip()
            end_text = str(timestamp.get("end", "")).strip()
            if not start_text or not end_text:
                return False

            record = {
                "chunk_index": idx,
                "start_seconds": _parse_timestamp(start_text),
                "end_seconds": _parse_timestamp(end_text),
                "text": str(segment.get("text", "")),
                "failed": idx in failed_chunk_indices,
                "punctuation_failed": bool(segment.get("punctuation_failed", False)),
            }
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return True


def migrate_legacy_outputs(
    wav_dir: Path = Path("wav"),
    legacy_output_dir: Path = Path("srt"),
    data_dir: Path = Path("data"),
    logs_root: Path = Path("logs/transcribe_runs"),
) -> dict[str, int]:
    """將舊的 srt outputs / partial logs 搬到新的 data / logs contract。"""
    summary = {
        "output_files_moved": 0,
        "output_files_deduped": 0,
        "output_file_conflicts": 0,
        "chunk_logs_moved": 0,
        "chunk_logs_deduped": 0,
        "chunk_log_conflicts": 0,
        "chunk_logs_synthesized": 0,
        "updated_reports": 0,
        "missing_legacy_partials": 0,
        "remaining_legacy_partials": 0,
    }

    data_dir.mkdir(parents=True, exist_ok=True)

    if legacy_output_dir.exists():
        for legacy_output_path in legacy_output_dir.rglob("*.json"):
            target_output_path = data_dir / legacy_output_path.relative_to(legacy_output_dir)
            move_result = _move_file(legacy_output_path, target_output_path)
            if move_result == "moved":
                summary["output_files_moved"] += 1
            elif move_result == "deduped":
                summary["output_files_deduped"] += 1
            elif move_result == "conflict":
                summary["output_file_conflicts"] += 1

    if logs_root.exists():
        for report_path in sorted(logs_root.rglob("batch_report.json")):
            report = _load_json(report_path)
            report_changed = False

            for audio_record in report.get("audio_files", []):
                relative_stem = _infer_relative_stem(
                    audio_record,
                    wav_dir=wav_dir,
                    legacy_output_dir=legacy_output_dir,
                    data_dir=data_dir,
                )
                output_path = get_json_output_path(
                    wav_path=wav_dir / relative_stem.with_suffix(".wav"),
                    wav_dir=wav_dir,
                    data_dir=data_dir,
                )
                chunk_log_path = get_chunk_log_path(relative_stem, report_path.parent)

                if audio_record.get("output_path") != str(output_path):
                    audio_record["output_path"] = str(output_path)
                    report_changed = True
                if audio_record.get("final_output_path") != str(output_path):
                    audio_record["final_output_path"] = str(output_path)
                    report_changed = True
                if audio_record.get("chunk_log_path") != str(chunk_log_path):
                    audio_record["chunk_log_path"] = str(chunk_log_path)
                    report_changed = True
                if audio_record.get("retry_source") != "chunk_log_path":
                    audio_record["retry_source"] = "chunk_log_path"
                    report_changed = True
                if audio_record.get("final_output_kind") != "json":
                    audio_record["final_output_kind"] = "json"
                    report_changed = True
                if audio_record.get("relative_stem") != str(relative_stem):
                    audio_record["relative_stem"] = str(relative_stem)
                    report_changed = True
                if audio_record.get("status") == "partial_failed":
                    audio_record["status"] = "chunk_failed"
                    report_changed = True

                legacy_partial_text = audio_record.pop("partial_path", None)
                if legacy_partial_text is None:
                    continue

                report_changed = True
                legacy_partial_path = Path(str(legacy_partial_text))
                move_result = _move_file(legacy_partial_path, chunk_log_path)
                if move_result == "moved":
                    summary["chunk_logs_moved"] += 1
                elif move_result == "deduped":
                    summary["chunk_logs_deduped"] += 1
                elif move_result == "conflict":
                    summary["chunk_log_conflicts"] += 1
                elif move_result == "missing" and not chunk_log_path.exists():
                    summary["missing_legacy_partials"] += 1

                if not chunk_log_path.exists() and _synthesize_chunk_log_from_output(
                    output_path,
                    chunk_log_path,
                    audio_record,
                ):
                    summary["chunk_logs_synthesized"] += 1

            if legacy_partial_text is None and not chunk_log_path.exists():
                if _synthesize_chunk_log_from_output(
                    output_path,
                    chunk_log_path,
                    audio_record,
                ):
                    summary["chunk_logs_synthesized"] += 1

            if report_changed:
                _write_json(report_path, report)
                summary["updated_reports"] += 1

    if legacy_output_dir.exists():
        summary["remaining_legacy_partials"] = sum(
            1 for _ in legacy_output_dir.rglob("*.partial.jsonl")
        )

    return summary
