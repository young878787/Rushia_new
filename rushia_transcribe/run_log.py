from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .output import format_timestamp
from .types import Segment


def make_run_id() -> str:
    """建立可排序的批次執行 ID。"""
    return datetime.now().strftime("%Y-%m-%d_%H%M%S")


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def make_chunk_issue(
    idx: int,
    chunk: Segment,
    chunk_file: Path | None,
    fallback: str,
    error: Exception | None = None,
    reason: str | None = None,
    detail: str | None = None,
    preserved_chunk_file: Path | None = None,
) -> dict[str, Any]:
    """建立聚合報告使用的單一 chunk 問題紀錄。

    Args:
        idx: chunk 索引。
        chunk: 原始 VAD segment（含 start/end）。
        chunk_file: 對應的暫存 wav 路徑。
        fallback: 失敗時使用的內容策略（segment_failed / raw_asr_text）。
        error: 拋出的例外（網路/解析錯誤時填入）。
        reason: 失敗原因的分類字串（例如 vllm_returned_null / prompt_leak_detected）。
        detail: 額外診斷資訊（例如原始回應前 200 字元）。
        preserved_chunk_file: 長期保存的失敗 chunk wav 路徑，可供後續 retry 使用。
    """
    start = float(chunk["start"])
    end = float(chunk["end"])
    issue: dict[str, Any] = {
        "chunk_index": idx,
        "start_seconds": start,
        "end_seconds": end,
        "time": f"{format_timestamp(start)}-{format_timestamp(end)}",
        "fallback": fallback,
        "chunk_file": str(chunk_file) if chunk_file is not None else None,
    }
    if preserved_chunk_file is not None:
        issue["preserved_chunk_file"] = str(preserved_chunk_file)
    if reason is not None:
        issue["reason"] = reason
    if detail is not None:
        issue["detail"] = detail
    if error is not None:
        issue["error_type"] = type(error).__name__
        issue["message"] = str(error)
    return issue


class BatchRunLog:
    """維護單一 batch report JSON，讓批次錯誤按音檔聚合。"""

    def __init__(self, run_id: str, root_dir: Path = Path("logs/transcribe_runs")) -> None:
        self.run_id = run_id
        self.run_dir = root_dir / run_id
        self.report_path = self.run_dir / "batch_report.json"
        self.started_at = _now_iso()
        self.finished_at: str | None = None
        self.audio_files: list[dict[str, Any]] = []
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.flush()

    def record_audio(self, record: dict[str, Any]) -> None:
        self.audio_files.append(record)
        self.flush()

    def finish(self) -> None:
        self.finished_at = _now_iso()
        self.flush()

    def _totals(self) -> dict[str, int]:
        total = len(self.audio_files)
        success = sum(1 for item in self.audio_files if item.get("status") == "success")
        return {
            "total_audio": total,
            "success": success,
            "failed": total - success,
            "asr_failed_chunks": sum(
                int(item.get("summary", {}).get("asr_failed", 0))
                for item in self.audio_files
            ),
            "punctuation_failed_chunks": sum(
                int(item.get("summary", {}).get("punctuation_failed", 0))
                for item in self.audio_files
            ),
            "format_errors": sum(
                int(item.get("summary", {}).get("format_errors", 0))
                for item in self.audio_files
            ),
            "verification_warnings": sum(
                int(item.get("summary", {}).get("verification_warnings", 0))
                for item in self.audio_files
            ),
            "pipeline_errors": sum(
                int(item.get("summary", {}).get("pipeline_errors", 0))
                for item in self.audio_files
            ),
        }

    def flush(self) -> None:
        data = {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "totals": self._totals(),
            "audio_files": self.audio_files,
        }
        self.report_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
