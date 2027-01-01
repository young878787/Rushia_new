from __future__ import annotations

import argparse
import asyncio
import logging
import os
from pathlib import Path

from .config import (
    DEFAULT_ASR_VOCAB_PATH,
    DEFAULT_ASR_VOCAB_LIMIT,
    DEFAULT_ASR_BASE_URL,
    ASR_API_KEY,
    ASR_MODEL_NAME,
    PUNCTUATION_PROVIDER,
    PUNCTUATION_MODEL,
    GOOGLE_PUNCTUATION_MODEL,
)
from .vocab import load_asr_vocab_terms, build_asr_system_prompt
from .asr import check_vllm_server
from .paths import scan_wav_files, get_json_output_path
from .artifacts.migration import migrate_legacy_outputs
from .artifacts.run_log import BatchRunLog, make_run_id


def parse_args() -> argparse.Namespace:
    """解析命令列參數。"""
    parser = argparse.ArgumentParser(description="日文雜談音檔批次轉譯 Pipeline")
    parser.add_argument(
        "--audio",
        type=str,
        default=None,
        help="指定單一 .wav 路徑（不指定則掃描 data/audio/wav/ 全部）",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=DEFAULT_ASR_BASE_URL,
        help=f"vLLM ASR 伺服器位址（預設：{DEFAULT_ASR_BASE_URL}；可用 ASR_BASE_URL 環境變數覆寫）",
    )
    parser.add_argument(
        "--asr-api-key",
        type=str,
        default=ASR_API_KEY,
        help="vLLM ASR API key（預設讀 ASR_API_KEY 環境變數；留空不帶 Authorization header）",
    )
    parser.add_argument(
        "--asr-model-name",
        type=str,
        default=ASR_MODEL_NAME,
        help="vLLM ASR 模型 id（預設讀 ASR_MODEL_NAME 環境變數；留空由 vLLM 端自動選）",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="強制重新處理已有結果的檔案",
    )
    parser.add_argument(
        "--retry-run",
        nargs="?",
        const="",
        type=str,
        default=None,
        help="重跑 ASR 失敗 chunk；未指定 run 時使用最新 logs/transcribe_runs，可填 run_id",
    )
    parser.add_argument(
        "--min-duration",
        type=float,
        default=60.0,
        help="chunk 最短秒數（預設：60）",
    )
    parser.add_argument(
        "--max-duration",
        type=float,
        default=120.0,
        help="chunk 目標最長秒數（預設：120）",
    )
    parser.add_argument(
        "--hard-max-duration",
        type=float,
        default=150.0,
        help="chunk 絕對上限秒數，超過強制切割（預設：150）",
    )
    parser.add_argument(
        "--min-effective-chunk-duration",
        type=float,
        default=1.5,
        help="低於此秒數的 VAD 邊界碎段不送 ASR（預設：1.5）",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=1800,
        help="vLLM API 請求逾時秒數（預設：1800）",
    )
    parser.add_argument(
        "--asr-vocab-path",
        type=str,
        default=str(DEFAULT_ASR_VOCAB_PATH),
        help=f"ASR 日文詞彙表 JSON 路徑（預設：{DEFAULT_ASR_VOCAB_PATH}）",
    )
    parser.add_argument(
        "--asr-vocab-limit",
        type=int,
        default=DEFAULT_ASR_VOCAB_LIMIT,
        help=f"注入 ASR prompt 的日文詞彙上限（預設：{DEFAULT_ASR_VOCAB_LIMIT}）",
    )
    parser.add_argument(
        "--vllm-concurrency",
        type=int,
        default=3,
        help="vLLM 同時請求上限（預設：3）",
    )
    parser.add_argument(
        "--vllm-max-retries",
        type=int,
        default=2,
        help="vLLM ASR 失敗 chunk 重新排入 queue 的最大次數（預設：2）",
    )
    parser.add_argument(
        "--punctuation-provider",
        type=str,
        choices=["google", "opencode"],
        default=PUNCTUATION_PROVIDER,
        help=f"標點 provider（預設：{PUNCTUATION_PROVIDER}）",
    )
    parser.add_argument(
        "--punctuation-concurrency",
        "--gemini-concurrency",
        dest="punctuation_concurrency",
        type=int,
        default=3,
        help="標點 worker 數量（預設：3；--gemini-concurrency 為相容舊參數）",
    )
    parser.add_argument(
        "--punctuation-model",
        "--gemini-model",
        dest="punctuation_model",
        type=str,
        default=PUNCTUATION_MODEL,
        help=f"標點模型名稱（預設：{PUNCTUATION_MODEL}；--gemini-model 為相容舊參數）",
    )
    parser.add_argument(
        "--punctuation-max-retries",
        "--gemini-max-retries",
        dest="punctuation_max_retries",
        type=int,
        default=2,
        help="標點失敗 chunk 重新排入 queue 的最大次數（預設：2；--gemini-max-retries 為相容舊參數）",
    )
    return parser.parse_args()


