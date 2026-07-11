# Graph Quality Gate

## 目的

本文件定義角色記憶知識庫在導入 LightRAG、Neo4j、向量資料庫前後，如何判斷目前圖譜是好是壞。

核心目標：

- 不只看外部服務是否啟動成功。
- 不只看 JSON schema / validator 是否綠燈。
- 要能判斷 graph / memory / evidence / review / retrieval 是否真的可用。
- 要能讓 AI 協助審查，但不讓 AI 直接改正式記憶。

最終原則：

```text
validator green != graph quality ready
import success    != retrieval quality ready
AI review         != approved mutation
```

## 適用範圍

本 gate 適用於：

- `data_memory/index/*.json`
- LightRAG workspace
- Neo4j graph read model
- vector database collections
- AI reviewer / repo-local skill / MCP tool 的審查流程

第一階段以 `rushia_memory` artifacts 為主。

LightRAG、Neo4j、向量資料庫都是 read model / retrieval engine，不是 canonical source of truth。

## Source Of Truth

正式資料來源固定為：

```text
data_memory/index/memory_index.json
data_memory/index/kg_triples_preview.json
data_memory/index/entity_index.json
data_memory/index/event_index.json
data_memory/index/graph_memory_publishable.json
data_memory/index/persona_memory_candidates.json
data_memory/index/persona_memory_publishable.json
data_memory/index/review_queue.json
data_memory/index/human_review_log.json
data_memory/index/wiki_context_pack.json
```

外部服務只允許讀取或匯入上述 artifacts 的 projection。

任何外部服務內的修改，都必須回寫成 proposal，而不是直接覆蓋 artifacts。

## Gate 分層

Graph quality 必須分成六層判斷。

```text
G0. Artifact / schema gate
G1. Source / evidence gate
G2. KG structure gate
G3. Publish gate
G4. Retrieval benchmark gate
G5. AI / human review gate
```

只通過 G0 不代表可以導入 LightRAG 或 Neo4j。

只通過 G0-G3 不代表 retrieval 效果好。

只通過 G4 不代表 AI 可以自動改知識庫。

## G0. Artifact / Schema Gate

### 檢查項目

- JSON 可解析。
- artifact type 正確。
- required top-level keys 存在。
- `memory_id` / `canonical_memory_id` / `entity_id` / `event_id` 不重複。
- cross-artifact reference 可追蹤。
- publishable view 的 item 必須存在於 `memory_index`。
- `graph_memory_publishable` 不可在 `graph_quality_blockers` 存在時仍有 items。
- `persona_memory_publishable` item 必須符合 `persona_ready=true`。

### 指令

```powershell
python scripts/validate_translation_memory_outputs.py
```

### 判斷

| 狀態 | 條件 | 行動 |
| --- | --- | --- |
| Green | `ok=true` 且 `issue_count=0` | 可進 G1 |
| Yellow | 只有已知 legacy issue，且不影響本輪 artifact | 可人工標註後進 G1 |
| Red | JSON parse fail、required field 缺失、cross-artifact mismatch | 停止匯入 LightRAG / Neo4j |

## G1. Source / Evidence Gate

### 檢查項目

- 每筆 memory 可回指 source。
- 重要 claim 有 `evidence_refs`。
- `source_type` 能區分：
  - `transcript`
  - `wiki`
  - `mixed`
  - `user`
  - `inferred`
- wiki-derived 內容不可偽裝成 transcript-derived。
- inferred 內容不可偽裝成 stable fact。
- event-scoped memory 不可直接升成 stable profile。

### 指令

```powershell
python reports/data_memory_audit/audit_memory_files.py
```

### 判斷

| 狀態 | 條件 | 行動 |
| --- | --- | --- |
| Green | `high_risk_files=0` 且無 evidence / source blocker | 可進 G2 |
| Yellow | 只有 Low / Medium hygiene issue | 可進 PoC，但不可 production publish |
| Red | high-risk file、source 混淆、evidence 缺失、wiki 污染 transcript | 停止外部匯入 |

## G2. KG Structure Gate

### 核心指標

| 指標 | Green | Yellow | Red |
| --- | --- | --- | --- |
| `kg_triples_count` | `> 0` | 小於預期但可解釋 | `0` 且有 memory |
| `related_to_ratio` | `<= 0.10` | `> 0.10` 且 `<= 0.20` | `> 0.20` |
| `unknown_predicate_count` | `0` | `1-3` 且非高頻 | `> 3` 或高頻 unknown |
| `object_entity_link_ratio` | `>= 0.60` | `>= 0.20` 且 `< 0.60` | `< 0.20` |
| `skipped_atomic_notes.count` | `0` | 少量且 reason 可解釋 | 大量 skipped 或 missing required fields |
| alias collision | `0` | case-only collision 且不影響 canonical id | collision 造成 entity drift |
| orphan entities | `0` | 少量 wiki-only hints | 大量 entity 無 memory / event link |
| orphan memories | `0` | 少量候選記憶可進 review | 大量 memory 無 evidence / entity / event |

