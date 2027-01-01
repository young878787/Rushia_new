# Rushia Pipeline

潤羽るしあ(hololive)的日文直播/雜談/歌枠音檔批次處理流水線,涵蓋**人聲分離 → ASR → 標點 → 翻譯 → 記憶整理 → RAG 評測**的完整鏈路。

> 開發規範見 [`AGENTS.md`](AGENTS.md)、架構見 [`ARCHITECTURE.md`](ARCHITECTURE.md)、決策紀錄見 [`docs/decisions/`](docs/decisions/README.md)。

---

## 1. 專案結構

> ⚠️ `rushia_rag_eval` 與 LightRAG 同步路徑目前標示為**建置中,可能替換為其他記憶組件**;下列對應描述僅供參考,實際部署前請確認。

| 路徑 | 角色 |
|---|---|
| `transcribe_pipeline.py` | 根目錄入口,委派給 `rushia_transcribe` |
| `translation_memory_pipeline.py` | 根目錄入口,委派給 `rushia_memory` |
| `lightrag_memory_sync.py` | 將整理後的記憶同步到本地 LightRAG 伺服器 |
| `rushia_transcribe/` | **ASR 流水線**:VAD 切 chunk → vLLM 轉譯 → 標點 → JSON 落盤 |
| `rushia_rag_eval/` | **RAG 評測**:**建置中**,可能替換為其他記憶組件;目前框架為基於翻譯樣本建題、打 LightRAG 查詢、評分 |
| `rushia_memory/` | **翻譯 + 記憶整理**:對 ASR JSON 做翻譯、實體/事件抽取、滾動視窗鞏固 |
| `python-audio-separator/` | **離線人聲分離前處理**:`audio/雜談/*` → `data/audio/wav/雜談/*` |
| `rushia_wiki/` | 日文詞彙、萌娘百科條目、維基百科條目等 wiki 知識源 |
| `audio/` | 原始音檔(其他人/遊戲/歌/雜談/ASMR) |
| `data/` | 處理後的資料(cleaned / memory / rag_eval / raw / translated) |
| `rag_storage/` | 本地 LightRAG 的儲存目錄 |
| `logs/` | 轉譯、重試、評測等執行日誌 |
| `docs/` | 守則(`guides/`)、流程圖(`flows/`)、決策紀錄(`decisions/`)、計畫(`plans/`) |
| `tests/` | `unittest` 單元測試,依套件分資料夾(不用 pytest) |

---

## 2. 處理鏈路總覽

```
audio/雜談/*.webm                       (原始直播音檔)
        │
        ▼
python-audio-separator/vocal_separator.py        (audio-separator + BS-RoFormer)
        │
        ▼
data/audio/wav/雜談/*.wav                       (分離後人聲)
        │
        ▼
transcribe_pipeline.py / rushia_transcribe
        │   ① silero-vad 切 chunk(60–150s)
        │   ② vLLM /v1/chat/completions ASR(注入日文詞彙提示)
        │   ③ 標點(google Gemini 或 opencode Go provider)
        ▼
data/raw/**/*.json                                (轉譯結果,含每 chunk 文字與時間戳)
        │
        ▼
rushia_memory run translate / consolidate
        │   ① 翻譯(中英等)
        │   ② 抽取實體 / 事件 / 三元組
        │   ③ 滾動視窗鞏固
        ▼
data/translated/**、data/memory/index/**
        │
        ▼
lightrag_memory_sync.py                           (建立 LightRAG read-model 文件)
        │
        ▼
rag_storage/*                                     (本地 LightRAG 索引;建置中、可能替換)
        │
        ▼
rushia_rag_eval                                   (建題、查詢、評測;建置中、可能替換為其他記憶組件)
```

---

## 3. 環境需求

