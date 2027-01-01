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

## 已知的結構債

多個模組超過 800 行，`rushia_rag_eval/` 與 `rushia_transcribe/` 超過 10 個程式檔；拆分方案見
[進行中的計畫](docs/plans/active/2027-01-01-split-oversized-modules.md)。
