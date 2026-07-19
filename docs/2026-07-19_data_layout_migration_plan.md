# 資料目錄整併計劃

日期：2026-07-19  
狀態：已完成（2026-07-19）

## 目標與邊界

本次只整理 repository 根目錄下的資料落點，並同步修正程式預設路徑與既有結構化 artifact 的 provenance 路徑。既有 CLI 名稱、Python import 路徑、資料 schema、資料內容與 LightRAG 的讀取語義均不改變。

`rushia_rag_eval/` 是可由 `python -m rushia_rag_eval...` 匯入的 Python 套件，不能移入 `data/`；否則會改變模組搜尋路徑與 CLI 行為。此次會移動其中的 generated `workspace/`，並將 frozen datasets 自 `data_memory/evaluation/` 移至 `data/rag_eval/datasets/`。程式碼套件本身保留於 repository 根目錄。

不改寫歷史 `logs/` 或 `reports/`：它們是執行紀錄，不是目前 runtime 的資料來源；保留原始路徑可維持歷史可追溯性。未來新執行會由新預設產生正確路徑。

## 探索結果

| 現有根目錄 | 用途 | 已確認大小 | 風險 |
| --- | --- | ---: | --- |
| `data/雜談/` | ASR 最終 transcript | 約 10 MB | 必須先收至 raw 層，避免與新子目錄混雜 |
| `data_cleaned/` | 清洗後的 canonical transcript | 約 19 MB | `data_memory`、題庫 source snapshot 會引用它 |
| `data_translated/` | 雙語翻譯 artifact | 約 0.5 MB | `data_memory` artifact 會引用它 |
| `data_memory/` | memory artifact、index、既有 evaluation dataset | 約 1.8 MB | index 與 frozen dataset 有不同責任，需拆開 |
| `wav/` | 原始 WAV 音檔 | 約 103 GB | 僅能同磁碟 rename，不可 copy/re-encode |
| `temp_wav/` | 可再生的處理暫存 | 目前無檔案 | 仍保留既有內容與相對階層 |
| `rushia_rag_eval/workspace/` | 題庫 generation workspace | 約 3.7 MB（包含在套件目錄統計） | 保存 staging/current 生命週期，需保留原子 promote 規則 |

已確認需要同步的程式責任點：ASR 讀寫路徑、清洗輸入/輸出、translation-memory 預設、LightRAG index 預設、RAG evaluation 的 dataset/workspace/default crosswalk，以及其對應測試與使用說明。資料 artifact 中也有 `source_path`、`bilingual_path`、`memory_path`、`input_dir` 等路徑欄位，搬遷後必須做結構化重寫。

## 目標目錄

```text
data/
├── raw/                 # 原 data/雜談/
├── cleaned/             # 原 data_cleaned/
├── translated/          # 原 data_translated/
├── memory/              # 原 data_memory/，但不含 evaluation/
│   ├── index/
│   └── <category>/
├── audio/
│   ├── wav/             # 原 wav/
│   └── temp_wav/        # 原 temp_wav/
└── rag_eval/
    ├── datasets/        # 原 data_memory/evaluation/
    └── workspace/       # 原 rushia_rag_eval/workspace/
```

## 一對一遷移表

| 原位置 | 目標位置 | 處理 |
| --- | --- | --- |
| `data/雜談/` | `data/raw/雜談/` | 移動 raw transcript，不變更內容 |
| `data_cleaned/` | `data/cleaned/` | 移動後重寫引用它的 provenance |
| `data_translated/` | `data/translated/` | 移動後重寫引用它的 provenance |
| `data_memory/` | `data/memory/` | 先完整移動；再抽出 evaluation dataset |
| `data/memory/evaluation/` | `data/rag_eval/datasets/` | 從 memory read-model 分離，保持 frozen 資料集唯讀邊界 |
| `wav/` | `data/audio/wav/` | 同一磁碟 rename；不複製約 103 GB 音檔 |
| `temp_wav/` | `data/audio/temp_wav/` | 移動暫存階層，不清除檔案 |
| `rushia_rag_eval/workspace/` | `data/rag_eval/workspace/` | 只移動 generated workspace，不移動 Python package |

## 實作順序

1. 新增可重跑的 migration command，預設 dry-run；它先驗證所有來源與目標皆符合預期，避免覆蓋既有資料。
2. 將程式的預設路徑改為目標目錄，並更新 path-safety allow/deny 邊界、CLI help、README 與聚焦測試。顯式傳入舊路徑的 API 行為不改，但資料搬遷後應改用新路徑。
3. 在暫存 fixture 執行 migration command，確認目錄搬遷與 JSON/JSONL provenance 重寫是可重跑且不改內容欄位的。
4. 先執行真實資料的 `--dry-run`，確認每個來源、目標與要重寫的 artifact 數量。
5. 執行真實資料的 `--apply`。所有移動都在 `D:` 同一磁碟，以 rename 完成；目的地若已存在即 fail closed。
6. 執行結構驗證、路徑殘留稽核與相關單元測試；最後保留 migration command 與本文件供後續 checkout/復原使用。

## Provenance 重寫規則

只處理 `data/translated/`、`data/memory/`、`data/rag_eval/` 下的 JSON 與 JSONL。遞迴重寫的對象只限於完整路徑字串（或明確路徑欄位），採最長前綴優先：

```text
data_memory/evaluation/        -> data/rag_eval/datasets/
rushia_rag_eval/workspace/     -> data/rag_eval/workspace/
data_cleaned/                  -> data/cleaned/
data_translated/               -> data/translated/
data_memory/                   -> data/memory/
temp_wav/                      -> data/audio/temp_wav/
wav/                           -> data/audio/wav/
```

同時支援 Windows 絕對路徑與 `/`、`\\` 分隔符。一般對話文字、歷史 log/report 與資料 schema 均不作廣泛文字取代。

## 驗收條件

1. 新目錄存在，舊根目錄的資料來源與 workspace 不存在；`rushia_rag_eval/` 套件仍存在。
2. 轉錄、清洗、translation-memory、LightRAG sync、RAG evaluation 的預設路徑均指向 `data/`。
3. 結構化 artifact 不再含舊資料根目錄的 path-prefix。
4. `python -m unittest` 的轉錄路徑、memory、RAG evaluation 相關測試通過。
5. `python -m rushia_memory validate` 與 RAG evaluation 的 read-only preflight 至少可解析新預設路徑；若外部 LightRAG/provider 未啟動，該 runtime 限制必須分開回報，不視為路徑失敗。

## 回退

在尚未對舊 checkout 發生新寫入前，可用相反的 mapping 將目錄 rename 回原位置，再以 migration command 的反向 mapping 重寫 structured artifact。這是資料位置回退，不能取代對於新生成 artifact 的版本控管；因此實作前會先做 dry-run，且 apply 對既有目的地 fail closed。

## 執行結果

- 八個目錄均已依遷移表完成 rename；WAV 沒有複製、重新編碼或刪除。
- migration dry-run 先解析 69 個 JSON/JSONL artifact；apply 後重寫 42 個檔案、共 360 個 provenance 路徑值。
- 完成後的 second dry-run 顯示八個 mapping 全為 `complete`，且 69 個 artifact 的待更新路徑值為 `0`。
- `python -m rushia_memory validate --log-root logs/translation_memory --run-id 2026-07-11_151731` 回傳 `{"ok": true, "issue_count": 0}`。
- `question_cli source` 已以 `data/cleaned/` 與 `data/translated/` 的真實資料完成一檔、一 segment 的 read-only smoke check。