async def main_async() -> None:
    """CLI 非同步入口。"""
    logging.basicConfig(
        level=logging.WARNING,
        format="%(levelname)s: %(message)s",
    )

    print("🚀 啟動日文雜談音檔批次轉譯 Pipeline")

    args = parse_args()

    from .punctuation.client import load_env, create_punctuation_client

    if args.punctuation_model == PUNCTUATION_MODEL:
        args.punctuation_model = os.getenv("PUNCTUATION_MODEL") or (
            os.getenv("OPENCODE_GO_PUNCTUATION_MODEL", "deepseek-v4-flash")
            if args.punctuation_provider == "opencode"
            else os.getenv("GEMINI_PUNCTUATION_MODEL", GOOGLE_PUNCTUATION_MODEL)
        )

    load_env(args.punctuation_provider)
    print("🔑 環境變數已載入")

    asr_vocab_terms = load_asr_vocab_terms(
        Path(args.asr_vocab_path),
        args.asr_vocab_limit,
    )
    asr_system_prompt = build_asr_system_prompt(asr_vocab_terms)
    if asr_vocab_terms:
        print(f"📚 ASR 詞彙提示已載入 {len(asr_vocab_terms)} 筆：{args.asr_vocab_path}")
    else:
        print("📚 ASR 詞彙提示未載入，使用預設 prompt")

    punctuation_client = create_punctuation_client(args.punctuation_provider)
    print(f"🤖 標點 provider 已建立：{args.punctuation_provider}（模型：{args.punctuation_model}）")

    print(f"🔌 檢查 vLLM ASR 伺服器：{args.base_url}")
    print(
        f"🤖 ASR 設定：model={args.asr_model_name or '(由 vLLM 自動選擇)'}，"
        f"api_key={'已設定' if args.asr_api_key else '未設定（不帶 Authorization）'}"
    )
    if not check_vllm_server(args.base_url):
        print(f"⚠️ 警告：vLLM ASR 伺服器 {args.base_url} 似乎未就緒，將繼續嘗試處理")
    else:
        print("✅ vLLM ASR 伺服器就緒")

    wav_dir = Path("data/audio/wav")
    data_dir = Path("data/raw")
    await asyncio.to_thread(data_dir.mkdir, parents=True, exist_ok=True)

    migration_summary = migrate_legacy_outputs(
        wav_dir=wav_dir,
        legacy_output_dir=Path("srt"),
        data_dir=data_dir,
    )
    if any(migration_summary.values()):
        print(f"🗃️ 已同步舊輸出到新路徑：{migration_summary}")

    if args.retry_run is not None:
        from .retry_failed import retry_failed_chunks_async

        retry_label = args.retry_run or "最新 logs/transcribe_runs"
        print(f"🔁 重跑失敗 chunk：{retry_label}")
        retry_report_path = await retry_failed_chunks_async(
            args.retry_run,
            args,
            punctuation_client,
            asr_system_prompt,
        )
        print(f"🧾 retry 報告：{retry_report_path}")
        return

    from .pipeline import process_audio_async
    from .segmentation.vad import load_vad_model

    vad_model = load_vad_model()
    print("🎙️ VAD 模型已載入")

    if args.audio:
        audio_path = Path(args.audio)
        output_path = get_json_output_path(audio_path, wav_dir, data_dir)
        if output_path.exists() and not args.force:
            print(f"⏭️  已存在結果，跳過：{audio_path}")
            wav_files = []
        else:
            wav_files = [audio_path]
    else:
        wav_files = scan_wav_files(wav_dir, data_dir, args.force)

    if not wav_files:
        print("ℹ️ 沒有需要處理的音檔")
        return

    print(f"📁 即將處理 {len(wav_files)} 個音檔")
    batch_log = BatchRunLog(make_run_id())
    print(f"🧾 批次報告將寫入：{batch_log.report_path}")

    success_count = 0
    fail_count = 0
    for wav_path in wav_files:
        if await process_audio_async(
            wav_path,
            args,
            vad_model,
            punctuation_client,
            asr_system_prompt,
            batch_log,
        ):
            success_count += 1
        else:
            fail_count += 1

    batch_log.finish()
    print(f"🎉 全部完成！成功：{success_count}，失敗：{fail_count}")
    print(f"🧾 批次報告：{batch_log.report_path}")


def main() -> None:
    """同步包裝，啟動事件迴圈。"""
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
