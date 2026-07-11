# 2026-07-06 角色查詢記憶資料庫 / Persona Layer 定位 Audit

## 問題理解

這次目標不是檢查 `data_memory/index` 有沒有「壞掉」，而是重新對齊真正產品定位：

1. 主要目標：作為「角色查詢記憶資料庫」
2. 次要目標：在此基礎上，額外設計人格層（persona layer）
3. 架構判斷：人格應不應直接整合進 graph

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

結論先講：目前是「contract 綠燈，但比較適合做角色記憶候選庫，不適合直接把 graph 本體當人格底座」。

## 定位結論

如果你的目標是「角色查詢記憶資料庫」，目前最合理的定位不是：

- `graph = persona`

而是：

- `memory database + graph retrieval + persona overlay`

也就是：

1. 記憶庫主體負責保存可查詢的角色事實、事件、偏好、關係、語句證據
2. graph 負責 entity / relation / event 的檢索與關聯展開
3. persona 不直接等於 graph，而是建立在 graph 與 memory evidence 之上的額外控制層

我不建議把人格直接整合進 graph 本體，原因是：

1. graph 比較適合表達「可引用、可查詢、可驗證」的記憶事實
2. persona 還包含權重、語氣、禁忌、穩定度、情緒邊界、回應策略
3. 這些人格控制訊號本質上不是單純的 node / edge 關係
4. 若一開始把 persona 直接 graph 化，事件性內容、情緒片段、推測句很容易被誤升成角色設定

因此這份報告後面的評估標準，會以「能不能成為角色查詢記憶庫的核心資料層」為主，再評估哪些部分可以安全升格成 persona layer。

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

這不是「已經形成長期人格記憶」，而是「已經有角色記憶候選池，但還沒有成熟的人格層」。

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

### 3. `graph_ready` 的門檻對角色資料庫還可以，但對人格層仍太寬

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

這對一般角色查詢記憶庫或許還能容忍，但對「人格層」很危險，因為它會把單次情境表述誤當穩定 persona。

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
3. persona layer 還沒有「已核准可發布」的明確讀模型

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

### 5. 目前還沒有真正的「跨來源長期角色記憶」，只有單來源候選記憶

所有 `memory_index` 項目都是：

- `source_count=1`
- `merge_decisions` 全部是 `indexed`
- `multi_merged=0`

這表示目前全域 index 已經「集中存放」，但還沒有發生足夠的跨場次 merge / corroboration。對角色查詢資料庫來說可以先用；對 persona layer 來說仍太早。

如果未來要把它升成角色人格層，至少要能區分：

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

### 7. `semantic_readiness` 目前偏向「有沒有產出」，不是「是否已達角色資料庫 / persona layer 的發布品質」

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
- 但角色資料庫 / persona layer quality 仍不足以安全發布

## 架構判斷：人格要不要整合進 Graph

### 建議答案

建議採用：

- `角色查詢記憶資料庫` 作為主體
- `人格層` 作為額外設計

不建議採用：

- `把人格直接整合進 graph 本體`

### 為什麼不建議把人格直接整合進 graph

1. graph 適合放可檢索記憶，不適合直接承擔人格控制
2. 人格不只是 fact，還包含：
   - 長期穩定偏好
   - 回應風格
   - 關係邊界
   - 禁忌與敏感話題
   - 不同證據來源的權重
   - 衝突記憶時的優先級
3. 這些比較像「推理 / 生成 policy」或「publish gate」，不是純資料邊
4. 若直接 graph 化，之後很難分辨：
   - 可被查詢的角色記憶
   - 僅屬於單次直播的情緒片段
   - 已人工核准的人格特徵
   - 不該長期保留的高風險內容

### 比較建議的分層

#### A. 記憶資料庫層

保存：

- atomic notes
- event items
- memory items
- provenance / evidence
- review status

這一層的重點是：

- 可追溯
- 可查詢
- 可重建
- 可人工審核

#### B. Graph 檢索層

保存：

- entities
- event nodes
- typed relations
- graph-ready memories

這一層的重點是：

- relation-aware retrieval
- entity expansion
- event traversal
- query-time grounding

#### C. Persona Layer

保存：

- approved stable traits
- approved speaking tendencies
- approved relationship boundaries
- blocked / downgraded persona candidates
- persona-specific weighting rules

這一層的重點是：

- 只吃核准後資料
- 不直接等於所有 graph 記憶
- 需要比 graph 更嚴格的 promotion gate

### 這樣分層的好處

1. 角色記憶查詢可以先落地，不必等 persona 設計完全成熟
2. graph 可以專心把檢索品質做好，不會混進過多風格控制責任
3. persona layer 可以慢慢迭代，不會污染基礎記憶庫
4. 之後若要做不同人格版本，也可以共用同一套角色記憶資料庫

