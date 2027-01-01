# 測試

現行規則以此為準（[ADR 0001](../decisions/0001-docs-structure.md)）。

## 框架

標準庫 `unittest`。`.venv` 沒有安裝 pytest，不要用 pytest（舊 README 亦寫明禁止，commit `ff7a74b`，未記錄原因）。
`sample/` 底下的 pytest 檔是其他專案的參考程式，不在本專案測試範圍。

## 分層節奏

| 層級 | 何時 | 指令 |
|---|---|---|
| L0 | 改單一模組 | `python -m unittest tests.memory.test_rushia_memory_cli`（換成對應檔案） |
| L1 | 改一個套件 | `python -m unittest discover -s tests/memory -t tests`（或 `rag_eval`、`transcribe`、`tooling`） |
| L2 | 交付前 | `python -m unittest discover -s tests`，加 lint 全套 |

指令都用 `.venv/Scripts/python.exe` 在 repo 根目錄執行。CI 目前**只跑 lint，不跑單元測試**。

## 基線（2027-01-01）

151 個測試、150 通過、1 error。已知失敗：`tooling/test_data_memory_audit.py` 匯入的 `reports.data_memory_audit`
從未進版控，改動前就無法匯入。

## 規則

- **測試不得碰真實資料**：呼叫 `run_translation_memory_sample` 時，所有路徑參數（含 `resume_state_path`）都指向暫存目錄；
  呼叫 `rushia_memory.cli.main()` 時要替換掉 pipeline。漏掉一個就會覆寫 `data/memory/index/`。
- 不呼叫真實 LLM 或外部服務；用假 client。
- 修 bug 先寫能重現的測試；不得弱化或跳過有效測試。

## 真實環境實測

需要 vLLM、LLM 金鑰或 LightRAG 的流程不在自動測試內。先用 `--dry-run` 或 `--limit-files 1`，會產生費用的呼叫先估次數。
