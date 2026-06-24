#!/usr/bin/env python3
r"""
雜談音檔批次去人聲 Pipeline

流程：
    1. 掃描 audio/雜談 下所有音檔（.m4a / .webm / .mp3 / .wav / .flac 等）
    2. 跳過 < 2 分鐘的短音檔（記錄到日誌）
    3. 使用 ffmpeg 轉換為 PCM_16 WAV（暫存到 wav/雜談/temp）
    4. 使用 audio-separator + BS-RoFormer MDXC 模型分離人聲
    5. 輸出人聲 WAV 到 wav/雜談/
    6. 清理暫存檔案

使用方式：
    python vocal_separator.py
    python vocal_separator.py --force          # 強制重新處理所有檔案
    python vocal_separator.py --dry-run        # 只顯示會處理的檔案，不實際執行
    python vocal_separator.py --chunk-duration 600  # 自訂分塊秒數（預設 300）
    python vocal_separator.py --mdxc_batch_size 8 --mdxc_segment_size 256 --mdxc_overlap 8 --use_autocast --normalization 0.9
    python vocal_separator.py --benchmark-file "D:\Rushia_new\audio\遊戲\【スーパーマリオブラザーズ】１０回死んだら終了【潤羽るしあ⧸ホロライブ】 (2).webm"
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import threading
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from queue import Empty, Full, Queue

from tqdm import tqdm

# ---------------------------------------------------------------------------
# 常數 / 路徑
# ---------------------------------------------------------------------------
# 取得專案根目錄（vocal_separator.py 的上層目錄）
PROJECT_ROOT = Path(__file__).resolve().parent.parent

AUDIO_INPUT_DIR = PROJECT_ROOT / "audio" / "雜談"
WAV_OUTPUT_DIR = PROJECT_ROOT / "wav" / "雜談"
TEMP_DIR = WAV_OUTPUT_DIR / "temp"
LOG_DIR = PROJECT_ROOT / "python-audio-separator" / "logs"
DEFAULT_BENCHMARK_FILE = (
    PROJECT_ROOT
    / "audio"
    / "遊戲"
    / "【スーパーマリオブラザーズ】１０回死んだら終了【潤羽るしあ⧸ホロライブ】 (2).webm"
)

# 支援的音檔副檔名
SUPPORTED_EXTENSIONS = {".m4a", ".webm", ".wav", ".mp3", ".flac", ".ogg", ".aac", ".wma"}

# 最小音檔長度門檻（秒）：低於此值的檔案會被跳過
MIN_DURATION_SECONDS = 120  # 2 分鐘

# audio-separator 設定
MODEL_FILENAME = "model_bs_roformer_ep_368_sdr_12.9628.ckpt"
DEFAULT_CHUNK_DURATION = 600  # 10 分鐘
DEFAULT_MDXC_SEGMENT_SIZE = 512
DEFAULT_MDXC_OVERLAP = 8
DEFAULT_MDXC_BATCH_SIZE = 4  # RTX 5060 Ti 16G：比 4090 設定保守，先保留 VRAM 餘裕
DEFAULT_MDXC_PITCH_SHIFT = 0
DEFAULT_NORMALIZATION = 0.9

# 重試設定
MAX_RETRIES = 3             # 最大重試次數
RETRY_BASE_WAIT = 5         # 重試基礎等待秒數（指數退避：5, 10, 20...）

# 要跳過的子目錄名稱
SKIP_SUBDIRS = {"only vioce", "only voice"}

# 轉檔可稍微超前分離，但避免暫存 WAV 無限制累積佔滿磁碟。
CONVERT_QUEUE_MAXSIZE = 2


@dataclass
class ConversionResult:
    file_idx: int
    source_path: Path
    wav_path: Path | None


# ---------------------------------------------------------------------------
# 日誌設定
# ---------------------------------------------------------------------------
def setup_logging() -> logging.Logger:
    """設定日誌系統，同時輸出到檔案和 console。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = LOG_DIR / f"vocal_separator_{timestamp}.log"

    logger = logging.getLogger("vocal_separator")
    logger.setLevel(logging.DEBUG)

    # 檔案 handler
    file_handler = logging.FileHandler(str(log_file), encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))

    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(logging.Formatter("%(message)s"))

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    logger.info(f"📋 日誌檔案：{log_file}")
    return logger


