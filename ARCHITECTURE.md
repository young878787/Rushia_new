# 架構

流程圖見 [`docs/flows/`](docs/flows/README.md)；決策理由見 [`docs/decisions/`](docs/decisions/README.md)。

## 模組職責

| 路徑 | 職責 |
|---|---|
| `python-audio-separator/vocal_separator.py` | 獨立離線腳本：原始音檔 → 人聲 WAV。不被其他套件 import |
| `transcribe_pipeline.py` → `rushia_transcribe/` | VAD 切 chunk → vLLM ASR → 標點 → `data/raw/**/*.json`；失敗 chunk 可單獨重跑 |
| `scripts/cleaning/` | ASR 結果清洗與稽核：`data/raw/` → `data/cleaned/` |
| `translation_memory_pipeline.py` → `rushia_memory/` | 雙語翻譯、滾動視窗記憶整理、索引與驗證 |
| `lightrag_memory_sync.py` | 由 `data/memory/index/` 產生 LightRAG read model |
| `rushia_rag_eval/` | 對 LightRAG 的唯讀評測：建題（`question_cli`）與評分（`benchmark_cli`） |
| `tools/` | 記憶審查的本機 Web 介面（`memory_server.py`＋靜態前端） |
| `rushia_wiki/` | 詞彙與人物背景知識來源 |

`rushia_rag_eval` 與 LightRAG 同步路徑標示為**建置中，可能替換為其他記憶組件**。

### 套件內部

| 路徑 | 內容 |
|---|---|
| `rushia_model.py` | 標點、翻譯、記憶整理、出題共用的模型設定、串流請求與 thinking 過濾（[0010](docs/decisions/0010-single-shared-model.md)、[0011](docs/decisions/0011-thinking-on-with-streaming.md)） |
| `rushia_transcribe/segmentation/`、`artifacts/` | 讀音檔／VAD／切 chunk；輸出、執行紀錄、舊檔遷移、完整性檢查 |
| `rushia_memory/memory_tagger/` | `windows`（視窗規劃、prompt、work artifact）、`llm`（呼叫模型與正規化）、`artifacts` |
| `rushia_memory/indexing/` | `publish`（正式 v2 索引）、`v2_records`、`graph_views`、`review_gates`、`common` |
| `rushia_memory/validation/`、`review/` | 產物驗證；人工審查的佇列、決定、dashboard |
| `rushia_rag_eval/dataset/`、`lightrag/`、`scoring/` | 建題與 workspace；唯讀 client 與 crosswalk；評分與報告 |
| `rushia_rag_eval/benchmark_readiness.py` | `benchmark_cli` 的 preflight 與 readiness 守門 |
| `scripts/cleaning/run_cleaning.py` | 清洗入口；規則在 `cleaning_rules`，報告在 `cleaning_report` |
| `python-audio-separator/` | 入口 `vocal_separator`；常數 `vocal_config`、`ffmpeg_convert`、`vocal_model`、`vocal_benchmark` |

`indexing`、`validation`、`review`、`scoring` 的公開名稱由 `__init__.py` 再匯出；測試要 patch 時指到實際定義的子模組。

## 分層與依賴方向

`rushia_transcribe`（ASR）→ 清洗 → `rushia_memory`（翻譯與記憶）→ LightRAG projection → `rushia_rag_eval`。
下游讀上游的**檔案產物**；上游不 import 下游。`rushia_rag_eval` 只沿用 `rushia_memory.manifest` 做來源抽樣。

## 資料目錄（全部不入版控，[0007](docs/decisions/0007-data-directory-layout.md)）

| 路徑 | 內容 |
|---|---|
| `audio/<分類>/` | 原始音檔 |
| `data/audio/wav/`、`data/audio/temp_wav/` | 分離後人聲、切段暫存 |
| `data/raw/` → `data/cleaned/` → `data/translated/` | 轉譯、清洗、雙語 |
| `data/memory/<分類>/*.memory.json` | **記憶的唯一事實來源** |
| `data/memory/index/` | `memory_index.json`、`source_index.json`、`index_manifest.json`（可由上一列重建） |
| `data/memory/work/` | 視窗中間產物，供續跑重用 |
| `data/rag_eval/` | 凍結題庫與建題 workspace |
| `logs/`、`reports/`、`rag_storage/` | 執行紀錄、報告、LightRAG 儲存 |
