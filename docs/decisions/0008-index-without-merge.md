# 0008 記憶索引不合併來源，固定路徑原子覆寫

- 狀態：採用
- 日期：2026-07-20
- 來源：`git show e945897^:docs/2026-07-20_直播記憶索引收斂計畫.md`；commit `112b473`。事後追溯（2027-01-01）

## 背景

舊索引依 merge key 聚合，缺 `memory_level`、`content_type`、`temporal_scope`，另外還有 11 類衍生 artifact。

## 決定

1. 正式索引收斂成 `memory_index.json`、`source_index.json`、`index_manifest.json` 三份。
2. 每個來源 item 獨立存放，不依標題、摘要或 tag 相似度合併；不同時間或矛盾的內容並存。
3. 檢索索引只放 L1～L3；L0 保留在來源 lineage。
4. 生成檔固定路徑原子覆寫，只保留最近一次完整結果，不建歷史版本。

## 後果

- 索引可由 `*.memory.json` 完整重建。
- 被覆寫的索引沒有歷史版本可回復。
