# 2026-07-06 Graph RAG / Persona Memory Current-State Audit

## 問題理解

這次目標不是檢查 `data_memory/index` 有沒有「壞掉」，而是判斷它目前能不能安全地拿來做：

1. Graph RAG 的知識圖譜檢索與關係推理
2. 人格記憶（persona memory）的長期使用

我把分析分成三層：

1. live artifacts：`data_memory/index/*.json`、`data_memory/雜談/*.memory.json`、`data_translated/雜談/*.bilingual.json`
2. 現有驗證：`reports/data_memory_audit/audit_memory_files.py`、`scripts/validate_translation_memory_outputs.py`
3. 真實 owner code：`rushia_memory/indexing.py`、`rushia_memory/review.py`、`rushia_memory/memory_tagger/opencode.py`、`rushia_memory/wiki_context/builder.py`、`rushia_memory/cli.py`

## 驗證基線

- `python reports/data_memory_audit/audit_memory_files.py`
  - 結果：`severity_counts={"Medium": 1}`、`total_issues=1`
  - 問題類型：`related_to_ratio_warning`
- `python scripts/validate_translation_memory_outputs.py`
  - 結果：`{"ok": true, "issue_count": 0}`
- `data_memory/index/*.json`
  - 產生時間：`2026-07-06 15:20:21 +08:00`
- `reports/data_memory_audit/audit_full_report.json`
  - 產生時間：`2026-07-06T15:54:45`

結論先講：目前是「contract 綠燈，但語義品質還不夠拿來直接當人格記憶底座」。

## 當前資料輪廓

### 上游前處理覆蓋

- `data_translated/雜談`：5 個 bilingual files
- segment translation status：
  - `ok=21`
  - `needs_review=4`
- `data_memory/雜談`：5 個 memory files、5 個 stream summary files
- 匯總後：
  - `atomic_notes=31`
  - `event_items=10`
  - `memory_items=17`
  - `selected_segment_total=25`
  - `translated_ok_segment_total=21`

這代表至少有 4 個已選入摘要/記憶候選的 segment，因為 translation 不是 `ok`，不會進入 `memory_tagger` 的下游 prompt。`rushia_memory/memory_tagger/opencode.py` 目前明確只吃 `translation_status == "ok"` 的 segment。

### index 層狀態

- `memory_index=17`
- `kg_triples_preview=31`
- `entity_index=4`
- `event_index=10`
- `review_queue=10`
- `conflict_queue=0`
- `human_review_log=0`

### Persona / Graph readiness 輪廓

- `graph_ready=True`：4 / 17
- `persona_ready=True`：0 / 17
- `needs_review=True`：12 / 17
- `source_count=1`：17 / 17
- `merge_decisions.decision_type=indexed`：17 / 17
- `multi_merged=0`

這不是「已經形成長期人格記憶」，而是「仍在候選池階段」。

## 主要問題

### 1. KG relation ontology 太鬆，`related_to` 吃掉太多語義

目前 `kg_triples_preview`：

- `kg_triples_count=31`
- `related_to_count=10`
- `related_to_ratio=0.3226`
- `unknown_predicate_count=10`

目前被折疊進 `related_to` 的 raw predicates 包含：

- `自評`
- `被稱為`
- `自嘲`
- `探索`
- `身體不適`
- `選擇`
- `感到不安`
- `表達感謝`
- `夢到`
- `決定努力`

這會直接降低 Graph RAG 的可檢索性與可推理性，因為：

1. 查「健康」時，`身體不適` 沒進 `health_state`
2. 查「心理狀態」時，`感到不安` 沒進 `emotional_state`
3. 查「粉絲互動」時，`表達感謝` 沒進 `fan_interaction`
4. 查「夢境/揣測/戲謔」時，`夢到`、`自嘲` 被混成一般關聯

真實 owner：

- `rushia_memory/indexing.py:_kg_triples_preview()`
- `rushia_memory/indexing.py:_relation_type()`
- `rushia_memory/schemas/constants.py:RELATION_PREDICATE_ALIASES`

### 2. 圖譜連結度太低，現在更像文字索引，不像可推理 KG

目前 `kg_triples_preview` 只有：

- `object_entity_id` 已成功對齊：4 / 31
- `object_entity_link_ratio=0.129`
- `entity_index=4`
  - `akai_haato`
  - `azuki`
  - `houshou_marine`
  - `uruha_rushia`

