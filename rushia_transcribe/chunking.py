from __future__ import annotations

from pathlib import Path

from pydub import AudioSegment

from .config import TARGET_SAMPLE_RATE
from .paths import get_audio_relative_stem
from .types import Segment


DEFAULT_MIN_EFFECTIVE_DURATION = 1.5


def filter_short_segments(
    segments: list[Segment],
    min_duration: float = DEFAULT_MIN_EFFECTIVE_DURATION,
) -> list[Segment]:
    """過濾 VAD 邊界產生的極短碎段，避免送入 ASR 造成無效失敗。"""
    if min_duration <= 0:
        return list(segments)
    return [
        seg
        for seg in segments
        if float(seg["end"]) - float(seg["start"]) >= min_duration
    ]


def merge_segments_to_chunks(
    segments: list[Segment],
    target_min: float = 60.0,
    target_max: float = 120.0,
    hard_max: float = 150.0,
    min_effective_duration: float = DEFAULT_MIN_EFFECTIVE_DURATION,
) -> list[Segment]:
    """
    將 VAD 段落合併為以「實際時間（wall-clock）」為準的 chunk。

    - 目標區間：target_min ~ target_max（預設 60~120 秒，即 1~2 分鐘）
    - 絕對上限：hard_max（預設 150 秒，即 2 分 30 秒），超過時強制切分
    - 優先在語音段落之間的靜音處切分
    - 最後一個 chunk 過小時，若與前一個合併後 <= hard_max，則合併
    - 低於 min_effective_duration 的 VAD 邊界碎段視為無效語音，不送 ASR
    """
    segments = filter_short_segments(segments, min_effective_duration)
    if not segments:
        return []

    chunks: list[Segment] = []
    current_start: float | None = None
    current_end: float | None = None

    def _flush_current() -> None:
        """將目前累積的 chunk 寫入結果。"""
        nonlocal current_start, current_end
        if (
            current_start is not None
            and current_end is not None
            and current_end > current_start
        ):
            chunks.append({"start": current_start, "end": current_end})
        current_start = None
        current_end = None

    for seg in segments:
        seg_start = seg["start"]
        seg_end = seg["end"]

        # 單一段落本身就超過 hard_max：直接等距切分
        if seg_end - seg_start > hard_max:
            _flush_current()
            start = seg_start
            while seg_end - start > hard_max:
                chunks.append({"start": start, "end": start + hard_max})
                start += hard_max
            current_start = start
            current_end = seg_end
            continue

        if current_start is None:
            current_start = seg_start
            current_end = seg_end
            continue

        # 如果納入此段落會超過絕對上限：必須在上一個段落結尾切分
        if seg_end - current_start > hard_max:
            _flush_current()
            current_start = seg_start
            current_end = seg_end
            continue

        # 如果納入此段落會超過目標上限：且目前 chunk 已達下限，則在此切分
        if seg_end - current_start > target_max:
            if current_end - current_start >= target_min:
                chunks.append({"start": current_start, "end": current_end})
                current_start = seg_start
                current_end = seg_end
                continue

        # 否則繼續合併
        current_end = seg_end

    _flush_current()

    # 最後一個 chunk 過小時，嘗試與前一個合併（但不能超過 hard_max）
    if len(chunks) >= 2:
        last = chunks[-1]
        prev = chunks[-2]
        last_duration = last["end"] - last["start"]
        if last_duration < target_min:
            merged_duration = last["end"] - prev["start"]
            if merged_duration <= hard_max:
                chunks[-2] = {"start": prev["start"], "end": last["end"]}
                chunks.pop()

    return filter_short_segments(chunks, min_effective_duration)


def export_chunks(
    wav_path: Path,
    chunks: list[Segment],
    output_dir: Path,
) -> list[Path]:
    """
    使用 pydub 將原始音檔依 chunks 切分為暫存 .wav 檔。
    匯出到 temp_wav/{relative_stem}/chunk_NNN.wav。
    回傳匯出檔案路徑列表（順序與 chunks 一致）。

    記憶體注意事項：
        此處同樣會一次性載入原始音檔；若前面 VAD 已改為串流讀取，
        這裡也可以搭配 torchaudio/soundfile 的區段讀取能力，
        只把 chunk 對應時間區間的幾秒到幾十秒資料取出並匯出，
        避免為了切檔而長時間佔住整份音訊。
    """
    audio = AudioSegment.from_wav(str(wav_path))
    chunk_dir = output_dir / get_audio_relative_stem(wav_path)
    chunk_dir.mkdir(parents=True, exist_ok=True)

    exported: list[Path] = []
    for i, chunk in enumerate(chunks):
        start_ms = int(chunk["start"] * 1000)
        end_ms = int(chunk["end"] * 1000)
        # 後續 ASR 與 VAD 都以 16k mono 為主，先在切檔時統一格式以縮小 payload。
        segment = audio[start_ms:end_ms].set_channels(1).set_frame_rate(TARGET_SAMPLE_RATE)
        out_path = chunk_dir / f"chunk_{i:03d}.wav"
        segment.export(str(out_path), format="wav")
        exported.append(out_path)

    print(f"💾 已匯出 {len(exported)} 個 chunk 到 {chunk_dir}")
    return exported