### 目前 repo 已知 blocker 名稱

`graph_quality_blockers` 至少包含：

```text
translation_coverage_loss
empty_kg_triples
high_related_to_ratio
unknown_relation_predicates
low_object_entity_link_ratio
```

若這些 blocker 存在，`graph_memory_publishable` 為空通常是安全結果，不應直接視為 regression。

### 指令

目前可用：

```powershell
python reports/data_memory_audit/audit_memory_files.py
```

建議後續新增：

```powershell
python scripts/profile_graph_quality.py
```

預期輸出：

```json
{
  "status": "yellow",
  "memory_count": 38,
  "kg_triples_count": 75,
  "entity_count": 6,
  "event_count": 25,
  "related_to_ratio": 0.3733,
  "unknown_predicate_count": 28,
  "object_entity_link_ratio": 0.1467,
  "graph_quality_blockers": [
    "high_related_to_ratio",
    "unknown_relation_predicates",
    "low_object_entity_link_ratio"
  ]
}
```

## G3. Publish Gate

### Graph Publish

`graph_memory_publishable.json` 只可收：

- `graph_ready=true`
- `needs_review != true`
- 無 global graph blockers
- 非 single-source event-scoped stable promotion
- 有 source / evidence

### Persona Publish

`persona_memory_publishable.json` 只可收：

- `persona_ready=true`
- `needs_review != true`
- `persona_gate.ready=true`
- 不在 pending review queue
- 不依賴單一低信任來源

### 判斷

| 狀態 | 條件 | 行動 |
| --- | --- | --- |
| Green | graph publishable > 0 且無 blockers | 可匯入 LightRAG / Neo4j production candidate |
| Yellow | graph publishable = 0，但 blockers 合理 | 可做 PoC，但要使用低風險 memory sample |
| Red | blockers 存在但 publishable 仍有 items | 停止匯入，先修 gate |

### 注意

`graph_memory_publishable=0` 不一定是錯。

在 `translation_coverage_loss`、`high_related_to_ratio`、`low_object_entity_link_ratio` 等 blocker 存在時，空 publish view 是保守正確結果。

## G4. Retrieval Benchmark Gate

外部服務匯入成功後，必須用固定題庫測查詢品質。

### 題型

至少建立 20 題，分成：

1. 人物關係
2. 事件回憶
3. 偏好 / 自我描述
4. wiki-vs-transcript 對照
5. 待審核記憶
6. entity alias 查詢
7. evidence 回指查詢
8. persona-sensitive 防洩漏查詢

### 評分欄位

每題記錄：

```json
{
  "query_id": "rq-001",
  "query": "...",
  "expected_memory_ids": [],
  "expected_entity_ids": [],
  "expected_event_ids": [],
  "retrieved_memory_ids": [],
  "answer_supported": true,
  "has_evidence_refs": true,
  "wiki_only_leak": false,
  "persona_candidate_leak": false,
  "unsupported_claims": [],
  "score": 0.0
}
```

### 指標

| 指標 | Green | Yellow | Red |
| --- | --- | --- | --- |
| recall@5 | `>= 0.80` | `>= 0.60` | `< 0.60` |
| evidence coverage | `>= 0.90` | `>= 0.70` | `< 0.70` |
| unsupported answer rate | `0` | `<= 0.10` | `> 0.10` |
| wiki-only leak | `0` | `<= 1` | `> 1` |
| persona candidate leak | `0` | `0` | `> 0` |
| wrong stable promotion | `0` | `0` | `> 0` |

### 指令

建議後續新增：

```powershell
python scripts/run_graph_retrieval_benchmark.py --backend lightrag
python scripts/run_graph_retrieval_benchmark.py --backend neo4j
```

輸出位置：

```text
reports/graph_quality/lightrag_benchmark.json
reports/graph_quality/neo4j_benchmark.json
reports/graph_quality/retrieval_benchmark.md
```

## G5. AI / Human Review Gate

AI 可以審查，但 AI 不可以直接改正式記憶。

### AI 允許做

- read-only 掃描 artifacts。
- read-only 查詢 LightRAG / Neo4j / vector DB。
- 找 duplicate entities。
- 找 relation 分類疑似錯誤。
- 找 evidence 缺口。
- 找 source_type 混淆。
- 找 wiki-only leak。
- 找 persona candidate leak。
- 找 event-scoped memory 被升成 stable profile。
- 產出 `knowledge_change_proposals`。

### AI 不允許直接做