- Windows 10/11 + PowerShell 5.1
- Python 3.11+(本倉庫已附 `.venv`)
- NVIDIA GPU:ASR(BS-RoFormer / vLLM)、人聲分離都要 CUDA;RTX 5060 Ti 16G 已在 `python-audio-separator/vocal_separator.py` 預設保守的 `mdxc_batch_size=4`
- `ffmpeg` 須安裝於系統 PATH(`python-audio-separator` 與 `rushia_transcribe` 都靠它做 WAV 轉檔)

### 套件安裝

```powershell
# 啟用既有 venv(已存在,不要重建)
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
& d:\Rushia_new\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

---

## 4. 環境變數設定

複製 `.env.example` 為 `.env`,依需求填入:

```powershell
Copy-Item .env.example .env -Force
notepad .env
```

### 4.1 vLLM ASR(本倉庫 ASR 流水線用)

| 變數 | 必填 | 用途 |
|---|---|---|
| `ASR_BASE_URL` | 否 | vLLM OpenAI 相容 API 根位址,預設 `http://localhost:8000` |
| `ASR_API_KEY` | 否 | vLLM 啟動時若用 `--api-key` 強制認證,於此填同值;留空不帶 `Authorization` header |
| `ASR_MODEL_NAME` | 否 | vLLM 端掛載的模型 id;多模型必填,單一模型可留空(由 vLLM 自動選) |

也可用 CLI 參數覆寫:`--base-url` / `--asr-api-key` / `--asr-model-name`(見 `transcribe_pipeline.py -h`)。

> **vLLM 端啟動範例**(請依實際模型調整):
>
> ```bash
> VLLM_API_KEY=your-secret vllm serve <your-asr-model-id> \
>   --host 0.0.0.0 --port 8000 --api-key "$VLLM_API_KEY"
> ```
>
> - 若伺服器只掛一個模型,`ASR_MODEL_NAME` 可留空。
> - 若伺服器多模型,client 端必須帶 `ASR_MODEL_NAME`(或 `--asr-model-name`)指向 ASR 模型。

### 4.2 標點 / 翻譯 / 記憶整理

| 區塊 | 變數 |
|---|---|
| Provider 選擇 | `PUNCTUATION_PROVIDER`(`google` / `opencode`) |
| OpenCode Go | `OPENCODE_GO_API_KEY`、`OPENCODE_GO_CHAT_COMPLETIONS_URL` |
| Google Gemini | `GEMINI_API_KEY`(可選 `GEMINI_BASE_URL` / `GEMINI_API_VERSION` / `GEMINI_PUNCTUATION_MODEL`) |
| 模型控制 | `PUNCTUATION_MODEL` / `TRANSLATION_MODEL` / `MEMORY_MODEL`,各自的 `*_THINKING` / `*_TIMEOUT` / `*_MAX_TOKENS` / `*_TEMPERATURE` |

---

## 5. 常用指令

### 5.1 人聲分離(`audio/雜談/` → `data/audio/wav/雜談/`)

```powershell
# 全量處理(預設略過 < 2 分鐘短檔)
python python-audio-separator\vocal_separator.py

# 強制重跑 + 自訂 MDXC 參數
python python-audio-separator\vocal_separator.py --force `
  --mdxc_batch_size 8 --mdxc_segment_size 256 --mdxc_overlap 8 `
  --use_autocast --normalization 0.9

# 單檔 benchmark
python python-audio-separator\vocal_separator.py --dry-run
python python-audio-separator\vocal_separator.py `
  --benchmark-file "D:\Rushia_new\audio\遊戲\【スーパーマリオブラザーズ】１０回死んだら終了【潤羽るしあ⧸ホロライブ】 (2).webm"
```

### 5.2 ASR 轉譯(`data/audio/wav/...` → `data/raw/...`)

```powershell
# 全量掃描 wav/ 並轉譯
python transcribe_pipeline.py

# 指定單一檔案
python transcribe_pipeline.py --audio "data\audio\wav\雜談\xxx.wav"

