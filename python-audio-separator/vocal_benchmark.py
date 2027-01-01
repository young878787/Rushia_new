"""單檔 ffmpeg 轉檔與分離測速。"""

from __future__ import annotations

import json
import logging
import time
import traceback
from datetime import datetime
from pathlib import Path

from ffmpeg_convert import convert_to_pcm16_wav, get_audio_duration_seconds
from vocal_config import LOG_DIR, MODEL_FILENAME, SUPPORTED_EXTENSIONS
from vocal_model import _format_elapsed, cleanup_input_file, create_separator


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
