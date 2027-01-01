# 實作守則

現行規則以此為準（[ADR 0001](../decisions/0001-docs-structure.md)）。

## 實作原則

- 修改前先理解相關程式碼、測試、文件、設定與真實資料流，不依檔名或局部片段猜測。
- 只做完成需求所需的最小、安全、可回退修改，遵循既有架構、命名與格式。
- 優先重用既有工具、函式、型別與模式；非必要不新增 dependency、抽象層、設定或預先設計。
- 除非任務明確要求，不改變 public API、資料 schema、既有行為，不順手重構。
- 清掉本次修改造成的 unused 或 dead code；無關問題只簡短指出。

## 資料與記憶

- `*.memory.json` 是唯一事實來源（[0006](../decisions/0006-artifacts-are-source-of-truth.md)）；不得由 LightRAG 或索引反向覆寫。
- 記憶整理用 15 段視窗、每次前進 10 段，正式產物維持 schema v2，不做跨視窗 merge 或矛盾裁決（[0002](../decisions/0002-rolling-window-memory.md)）。
- 送進記憶模型的來源文字不截斷；視窗失敗就整筆不發布（[0003](../decisions/0003-no-source-truncation.md)）。
- 索引不合併不同來源的 item，L0 只留在 lineage，固定路徑原子覆寫（[0008](../decisions/0008-index-without-merge.md)）。
- 翻譯一次只輸出目標段，前後各 2 段僅供消歧（[0004](../decisions/0004-translation-context-window.md)）。
- 資料一律放 `data/` 下（[0007](../decisions/0007-data-directory-layout.md)）。

## Lint

| 檢查 | 設定 | 要點 |
|---|---|---|
| Ruff | `ruff.toml`（繼承 `ruff.base.toml`） | 只開抓 bug 的規則；`sample/` 排除 |
| ast-grep | `sgconfig.yml`、`rules/` | 逾時、佇列上限、不得 sleep 輪詢等 |
| 行數／檔數 | `scripts/check_file_lines.py`、`check_dir_files.py` | 800 行、每資料夾 10 個程式檔 |
| 同步檔 | `scripts/check_lint_sync.py` | 工具箱同步的檔不得手改 |

- 例外要在該行上方寫 `# ast-grep-ignore: <id>` 或行尾 `# noqa: <代碼>`，並註明原因。
- 放寬設定或上限等同改決策，先問使用者。

## 常見修改

- **新增外部呼叫**：一律寫逾時，並說明逾時後重試、降級或放棄（見 `concurrency.md` S4）。
- **套件的再匯出**：寫成 `from .x import name as name`，避免被當成未使用而刪掉。
- **改 ASR 佇列**：`rushia_transcribe/pipeline.py` 在 worker 啟動前就放入全部 chunk，佇列上限不得小於 chunk 數。
- **改 CLI、資料路徑或 schema**：同一個 commit 更新 `README.md`、`ARCHITECTURE.md` 與對應 flows。
