# 2026-07-09 角色記憶知識庫 / LightRAG 導入定案目標書

## 定案結論

本專案後續不再以「完全自研 Graph RAG」作為主要方向。

正式方向定案為：

```text
rushia_memory artifacts 作為 canonical source of truth
  -> LightRAG 作為第一階段 Graph RAG / retrieval engine
  -> Neo4j + vector database 作為第二階段 production read model
  -> persona / 情感層維持獨立 overlay，不參與主記憶事實寫入
```

LightRAG 先用來降低自研 Graph RAG 的索引、檢索、graph traversal、WebUI / API、entity / relation 管理成本。

Neo4j 與向量資料庫後續再導入，目標是提供更穩定的長期圖查詢、可視化、Cypher 查錯、向量召回與 production deployment。

## 問題理解

目前 `rushia_memory` 已經建立出角色記憶 artifacts：

- `memory_index.json`
- `kg_triples_preview.json`
- `graph_memory_publishable.json`
- `persona_memory_candidates.json`
- `persona_memory_publishable.json`
- `review_queue.json`
- `human_review_log.json`
- `wiki_context_pack.json`

但若繼續完整自研 Graph RAG，會持續消耗在以下基礎設施問題：

- graph storage / query engine
- entity / relation incremental update
- relation ontology tuning
- entity linking / alias merge
- hybrid graph + vector retrieval
- WebUI / graph inspection
- API server / deployment
- AI 新增與編輯知識時的版本治理

這些不是角色記憶系統的核心差異化能力，應優先交給成熟框架處理。

本專案真正需要自己掌握的是：

- transcript / wiki / user / inferred 的來源邊界
- evidence refs 與可回指性
- AI 寫入前的 proposal / review gate
- graph publish 與 persona publish 分離
- 記憶是否可被角色查詢、安全回憶、長期維護

## 目標

1. 先引入並安裝 LightRAG，建立最小可查詢 prototype。
2. 保留 `rushia_memory` artifacts 為唯一正式資料來源。
3. 建立 `rushia_memory -> LightRAG` 的 export / adapter，而不是讓 LightRAG 反向覆蓋 artifacts。
4. 驗證 LightRAG 能否改善角色記憶查詢、關係查詢、事件回憶與跨文件召回。
5. 後續導入 Neo4j 與向量資料庫，將成熟 graph / vector backend 變成 production read model。
6. 為 AI 自我新增 / 編輯知識庫預留 proposal-first 架構。

## 非目標

本階段不做：

- 不把 LightRAG 當 canonical source of truth。
- 不讓 AI 直接覆寫 `memory_index.json`。
- 不直接把 `persona_memory_candidates` 發布成人格層。
- 不把 wiki 內容直接覆蓋 transcript 記憶。
- 不先上完整 Neo4j production deployment。
- 不在第一階段重寫整個 `rushia_memory` pipeline。
- 不因導入框架而刪掉既有 validator / audit / review artifacts。

## 架構原則

### 1. Artifacts first

`rushia_memory` 仍是主系統。

LightRAG、Neo4j、向量資料庫都只是 read model / retrieval engine。

```text
data_memory/index/*.json = 正式資料與審核狀態
external RAG engine       = 查詢索引與展示層
```

### 2. Proposal first

未來若讓 AI 新增、修訂、刪除知識，AI 不直接改正式記憶。

AI 只能先寫入：

```text
knowledge_change_proposals.json
```

再由 deterministic validation、conflict check、human review、或高信任 policy gate 決定是否合併。

### 3. Graph != persona

Graph 負責：

- entity
- relation
- event
- evidence traversal
- recall retrieval

Persona 負責：

- 對話風格
- 情感表現
- salience / valence 使用策略
- 角色扮演時的引用方式

Persona 不應反向污染主記憶事實。

### 4. Wiki 是輔助 context

`wiki_context_pack.json` 只作為：

- alias source
- glossary source
- known event hints
- known relationship hints
- transcript 對照來源

Wiki 不直接取代 transcript，不直接成為真實發言記憶。

## 目標架構

```text
data_cleaned/雜談/*.json
  -> data_translated/雜談/*.bilingual.json
  -> data_memory/雜談/*.memory.json
  -> data_memory/index/*.json
       |
       | canonical artifacts
       v
  adapter/export layer
       |
       +-> LightRAG workspace
       |     - document chunks
       |     - entities
       |     - relations
       |     - graph + vector retrieval
       |     - WebUI / API prototype
       |
       +-> Neo4j graph read model
       |     - Entity nodes
       |     - Memory nodes
       |     - Event nodes
       |     - Evidence nodes
       |     - Review / conflict nodes
       |
       +-> Vector database
             - memory embeddings
             - evidence embeddings
             - event summary embeddings
             - hybrid retrieval candidates
```

Runtime retrieval 預計流程：

```text
user query
  -> query classifier
  -> vector recall
  -> graph expansion
  -> evidence rerank
  -> memory answer pack
  -> persona overlay decides expression only
```

## 階段規劃

### Phase 0：目前基線固定

