from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

TARGET_SAMPLE_RATE = 16000
DEFAULT_ASR_VOCAB_PATH = Path("rushia_wiki/rushia_ja_zh_vocab.json")
DEFAULT_ASR_VOCAB_LIMIT = 100
ASR_MAX_TOKENS = 4096

# vLLM ASR 連線設定（OpenAI 相容 /v1/chat/completions）
# - ASR_BASE_URL：vLLM 伺服器位址，預設本機 8000 port
# - ASR_API_KEY：vLLM 啟動時若有用 --api-key 強制認證，於此填同值；留空代表不帶 Authorization header
# - ASR_MODEL_NAME：vLLM 端載入的模型 id；若伺服器只掛一個模型也可留空（會由 vLLM 自動選）
DEFAULT_ASR_BASE_URL = os.getenv("ASR_BASE_URL", "http://localhost:8000").rstrip("/")
ASR_API_KEY = os.getenv("ASR_API_KEY", "").strip()
ASR_MODEL_NAME = os.getenv("ASR_MODEL_NAME", "").strip()

ASR_SYSTEM_PROMPT = (
    "あなたは音声文字起こしエンジンです。\n"
    "音声から聞こえた日本語または英語の発話本文のみを出力してください。\n"
    "翻訳、説明、注釈、見出し、タグ、言語名、語彙リストは出力しないでください。"
)

PUNCTUATION_PROVIDER = os.getenv("PUNCTUATION_PROVIDER", "google").strip().lower()
GOOGLE_PUNCTUATION_MODEL = os.getenv("GEMINI_PUNCTUATION_MODEL", "gemini-3.1-flash-lite")
OPENCODE_GO_PUNCTUATION_MODEL = os.getenv("OPENCODE_GO_PUNCTUATION_MODEL", "deepseek-v4-flash")
PUNCTUATION_MODEL = os.getenv(
    "PUNCTUATION_MODEL",
    OPENCODE_GO_PUNCTUATION_MODEL if PUNCTUATION_PROVIDER == "opencode" else GOOGLE_PUNCTUATION_MODEL,
)
OPENCODE_GO_CHAT_COMPLETIONS_URL = os.getenv(
    "OPENCODE_GO_CHAT_COMPLETIONS_URL",
    "https://opencode.ai/zen/go/v1/chat/completions",
)
PUNCTUATION_THINKING = os.getenv("PUNCTUATION_THINKING", os.getenv("OPENCODE_GO_THINKING", "disabled")).strip().lower()
PUNCTUATION_MAX_TOKENS = int(os.getenv("PUNCTUATION_MAX_TOKENS", os.getenv("OPENCODE_GO_MAX_TOKENS", "4096")))
PUNCTUATION_TIMEOUT = float(os.getenv("PUNCTUATION_TIMEOUT", os.getenv("OPENCODE_GO_TIMEOUT", "180")))
PUNCTUATION_TEMPERATURE = float(os.getenv("PUNCTUATION_TEMPERATURE", os.getenv("OPENCODE_GO_TEMPERATURE", "0.1")))
OPENCODE_GO_THINKING = PUNCTUATION_THINKING
OPENCODE_GO_MAX_TOKENS = PUNCTUATION_MAX_TOKENS
OPENCODE_GO_TIMEOUT = PUNCTUATION_TIMEOUT
OPENCODE_GO_TEMPERATURE = PUNCTUATION_TEMPERATURE
PUNCTUATION_RETRY_WAITS = (5, 10, 15)
VLLM_RETRY_WAITS = (5, 10, 15)

GEMINI_PUNCTUATION_PROMPT_TEMPLATE = (
    "以下のテキストはVTuber配信・歌枠・雑談の日本語ASR書き起こしです。\n"
    "入力の文字、語順、表記、言い淀み、名前、固有名詞を変更せず、"
    "読みやすくなる最小限の日本語句読点（。、！？…）だけを追加してください。\n"
    "語句の追加、削除、置換、誤字修正、漢字変換、かな変換、翻訳、要約、説明、注釈は禁止です。\n"
    "改行、見出し、タグ、ラベル、前置きは出力しないでください。\n"
    "読点（、）は息継ぎ、並列、呼びかけ、長い修飾の切れ目にだけ入れ、"
    "短い文節ごとに機械的に入れすぎないでください。\n"
    "出力は句読点を付けた本文のみです。\n\n"
    "【入力】\n{text}\n\n"
    "【出力】\n"
)
