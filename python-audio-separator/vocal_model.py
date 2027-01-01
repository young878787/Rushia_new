"""audio-separator 模型建立與單檔分離。"""

from __future__ import annotations

import logging
import time
import traceback
from pathlib import Path

from tqdm import tqdm

from vocal_config import MAX_RETRIES, MODEL_FILENAME, RETRY_BASE_WAIT


# ---------------------------------------------------------------------------
# Stage 2：人聲分離（audio-separator）
# ---------------------------------------------------------------------------
def _format_elapsed(seconds: float) -> str:
    """格式化耗時為人類可讀字串。"""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes = int(seconds // 60)
    secs = seconds % 60
    return f"{minutes}m{secs:.0f}s"


def create_separator(
    output_dir: Path,
    chunk_duration: int,
    mdxc_params: dict,
    use_autocast: bool,
    normalization: float,
    logger: logging.Logger,
):
    """初始化並載入 audio-separator 模型。"""
    # 延遲 import，避免在 --dry-run 模式下需要安裝 audio-separator
    from audio_separator.separator import Separator

    output_dir.mkdir(parents=True, exist_ok=True)

    logger.info("🤖 初始化 audio-separator...")
    logger.info(f"   模型：{MODEL_FILENAME}")
    logger.info(f"   chunk_duration：{chunk_duration} 秒")
    logger.info(
        "   MDXC："
        f"batch_size={mdxc_params['batch_size']}, "
        f"segment_size={mdxc_params['segment_size']}, "
        f"overlap={mdxc_params['overlap']}, "
        f"override_segment={'on' if mdxc_params['override_model_segment_size'] else 'off'}, "
        f"pitch_shift={mdxc_params['pitch_shift']}"
    )
    logger.info(f"   autocast：{'on' if use_autocast else 'off'}")
    logger.info(f"   normalization：{normalization}")
    logger.info(f"   輸出目錄：{output_dir}")

    separator = Separator(
        output_dir=str(output_dir),
        output_format="WAV",
        output_single_stem="Vocals",
        chunk_duration=chunk_duration,
        mdxc_params=mdxc_params,
        use_autocast=use_autocast,
        normalization_threshold=normalization,
    )

    logger.info("📥 載入模型（首次使用會自動下載）...")
    separator.load_model(model_filename=MODEL_FILENAME)
    logger.info("✅ 模型載入完成")
    return separator


def cleanup_input_file(
    wav_path: Path,
    cleanup_input_files: bool,
    logger: logging.Logger,
) -> None:
    """視設定刪除單檔暫存 WAV。"""
    if not cleanup_input_files or not wav_path.exists():
        return
    try:
        wav_path.unlink()
        logger.debug(f"🧹 已刪除暫存輸入檔：{wav_path}")
    except OSError as e:
        logger.warning(f"⚠️  暫存輸入檔刪除失敗：{wav_path} — {e}")


def separate_vocal_file(
    separator,
    wav_path: Path,
    output_dir: Path,
    file_idx: int,
    total: int,
    force: bool,
    logger: logging.Logger,
    max_retries: int = MAX_RETRIES,
) -> bool:
    """分離單一 WAV 檔，成功回傳 True，最終失敗回傳 False。"""
    file_size_mb = wav_path.stat().st_size / (1024 * 1024)

    expected_output = output_dir / f"{wav_path.stem}_(Vocals).wav"
    if expected_output.exists() and not force:
        logger.info(f"⏭️  [{file_idx}/{total}] 已有輸出，跳過：{wav_path.stem}")
        return True

    for attempt in range(max_retries + 1):
        try:
            if attempt > 0:
                wait = RETRY_BASE_WAIT * (2 ** (attempt - 1))
                logger.warning(
                    f"⏳ [{file_idx}/{total}] 分離重試 {attempt}/{max_retries}，等待 {wait}s：{wav_path.name}"
                )
                time.sleep(wait)

            logger.info(f"🎵 [{file_idx}/{total}] 分離中：{wav_path.name}（{file_size_mb:.0f} MB）")
            start_time = time.time()

            output_files = separator.separate(str(wav_path))

            elapsed = time.time() - start_time
            logger.info(f"✅ [{file_idx}/{total}] 分離完成：{wav_path.stem}（耗時 {_format_elapsed(elapsed)}）")
            logger.debug(f"   輸出檔案：{output_files}")
            return True

        except Exception as e:
            logger.error(
                f"❌ [{file_idx}/{total}] 分離失敗（第 {attempt + 1}/{max_retries + 1} 次）：{wav_path.name} — {e}"
            )
            logger.debug(f"   Traceback:\n{traceback.format_exc()}")

    logger.error(f"🚫 [{file_idx}/{total}] 分離最終失敗（已重試 {max_retries} 次）：{wav_path.name}")
    return False


def separate_vocals(
    wav_files: list[Path],
    output_dir: Path,
    chunk_duration: int,
    mdxc_params: dict,
    use_autocast: bool,
    normalization: float,
    force: bool,
    logger: logging.Logger,
    max_retries: int = MAX_RETRIES,
    cleanup_input_files: bool = False,
) -> tuple[list[str], list[str]]:
    """
    使用 audio-separator 進行人聲分離，帶指數退避重試。
    cleanup_input_files=True 時，會在單檔處理完成後刪除傳入的暫存輸入檔。
    回傳 (成功檔案列表, 失敗檔案列表)。
    """
    succeeded = []
    failed = []
    total = len(wav_files)

    logger.info(f"   最大重試次數：{max_retries}")
    separator = create_separator(output_dir, chunk_duration, mdxc_params, use_autocast, normalization, logger)

    pipeline_start = time.time()

    pbar = tqdm(wav_files, desc="人聲分離", unit="file", ncols=100)
    for file_idx, wav_path in enumerate(pbar, 1):
        file_size_mb = wav_path.stat().st_size / (1024 * 1024)
        pbar.set_postfix_str(
            f"{file_idx}/{total} | {wav_path.stem[:30]}... | {file_size_mb:.0f}MB",
            refresh=True,
        )

        try:
            if separate_vocal_file(
                separator,
                wav_path,
                output_dir,
                file_idx,
                total,
                force,
                logger,
                max_retries,
            ):
                succeeded.append(wav_path.stem)
            else:
                failed.append(wav_path.stem)
        finally:
            cleanup_input_file(wav_path, cleanup_input_files, logger)

    pbar.close()

    total_elapsed = time.time() - pipeline_start
    logger.info(
        f"🏁 分離階段完成：成功 {len(succeeded)}，失敗 {len(failed)}（總耗時 {_format_elapsed(total_elapsed)}）"
    )

    return succeeded, failed