# 自訂 vLLM 端點 / 認證
python transcribe_pipeline.py `
  --base-url http://gpu-host:8000 `
  --asr-api-key "$env:ASR_API_KEY" `
  --asr-model-name "Qwen/Qwen2-Audio-7B-Instruct"

# 重跑失敗 chunk(讀 logs\transcribe_runs 最新 batch_report)
python transcribe_pipeline.py --retry-run
python transcribe_pipeline.py --retry-run 2026-07-22_183012

# 併發 / 重試控制
python transcribe_pipeline.py `
  --vllm-concurrency 3 --vllm-max-retries 2 `
  --punctuation-concurrency 3 --punctuation-max-retries 2
```

### 5.3 翻譯 + 記憶整理

```powershell
# 進入翻譯 / 鞏固 pipeline(子命令請用 --help 查)
python translation_memory_pipeline.py --help
python -m rushia_memory run --help
```

### 5.4 同步到 LightRAG(建置中、可能替換)

```powershell
python lightrag_memory_sync.py            # 預設從 data/memory/index 同步到 http://127.0.0.1:9621
python lightrag_memory_sync.py --help
```

### 5.5 RAG 評測(建置中、可能替換為其他記憶組件)

```powershell
python -m rushia_rag_eval.question_cli --help    # 建立與凍結題庫
python -m rushia_rag_eval.benchmark_cli --help   # 唯讀評測與評分
```

---

## 6. 輸出與日誌位置

| 類型 | 路徑 |
|---|---|
| 原始音檔 | `audio/<分類>/*` |
| 人聲分離結果 | `data/audio/wav/<分類>/*` |
| ASR 結果 | `data/raw/**/<音檔名>.json` |
| ASR chunk log | `logs/transcribe_runs/<run_id>/<音檔>/chunks.jsonl` |
| ASR 批次報告 | `logs/transcribe_runs/<run_id>/batch_report.json` |
| 重試報告 | `logs/retry/<retry_id>/retry_report.json` |
| 翻譯結果 | `data/translated/**` |
| 記憶索引 | `data/memory/index/*.json` |
| LightRAG 同步(建置中) | `reports/lightrag_import/memory_docs_payload.json`、`rag_storage/*` |
| RAG 評測(建置中) | `reports/rag_eval/*`、`reports/memory_index/*` |

---

## 7. 開發與驗證

完整規則見 [`AGENTS.md`](AGENTS.md) 與 [`docs/guides/`](docs/guides/coding-style.md)。

```powershell
# 單元測試(repo 根目錄;不用 pytest)
.venv\Scripts\python.exe -m unittest discover -s tests

# lint(與 CI 相同;版本鎖定)
uvx ruff@0.17.5 check .
uvx --from ast-grep-cli@0.51.2 ast-grep test
uvx --from ast-grep-cli@0.51.2 ast-grep scan
python scripts\check_file_lines.py
python scripts\check_dir_files.py
python scripts\check_lint_sync.py
```

- 行數檢查只剩 `sample/` 兩個參考檔未通過,見 [進行中的計畫](docs/plans/active/2027-01-01-split-oversized-modules.md)。
- **不要重建 `.venv`**;直接 `& d:\Rushia_new\.venv\Scripts\Activate.ps1` 即可。
- **不要把金鑰寫進程式碼、log、文件或 commit**。

---

## 8. 已知慣例

- vLLM 端 `--api-key` 一旦啟用,**`rushia_transcribe` 必須帶相同 key**,否則 `/health` 探活會先 401/403。`ASR_API_KEY` 就是為此設計。
- `python-audio-separator/` 與 `rushia_transcribe/` **不共用 Python 套件呼叫**,前者是獨立離線腳本,後者讀 `data/audio/wav/...`。要跑 ASR 前請先跑人聲分離。
- 所有中文回覆以**繁體中文**為主,程式碼 / 指令 / 檔名 / log 保留原文。
