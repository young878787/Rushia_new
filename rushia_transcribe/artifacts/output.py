from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from ..types import Segment, WriteQueueItem


def format_timestamp(seconds: float) -> str:
    """將秒數轉換為 HH:MM:SS.mmm 格式。"""
    total_ms = int(round(seconds * 1000))
    hours = total_ms // 3600000
    minutes = (total_ms % 3600000) // 60000
    secs = (total_ms % 60000) // 1000
    millis = total_ms % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def write_json_data(path: Path, data: dict[str, Any]) -> None:
    """以專案固定格式寫入 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def build_final_output_data(segments: list[Segment], final: bool = False) -> dict[str, Any]:
    """把內部 segment 轉成 final transcript JSON schema。"""
    if final:
        segments = sorted(segments, key=lambda s: float(s["start_seconds"]))

    out_segments = []
    for seg in segments:
        start_seconds = float(seg["start_seconds"])
        end_seconds = float(seg["end_seconds"])
        out_segments.append(
            {
                "timestamp": {
                    "start": format_timestamp(start_seconds),
                    "end": format_timestamp(end_seconds),
                },
                "text": seg.get("text", ""),
                "punctuation_failed": seg.get("punctuation_failed", False),
            }
        )

    return {"segments": out_segments}


def write_json_outputs(
    audio_name: str,
    segments: list[Segment],
    output_dir: Path,
    final: bool = False,
) -> Path:
    """
    將轉譯結果寫入 output_dir/{audio_name}.json。

    Args:
        audio_name: 輸出檔名主幹（不含副檔名）。
        segments: 每個元素為 {"start_seconds": float, "end_seconds": float, "text": str}。
        output_dir: 輸出目錄，例如 data/ 或 data/{relative_parent}/。
        final: 若為 True，會按 timestamp（start_seconds）排序後輸出最終檔案。
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    output_path = output_dir / f"{audio_name}.json"
    write_json_data(output_path, build_final_output_data(segments, final=final))
    return output_path


def make_chunk_log_record(idx: int, segment: Segment, failed: bool) -> dict[str, Any]:
    """建立 chunk log 單列資料，集中維護 retry patch 依賴的欄位。"""
    return {
        "chunk_index": idx,
        "start_seconds": float(segment["start_seconds"]),
        "end_seconds": float(segment["end_seconds"]),
        "text": segment.get("text", ""),
        "failed": failed,
        "punctuation_failed": segment.get("punctuation_failed", False),
    }


def append_chunk_log_output(chunk_log_path: Path, idx: int, segment: Segment, failed: bool) -> None:
    """以 append 方式記錄單一 chunk 的處理結果，避免每次重寫整份 JSON。"""
    record = make_chunk_log_record(idx, segment, failed)
    chunk_log_path.parent.mkdir(parents=True, exist_ok=True)
    with chunk_log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_chunk_log_records(chunk_log_path: Path) -> list[dict[str, Any]]:
    """讀取 chunk_results.jsonl。"""
    records: list[dict[str, Any]] = []
    with chunk_log_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def write_chunk_log_records(
    chunk_log_path: Path,
    records: list[dict[str, Any]],
) -> None:
    """覆寫 chunk_results.jsonl。"""
    chunk_log_path.parent.mkdir(parents=True, exist_ok=True)
    with chunk_log_path.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def format_chunk_log_record_time(record: dict[str, Any]) -> str:
    """將 chunk log row 的秒數範圍轉成 retry issue 使用的時間 key。"""
    start = format_timestamp(float(record["start_seconds"]))
    end = format_timestamp(float(record["end_seconds"]))
    return f"{start}-{end}"


def patch_chunk_log_record(
    chunk_log_path: Path,
    issue: dict[str, Any],
    text: str,
    punctuation_failed: bool,
) -> dict[str, Any]:
    """用 chunk_index 與 time 對齊 chunk_results.jsonl，原地補回成功文字。"""
    chunk_index = int(issue["chunk_index"])
    issue_time = issue.get("time")
    records = load_chunk_log_records(chunk_log_path)

    for record in records:
        if int(record.get("chunk_index", -1)) != chunk_index:
            continue

        record_time = format_chunk_log_record_time(record)
        if issue_time and issue_time != record_time:
            return {
                "status": "skipped",
                "reason": "chunk_log_time_mismatch",
                "chunk_index": chunk_index,
                "issue_time": issue_time,
                "chunk_log_time": record_time,
            }

        record["text"] = text
        record["failed"] = False
        record["punctuation_failed"] = punctuation_failed
        write_chunk_log_records(chunk_log_path, records)
        return {
            "status": "patched",
            "chunk_index": chunk_index,
            "time": record_time,
        }

    return {
        "status": "skipped",
        "reason": "chunk_log_chunk_not_found",
        "chunk_index": chunk_index,
    }


def rebuild_final_json_from_chunk_log(chunk_log_path: Path, output_path: Path) -> None:
    """從 chunk_results.jsonl 原地重建 final JSON，保持既有 schema。"""
    records = sorted(
        load_chunk_log_records(chunk_log_path),
        key=lambda record: float(record["start_seconds"]),
    )
    segments: list[Segment] = []
    for record in records:
        segments.append(
            {
                "start_seconds": float(record["start_seconds"]),
                "end_seconds": float(record["end_seconds"]),
                "text": record.get("text", ""),
                "punctuation_failed": record.get("punctuation_failed", False),
            }
        )

    write_json_data(output_path, build_final_output_data(segments))


def append_partial_output(progress_path: Path, idx: int, segment: Segment, failed: bool) -> None:
    """相容舊名稱，實際已改寫到 chunk log。"""
    append_chunk_log_output(progress_path, idx, segment, failed)


def make_transcription_segment(chunk: Segment, text: str, punctuation_failed: bool = False) -> Segment:
    """將 chunk 時間範圍與文字轉成 writer/final JSON 共用 segment。"""
    return {
        "start_seconds": chunk["start"],
        "end_seconds": chunk["end"],
        "text": text,
        "punctuation_failed": punctuation_failed,
    }


def make_write_item(
    idx: int, chunk: Segment, text: str, failed: bool, punctuation_failed: bool = False
) -> WriteQueueItem:
    """建立 writer queue item，集中維護內部欄位形狀。"""
    return {
        "idx": idx,
        "segment": make_transcription_segment(chunk, text, punctuation_failed=punctuation_failed),
        "failed": failed,
    }


def cleanup_temp(temp_dir: Path) -> None:
    """遞迴刪除該音檔的暫存目錄。"""
    if temp_dir.exists():
        shutil.rmtree(temp_dir, ignore_errors=True)
