from __future__ import annotations

import argparse
import asyncio
import shutil
from pathlib import Path
from typing import Any

import aiohttp
from tqdm import tqdm

from .types import Segment, VllmQueueItem, PunctuationQueueItem, WriteQueueItem
from .paths import get_audio_relative_stem, get_chunk_log_path
from .segmentation.audio import get_audio_duration
from .segmentation.vad import vad_detect_segments
from .segmentation.chunking import merge_segments_to_chunks, export_chunks, filter_short_segments
from .asr import transcribe_chunk_async
from .punctuation import add_punctuation_async
from .artifacts.output import write_json_outputs, append_chunk_log_output, make_write_item, cleanup_temp
from .artifacts.verification import verify_completeness
from .artifacts.run_log import BatchRunLog, make_chunk_issue


async def process_audio_async(
    wav_path: Path,
    args: argparse.Namespace,
    vad_model: Any,
    punctuation_client: Any,
    asr_system_prompt: str,
    batch_log: BatchRunLog | None = None,
) -> bool:
    """
    處理單一音檔的完整流程（queue workers 版本）。
    vLLM、punctuation、writer 各自透過 queue 串接並獨立運行。
    單條完成後即 append chunk 結果，全部完成後再按 timestamp 排序輸出最終 JSON。
    回傳 True 表示成功（驗證完整且無失敗片段）。
    """
    relative_stem = get_audio_relative_stem(wav_path)
    audio_name = relative_stem.name
    output_dir = Path("data/raw") / relative_stem.parent
    temp_root = Path("data/audio/temp_wav")
    temp_dir = temp_root / relative_stem
    output_path = output_dir / f"{audio_name}.json"
    if batch_log is not None:
        chunk_log_path = get_chunk_log_path(relative_stem, batch_log.run_dir)
    else:
        chunk_log_path = get_chunk_log_path(relative_stem, Path("logs/transcribe_runs/_adhoc"))
    total_duration: float | None = None
    chunks: list[Segment] = []
    chunk_files: list[Path] = []
    completed_segments: list[Segment] = []
    failed_segments: list[int] = []
    asr_failed_chunks: list[dict[str, Any]] = []
    punctuation_failed_chunks: list[dict[str, Any]] = []
    format_errors: list[dict[str, str]] = []
    verification_warnings: list[str] = []
    pipeline_errors: list[dict[str, str]] = []

    def _record_audio(status: str) -> None:
        if batch_log is None:
            return
        batch_log.record_audio(
            {
                "run_id": batch_log.run_id,
                "audio_path": str(wav_path),
                "relative_stem": str(relative_stem),
                "output_path": str(output_path),
                "final_output_path": str(output_path),
                "final_output_kind": "json",
                "chunk_log_path": str(chunk_log_path),
                "retry_source": "chunk_log_path",
                "status": status,
                "summary": {
                    "total_duration": total_duration,
                    "total_chunks": len(chunks),
                    "completed_chunks": len(completed_segments),
                    "asr_failed": len(asr_failed_chunks),
                    "punctuation_failed": len(punctuation_failed_chunks),
                    "format_errors": len(format_errors),
                    "verification_warnings": len(verification_warnings),
                    "pipeline_errors": len(pipeline_errors),
                },
                "errors": {
                    "asr_failed_chunks": asr_failed_chunks,
                    "punctuation_failed_chunks": punctuation_failed_chunks,
                    "format_errors": format_errors,
                    "verification_warnings": verification_warnings,
                    "pipeline_errors": pipeline_errors,
                },
            }
        )

    def _preserve_failed_chunk(idx: int, chunk_file: Path) -> Path | None:
        """保存 ASR 最終失敗 chunk，供後續只重跑失敗片段。"""
        if batch_log is None or not chunk_file.exists():
            return None

        preserved_path = batch_log.run_dir / relative_stem / chunk_file.name
        preserved_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(chunk_file, preserved_path)
        print(f"🧩 已保存失敗 chunk {idx}：{preserved_path}")
        return preserved_path

    print(f"🎵 開始處理：{wav_path}")

    try:
        total_duration = get_audio_duration(wav_path)
        print(f"⏱️ 音檔長度：{total_duration:.2f} 秒")

        print("🔍 VAD 偵測語音段落...")
        raw_segments = vad_detect_segments(wav_path, vad_model)
        segments = filter_short_segments(
            raw_segments,
            min_duration=args.min_effective_chunk_duration,
        )
        skipped_short_segments = len(raw_segments) - len(segments)
        if skipped_short_segments:
            print(
                f"✅ 偵測到 {len(raw_segments)} 個語音段落，"
                f"依規則忽略 {skipped_short_segments} 個"
                f" < {args.min_effective_chunk_duration:.2f} 秒的邊界碎段"
            )
        else:
            print(f"✅ 偵測到 {len(segments)} 個語音段落")

        print("✂️ 合併切分片段...")
        chunks = merge_segments_to_chunks(
            segments,
            target_min=args.min_duration,
            target_max=args.max_duration,
            hard_max=args.hard_max_duration,
            min_effective_duration=args.min_effective_chunk_duration,
        )
        print(f"✅ 產生 {len(chunks)} 個 chunk")

        print("💾 匯出暫存音檔...")
        await asyncio.to_thread(temp_root.mkdir, parents=True, exist_ok=True)
        chunk_files = export_chunks(wav_path, chunks, temp_root)

        print(
            f"📝 啟動 workers：vLLM 同時請求上限 x{args.vllm_concurrency}，"
            f"{args.punctuation_provider} punctuation x{args.punctuation_concurrency}，writer x1..."
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        if chunk_log_path.exists():
            chunk_log_path.unlink()
        print(f"🗂️ chunk 結果將寫入：{chunk_log_path}")

        vllm_workers = max(1, args.vllm_concurrency)
        vllm_max_retries = max(0, getattr(args, "vllm_max_retries", 0))
        punctuation_workers = max(1, args.punctuation_concurrency)
        punctuation_max_retries = max(0, getattr(args, "punctuation_max_retries", 0))
        transcribe_sem = asyncio.Semaphore(vllm_workers)
        punctuate_sem = asyncio.Semaphore(punctuation_workers)
        # 滿載時 put 會等待；上限取「全部 chunk＋各 worker 的結束訊號」，正常流程不會滿。
        # 不可調小：worker 啟動前就要放入全部 chunk。
        queue_limit = len(chunks) + max(vllm_workers, punctuation_workers)
        transcribe_queue: asyncio.Queue[VllmQueueItem | None] = asyncio.Queue(maxsize=queue_limit)
        punctuate_queue: asyncio.Queue[PunctuationQueueItem | None] = asyncio.Queue(maxsize=queue_limit)
        write_queue: asyncio.Queue[WriteQueueItem | None] = asyncio.Queue(maxsize=queue_limit)

        timeout_obj = aiohttp.ClientTimeout(total=args.timeout)

        async def _vllm_worker(worker_idx: int, session: aiohttp.ClientSession) -> None:
            """持續消費 chunk，完成 vLLM 轉譯後送往標點或 writer。"""
            while True:
                item = await transcribe_queue.get()
                if item is None:
                    transcribe_queue.task_done()
                    break

                idx, chunk, chunk_file, attempt = item
                try:
                    raw_text, asr_reason, asr_detail = await transcribe_chunk_async(
                        session,
                        transcribe_sem,
                        chunk_file,
                        base_url=args.base_url,
                        max_retries=0,
                        timeout=args.timeout,
                        system_prompt=asr_system_prompt,
                        api_key=getattr(args, "asr_api_key", None) or None,
                        model=getattr(args, "asr_model_name", None) or None,
                    )
                    if raw_text is None:
                        if attempt < vllm_max_retries:
                            next_attempt = attempt + 1
                            print(
                                f"↩️ vLLM chunk {idx} 無有效文字"
                                f"（{asr_reason or 'unknown'}），"
                                f"重新排隊重試 {next_attempt}/{vllm_max_retries}"
                            )
                            await transcribe_queue.put((idx, chunk, chunk_file, next_attempt))
                        else:
                            preserved_chunk_file = _preserve_failed_chunk(idx, chunk_file)
                            asr_failed_chunks.append(
                                make_chunk_issue(
                                    idx,
                                    chunk,
                                    chunk_file,
                                    fallback="segment_failed",
                                    reason=asr_reason,
                                    detail=asr_detail,
                                    preserved_chunk_file=preserved_chunk_file,
                                )
                            )
                            await write_queue.put(
                                make_write_item(idx, chunk, "", failed=True, punctuation_failed=False)
                            )
                    else:
                        await punctuate_queue.put((idx, chunk, raw_text, 0))
                except Exception as exc:
                    if attempt < vllm_max_retries:
                        next_attempt = attempt + 1
                        print(
                            f"↩️ vLLM worker {worker_idx} 處理 chunk {idx} 時發生例外，"
                            f"重新排隊重試 {next_attempt}/{vllm_max_retries}：{exc}"
                        )
                        await transcribe_queue.put((idx, chunk, chunk_file, next_attempt))
                    else:
                        print(f"❌ vLLM worker {worker_idx} 處理 chunk {idx} 時發生例外：{exc}")
                        preserved_chunk_file = _preserve_failed_chunk(idx, chunk_file)
                        asr_failed_chunks.append(
                            make_chunk_issue(
                                idx,
                                chunk,
                                chunk_file,
                                fallback="segment_failed",
                                error=exc,
                                preserved_chunk_file=preserved_chunk_file,
                            )
                        )
                        await write_queue.put(make_write_item(idx, chunk, "", failed=True, punctuation_failed=False))
                finally:
                    transcribe_queue.task_done()

        async def _punctuation_worker(worker_idx: int) -> None:
            """為已完成轉譯的文字補標點，完成後交給 writer。"""
            while True:
                item = await punctuate_queue.get()
                if item is None:
                    punctuate_queue.task_done()
                    break

                idx, chunk, raw_text, attempt = item
                punctuation_failed = False
                try:
                    punctuated_text = await add_punctuation_async(
                        raw_text,
                        punctuation_client,
                        punctuate_sem,
                        model=args.punctuation_model,
                        max_retries=0,
                    )
                    if punctuated_text:
                        final_text = punctuated_text
                    else:
                        if attempt < punctuation_max_retries:
                            next_attempt = attempt + 1
                            print(
                                f"↩️ punctuation chunk {idx} 無有效文字，"
                                f"重新排隊重試 {next_attempt}/{punctuation_max_retries}"
                            )
                            await punctuate_queue.put((idx, chunk, raw_text, next_attempt))
                            punctuate_queue.task_done()
                            continue

                        final_text = raw_text
                        punctuation_failed = True
                        chunk_file = chunk_files[idx] if idx < len(chunk_files) else None
                        punctuation_failed_chunks.append(
                            make_chunk_issue(
                                idx,
                                chunk,
                                chunk_file,
                                fallback="raw_asr_text",
                            )
                        )
                except Exception as exc:
                    if attempt < punctuation_max_retries:
                        next_attempt = attempt + 1
                        print(
                            f"↩️ punctuation worker {worker_idx} 處理 chunk {idx} 時發生例外，"
                            f"重新排隊重試 {next_attempt}/{punctuation_max_retries}：{exc}"
                        )
                        await punctuate_queue.put((idx, chunk, raw_text, next_attempt))
                        punctuate_queue.task_done()
                        continue

                    print(f"⚠️ punctuation worker {worker_idx} 處理 chunk {idx} 時發生例外：{exc}")
                    final_text = raw_text
                    punctuation_failed = True
                    chunk_file = chunk_files[idx] if idx < len(chunk_files) else None
                    punctuation_failed_chunks.append(
                        make_chunk_issue(
                            idx,
                            chunk,
                            chunk_file,
                            fallback="raw_asr_text",
                            error=exc,
                        )
                    )

                await write_queue.put(
                    make_write_item(idx, chunk, final_text, failed=False, punctuation_failed=punctuation_failed)
                )
                punctuate_queue.task_done()

        async def _writer_worker() -> None:
            """以單一 writer 順序落盤 chunk 結果並更新完成清單。"""
            while True:
                item = await write_queue.get()
                if item is None:
                    write_queue.task_done()
                    break

                idx = int(item["idx"])
                segment = dict(item["segment"])
                failed = bool(item["failed"])
                completed_segments.append(segment)
                if failed:
                    failed_segments.append(idx)
                append_chunk_log_output(chunk_log_path, idx, segment, failed)
                pbar.update(1)
                write_queue.task_done()

        connector = aiohttp.TCPConnector(
            limit=vllm_workers,
            limit_per_host=vllm_workers,
        )
        async with aiohttp.ClientSession(
            timeout=timeout_obj,
            connector=connector,
        ) as session:
            with tqdm(
                total=len(chunk_files),
                desc="📝 vLLM → punctuation → writer",
                unit="chunk",
            ) as pbar:
                for i, chunk_file in enumerate(chunk_files):
                    await transcribe_queue.put((i, chunks[i], chunk_file, 0))

                vllm_tasks = [asyncio.create_task(_vllm_worker(i, session)) for i in range(vllm_workers)]
                punctuation_tasks = [asyncio.create_task(_punctuation_worker(i)) for i in range(punctuation_workers)]
                writer_task = asyncio.create_task(_writer_worker())

                await transcribe_queue.join()
                for _ in range(vllm_workers):
                    await transcribe_queue.put(None)
                await asyncio.gather(*vllm_tasks)

                await punctuate_queue.join()
                for _ in range(punctuation_workers):
                    await punctuate_queue.put(None)
                await asyncio.gather(*punctuation_tasks)

                await write_queue.put(None)
                await write_queue.join()
                await writer_task

        # 最後按 timestamp 排序並輸出最終 JSON
        try:
            output_path = write_json_outputs(
                audio_name,
                completed_segments,
                output_dir,
                final=True,
            )
        except Exception as exc:
            format_errors.append(
                {
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }
            )
            raise
        print(f"💾 最終結果已儲存：{output_path}")

        print("🔎 檢查完整性...")
        failed_segments.sort()
        verification = verify_completeness(
            chunks,
            completed_segments,
            total_duration,
            failed_segments=failed_segments,
            vad_segments=segments,
        )
        verification_warnings.extend(str(warning) for warning in verification["warnings"])

        cleanup_temp(temp_dir)
        print("🧹 暫存檔案已清除")

        success = verification["complete"] and len(verification["failed_segments"]) == 0
        if success:
            print(f"✅ 完成處理：{wav_path.name}")
            _record_audio("success")
        else:
            print(f"⚠️ 處理完成但完整性檢查未通過：{wav_path.name}")
            if verification["failed_segments"]:
                print(f"   失敗片段：{verification['failed_segments']}")
            if verification["warnings"]:
                for warning in verification["warnings"]:
                    print(f"   ⚠️ {warning}")
            _record_audio("chunk_failed")

        return success

    except Exception as e:
        print(f"❌ 處理 {wav_path.name} 時發生錯誤：{e}")
        pipeline_errors.append(
            {
                "error_type": type(e).__name__,
                "message": str(e),
            }
        )
        _record_audio("pipeline_failed")
        cleanup_temp(temp_dir)
        return False