## 修正優先級建議

### P0：先補 readiness gate，不要讓 false green 往角色資料庫 / persona layer 下游流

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
  - 定位為角色查詢記憶資料庫可發布層
  - 至少要通過 ontology / entity-link / review quality gate
- `persona_memory_publishable.json`
  - 定位為人格層專用可發布層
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

- 可以當「角色查詢記憶資料庫的候選資料池」
- 可以當「Graph 檢索層的前身」
- 不建議直接當「已發布的人格層」

如果目標是你說的「角色查詢記憶資料庫，人格額外設計」，我建議的定位是：

- `記憶庫主體`：用 `data_memory/index` 這條線繼續打磨
- `人格層`：另外做 publish gate 與 approved view
- `graph`：服務查詢與關聯推理，不直接等於 persona

最主要不是因為檔案壞掉，而是因為：

1. relation ontology 還不夠穩
2. entity-linked graph 太薄
3. 單來源事件性內容仍可能升成 stable/graph-ready
4. persona review 還沒形成 publish 閉環
5. readiness gate 仍偏向 existence，不是 quality

如果只做最小、最有效的修正，我建議順序是：

1. 先補 readiness / publish gate
2. 再補 relation ontology
3. 再把角色記憶庫與 persona layer 的讀模型拆開
4. 再收緊 stable vs event-scoped promotion
5. 最後再做 alias/entity 擴充與 review workflow 落地

## 已確認的實作方向

以下方向已確認，可作為下一個 session 的預設：

- `memory_index.json`
  - 維持為主記憶庫
  - 只做 additive 擴充，不破壞既有欄位語意
- `graph_memory_publishable.json`
  - 新增到 `data_memory/index/`
  - 作為 Graph RAG / query engine 的發布視圖
- `persona_memory_candidates.json`
  - 新增到 `data_memory/index/`
  - 作為 persona 候選保留層
  - 保留、不刪除、不直接發布
- `persona_memory_publishable.json`
  - 先預留 contract
  - 第一階段可以先產空集合，或先不真正輸出內容

### 第一階段預設規則

若下一個 session 不另外改規則，預設採用：

1. 所有新 artifact 都先放在 `data_memory/index/`
2. `memory_index.json` 不做破壞性調整
3. `graph_memory_publishable.json` 預設只收：
   - `graph_ready == true`
   - `needs_review == false`
4. `persona_memory_candidates.json` 預設收：
   - `persona_sensitive` 類記憶
   - 或雖不適合直接 persona publish、但值得保留的 `needs_review` 記憶
5. `valence` / `salience` 先保留設計位，不列入這一輪實作強制範圍

## 下一個 Session 建議實作切片

下一輪最適合的實作切片是：

1. 在 `rushia_memory/indexing.py` 補 publish/reserve artifact builder
2. 在 `rushia_memory/validation.py` 補新 artifact 的結構驗證
3. 在 `rushia_memory/cli.py` 或對應輸出層補 summary counts / artifact path
4. 在 `tests/` 補：
   - graph publish view 測試
   - persona reserve view 測試
   - 既有 `memory_index` 相容性測試
5. 做一次 read-only rebuild，確認 `data_memory/index` 能穩定產出新視圖

## 下一個 Session 需要特別注意的事

- 不要把 `persona_memory_candidates` 做成 hard delete filter
  - 這層的目的是保留，不是清掉
- 不要讓 `graph_memory_publishable` 直接等於 `memory_index`
  - 否則拆層會失效
- 不要在第一階段同時引入 `valence`、`salience`、relation ontology 大改
  - 會讓 scope 膨脹
- 不要改舊 artifact path 或舊欄位名稱
  - 先守住 additive contract

## 實作前最後確認點

目前沒有硬 blocker，可以直接開始實作。

若下個 session 要再確認，優先只需要檢查：

1. 新 artifact 名稱是否維持：
   - `graph_memory_publishable.json`
   - `persona_memory_candidates.json`
   - `persona_memory_publishable.json`
2. 第一階段是否仍維持「additive、不刪資料、不改舊欄位語意」
3. 測試與 validator 是否一起更新

若以上三點不變，下一輪可以直接進入實作，不需要再重開一輪架構討論。

## 這份報告的假設與邊界

- 本次結論基於 `2026-07-06` 工作樹 live artifacts，不沿用舊版 audit 結論
- 本次沒有改 code / data，只做 current-state 分析
- `reports/translation_memory_sample_report.json` 是舊的 dry-run 快照，不作為這次現況判斷依據
