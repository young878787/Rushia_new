"""人聲分離的路徑與參數常數。"""

from __future__ import annotations

from pathlib import Path


# ---------------------------------------------------------------------------
# 常數 / 路徑
# ---------------------------------------------------------------------------
# 取得專案根目錄（vocal_separator.py 的上層目錄）
PROJECT_ROOT = Path(__file__).resolve().parent.parent

AUDIO_INPUT_DIR = PROJECT_ROOT / "audio" / "雜談"
WAV_OUTPUT_DIR = PROJECT_ROOT / "data" / "audio" / "wav" / "雜談"
TEMP_DIR = WAV_OUTPUT_DIR / "temp"
LOG_DIR = PROJECT_ROOT / "python-audio-separator" / "logs"
DEFAULT_BENCHMARK_FILE = (
    PROJECT_ROOT / "audio" / "遊戲" / "【スーパーマリオブラザーズ】１０回死んだら終了【潤羽るしあ⧸ホロライブ】 (2).webm"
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
MAX_RETRIES = 3  # 最大重試次數
RETRY_BASE_WAIT = 5  # 重試基礎等待秒數（指數退避：5, 10, 20...）
FFMPEG_TIMEOUT_SECONDS = 3600  # 長直播轉檔留足餘裕，只擋卡死

# 要跳過的子目錄名稱
SKIP_SUBDIRS = {"only vioce", "only voice"}

# 轉檔可稍微超前分離，但避免暫存 WAV 無限制累積佔滿磁碟。
CONVERT_QUEUE_MAXSIZE = 2