# ---------------------------------------------------------------------------
# Stage 0：掃描音檔
# ---------------------------------------------------------------------------
def scan_audio_files(input_dir: Path, logger: logging.Logger) -> list[Path]:
    """
    掃描輸入目錄下的所有音檔（不進入子目錄）。
    跳過 SKIP_SUBDIRS 中列出的子資料夾。
    """
    if not input_dir.exists():
        logger.error(f"❌ 輸入目錄不存在：{input_dir}")
        sys.exit(1)

    audio_files = []
    for item in sorted(input_dir.iterdir()):
        # 跳過子目錄
        if item.is_dir():
            if item.name in SKIP_SUBDIRS:
                logger.info(f"⏭️  跳過子目錄：{item.name}")
            continue

        # 檢查副檔名
        if item.suffix.lower() in SUPPORTED_EXTENSIONS:
            audio_files.append(item)

    logger.info(f"🔍 找到 {len(audio_files)} 個音檔")
    return audio_files


def get_audio_duration_seconds(file_path: Path) -> float | None:
    """
    使用 ffprobe 取得音檔長度（秒）。只讀取檔案 metadata，不載入整個檔案。
    失敗時回傳 None。
    """
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v", "quiet",
                "-show_entries", "format=duration",
                "-of", "csv=p=0",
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


def filter_by_duration(
    audio_files: list[Path],
    min_duration: float,
    logger: logging.Logger,
) -> tuple[list[Path], list[dict]]:
    """
    過濾掉長度不足 min_duration 秒的音檔。
    回傳 (合格檔案列表, 跳過紀錄列表)。
    """
    qualified = []
    skipped_records = []

    logger.info(f"⏱️  檢查音檔長度（門檻：{min_duration:.0f} 秒 = {min_duration/60:.1f} 分鐘）...")

    for f in tqdm(audio_files, desc="檢查音檔長度", unit="file"):
        duration = get_audio_duration_seconds(f)

        if duration is None:
            logger.warning(f"⚠️  無法讀取長度，跳過：{f.name}")
            skipped_records.append({
                "file": f.name,
                "reason": "無法讀取音檔長度",
                "duration_seconds": None,
            })
            continue

        if duration < min_duration:
            logger.info(
                f"⏭️  跳過（{duration:.1f}s < {min_duration:.0f}s）：{f.name}"
            )
            skipped_records.append({
                "file": f.name,
                "reason": f"長度不足（{duration:.1f}s < {min_duration:.0f}s）",
                "duration_seconds": round(duration, 1),
            })
            continue

        qualified.append(f)

    logger.info(
        f"✅ 合格 {len(qualified)} 個，跳過 {len(skipped_records)} 個"
    )
    return qualified, skipped_records


