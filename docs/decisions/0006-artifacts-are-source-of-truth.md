# 0006 rushia_memory 產物是唯一事實來源，LightRAG 只是 read model

- 狀態：採用
- 日期：2026-07-09
- 來源：`git show d13bd7d^:docs/2026-07-09_lightrag_neo4j_vector_goal.md`；commit `b7dedfd`。事後追溯（2027-01-01）

## 背景

繼續自研完整 Graph RAG 會持續耗在 graph 儲存、增量更新、entity linking、WebUI、部署等基礎設施上，
這些不是角色記憶系統的差異所在。

## 決定

1. `rushia_memory` 產物是唯一事實來源；LightRAG（與之後的圖／向量後端）只是 read model。
2. 檢索引擎採用 LightRAG，不再以自研 Graph RAG 為主要方向。
3. persona／情感層是獨立 overlay，不寫入事實記憶。

## 後果

- 原定第二階段的 Neo4j 與向量資料庫尚未導入。
- 2026-07-22 起 README 把 LightRAG 路徑標為「建置中，可能替換」；換引擎時第 1、3 點仍然適用。