這表示大多數 triple 還是 `subject -> text object`，不是 `subject -> entity` 或更可推理的結構化 node。Graph RAG 若靠這份圖做鄰接擴展，會很快退化成 keyword over text，而不是 relation-aware retrieval。

真實 owner：

- `rushia_memory/indexing.py:_object_entity_id()`
- `rushia_memory/wiki_context/builder.py:_canonical_entities()`
- `rushia_memory/wiki_context/builder.py:_alias_map()`

### 3. `graph_ready` 的門檻對人格記憶仍太寬，事件性內容可能被升成穩定記憶

目前 `graph_ready=True` 的 4 筆包含：

- `與赤井心的「強陣組」組合`
- `演唱會心態轉變`
- `對AZKi表演的讚賞`
- `喜歡恐怖遊戲但會被嚇到`

其中 `演唱會心態轉變` 明確帶有 `related_event_ids`，但仍被標成：

- `stability_levels=["stable"]`
- `graph_ready=true`
- `source_count=1`

這透露出一個重要 contract 風險：

1. `memory_tagger` 若先產出 `stability_level="stable"`
2. `_stability_level()` 會優先吃 explicit stability
3. `_is_graph_ready_candidate()` 只檢查：
   - `needs_review != True`
   - `support_level != inferred`
   - `confidence >= 0.75`
   - `stability == stable`

結果就是：單一直播、帶 event context 的陳述，只要 confidence 高、沒被標 review，就可能進 `graph_ready`。

這對一般 Graph RAG 或許還能容忍，但對「人格記憶」很危險，因為它會把單次情境表述誤當穩定 persona。

真實 owner：

- `rushia_memory/memory_tagger/opencode.py:_stability_level()`
- `rushia_memory/memory_tagger/opencode.py:_graph_ready()`
- `rushia_memory/indexing.py:_is_graph_ready_candidate()`

### 4. Persona promotion 幾乎全卡住，而且還沒有 review 閉環

目前：

- `persona_ready=True`：0 / 17
- `review_queue=10`
- `review_pending=10`
- `human_review_log=0`

review 類型：

- `persona_sensitive_memory`：9
- `granularity_conflict`：1

代表現在系統已經知道很多東西不能直接升格，但還沒有真正把人工判斷寫回閉環。這使得：

1. raw memory artifacts 仍保留大量候選內容
2. downstream 若直接吃 `memory_index.json`，很容易越過 review gate
3. persona memory 還沒有「已核准可發布」的明確讀模型

具體例子：

- `露西亞有逆流性食道炎的病史`
  - category=`stable_profile`
  - review_type=`granularity_conflict`
  - 仍是 `single_source`
- `對粉絲抱有強烈的獨佔慾與情感依賴`
  - category=`trait`
  - review_type=`persona_sensitive_memory`
- `赤井心夢到露西亞被營運責罵`
  - category=`relationship`
  - 實際上是夢境敘事，不應直接進人格長期記憶

真實 owner：

- `rushia_memory/review.py:build_review_queue()`
- `rushia_memory/review.py:_is_persona_sensitive()`
- `rushia_memory/indexing.py:_persona_gate()`

### 5. 目前還沒有真正的「跨來源長期記憶」，只有單來源候選記憶

所有 `memory_index` 項目都是：

- `source_count=1`
- `merge_decisions` 全部是 `indexed`
- `multi_merged=0`

這表示目前全域 index 已經「集中存放」，但還沒有發生足夠的跨場次 merge / corroboration。對 Graph RAG 來說可以先用；對 persona memory 來說仍太早。

如果未來要把它當人格記憶，至少要能區分：

1. transcript single-episode impression
2. repeated cross-stream pattern
3. wiki/curated fact
4. approved persona memory

目前這四層還沒有拆成下游讀模型。

### 6. alias 正規化存在大小寫碰撞風險

`wiki_context_pack.json` 本身是合法 JSON，但 `alias_map` 目前存在 casefold collision：

- `azki`
- `AZKi`

Python 這類大小寫敏感 parser 可以讀；但 PowerShell 這類大小寫不敏感 consumer 會視為 duplicate key。這不只是工具相容性小事，也反映 alias canonicalization 還沒有明確分成：

1. 原始展示 alias
2. casefold lookup alias
3. downstream export alias

真實 owner：

- `rushia_memory/wiki_context/builder.py:_alias_map()`

### 7. `semantic_readiness` 目前偏向「有沒有產出」，不是「品質是否可發布」

`rushia_memory/cli.py:_semantic_readiness()` 目前只檢查：

