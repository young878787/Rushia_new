"""音檔長度偵測與 ffmpeg 轉檔。"""

from __future__ import annotations

import logging
import subprocess
import time
import traceback
from pathlib import Path

from vocal_config import FFMPEG_TIMEOUT_SECONDS, MAX_RETRIES, RETRY_BASE_WAIT


def get_audio_duration_seconds(file_path: Path) -> float | None:
    """
    使用 ffprobe 取得音檔長度（秒）。只讀取檔案 metadata，不載入整個檔案。
    失敗時回傳 None。
    """
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
        return None
    except (subprocess.TimeoutExpired, ValueError, FileNotFoundError):
        return None


# ---------------------------------------------------------------------------
# Stage 1：格式轉換（→ PCM_16 WAV）
# ---------------------------------------------------------------------------
def convert_to_pcm16_wav(
    input_path: Path,
    output_dir: Path,
    logger: logging.Logger,
    max_retries: int = MAX_RETRIES,
) -> Path | None:
    """
    將任意格式音檔轉換為 PCM_16 WAV，帶指數退避重試。
    輸出檔名 = 原始檔名主幹 + .wav。
    回傳輸出路徑，所有重試都失敗時回傳 None。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{input_path.stem}.wav"

    for attempt in range(max_retries + 1):
        try:
            if attempt > 0:
                wait = RETRY_BASE_WAIT * (2 ** (attempt - 1))
                logger.warning(f"⏳ 轉換重試 {attempt}/{max_retries}，等待 {wait}s：{input_path.name}")
                time.sleep(wait)

            logger.debug(f"🔄 轉換中：{input_path.name}")
            start_time = time.time()

            result = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(input_path),
                    "-vn",
                    "-acodec",
                    "pcm_s16le",
                    str(output_path),
                ],
                capture_output=True,
                text=True,
                timeout=FFMPEG_TIMEOUT_SECONDS,
            )
            if result.returncode != 0:
                stderr = result.stderr.strip() or f"ffmpeg exit code {result.returncode}"
                raise RuntimeError(stderr)

            elapsed = time.time() - start_time
            file_size_mb = output_path.stat().st_size / (1024 * 1024)
            logger.info(f"✅ 轉換完成：{input_path.name} → {file_size_mb:.1f} MB（{elapsed:.1f}s）")
            return output_path

        except Exception as e:
            logger.error(f"❌ 轉換失敗（第 {attempt + 1}/{max_retries + 1} 次）：{input_path.name} — {e}")
            logger.debug(f"   Traceback:\n{traceback.format_exc()}")

            if attempt == max_retries:
                logger.error(f"🚫 轉換最終失敗（已重試 {max_retries} 次）：{input_path.name}")
                # 清理可能的損壞輸出檔
                if output_path.exists():
                    output_path.unlink(missing_ok=True)
                return None

    return None
