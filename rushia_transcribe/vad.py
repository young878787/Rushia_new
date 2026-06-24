from __future__ import annotations

from pathlib import Path
from typing import Any

import torch
from pydub import AudioSegment
from silero_vad.utils_vad import get_speech_timestamps

from .config import TARGET_SAMPLE_RATE
from .types import Segment


def load_vad_model() -> Any:
    """載入 Silero-VAD 模型（ONNX 版本為 OnnxWrapper，非 torch.nn.Module）。"""
    model, _ = torch.hub.load(
        repo_or_dir="snakers4/silero-vad",
        model="silero_vad",
        force_reload=False,
        onnx=True,
    )
    # ONNX 版本的包裝器沒有 .eval()，只在 PyTorch 模組上呼叫
    if hasattr(model, "eval"):
        model.eval()
    return model


def vad_detect_segments(wav_path: Path, model: Any) -> list[Segment]:
    """
    使用 Silero-VAD 偵測語音段落。
    音訊會被重採樣為 16kHz mono。
    回傳: [{"start": float, "end": float}, ...]，單位秒。

    記憶體注意事項：
        目前實作會先用 pydub 把整個檔案載入記憶體後，才轉成 torch.Tensor 並送上 GPU。
        若日後要處理數小時以上的長錄音，建議改成串流讀取：

        - torchaudio.load(wav_path, frame_offset=offset, num_frames=chunk_frames)
          每次只讀一塊，偵測完即釋放 tensor。
        - soundfile.blocks(wav_path, blocksize=chunk_samples, dtype='float32')
          以區塊 generator 方式讀取，CPU 端幾乎不占記憶體。

        不論選哪種方式，都應該只在「該區段要進行 VAD 偵測」時，
        才把那一小段的 tensor 搬到 GPU；偵測結果用秒為單位記錄下來即可。
        這樣可以把峰值 GPU/CPU 記憶體從「整檔大小」壓到「單一區段大小」。
    """
    audio = AudioSegment.from_wav(str(wav_path))
    audio = audio.set_channels(1).set_frame_rate(TARGET_SAMPLE_RATE)

    # pydub 樣本為 16-bit signed int，正規化到 [-1, 1]
    samples = torch.tensor(audio.get_array_of_samples(), dtype=torch.float32)
    samples = samples / 32768.0

    # ONNX 包裝器沒有 .parameters()，偵測不到時預設使用 CPU
    try:
        device = next(model.parameters()).device
    except (AttributeError, StopIteration):
        device = torch.device("cpu")
    samples = samples.to(device)

    timestamps = get_speech_timestamps(
        samples, model, sampling_rate=TARGET_SAMPLE_RATE
    )

    return [
        {"start": ts["start"] / TARGET_SAMPLE_RATE, "end": ts["end"] / TARGET_SAMPLE_RATE}
        for ts in timestamps
    ]