def filter_already_processed(
    audio_files: list[Path],
    output_dir: Path,
    force: bool,
    logger: logging.Logger,
) -> list[Path]:
    """排除已存在人聲輸出的音檔，讓它們不進入後續任何處理流程。"""
    if force:
        return audio_files

    to_process = []
    for f in audio_files:
        expected_output = output_dir / f"{f.stem}_(Vocals).wav"
        if expected_output.exists():
            logger.info(f"⏭️  已有輸出，跳過所有流程：{f.stem}")
        else:
            to_process.append(f)

    logger.info(f"📝 需處理 {len(to_process)} 個檔案（已跳過已完成的）")
    return to_process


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
                logger.warning(
                    f"⏳ 轉換重試 {attempt}/{max_retries}，等待 {wait}s：{input_path.name}"
                )
                time.sleep(wait)

            logger.debug(f"🔄 轉換中：{input_path.name}")
            start_time = time.time()

            result = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel", "error",
                    "-y",
                    "-i", str(input_path),
                    "-vn",
                    "-acodec", "pcm_s16le",
                    str(output_path),
                ],
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                stderr = result.stderr.strip() or f"ffmpeg exit code {result.returncode}"
                raise RuntimeError(stderr)

            elapsed = time.time() - start_time
            file_size_mb = output_path.stat().st_size / (1024 * 1024)
            logger.info(
                f"✅ 轉換完成：{input_path.name} → {file_size_mb:.1f} MB（{elapsed:.1f}s）"
            )
            return output_path

        except Exception as e:
            logger.error(
                f"❌ 轉換失敗（第 {attempt + 1}/{max_retries + 1} 次）：{input_path.name} — {e}"
            )
            logger.debug(f"   Traceback:\n{traceback.format_exc()}")

            if attempt == max_retries:
                logger.error(
                    f"🚫 轉換最終失敗（已重試 {max_retries} 次）：{input_path.name}"
                )
                # 清理可能的損壞輸出檔
                if output_path.exists():
                    output_path.unlink(missing_ok=True)
                return None

    return None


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
                    f"⏳ [{file_idx}/{total}] 分離重試 {attempt}/{max_retries}，"
                    f"等待 {wait}s：{wav_path.name}"
                )
                time.sleep(wait)

            logger.info(
                f"🎵 [{file_idx}/{total}] 分離中：{wav_path.name}（{file_size_mb:.0f} MB）"
            )
            start_time = time.time()

            output_files = separator.separate(str(wav_path))

            elapsed = time.time() - start_time
            logger.info(
                f"✅ [{file_idx}/{total}] 分離完成：{wav_path.stem}"
                f"（耗時 {_format_elapsed(elapsed)}）"
            )
            logger.debug(f"   輸出檔案：{output_files}")
            return True

        except Exception as e:
            logger.error(
                f"❌ [{file_idx}/{total}] 分離失敗"
                f"（第 {attempt + 1}/{max_retries + 1} 次）：{wav_path.name} — {e}"
            )
            logger.debug(f"   Traceback:\n{traceback.format_exc()}")

    logger.error(
        f"🚫 [{file_idx}/{total}] 分離最終失敗"
        f"（已重試 {max_retries} 次）：{wav_path.name}"
    )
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
        f"🏁 分離階段完成：成功 {len(succeeded)}，失敗 {len(failed)}"
        f"（總耗時 {_format_elapsed(total_elapsed)}）"
    )

    return succeeded, failed


