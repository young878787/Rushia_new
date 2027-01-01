# 拆分超過行數與檔數上限的模組

狀態：**進行中**：待使用者確認，尚未動任何模組。

## 0. 問題

`scripts/check_file_lines.py`（上限 800 行）與 `scripts/check_dir_files.py`（上限 10 檔）未通過，CI 的 `file-limits` job 會是紅的。

| 檔案 | 行數 |
|---|---|
| `rushia_memory/indexing.py` | 1490 |
| `rushia_rag_eval/scoring.py` | 1262 |
| `python-audio-separator/vocal_separator.py` | 1122 |
| `rushia_rag_eval/benchmark_cli.py` | 1117 |
| `scripts/cleaning/run_cleaning.py` | 1059 |
| `rushia_memory/validation.py` | 914 |
| `rushia_memory/memory_tagger/opencode.py` | 859 |
| `rushia_memory/review.py` | 831 |
| `sample/ai_eval/test_agent_case_eval.py` | 1918 |
| `sample/ai_eval/test_agent_behavior.py` | 952 |

資料夾：`rushia_rag_eval/` 17 檔、`rushia_transcribe/` 15 檔。

## 1. 設計

只搬移，不改行為。原本的 import 路徑（`rushia_memory.indexing`、`validation`、`review`、`rushia_rag_eval.scoring`）
改成套件並由 `__init__.py` 再匯出；`python -m` 的 CLI 入口留在原位。

| 元件 | 做法 |
|---|---|
| `rushia_memory/indexing.py` | 套件 `indexing/`：`publish`（v2 發布與寫檔）、`v2_records`、`graph_views`、`review_gates` |
| `rushia_memory/validation.py` | 套件 `validation/`：`pipeline`、`index_v2`、`index_views` |
| `rushia_memory/review.py` | 套件 `review/`：`queues`、`dashboard`、`gates` |
| `memory_tagger/opencode.py` | 視窗規劃與 work artifact 移到 `memory_tagger/windows.py` |
| `rushia_rag_eval/` | 子套件 `scoring/`（含 `reporting`）、`dataset/`（`dataset_builder`、`translation_builder`、`source_sampler`、`workspace_manager`、`opencode_client`）、`lightrag/`（`lightrag_client`、`crosswalk`） |
| `benchmark_cli.py` | preflight 與 readiness 移到 `benchmark_readiness.py` |
| `rushia_transcribe/` | 子套件 `segmentation/`（`audio`、`chunking`、`vad`）、`artifacts/`（`output`、`run_log`、`migration`、`verification`） |
| `run_cleaning.py` | `cleaning_rules.py`、`cleaning_report.py`；保留 `detect_status_and_clean` 的再匯出 |
| `vocal_separator.py` | `ffmpeg_convert.py`、`benchmark.py` |

不在範圍：任何行為、schema、CLI 參數變更；放寬行數或檔數上限。

**需要使用者決定**：`sample/` 是其他專案的參考程式（import 的 `training.*` 在本 repo 不存在）。
(a) 刪除（git 歷史找得回，建議）；(b) 保留，並讓 `check_file_lines.py` 改為專案自有版本以排除它；(c) 照樣拆分。

## 2. 實作步驟

一個套件一個 commit，依序 `rushia_transcribe` → `rushia_memory` → `rushia_rag_eval` → 腳本。

1. 改動前保存基準（見 R1～R3）→ 基準檔寫在 repo 外
2. 逐套件搬移並更新 import、測試的 patch 目標 → `python -m unittest discover -s tests`
3. 同步 `ARCHITECTURE.md`、`docs/flows/`、`README.md` → lint 全套

## 3. 驗收計畫

### 3.1 自動化（離線）

| 項目 | 指令 | 通過標準 | 失敗時 |
|---|---|---|---|
| V1 單元測試 | `python -m unittest discover -s tests` | 151 個、只有 `test_data_memory_audit` 1 error | 修程式，不改斷言 |
| V2 lint 全套 | `bash D:/Rushia_on/scripts/lint.sh Rushia_new` | 0 違規（`sample/` 依上面決定） | 修到通過，不放寬設定 |
| V3 全模組可匯入 | 逐一 `import` 三個套件的所有子模組 | 0 個失敗 | 修 import |
| V4 不寫真實資料 | 測試前後比對 `data/`、`logs/`、`reports/` 的 mtime | 沒有任何差異 | 修測試路徑 |

### 3.2 真實資料（不呼叫 LLM）

| 項目 | 操作 | 通過標準 | 失敗時 |
|---|---|---|---|
| R1 索引不變 | 用 `refresh_memory_index_v2` 把 `data/memory` 建到暫存目錄 | 除 `generated_at` 外與改動前逐欄相同 | 停下回報 |
| R2 CLI 不變 | 各 CLI 的 `--help` 輸出 | 與改動前逐行相同 | 停下回報 |
| R3 清洗不變 | `run_cleaning` 輸出到暫存目錄 | 除時間欄位外與改動前相同 | 停下回報 |

### 3.3 人工（使用者判斷）

| 項目 | 做法 | 通過標準 |
|---|---|---|
| H1 分檔是否順手 | 附上拆分後的檔案與行數表 | 使用者接受或指定調整 |

### 3.4 不在本次範圍

- 不跑 vLLM、LLM、LightRAG、人聲分離的實際推論：本次只搬移程式。

## 4. 風險與假設

- 測試用 `patch` 指到模組內部名稱，搬移後可能 patch 不到而仍然通過；需逐一檢查 patch 目標。
- `vocal_separator.py` 沒有測試，只能靠匯入與 `--help` 驗證。
- 假設沒有 repo 外的程式 import 這些內部模組。

## 5. 實作結果

尚未實作。
