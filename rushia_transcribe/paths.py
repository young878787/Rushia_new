from __future__ import annotations

from pathlib import Path


def get_audio_relative_stem(wav_path: Path, wav_dir: Path = Path("data/audio/wav")) -> Path:
    """
    回傳 wav_path 在 wav_dir 下的相對檔名主幹。
    例如 data/audio/wav/雜談/foo.wav -> 雜談/foo；若檔案不在 wav_dir 下，退回檔名主幹。
    """
    try:
        relative_path = wav_path.resolve().relative_to(wav_dir.resolve())
    except ValueError:
        relative_path = Path(wav_path.name)
    return relative_path.with_suffix("")


def get_json_output_path(
    wav_path: Path,
    wav_dir: Path = Path("data/audio/wav"),
    data_dir: Path = Path("data/raw"),
) -> Path:
    """回傳 wav_path 對應的最終 transcript JSON 輸出路徑。"""
    return data_dir / get_audio_relative_stem(wav_path, wav_dir).with_suffix(".json")


def get_chunk_log_path(
    relative_stem: Path,
    run_dir: Path,
) -> Path:
    """回傳單一音檔在該 run 下的 chunk log 路徑。"""
    return run_dir / relative_stem / "chunk_results.jsonl"


def scan_wav_files(wav_dir: Path, data_dir: Path, force: bool = False) -> list[Path]:
    """
    遞迴掃描 wav_dir 下所有 .wav 檔案。
    若 data_dir/{relative_stem}.json 已存在且 force=False，則跳過該檔案。
    """
    wav_files = sorted(wav_dir.rglob("*.wav"))
    if force:
        print(f"🔍 強制模式：找到 {len(wav_files)} 個 .wav 檔案")
        return wav_files

    to_process: list[Path] = []
    for wav_path in wav_files:
        output_path = get_json_output_path(wav_path, wav_dir, data_dir)
        if output_path.exists():
            print(f"⏭️  已存在結果，跳過：{wav_path}")
        else:
            to_process.append(wav_path)

    print(f"🔍 找到 {len(wav_files)} 個 .wav，需處理 {len(to_process)} 個")
    return to_process