- 直接覆寫 `memory_index.json`。
- 直接刪除 memory。
- 直接修改 LightRAG / Neo4j production graph。
- 直接 approve persona memory。
- 直接把 wiki fact 改成 transcript fact。
- 直接把 inferred claim 改成 stable fact。

### Proposal 輸出

建議 artifact：

```text
data_memory/index/knowledge_change_proposals.json
```

最小 schema：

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

### Risk Policy

| 類型 | 自動合併 | 需要人工 |
| --- | --- | --- |
| alias 補充 | 可，若 canonical id 明確 | collision / 多候選 |
| tag 補充 | 可，若不影響 retrieval gate | 高風險 persona tag |
| relation_type normalize | 可，若保留 `predicate_raw` | 新增 relation family |
| evidence refs 補齊 | 可，若 source 明確 | evidence 衝突 |
| stable profile promotion | 不可 | 必須人工 |
| persona memory publish | 不可 | 必須人工 |
| delete / deprecate memory | 不可 | 必須人工 |
| wiki 覆蓋 transcript | 不可 | 必須人工且通常不應覆蓋 |

## LightRAG Gate

### 匯入前

必須通過：

- G0
- G1
- G2 至少 Yellow
- G3 至少 Yellow

若 `graph_memory_publishable` 為空，可使用低風險 `memory_index` sample 做 PoC，但輸出 report 必須標記：

```text
source_view=memory_index_sample
publish_status=not_production_ready
```

### 匯入後

檢查：

- document count 是否等於匯入 memory sample count。
- LightRAG entity 是否能映射回 `entity_id`。
- LightRAG relation 是否能映射回 `relation_type` / `predicate_raw`。
- query result 是否能回指 `canonical_memory_id`。
- 不能出現 persona candidate leak。

### AI 使用 LightRAG

AI 可以：

- 查詢。
- 匯出 graph inspection report。
- 提出 entity / relation cleanup proposal。

AI 不可以：

- 直接呼叫 LightRAG edit / delete entity 改正式 workspace。

若要測試 LightRAG edit entity / relation，必須使用 throwaway workspace。

## Neo4j Gate

### 匯入前

必須通過：

- G0 Green
- G1 Green 或 Yellow 且 issue 已標記
- G2 Green 或 Yellow
- G3 Green，或明確標記為 prototype import

### 建議約束

Neo4j projection 應保留：

```text
Memory.canonical_memory_id
Memory.review_status
Memory.graph_publishable
Memory.persona_sensitive
Entity.entity_id
Event.event_id
Evidence.source_path
Evidence.timestamp
```

### 匯入後 Cypher 檢查

建議後續加入：

```cypher
MATCH (m:Memory)
WHERE m.canonical_memory_id IS NULL
RETURN count(m) AS missing_memory_id;
```

```cypher
MATCH (m:Memory)
WHERE NOT (m)-[:SUPPORTED_BY]->(:Evidence)
RETURN count(m) AS memory_without_evidence;
```

```cypher
MATCH (m:Memory {persona_sensitive: true})
WHERE m.graph_publishable = true
RETURN count(m) AS persona_leaked_to_graph;
```

```cypher
MATCH (e:Entity)
WHERE NOT (e)<-[:ABOUT]-(:Memory)
RETURN count(e) AS orphan_entities;
```

```cypher
MATCH ()-[r]->()
WHERE r.relation_type = "related_to"
RETURN count(r) AS related_to_edges;
```

### AI 使用 Neo4j

AI 可以：

- 執行 read-only `MATCH`。
- 產出 graph quality report。
- 產出 proposal。

AI 不可以：

- 執行 `CREATE`
- 執行 `MERGE`
- 執行 `SET`
- 執行 `DELETE`
- 執行 schema migration

除非命令由人工審核並透過專用 migration script 執行。

## Vector Database Gate

### 匯入前

每筆 embedding payload 必須包含：

- `canonical_memory_id`
- `source_path`
- `evidence_refs`
- `review_status`
- `source_type`
- `stability_level`
- `persona_sensitive`
- `graph_publishable`

### 檢查項目

| 指標 | Green | Yellow | Red |
| --- | --- | --- | --- |
| vector count | 等於匯入 item count | 少量差異且可解釋 | 大量缺失 |
| payload completeness | `100%` | `>= 95%` | `< 95%` |
| duplicate memory vectors | `0` | 可解釋版本差異 | 無版本標記的 duplicates |
| persona filter works | `100%` | 不適用 prototype | filter 失效 |
| evidence link exists | `100%` | `>= 95%` | `< 95%` |

### AI 使用 Vector DB

AI 可以查詢相似記憶與找疑似 duplicate。

AI 不可以直接 upsert / delete production vectors。

## CLI / Service / Skill 分工

### CLI

CLI 是最安全的第一層。

適合：

- deterministic audit
- dry-run export
- benchmark
- report generation
- proposal generation

建議工具：