目的：不讓外部框架導入時破壞既有 contract。

交付：

- 保留 `memory_index` 為主記憶 store。
- 保留 `graph_memory_publishable` 為 Graph RAG 發布候選。
- 保留 `persona_memory_candidates` / `persona_memory_publishable` 分離。
- 保留 validator / audit / semantic readiness。

驗證：

```powershell
python scripts/validate_translation_memory_outputs.py
python reports/data_memory_audit/audit_memory_files.py
```

### Phase 1：LightRAG 安裝與最小 PoC

目的：確認成熟 Graph RAG engine 是否能降低自研成本。

交付：

- 建立 LightRAG 本地 workspace。
- 固定 LightRAG 版本與啟動方式。
- 建立最小測試資料集，先匯入 20-50 筆乾淨記憶。
- 測試 WebUI / API 查詢。

資料來源：

- 優先用 `graph_memory_publishable.json`。
- 若該 artifact 仍為空，使用 `memory_index.json` 中低風險、`needs_review=false`、有 evidence 的項目做 PoC。

驗證查詢：

- 查人物關係。
- 查事件回憶。
- 查偏好與自我描述。
- 查某個 entity 相關記憶。
- 查哪些記憶仍待 review。

成功條件：

- 回答能附回 `memory_id` 或 source reference。
- 不會把 persona candidate 當正式事實。
- 不會把 wiki-only context 混成 transcript memory。

### Phase 2：LightRAG adapter

目的：讓 LightRAG 成為可重建的 read model。

交付：

- `scripts/export_memory_to_lightrag.py`
- `reports/lightrag_eval/*.json`
- LightRAG 匯入 manifest
- 查詢評估樣本

Adapter 規則：

- 每筆 memory 必須帶 `canonical_memory_id`。
- 每筆 document 必須帶 source path / evidence refs。
- Entity name 必須先經 `rushia_memory` canonicalization。
- Relation 必須使用已正規化的 `relation_type`，同時保留 raw predicate。
- LightRAG workspace 可以刪除重建，不可成為唯一資料來源。

### Phase 3：AI 自我新增 / 編輯知識 proposal loop

目的：讓 AI 可以協助知識庫成長，但不直接改史。

新增 artifact：

```text
data_memory/index/knowledge_change_proposals.json
```

Proposal 類型：

- `add_claim`
- `update_claim`
- `deprecate_claim`
- `merge_entity`
- `link_entity`
- `resolve_conflict`
- `promote_to_stable_memory`

最小欄位：

```json
{
  "proposal_id": "proposal-...",
  "operation": "add_claim",
  "target_id": null,
  "claim_zh_tw": "...",
  "evidence_refs": [],
  "source_type": "transcript",
  "confidence_score": 0.0,
  "risk_level": "medium",
  "review_required": true,
  "created_by": "ai",
  "run_id": "..."
}
```

合併規則：

- low risk metadata 補強可自動合併。
- stable profile、persona、情感、關係覆寫必須 review。
- delete / deprecate 必須保留舊 claim 與 decision log。
- 任何 proposal 都要可追溯回 evidence。

### Phase 4：Neo4j + vector database

目的：把 prototype 轉成長期可維護的 production read model。

建議技術選型：

- Graph DB：Neo4j
- Vector DB 第一候選：Qdrant
- Vector DB 備選：Milvus、pgvector、Neo4j vector index
- Orchestration / adapter：先自寫薄 adapter，必要時再接 LlamaIndex PropertyGraphIndex

Neo4j 節點規劃：

```text
(:Entity)
(:Memory)
(:Event)
(:Evidence)
(:Source)
(:ReviewItem)
(:Conflict)
(:Proposal)
```

Neo4j 關係規劃：

```text
(:Memory)-[:ABOUT]->(:Entity)
(:Memory)-[:SUPPORTED_BY]->(:Evidence)
(:Memory)-[:RELATED_TO_EVENT]->(:Event)
(:Memory)-[:HAS_REVIEW]->(:ReviewItem)
(:Proposal)-[:TARGETS]->(:Memory)
(:Conflict)-[:INVOLVES]->(:Memory)
(:Entity)-[:ALIASED_AS]->(:Entity)
```

Vector DB collections：

```text
memory_embeddings
evidence_embeddings
event_summary_embeddings
wiki_context_embeddings
```

Vector payload 必須包含：

- `canonical_memory_id`
- `source_path`
- `evidence_refs`
- `review_status`
- `source_type`
- `stability_level`
- `persona_sensitive`

### Phase 5：服務化與查詢 API

目的：讓角色系統可以穩定讀取記憶與回憶。

預計 API：

```text
POST /memory/query
POST /memory/recall
POST /memory/proposals
POST /memory/proposals/{id}/approve
POST /memory/proposals/{id}/reject
GET  /memory/entities/{entity_id}
GET  /memory/events/{event_id}
GET  /memory/review-queue
```

回傳格式要保留：

- answer context
- supporting memories
- evidence refs
- graph path
- review warnings
- persona restrictions

## 框架定位