def write_benchmark_log(result: dict, logger: logging.Logger) -> Path:
    """寫入單檔 benchmark JSON，方便比較不同 MDXC 參數。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    benchmark_path = LOG_DIR / f"benchmark_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    benchmark_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info(f"📋 Benchmark 紀錄已寫入：{benchmark_path}")
    return benchmark_path


def run_benchmark_file(
    input_file: Path,
    output_dir: Path,
    chunk_duration: int,
    mdxc_params: dict,
    use_autocast: bool,
    normalization: float,
    keep_temp: bool,
    logger: logging.Logger,
) -> dict:
    """針對單一音檔測 ffmpeg 轉檔與人聲分離耗時。"""
    if not input_file.exists():
        raise FileNotFoundError(f"Benchmark 輸入檔不存在：{input_file}")
    if input_file.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"不支援的 benchmark 音檔格式：{input_file.suffix}")

    benchmark_output_dir = output_dir / "benchmark"
    benchmark_temp_dir = benchmark_output_dir / "temp"
    benchmark_output_dir.mkdir(parents=True, exist_ok=True)
    benchmark_temp_dir.mkdir(parents=True, exist_ok=True)

    result = {
        "timestamp": datetime.now().isoformat(),
        "status": "running",
        "input_file": str(input_file),
        "input_size_mb": round(input_file.stat().st_size / (1024 * 1024), 2),
        "input_duration_seconds": get_audio_duration_seconds(input_file),
        "model": MODEL_FILENAME,
        "output_dir": str(benchmark_output_dir),
        "temp_dir": str(benchmark_temp_dir),
        "chunk_duration": chunk_duration,
        "mdxc_params": mdxc_params,
        "use_autocast": use_autocast,
        "normalization": normalization,
        "keep_temp": keep_temp,
        "timings": {},
        "output_files": [],
        "error": None,
    }

    logger.info("")
    logger.info("═" * 60)
    logger.info("🧪 Benchmark：單檔 ffmpeg 轉檔與人聲分離測速")
    logger.info("═" * 60)
    logger.info(f"   輸入：{input_file}")
    logger.info(f"   輸出：{benchmark_output_dir}")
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

    total_start = time.time()
    wav_path: Path | None = None
    try:
        convert_start = time.time()
        wav_path = convert_to_pcm16_wav(input_file, benchmark_temp_dir, logger)
        convert_elapsed = time.time() - convert_start
        result["timings"]["ffmpeg_convert_seconds"] = round(convert_elapsed, 3)

        if wav_path is None:
            result["status"] = "convert_failed"
            logger.error("🚫 Benchmark 停止：ffmpeg 轉檔失敗")
            return result

        result["converted_wav"] = str(wav_path)
        result["converted_wav_size_mb"] = round(wav_path.stat().st_size / (1024 * 1024), 2)

        model_start = time.time()
        separator = create_separator(
            benchmark_output_dir,
            chunk_duration,
            mdxc_params,
            use_autocast,
            normalization,
            logger,
        )
        result["timings"]["model_load_seconds"] = round(time.time() - model_start, 3)

        separate_start = time.time()
        logger.info("🎵 Benchmark 人聲分離中...")
        output_files = separator.separate(str(wav_path))
        separate_elapsed = time.time() - separate_start
        result["timings"]["vocal_separation_seconds"] = round(separate_elapsed, 3)
        result["output_files"] = output_files
        result["status"] = "success"
        logger.info(f"✅ Benchmark 人聲分離完成（耗時 {_format_elapsed(separate_elapsed)}）")
        return result

    except Exception as e:
        result["status"] = "failed"
        result["error"] = str(e)
        logger.error(f"❌ Benchmark 失敗：{e}")
        logger.debug(f"   Traceback:\n{traceback.format_exc()}")
        return result
    finally:
        result["timings"]["total_seconds"] = round(time.time() - total_start, 3)
        if wav_path is not None and not keep_temp:
            cleanup_input_file(wav_path, True, logger)
        write_benchmark_log(result, logger)


def run_streaming_pipeline(
    audio_files: list[Path],
    output_dir: Path,
    temp_dir: Path,
    chunk_duration: int,
    mdxc_params: dict,
    use_autocast: bool,
    normalization: float,
    force: bool,
    logger: logging.Logger,
) -> tuple[list[str], list[str]]:
    """
    轉檔 producer 與人聲分離 consumer 分開執行。
    每個 WAV 轉好後立刻進入分離 queue；分離完成後立即刪除該 WAV 暫存檔。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    temp_dir.mkdir(parents=True, exist_ok=True)

    total = len(audio_files)
    convert_queue = Queue(maxsize=CONVERT_QUEUE_MAXSIZE)
    stop_event = threading.Event()
    sentinel = object()

    succeeded: list[str] = []
    convert_failed: list[str] = []
    sep_failed: list[str] = []
    producer_errors: list[str] = []
    consumer_errors: list[str] = []

    pipeline_start = time.time()
    convert_start = time.time()

    logger.info("🤝 啟動非同步串流：ffmpeg 轉檔 producer x1，分離 consumer x1")
    logger.info(f"   轉檔 queue 上限：{CONVERT_QUEUE_MAXSIZE} 個 WAV")
    logger.info(f"   最大重試次數：{MAX_RETRIES}")

    pbar = tqdm(total=total, desc="完整處理", unit="file", ncols=100)

    def put_queue(item) -> bool:
        while not stop_event.is_set():
            try:
                convert_queue.put(item, timeout=1)
                return True
            except Full:
                continue
        return False

    def producer() -> None:
        try:
            for file_idx, source_path in enumerate(audio_files, 1):
                if stop_event.is_set():
                    break

                logger.info(f"📦 [{file_idx}/{total}] 轉檔排程：{source_path.name}")
                wav_path = convert_to_pcm16_wav(source_path, temp_dir, logger)
                if not put_queue(ConversionResult(file_idx, source_path, wav_path)):
                    break
        except Exception as e:
            producer_errors.append(str(e))
            logger.error(f"❌ 轉檔 producer 發生未預期錯誤：{e}")
            logger.debug(f"   Traceback:\n{traceback.format_exc()}")
            stop_event.set()
        finally:
            if not stop_event.is_set():
                put_queue(sentinel)

    def consumer() -> None:
        try:
            separator = create_separator(output_dir, chunk_duration, mdxc_params, use_autocast, normalization, logger)
            while True:
                if stop_event.is_set() and convert_queue.empty():
                    break

                try:
                    item = convert_queue.get(timeout=1)
                except Empty:
                    continue

                if item is sentinel:
                    break

                wav_path = item.wav_path
                source_stem = item.source_path.stem

                if wav_path is None:
                    convert_failed.append(source_stem)
                    pbar.set_postfix_str(
                        f"{item.file_idx}/{total} | 轉檔失敗 | {source_stem[:30]}...",
                        refresh=True,
                    )
                    pbar.update(1)
                    continue

                file_size_mb = wav_path.stat().st_size / (1024 * 1024)
                pbar.set_postfix_str(
                    f"{item.file_idx}/{total} | 分離中 | {wav_path.stem[:30]}... | {file_size_mb:.0f}MB",
                    refresh=True,
                )

                try:
                    if separate_vocal_file(
                        separator,
                        wav_path,
                        output_dir,
                        item.file_idx,
                        total,
                        force,
                        logger,
                    ):
                        succeeded.append(wav_path.stem)
                    else:
                        sep_failed.append(wav_path.stem)
                finally:
                    cleanup_input_file(wav_path, True, logger)
                    pbar.update(1)
        except Exception as e:
            consumer_errors.append(str(e))
            logger.error(f"❌ 分離 consumer 發生未預期錯誤：{e}")
            logger.debug(f"   Traceback:\n{traceback.format_exc()}")
            stop_event.set()

    producer_thread = threading.Thread(target=producer, name="vocal-converter")
    consumer_thread = threading.Thread(target=consumer, name="vocal-separator")

    consumer_thread.start()
    producer_thread.start()
    producer_thread.join()
    consumer_thread.join()

    processed = set(succeeded) | set(convert_failed) | set(sep_failed)
    interrupted = [f.stem for f in audio_files if f.stem not in processed]
    if interrupted:
        sep_failed.extend(interrupted)
        pbar.update(len(interrupted))
        logger.error(f"🚫 串流流程提前停止，未完成 {len(interrupted)} 個檔案，已列為失敗")

    pbar.close()

    convert_elapsed = time.time() - convert_start
    pipeline_elapsed = time.time() - pipeline_start
    logger.info(
        f"📦 轉檔結果：成功 {total - len(convert_failed) - len(interrupted)}，"
        f"失敗 {len(convert_failed)}（耗時 {_format_elapsed(convert_elapsed)}）"
    )
    logger.info(
        f"🏁 串流處理完成：成功 {len(succeeded)}，失敗 {len(convert_failed) + len(sep_failed)}"
        f"（總耗時 {_format_elapsed(pipeline_elapsed)}）"
    )

    if producer_errors or consumer_errors:
        logger.error("⚠️  串流流程期間有 worker 未預期錯誤，請查看上方 traceback")

    return succeeded, convert_failed + sep_failed