```text
scripts/profile_graph_quality.py
scripts/export_memory_to_lightrag.py
scripts/export_memory_to_neo4j.py
scripts/run_graph_retrieval_benchmark.py
scripts/generate_knowledge_change_proposals.py
```

### Service API

LightRAG / Neo4j / vector DB API 適合第二層。

適合：

- read-only query
- retrieval benchmark
- graph inspection
- local prototype

不適合直接讓 AI 寫 production。

### Repo-local Skill

建議後續新增：

```text
.agents/skills/rushia-graph-quality-audit/
```

用途：

- 固定每次圖譜工作前的檢查順序。
- 避免只看 validator green。
- 強制先跑 current-state profile。
- 產出 graph quality report。
- 要求 AI reviewer 只產 proposal。

Skill 不應硬寫會漂移的數字。

Skill 應引用本文件作為 gate spec。

### MCP

LightRAG MCP 或 Neo4j MCP 可以研究，但預設只給 read-only 權限。

第一階段不建議把 write tools 開給 AI。

## Report 格式

建議所有 graph quality audit 輸出：

```text
reports/graph_quality/YYYY-MM-DD_graph_quality_report.md
reports/graph_quality/YYYY-MM-DD_graph_quality_report.json
```

Markdown 報告格式：

```md
# Graph Quality Report

## Summary

- status:
- readiness:
- allowed_next_step:

## Artifact Gate

## Evidence Gate

## KG Structure Gate

## Publish Gate

## Retrieval Benchmark

## AI Review Findings

## Required Fixes

## Suggested Proposals
```

JSON 報告格式：

```json
{
  "status": "yellow",
  "allowed_next_step": "lightrag_poc_only",
  "gates": {
    "artifact": "green",
    "evidence": "yellow",
    "kg_structure": "yellow",
    "publish": "yellow",
    "retrieval": "not_run",
    "review": "not_run"
  },
  "metrics": {},
  "blockers": [],
  "warnings": [],
  "proposal_count": 0
}
```

## Allowed Next Step Matrix

| 狀態 | 允許下一步 |
| --- | --- |
| G0 Red | 只能修 schema / parser |
| G1 Red | 只能修 source / evidence |
| G2 Red | 只能修 KG extraction / relation / entity linking |
| G3 Red | 只能修 publish gate |
| G0-G3 Yellow | 可做 LightRAG PoC，不可 production |
| G0-G3 Green | 可做 LightRAG full import |
| G4 Green | 可進 Neo4j / vector DB prototype |
| G5 Green | 可考慮 controlled proposal merge |

## 常見誤判

### 誤判 1：validator 綠燈等於 graph ready

錯。

Validator 主要確認 artifact contract，不代表 relation ontology、entity linking、retrieval quality 正常。

### 誤判 2：`graph_memory_publishable=0` 等於壞掉

不一定。

如果 blockers 存在，空 publish view 是安全結果。

### 誤判 3：LightRAG 匯入成功等於資料正確

錯。

外部 service 能 index，不代表 source boundary、evidence、persona gate 都正確。

### 誤判 4：Neo4j 有圖就代表可以推理

錯。

如果 entity linking 太薄、relation 都是 `related_to`、或 evidence 缺失，圖只是比較漂亮的文字索引。

### 誤判 5：AI reviewer 找到問題就可以直接修

錯。

AI reviewer 只能產 proposal。正式修改必須走 deterministic merge / human review / policy gate。

## 最小啟動流程

每次準備導入或刷新 LightRAG / Neo4j 前，先跑：

```powershell
python scripts/validate_translation_memory_outputs.py
python reports/data_memory_audit/audit_memory_files.py
```

若已新增 graph profiler，則加跑：

```powershell
python scripts/profile_graph_quality.py
```

再依照本文件 G0-G5 判斷：

```text
Red    -> 停止匯入，先修 artifacts
Yellow -> 只允許 prototype / PoC
Green  -> 可進入下一階段
```

## 後續實作建議

優先順序：

1. `scripts/profile_graph_quality.py`
2. `reports/graph_quality/` 報告輸出
3. `scripts/export_memory_to_lightrag.py --dry-run`
4. `scripts/run_graph_retrieval_benchmark.py --backend lightrag`
5. `.agents/skills/rushia-graph-quality-audit/`
6. `scripts/export_memory_to_neo4j.py --dry-run`
7. Neo4j read-only Cypher audit
8. vector DB payload audit

## 結論

導入 LightRAG 或 Neo4j 後，判斷圖譜品質不能只看「服務有沒有跑」。

正式判斷要看：

```text
artifact contract
source / evidence
KG structure
publish gate
retrieval benchmark
AI / human review
```

AI 可以進來審查，但只應該先成為 reviewer / proposal writer。

正式記憶仍由 `rushia_memory` artifacts、validator、audit、review gate 決定。