- dry-run / no outputs
- ready_for_downstream
- retry_recommended
- entity / memory / kg triple count 是否為 0
- persona_ready_memory_count 是否為 0

它沒有把以下品質信號納入 blocker：

- `related_to_ratio`
- `unknown_predicate_count`
- `object_entity_link_ratio`
- `review_queue` 是否仍全 pending
- `human_review_log` 是否為 0
- `casefold collision`

所以未來很容易出現 false green：

- 檔案都有
- counts > 0
- validator 也綠
- 但 graph / persona quality 仍不足以安全發布

## 修正優先級建議

### P0：先補 readiness gate，不要讓 false green 往下游流

建議把以下指標加入 `semantic_readiness` 或新的 publish gate：

- `related_to_ratio <= 0.2`
- `unknown_predicate_count` 門檻
- `object_entity_link_ratio` 最低門檻
- `review_queue.pending_count == 0` 才能發 persona-ready
- `human_review_log` 至少有對應 decision，才能發 approved persona memory

### P1：擴充 relation ontology，先解掉目前 10 個 unknown predicates

優先處理：

- `身體不適` -> `health_state`
- `感到不安` -> `emotional_state`
- `表達感謝` -> `fan_interaction`
- `自評` / `自嘲` -> `self_description`
- `夢到` -> `speculation` 或新類別 `dream_report`
- `決定努力` / `選擇` / `探索` -> `event_action`
- `被稱為` -> `relationship` 或 `role_label`

如果不想立刻做大 schema 擴張，至少先把目前確定可歸類的 predicate 補進 `RELATION_PREDICATE_ALIASES`。

### P1：把 event-scoped 記憶升格為 stable 的條件收緊

建議規則：

1. 有 `related_event_ids` 時，預設先落 `event_scoped`
2. 除非：
   - multi-source corroboration
   - 或 wiki/curated support
   - 或人工核准
3. 否則不能只靠 model 給的 `stability_level="stable"` 就升 `graph_ready`

### P1：不要直接把 `memory_index.json` 當 persona memory 讀模型

建議新增或導出兩層：

- `graph_memory_publishable.json`
  - 至少要通過 ontology / entity-link / review quality gate
- `persona_memory_publishable.json`
  - 只包含人工核准或多來源 corroborated 的 persona memories

### P2：補 review 閉環

目前 `review_queue` 已經有：

- `suggested_actions`
- `target_snapshot`
- `review_flags`

但沒有真正被 `human_review_log` 消化成下游 publish 狀態。

建議：

1. review decision 要能回寫 canonical memory
2. approved / rejected / downgraded 要影響 publishable artifacts
3. downstream retrieval 僅讀 approved 視圖

### P2：補 alias / entity canonicalization 的雙層輸出

建議把 alias 分成：

- display alias：保留原樣
- lookup alias：casefold / normalized，不直接暴露衝突 key

另外，若 Graph RAG 之後要做人物關係推理，只靠目前 4 個 entity 遠遠不夠，應該讓 wiki context 或 transcript entity candidates 提供更可控的擴充入口。

### P3：補前處理 coverage 觀測

目前 `needs_review=4` 的 translation segments 會直接被下游排除。這是合理的保守策略，但應額外輸出：

- `selected_but_not_ok_segment_count`
- `memory_coverage_loss_reasons`
- `quarantine_segments_for_review`

不然之後很難回答「某段重要人格訊號為什麼沒進記憶」。

## 建議結論

目前這批 `data_memory/index`：

- 可以當「Graph RAG / persona memory 的候選資料池」
- 不建議直接當「已發布的人格記憶底座」

最主要不是因為檔案壞掉，而是因為：

1. relation ontology 還不夠穩
2. entity-linked graph 太薄
3. 單來源事件性內容仍可能升成 stable/graph-ready
4. persona review 還沒形成 publish 閉環
5. readiness gate 仍偏向 existence，不是 quality

如果只做最小、最有效的修正，我建議順序是：

1. 先補 readiness / publish gate
2. 再補 relation ontology
3. 再收緊 stable vs event-scoped promotion
4. 最後再做 alias/entity 擴充與 review workflow 落地

## 這份報告的假設與邊界

- 本次結論基於 `2026-07-06` 工作樹 live artifacts，不沿用舊版 audit 結論
- 本次沒有改 code / data，只做 current-state 分析
- `reports/translation_memory_sample_report.json` 是舊的 dry-run 快照，不作為這次現況判斷依據