# ---------------------------------------------------------------------------
# Stage 3：清理暫存
# ---------------------------------------------------------------------------
def cleanup_temp(temp_dir: Path, logger: logging.Logger) -> None:
    """遞迴刪除暫存目錄。"""
    if temp_dir.exists():
        logger.info(f"🧹 清理暫存目錄：{temp_dir}")
        shutil.rmtree(str(temp_dir), ignore_errors=True)
        logger.info("✅ 暫存已清理")


# ---------------------------------------------------------------------------
# 日誌摘要
# ---------------------------------------------------------------------------
def write_summary_log(
    skipped_records: list[dict],
    succeeded: list[str],
    failed: list[str],
    logger: logging.Logger,
) -> None:
    """輸出處理摘要。"""
    # 同時寫入 JSON 摘要
    summary = {
        "timestamp": datetime.now().isoformat(),
        "total_skipped_by_duration": len(skipped_records),
        "skipped_files": skipped_records,
        "total_succeeded": len(succeeded),
        "succeeded_files": succeeded,
        "total_failed": len(failed),
        "failed_files": failed,
    }

    summary_path = LOG_DIR / f"summary_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    logger.info("")
    logger.info("=" * 60)
    logger.info("📊 處理摘要")
    logger.info("=" * 60)
    logger.info(f"   ✅ 成功：{len(succeeded)} 個")
    logger.info(f"   ❌ 失敗：{len(failed)} 個")
    logger.info(f"   ⏭️  跳過（長度不足）：{len(skipped_records)} 個")

    if failed:
        logger.info("")
        logger.info("失敗檔案清單：")
        for f in failed:
            logger.info(f"   - {f}")

    if skipped_records:
        logger.info("")
        logger.info("跳過檔案清單：")
        for rec in skipped_records:
            logger.info(f"   - {rec['file']}：{rec['reason']}")

    logger.info("")
    logger.info(f"📋 詳細摘要已寫入：{summary_path}")
    logger.info("=" * 60)


