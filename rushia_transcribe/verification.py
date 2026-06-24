from __future__ import annotations

from .types import Segment


def _has_vad_speech(start: float, end: float, vad_segments: list[Segment]) -> bool:
    """
    檢查區間 [start, end] 內是否存在任何 VAD 偵測到的語音段。
    用於判斷 chunk 之間的 gap 是否為「VAD 過濾掉的非語音區間」。
    """
    return any(seg["end"] > start and seg["start"] < end for seg in vad_segments)


def verify_completeness(
    chunks: list[Segment],
    results: list[Segment | None],
    total_duration: float,
    failed_segments: list[int] | None = None,
    vad_segments: list[Segment] | None = None,
) -> dict:
    """
    檢查轉譯結果完整性：
    1. 是否所有 chunk 都有轉譯結果（無 None 或無額外指定失敗索引）
    2. 時間戳是否連續（只對包含 VAD 語音的區間報警告）
    3. 末段是否接近 total_duration

    Args:
        failed_segments: 可選，直接傳入已知的失敗片段索引。
                         未提供時，會從 results 中找尋 None 項目。
        vad_segments: 可選，原始 VAD 偵測結果。提供時會用來判斷 chunk 間的 gap
                      是否為 VAD 過濾掉的非語音區間，避免假性警告。
    """
    warnings: list[str] = []
    if failed_segments is None:
        failed_segments = [i for i, r in enumerate(results) if r is None]
    total_segments = len(chunks)

    if total_segments == 0:
        warnings.append("沒有偵測到任何 chunk")
        return {
            "complete": False,
            "total_segments": 0,
            "failed_segments": [],
            "warnings": warnings,
        }

    gap_tolerance = 0.5
    boundary_tolerance = 0.5
    vad_segments = vad_segments or []

    # 首段未從 0 開始：只有當 [0, 首段起點] 內有 VAD 語音時才報警告
    first_start = chunks[0]["start"]
    if first_start > boundary_tolerance and _has_vad_speech(0, first_start, vad_segments):
        warnings.append(f"首段起始時間為 {first_start:.3f} 秒，未接近 0")

    # 末段未接近總長度：只有當 [末段結束, 總長度] 內有 VAD 語音時才報警告
    last_end = chunks[-1]["end"]
    if (
        abs(last_end - total_duration) > boundary_tolerance
        and _has_vad_speech(last_end, total_duration, vad_segments)
    ):
        warnings.append(
            f"末段結束時間為 {last_end:.3f} 秒，"
            f"未接近總長度 {total_duration:.3f} 秒"
        )

    for i in range(total_segments - 1):
        gap_start = chunks[i]["end"]
        gap_end = chunks[i + 1]["start"]
        gap = gap_end - gap_start
        # 只對包含 VAD 語音的 gap 報警告；VAD 已過濾的靜音/BGM 區間視為正常
        if abs(gap) > gap_tolerance and _has_vad_speech(gap_start, gap_end, vad_segments):
            warnings.append(
                f"第 {i} 段結束於 {gap_start:.3f} 秒，"
                f"第 {i + 1} 段起始於 {gap_end:.3f} 秒，"
                f"時間不連續（差距 {gap:.3f} 秒）"
            )

    complete = len(failed_segments) == 0 and len(warnings) == 0

    return {
        "complete": complete,
        "total_segments": total_segments,
        "failed_segments": failed_segments,
        "warnings": warnings,
    }
