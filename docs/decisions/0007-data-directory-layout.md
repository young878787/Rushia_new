# 0007 資料統一放在 data/ 下

- 狀態：採用
- 日期：2026-07-19
- 來源：`git show e945897^:docs/2026-07-19_data_layout_migration_plan.md`；commit `02d912f`。事後追溯（2027-01-01）

## 背景

資料散在 repo 根目錄的多個資料夾（`data_cleaned/`、`data_translated/`、`data_memory/`、`wav/` 等），
凍結題庫又和記憶索引混在一起。

## 決定

1. 收到 `data/{raw,cleaned,translated,memory,audio,rag_eval}`。
2. 凍結題庫移出記憶目錄，維持唯讀邊界。
3. 不改 CLI 名稱、import 路徑與資料 schema；`rushia_rag_eval` 是套件，留在根目錄。

## 後果

- 歷史 `logs/`、`reports/` 保留舊路徑，不改寫。
