from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import aiohttp
from tqdm import tqdm

from .asr import transcribe_chunk_async
from .artifacts.output import (
    patch_chunk_log_record,
    rebuild_final_json_from_chunk_log,
    write_json_data,
)
from .punctuation import add_punctuation_async


def make_retry_id() -> str:
    """建立可排序的 retry 執行 ID。"""
    return datetime.now().strftime("%Y-%m-%d_%H%M%S")


def resolve_retry_report_path(
    retry_run: str,
    root_dir: Path = Path("logs/transcribe_runs"),
) -> Path:
    """解析 --retry-run 指定的 batch_report.json 路徑。"""
    if retry_run in {"", "latest"}:
        candidates = [
            path / "batch_report.json"
            for path in root_dir.iterdir()
            if path.is_dir() and (path / "batch_report.json").exists()
        ]
        if not candidates:
            raise FileNotFoundError(f"找不到任何 batch_report.json：{root_dir}")
        return max(candidates, key=lambda path: path.parent.stat().st_mtime)

    raw_path = Path(retry_run)
    if raw_path.is_file():
        return raw_path

    report_path = root_dir / retry_run / "batch_report.json"
    if report_path.exists():
        return report_path

    raise FileNotFoundError(f"找不到 retry run report：{retry_run}")


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    write_json_data(path, data)


def _build_retry_totals(records: list[dict[str, Any]], targets: int) -> dict[str, int]:
    return {
        "targets": targets,
        "completed": len(records),
        "pending": max(0, targets - len(records)),
        "patched": sum(1 for item in records if item.get("status") == "patched"),
        "failed": sum(1 for item in records if item.get("status") == "failed"),
        "skipped": sum(1 for item in records if item.get("status") == "skipped"),
    }


def _flush_retry_report(
    retry_report_path: Path,
    retry_id: str,
    source_report: Path,
    source_run_id: str | None,
    targets: int,
    records: list[dict[str, Any]],
) -> None:
    retry_report = {
        "retry_id": retry_id,
        "source_report": str(source_report),
        "source_run_id": source_run_id,
        "totals": _build_retry_totals(records, targets),
        "records": records,
    }
    _write_json(retry_report_path, retry_report)


def patch_partial_record(
    partial_path: Path,
    issue: dict[str, Any],
    text: str,
    punctuation_failed: bool,
) -> dict[str, Any]:
    """相容舊名稱，實際已改為操作 chunk log。"""
    return patch_chunk_log_record(partial_path, issue, text, punctuation_failed)


def rebuild_final_json_from_partial(partial_path: Path, output_path: Path) -> None:
    """相容舊名稱，實際已改為從 chunk log 重建 final JSON。"""
    rebuild_final_json_from_chunk_log(partial_path, output_path)


def collect_retry_targets(report: dict[str, Any]) -> list[dict[str, Any]]:
    """從 batch_report.json 收集可重試的 ASR failed chunks。"""
    targets: list[dict[str, Any]] = []
    for audio_record in report.get("audio_files", []):
        chunk_log_path_text = str(audio_record.get("chunk_log_path") or audio_record.get("partial_path") or "")
        chunk_log_path = Path(chunk_log_path_text) if chunk_log_path_text else None
        output_path = Path(str(audio_record.get("output_path", "")))
        issues = audio_record.get("errors", {}).get("asr_failed_chunks", [])
        for issue in issues:
            preserved_chunk_file = issue.get("preserved_chunk_file")
            if not preserved_chunk_file:
                targets.append(
                    {
                        "status": "skipped",
                        "reason": "missing_preserved_chunk_file",
                        "audio_path": audio_record.get("audio_path"),
                        "chunk_index": issue.get("chunk_index"),
                    }
                )
                continue
            if chunk_log_path is None:
                targets.append(
                    {
                        "status": "skipped",
                        "reason": "missing_chunk_log_path",
                        "audio_path": audio_record.get("audio_path"),
                        "chunk_index": issue.get("chunk_index"),
                    }
                )
                continue

            targets.append(
                {
                    "status": "pending",
                    "audio_path": audio_record.get("audio_path"),
                    "chunk_log_path": str(chunk_log_path),
                    "output_path": str(output_path),
                    "issue": issue,
                    "chunk_file": str(preserved_chunk_file),
                }
            )
    return targets


