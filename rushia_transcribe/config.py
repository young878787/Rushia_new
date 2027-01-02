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

PUNCTUATION_MAX_TOKENS = 4096
PUNCTUATION_TIMEOUT = 180.0
PUNCTUATION_TEMPERATURE = 0.1
PUNCTUATION_RETRY_WAITS = (5, 10, 15)
VLLM_RETRY_WAITS = (5, 10, 15)