### LightRAG

定位：第一階段導入的 Graph RAG prototype engine。

用途：

- 快速建立 graph + vector retrieval。
- 使用 WebUI / API 觀察效果。
- 測試 entity / relation query。
- 測試 incremental document insertion。
- 測試 AI 可否協助管理 entities / relations。

限制：

- 不作 canonical source。
- 不直接保存審核決策。
- 不負責 persona gate。
- 不負責 transcript / wiki source boundary。

### Neo4j

定位：第二階段 production graph read model。

用途：

- 長期保存可查詢 graph projection。
- 支援 Cypher 查錯與可視化。
- 管理 entity / relation / event / evidence。
- 支援 graph traversal 和 downstream debug。

限制：

- 不取代 artifacts。
- 不直接接受 AI 未審核寫入。
- 初期不必導入，等 LightRAG PoC 證明 retrieval 需求後再接。

### Vector database

定位：語意召回與 rerank candidate source。

第一候選：Qdrant。

原因：

- 本地 Docker 部署相對輕。
- 適合先做 memory / evidence embedding collection。
- 和 Python adapter 整合成本低。

備選：

- Milvus：資料量大後再考慮。
- pgvector：若後續 PostgreSQL 成為主要 read model，可降低服務數量。
- Neo4j vector index：若想簡化服務數量，可和 graph 放一起，但需要評估 recall 與操作彈性。

### LlamaIndex PropertyGraphIndex

定位：候選 orchestration layer，不是第一階段必需。

用途：

- schema-guided graph extraction。
- 自訂 retriever。
- 串接 graph / vector / rerank pipeline。

導入條件：

- LightRAG adapter 不足以支援自訂查詢流程。
- Neo4j + vector DB 需要更成熟的 retrieval orchestration。
- 自寫 query router 開始變得難維護。

## 決策表

| 問題 | 定案 |
| --- | --- |
| 是否繼續完整自研 Graph RAG | 否，改成引入成熟 engine |
| 第一階段引入什麼 | LightRAG |
| LightRAG 是否為正式資料來源 | 否，只是 read model / retrieval engine |
| 正式資料來源是什麼 | `data_memory/index/*.json` artifacts |
| 後續 graph backend | Neo4j |
| 後續 vector backend | Qdrant 優先，Milvus / pgvector / Neo4j vector 備選 |
| AI 是否可直接改記憶 | 否，只能寫 proposal |
| persona 是否進主 graph | 否，persona overlay 獨立 |
| wiki 是否可覆蓋 transcript | 否，只能輔助與對照 |

## 第一個實作切片

建議下一步只做 Phase 1，不做大搬家。

1. 新增 LightRAG 安裝筆記。
2. 建立最小 workspace。
3. 從 `memory_index.json` 或 `graph_memory_publishable.json` 匯出小樣本。
4. 寫入 LightRAG。
5. 手動測 5 類查詢。
6. 寫出 `reports/lightrag_eval/phase1_report.md`。

不在這個切片做：

- Neo4j schema migration。
- Qdrant production collection。
- AI proposal merge。
- persona runtime。
- 大量資料全量匯入。

## 驗證方式

文件層驗證：

```powershell
git diff --check -- docs/2026-07-09_lightrag_neo4j_vector_goal.md
```

Phase 1 實作後驗證：

```powershell
python scripts/validate_translation_memory_outputs.py
python reports/data_memory_audit/audit_memory_files.py
python scripts/export_memory_to_lightrag.py --dry-run
```

人工驗證：

- 查詢結果是否能回指 memory id。
- 查詢結果是否能回指 evidence。
- LightRAG 是否會混淆 wiki-only 與 transcript-derived 記憶。
- persona candidate 是否沒有被當正式事實。
- review queue 是否仍能阻擋高風險記憶發布。

## 外部方案依據

本文件以 2026-07-09 查閱到的官方資料作為方向依據：

- LightRAG 官方 README：LightRAG 是 knowledge-graph RAG framework，採 KG + vector embeddings 的雙層架構。
- LightRAG core docs：支援 entity / relation 的 create、edit、delete，適合作為第一階段 Graph RAG engine 評估。
- LightRAG API Server docs：提供 WebUI / API、document indexing、KG exploration、RAG query interface。
- Neo4j GraphRAG Python docs：官方 Python package，提供 RAG、Knowledge Graph Builder、Pipeline 與 retriever 相關能力。
- LlamaIndex PropertyGraphIndex docs：可用於 property graph construction / query，並支援 schema-guided extraction 類流程。

## 最終原則

這次導入成熟方案的目的不是放棄既有 `rushia_memory` 設計，而是把低差異化的 Graph RAG 基礎設施交給成熟框架。

本專案真正要保住的是：

```text
可追溯角色記憶
可審核知識變更
可分離 persona overlay
可回指 evidence 的回憶處理
```

因此最終架構不是：

```text
LightRAG 取代 rushia_memory
```

而是：

```text
rushia_memory governs memory truth
LightRAG / Neo4j / vector DB serve memory retrieval
```