async def retry_failed_chunks_async(
    retry_run: str,
    args: Any,
    punctuation_client: Any,
    asr_system_prompt: str,
    retry_root: Path = Path("logs/retry"),
) -> Path:
    """重跑指定 run 的 ASR failed chunks，並原地 patch chunk log/final JSON。"""
    report_path = resolve_retry_report_path(retry_run)
    report = _load_json(report_path)
    targets = collect_retry_targets(report)

    retry_id = make_retry_id()
    retry_dir = retry_root / retry_id
    retry_report_path = retry_dir / "retry_report.json"
    retry_dir.mkdir(parents=True, exist_ok=True)

    retry_records: list[dict[str, Any]] = [target for target in targets if target.get("status") == "skipped"]
    pending_targets = [target for target in targets if target.get("status") == "pending"]
    patched_outputs: set[tuple[str, str]] = set()
    source_run_id = report.get("run_id")

    _flush_retry_report(
        retry_report_path=retry_report_path,
        retry_id=retry_id,
        source_report=report_path,
        source_run_id=source_run_id,
        targets=len(targets),
        records=retry_records,
    )

    vllm_workers = max(1, int(getattr(args, "vllm_concurrency", 1)))
    punctuation_workers = max(1, int(getattr(args, "punctuation_concurrency", 1)))
    transcribe_sem = asyncio.Semaphore(vllm_workers)
    punctuate_sem = asyncio.Semaphore(punctuation_workers)
    timeout_obj = aiohttp.ClientTimeout(total=args.timeout)
    connector = aiohttp.TCPConnector(
        limit=vllm_workers,
        limit_per_host=vllm_workers,
    )

    async def _retry_one(
        session: aiohttp.ClientSession,
        target: dict[str, Any],
    ) -> dict[str, Any]:
        issue = target["issue"]
        chunk_file = Path(target["chunk_file"])
        chunk_log_path = Path(target["chunk_log_path"])
        output_path = Path(target["output_path"])
        base_record = {
            "audio_path": target.get("audio_path"),
            "chunk_log_path": str(chunk_log_path),
            "output_path": str(output_path),
            "chunk_index": issue.get("chunk_index"),
            "time": issue.get("time"),
            "chunk_file": str(chunk_file),
        }

        if not await asyncio.to_thread(chunk_file.exists):
            return {
                **base_record,
                "status": "skipped",
                "reason": "preserved_chunk_file_not_found",
            }
        if not await asyncio.to_thread(chunk_log_path.exists):
            return {
                **base_record,
                "status": "skipped",
                "reason": "chunk_log_path_not_found",
            }

        raw_text, asr_reason, asr_detail = await transcribe_chunk_async(
            session,
            transcribe_sem,
            chunk_file,
            base_url=args.base_url,
            max_retries=max(0, int(getattr(args, "vllm_max_retries", 0))),
            timeout=args.timeout,
            system_prompt=asr_system_prompt,
            verbose=False,
            api_key=getattr(args, "asr_api_key", None) or None,
            model=getattr(args, "asr_model_name", None) or None,
        )
        if raw_text is None:
            return {
                **base_record,
                "status": "failed",
                "stage": "asr",
                "reason": asr_reason,
                "detail": asr_detail,
            }

        punctuation_failed = False
        final_text = raw_text
        try:
            punctuated = await add_punctuation_async(
                raw_text,
                punctuation_client,
                punctuate_sem,
                model=args.punctuation_model,
                max_retries=max(0, int(getattr(args, "punctuation_max_retries", 0))),
                verbose=False,
            )
            if punctuated:
                final_text = punctuated
        except Exception as exc:
            punctuation_failed = True
            base_record["punctuation_error_type"] = type(exc).__name__
            base_record["punctuation_message"] = str(exc)

        patch_result = patch_chunk_log_record(
            chunk_log_path,
            issue,
            final_text,
            punctuation_failed=punctuation_failed,
        )
        if patch_result["status"] != "patched":
            return {
                **base_record,
                **patch_result,
            }

        patched_outputs.add((str(chunk_log_path), str(output_path)))
        return {
            **base_record,
            "status": "patched",
            "text_length": len(final_text),
            "punctuation_failed": punctuation_failed,
        }

    async with aiohttp.ClientSession(
        timeout=timeout_obj,
        connector=connector,
    ) as session:
        tasks = [asyncio.create_task(_retry_one(session, target)) for target in pending_targets]
        with tqdm(
            total=len(targets),
            initial=len(retry_records),
            desc="🔁 retry failed chunks",
            unit="chunk",
        ) as pbar:
            for completed_task in asyncio.as_completed(tasks):
                record = await completed_task
                retry_records.append(record)
                pbar.update(1)
                _flush_retry_report(
                    retry_report_path=retry_report_path,
                    retry_id=retry_id,
                    source_report=report_path,
                    source_run_id=source_run_id,
                    targets=len(targets),
                    records=retry_records,
                )

    for chunk_log_path_text, output_path_text in patched_outputs:
        rebuild_final_json_from_chunk_log(
            Path(chunk_log_path_text),
            Path(output_path_text),
        )

    _flush_retry_report(
        retry_report_path=retry_report_path,
        retry_id=retry_id,
        source_report=report_path,
        source_run_id=source_run_id,
        targets=len(targets),
        records=retry_records,
    )
    return retry_report_path