# ---------------------------------------------------------------------------
# GPU / Runtime 診斷
# ---------------------------------------------------------------------------
def log_acceleration_status(logger: logging.Logger) -> None:
    """記錄目前 Torch CUDA 與 ONNX Runtime provider 狀態，方便確認是否走 GPU。"""
    try:
        import torch
        import onnxruntime as ort
    except ImportError as e:
        logger.warning(f"⚠️  無法檢查 GPU runtime：{e}")
        return

    logger.info("🧪 GPU runtime 檢查")
    logger.info(f"   PyTorch：{torch.__version__}")
    logger.info(f"   CUDA 可用：{'是' if torch.cuda.is_available() else '否'}")

    if torch.cuda.is_available():
        device_name = torch.cuda.get_device_name(0)
        props = torch.cuda.get_device_properties(0)
        vram_gb = props.total_memory / (1024 ** 3)
        logger.info(f"   GPU：{device_name}（VRAM {vram_gb:.1f} GB）")

    providers = ort.get_available_providers()
    logger.info(f"   ONNX providers：{providers}")
    if "CUDAExecutionProvider" not in providers:
        logger.warning("⚠️  ONNX Runtime 沒有 CUDAExecutionProvider；若改跑 ONNX MDX 模型會無法完整使用 NVIDIA GPU")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="雜談音檔批次去人聲 Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="強制重新處理所有檔案（忽略已存在的輸出）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只顯示會處理的檔案清單，不實際執行",
    )
    parser.add_argument(
        "--benchmark-file",
        nargs="?",
        const=str(DEFAULT_BENCHMARK_FILE),
        default=None,
        help=(
            "針對單一音檔測 ffmpeg 轉檔與人聲分離耗時；"
            f"不帶路徑時使用預設測試檔：{DEFAULT_BENCHMARK_FILE}"
        ),
    )
    parser.add_argument(
        "--benchmark-keep-temp",
        action="store_true",
        help="Benchmark 完成後保留轉出的暫存 WAV，方便重複檢查",
    )
    parser.add_argument(
        "--chunk-duration",
        type=int,
        default=DEFAULT_CHUNK_DURATION,
        help=f"長音檔分塊秒數（預設 {DEFAULT_CHUNK_DURATION}）",
    )
    parser.add_argument(
        "--mdxc-batch-size",
        "--mdxc_batch_size",
        "--mdx-batch-size",
        type=int,
        default=DEFAULT_MDXC_BATCH_SIZE,
        dest="mdxc_batch_size",
        help=(
            "MDXC 每批推理數量（舊 alias：--mdx-batch-size）。"
            "RTX 5060 Ti 16G 建議 4 起測，仍有餘裕可試 8"
        ),
    )
    parser.add_argument(
        "--mdxc-segment-size",
        "--mdxc_segment_size",
        "--mdx-segment-size",
        type=int,
        default=None,
        dest="mdxc_segment_size",
        help=(
            f"MDXC segment size（未指定時使用模型 YAML 預設；5060 Ti 16G 可先試 {DEFAULT_MDXC_SEGMENT_SIZE}）。"
            "指定此參數時會自動覆蓋模型 YAML 預設"
        ),
    )
    parser.add_argument(
        "--mdxc-overlap",
        "--mdxc_overlap",
        "--mdx-overlap",
        type=int,
        default=DEFAULT_MDXC_OVERLAP,
        dest="mdxc_overlap",
        help=f"MDXC overlap（預設 {DEFAULT_MDXC_OVERLAP}；舊 alias：--mdx-overlap；建議 2-50）",
    )
    parser.add_argument(
        "--mdxc-override-model-segment-size",
        "--mdxc_override_model_segment_size",
        action="store_true",
        help="覆蓋模型 YAML 的 segment size；未指定時優先使用模型預設",
    )
    parser.add_argument(
        "--mdxc-pitch-shift",
        "--mdxc_pitch_shift",
        type=int,
        default=DEFAULT_MDXC_PITCH_SHIFT,
        dest="mdxc_pitch_shift",
        help=f"MDXC pitch shift（預設 {DEFAULT_MDXC_PITCH_SHIFT}；通常維持 0）",
    )
    parser.add_argument(
        "--use-autocast",
        "--use_autocast",
        action="store_true",
        dest="use_autocast",
        help="啟用 PyTorch autocast；RoFormer/MDXC 可測速與 VRAM 後決定是否保留",
    )
    parser.add_argument(
        "--normalization",
        type=float,
        default=DEFAULT_NORMALIZATION,
        help=f"輸入與輸出音訊正規化的最大 peak（預設 {DEFAULT_NORMALIZATION}）",
    )
    parser.add_argument(
        "--min-duration",
        type=float,
        default=MIN_DURATION_SECONDS,
        help=f"最小音檔長度門檻（秒，預設 {MIN_DURATION_SECONDS}）",
    )
    parser.add_argument(
        "--input-dir",
        type=str,
        default=str(AUDIO_INPUT_DIR),
        help=f"輸入目錄（預設 {AUDIO_INPUT_DIR}）",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=str(WAV_OUTPUT_DIR),
        help=f"輸出目錄（預設 {WAV_OUTPUT_DIR}）",
    )
    args = parser.parse_args()

    if args.chunk_duration <= 0:
        parser.error("--chunk-duration 必須大於 0")
    if args.mdxc_batch_size <= 0:
        parser.error("--mdxc-batch-size 必須大於 0")
    if args.mdxc_segment_size is not None and args.mdxc_segment_size <= 0:
        parser.error("--mdxc-segment-size 必須大於 0")
    if not 2 <= args.mdxc_overlap <= 50:
        parser.error("--mdxc-overlap 必須介於 2 和 50 之間")
    if not 0 < args.normalization <= 1:
        parser.error("--normalization 必須大於 0 且小於等於 1")

    return args


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    args = parse_args()
    logger = setup_logging()

    input_dir = Path(args.input_dir)
    output_dir = Path(args.output_dir)
    temp_dir = output_dir / "temp"
    mdxc_segment_size = args.mdxc_segment_size or DEFAULT_MDXC_SEGMENT_SIZE
    mdxc_override_model_segment_size = (
        args.mdxc_override_model_segment_size or args.mdxc_segment_size is not None
    )
    mdxc_params = {
        "segment_size": mdxc_segment_size,
        "override_model_segment_size": mdxc_override_model_segment_size,
        "overlap": args.mdxc_overlap,
        "batch_size": args.mdxc_batch_size,
        "pitch_shift": args.mdxc_pitch_shift,
    }

    logger.info("🎶 雜談音檔批次去人聲 Pipeline")
    logger.info(f"   輸入：{input_dir}")
    logger.info(f"   輸出：{output_dir}")
    logger.info(f"   暫存：{temp_dir}")
    logger.info(f"   模型：{MODEL_FILENAME}")
    logger.info(f"   chunk_duration：{args.chunk_duration}s")
    logger.info(
        "   MDXC："
        f"batch_size={args.mdxc_batch_size}, "
        f"segment_size={mdxc_segment_size}, "
        f"overlap={args.mdxc_overlap}, "
        f"override_segment={'on' if mdxc_override_model_segment_size else 'off'}, "
        f"pitch_shift={args.mdxc_pitch_shift}"
    )
    logger.info(f"   autocast：{'on' if args.use_autocast else 'off'}")
    logger.info(f"   normalization：{args.normalization}")
    logger.info(f"   最小長度門檻：{args.min_duration}s")
    logger.info(f"   強制模式：{'是' if args.force else '否'}")
    logger.info("")

    if args.benchmark_file:
        benchmark_file = Path(args.benchmark_file)
        if args.dry_run:
            duration = get_audio_duration_seconds(benchmark_file) if benchmark_file.exists() else None
            size_mb = benchmark_file.stat().st_size / (1024 * 1024) if benchmark_file.exists() else None
            logger.info("🔍 Benchmark Dry Run — 不執行 ffmpeg 或人聲分離")
            logger.info(f"   benchmark_file：{benchmark_file}")
            logger.info(f"   檔案存在：{'是' if benchmark_file.exists() else '否'}")
            if size_mb is not None:
                logger.info(f"   檔案大小：{size_mb:.1f} MB")
            if duration is not None:
                logger.info(f"   音檔長度：{duration:.1f}s")
            logger.info(f"   benchmark_keep_temp：{'是' if args.benchmark_keep_temp else '否'}")
            return

        log_acceleration_status(logger)
        result = run_benchmark_file(
            benchmark_file,
            output_dir,
            args.chunk_duration,
            mdxc_params,
            args.use_autocast,
            args.normalization,
            args.benchmark_keep_temp,
            logger,
        )
        if result["status"] != "success":
            sys.exit(1)
        return

    # ── Stage 0：掃描 ──
    audio_files = scan_audio_files(input_dir, logger)
    if not audio_files:
        logger.info("沒有找到任何音檔，結束。")
        return

    # ── 斷點續作：先排除已有人聲輸出的檔案，避免進入長度檢查、轉檔與分離 ──
    audio_files = filter_already_processed(audio_files, output_dir, args.force, logger)
    if not audio_files:
        logger.info("所有檔案都已處理完成，結束。")
        write_summary_log([], [], [], logger)
        return

    # ── 過濾：長度門檻 ──
    qualified, skipped_records = filter_by_duration(
        audio_files, args.min_duration, logger
    )
    if not qualified:
        logger.info("所有音檔都不符合長度門檻，結束。")
        write_summary_log(skipped_records, [], [], logger)
        return

    # ── Dry Run ──
    if args.dry_run:
        logger.info("")
        logger.info("🔍 Dry Run — 以下檔案會被處理：")
        for i, f in enumerate(qualified, 1):
            duration = get_audio_duration_seconds(f)
            dur_str = f"{duration:.1f}s" if duration else "?"
            size_mb = f.stat().st_size / (1024 * 1024)
            logger.info(f"   {i:3d}. [{dur_str:>8s}] [{size_mb:>7.1f} MB] {f.name}")
        logger.info("")
        logger.info(f"共 {len(qualified)} 個檔案")
        write_summary_log(skipped_records, [], [], logger)
        return

    log_acceleration_status(logger)
    logger.info("")

    # ── Stage 1 + 2：串流轉檔與人聲分離 ──
    logger.info("")
    logger.info("═" * 60)
    logger.info("📦🎤 Stage 1 + 2：串流轉檔（→ PCM_16 WAV）與人聲分離")
    logger.info("═" * 60)

    succeeded, all_failed = run_streaming_pipeline(
        qualified,
        output_dir,
        temp_dir,
        args.chunk_duration,
        mdxc_params,
        args.use_autocast,
        args.normalization,
        args.force,
        logger,
    )

    # ── Stage 3：清理暫存 ──
    logger.info("")
    logger.info("═" * 60)
    logger.info("🧹 Stage 3：清理暫存")
    logger.info("═" * 60)
    cleanup_temp(temp_dir, logger)

    # ── 摘要 ──
    write_summary_log(skipped_records, succeeded, all_failed, logger)


if __name__ == "__main__":
    main()
