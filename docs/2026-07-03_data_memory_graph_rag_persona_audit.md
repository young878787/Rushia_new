# 2026-07-03 `data_memory` Graph RAG / 人格記憶稽核報告

## 目的

確認 `data_memory/index` 目前作為 Graph RAG 與人格記憶使用前，是否存在會影響 KG 分類品質、記憶升格、檢索穩定性與人工審查安全性的實際問題，並把「已確認問題」與「下一輪修正計劃」分開整理。

本報告是 **report-only current-state audit**。本輪只修改本報告，不修改程式碼與 `data_memory` 產物。

## 稽核範圍

- 產物
  - `data_memory/雜談/*.memory.json`
  - `data_memory/雜談/*.stream_summary.json`
  - `data_memory/index/*.json`
  - `reports/data_memory_audit/audit_full_report.json`
- 對照責任層
  - `rushia_memory/memory_tagger/opencode.py`
  - `rushia_memory/indexing.py`
  - `rushia_memory/review.py`
  - `rushia_memory/validation.py`
  - `rushia_memory/schemas/constants.py`
- 本輪驗證命令
  - `python scripts/validate_translation_memory_outputs.py`
  - `python reports/data_memory_audit/audit_memory_files.py`
  - read-only JSON profile for `data_memory/index/*.json`

## Current-State 結論

目前 `data_memory` 是 **contract gate 通過，但 Graph RAG / persona quality gate 未通過**。

- `python scripts/validate_translation_memory_outputs.py`
  - `{"ok": true, "issue_count": 0}`
- `python reports/data_memory_audit/audit_memory_files.py`
  - `severity={'Medium': 10, 'High': 7}`
  - `json_parse_failures=0`
  - `high_risk_files=1`
  - `total_issues=17`
- 高風險檔案
  - `data_memory/雜談/NG【ホロライブ⧸潤羽るしあ】 (2)_(Vocals).memory.json`

所以這批資料不是 JSON parse failure，也不是整體 pipeline 完全壞掉；真正問題是：

1. validator 沒抓到會讓 KG 靜默掉資料的欄位缺失。
2. KG relation ontology 還太鬆，Graph RAG traversal 不穩。
3. persona memory promotion 仍幾乎停在單來源 episodic memory。
4. review 狀態有被標記，但 review reason 與 human decision lifecycle 還不完整。

## 目前產物規模

`data_memory/index` 最新計數如下：

- `memory_index.memory_index`: 16
- `kg_triples_preview.items`: 27
- `entity_index.entities`: 4
- `event_index.event_index`: 11
- `review_queue.items`: 10
- `conflict_queue.items`: 0
- `human_review_log.items`: 0

`memory_index` 分布：

- category
  - `trait`: 8
  - `special_event`: 4
  - `habit`: 1
  - `relationship`: 1
  - `quote`: 1
  - `uncertain`: 1
- stability
  - `stable`: 8
  - `session_scoped`: 4
  - `event_scoped`: 4
- `graph_ready`
  - `true`: 3
  - `false`: 13
- `needs_review`
  - `true`: 13
  - `false`: 3
- `source_count`
  - 全部 16 筆都是 `source_count=1`

## 已確認已改善或不是主問題的項目

### 1. `memory_index` 已保留主要語義欄位

先前報告寫到全域 `memory_index` 遺失 `summary_zh_tw`、`related_entities`、`tags`。這在目前 artifact **已不成立**。

目前 `rushia_memory/indexing.py:_memory_index(...)` 已保留：

- `summary_zh_tw`
- `summaries_zh_tw`
- `related_entities`
- `tags`
- `atomic_note_ids`
- `related_event_ids`
- `stability_levels`
- `graph_ready`

最新統計也確認：

- `summary_zh_tw` 缺值：0 / 16
- `related_entities` 缺值：0 / 16
- `tags` 缺值：0 / 16
- `atomic_note_ids` 缺值：0 / 16
- `related_event_ids` 缺值：1 / 16

結論：**不應再把「memory_index 丟語義欄位」列為 current failure**。真正問題已轉為「是否足夠升格成 persona layer」。

### 2. entity ID canonicalization 已有基本機制

`rushia_memory/schemas/constants.py` 已定義 `ENTITY_ALIAS_TO_ID`，目前至少涵蓋：

- `uruha_rushia`
- `houshou_marine`
- `usada_pekora`

`rushia_memory/indexing.py` 與 `rushia_memory/memory_tagger/opencode.py` 也會把顯示名映射成 machine ID。最新 `entity_index` 已是：

- `azuki`
- `haz_senpai`
- `houshou_marine`
- `uruha_rushia`

結論：**不是完全沒有 canonicalization**。剩餘問題是 wiki/context 層沒有完整提供 secondary entities 的 canonical profile 與 aliases。

### 3. review gate 已比舊報告更寬

目前 `review_queue.items=10`，全部是 `persona_sensitive_memory`，不是舊報告中的 `review_queue.items=1`。

`rushia_memory/review.py` 目前會針對 relationship、心理/健康、粉絲獨佔、猜測等 persona-sensitive memory 進 review queue。

結論：**review gate 並非完全太窄**。剩餘問題是 review reason 粒度、human decision lifecycle、以及 single-source persona promotion gate 還不夠明確。

## 已確認問題

### P0-1. validator 漏抓 `atomic_note.object` 缺失，導致 KG 靜默掉資料

最新 audit 有 7 個 High，全都集中在：

- `NG【ホロライブ⧸潤羽るしあ】 (2)_(Vocals).memory.json`
- `atomic_note_missing_field`
- index 0 到 index 6 都缺 `object`

影響很直接：

- `rushia_memory/indexing.py:_kg_triples_preview(...)` 會讀 `subject / predicate / object`
- 若 `object_value` 空值，該 atomic note 會被 `continue` 跳過
- 因此 validator 全綠時，KG preview 仍可能少收 triple

責任點：

- `rushia_memory/validation.py:_validate_stream_memory(...)`
  - 目前檢查 `note_id`、`evidence_refs`、`inferred -> needs_review`
  - 但沒有要求 `atomic_notes[*].subject / predicate / object`
- `rushia_memory/memory_tagger/opencode.py`
  - prompt 的 required_schema 有 `object`
  - normalize 階段沒有把缺 `object` 視為整批或單筆 failure
- `rushia_memory/indexing.py:_kg_triples_preview(...)`
  - 缺 `object` 時直接跳過，不會在 index artifact 留 skipped reason

這是本輪最重要的 confirmed blocker。

### P0-2. `needs_review` 語意混雜，造成 audit 中 10 個 Medium

最新 audit 有兩類 Medium：

- `needs_review_no_stage_errors`: 5
- `pair_needs_review_mismatch`: 5

目前每個 `.memory.json` 都有：

- `needs_review=true`
- `review_status=pending`
- `stage_errors=null`

但對應 `.stream_summary.json` 多數是：

- `needs_review=false`
- `review_status=pending`

這不一定代表 pipeline 壞掉，因為 memory 層的 `needs_review` 可能是內容敏感、推論、persona promotion 風險，而不是 stage error。

真正問題是欄位語意不夠分層：

- `needs_review=true` 沒有明確 `review_reasons`
- `stage_errors` 只代表執行失敗，不代表內容需審
- summary 與 memory 的 `needs_review` scope 不同，但 artifact 沒有說明

影響：

- audit 會把內容審查誤看成 stage 異常
- 使用者無法知道是「資料壞掉」還是「內容要人工判斷」
- human review UI / queue 未來很難做可操作決策

### P1-1. KG relation ontology 還太鬆，Graph RAG traversal 不穩

`kg_triples_preview.items=27`，但：

- `subject` 全部是 `uruha_rushia`
- `relation_type`
  - `related_to`: 19
  - `mentions`: 5
  - `emotional_state`: 3
- `predicate_raw`
  - `表達`: 7
  - `提及`: 4
  - `感到`: 3
  - 其餘多數只出現 1 次

目前 `RELATION_PREDICATE_ALIASES` 已能把 `提到 / 提及 / 表示` 映射到 `mentions`，把 `感到` 映射到 `emotional_state`。但仍有大量 predicate 掉到泛用 `related_to`：

- `推測`
- `自我介紹`
- `感謝`
- `演唱`
- `開始`
- `調整`
- `與`
- `稱讚`
- `發生`
- `分享`

影響：

- Graph RAG 很難穩定做 relation filtering
- 同類語義難聚合
- `related_to` 太大包，會降低 retrieval precision
- conflict detection 依 `(subject, predicate)` 分組時，predicate 太泛或太碎都會讓 queue 品質不穩

### P1-2. Graph 仍偏單中心，secondary entity 的 wiki/context 支撐不足

目前 entity / event 狀況：

- `entity_index.entities=4`
- 4 個 entity 的 `aliases` 都是空陣列
- `event_index` 11 筆中：
  - 9 筆 `participant_entity_ids` 長度為 1
  - 2 筆長度為 2
- `memory_index` 有 3 筆 multi-entity memory：
  - `與哈茲學姊的「強陣組」組合`
  - `稱讚あず的獨唱表演`
  - `露西亞提及寶鐘瑪琳的直播`
- `kg_triples_preview` 的 subject 仍全部是 `uruha_rushia`

`wiki_context_pack` 現況：

- `canonical_entities=1`
- `alias_map=5`
- `known_relationships=0`
- `known_traits=18`
- `known_events=28`

也就是說，transcript index 已抽到 secondary entities，但 wiki/context pack 仍只正式建了主角。

影響：

- secondary entity 缺 display name / aliases / role metadata
- Graph RAG 做 entity expansion 時缺背景邊
- `houshou_marine`、`haz_senpai`、`azuki` 這類節點能被引用，但不夠可解釋、不可穩定顯示

### P1-3. persona memory promotion 還沒有跨場累積門檻

`memory_index` 16 筆全部 `source_count=1`，代表目前沒有任何 memory 是跨來源合併而來。

同時：

- `stable`: 8
- `graph_ready=true`: 3
- `needs_review=true`: 13

這表示目前資料更接近：

- 單場 episodic memory
- 單場 observation
- 單場 persona-sensitive candidate

還不能等同於：

- 跨場穩定人格設定
- 長期偏好
- 可直接注入 persona prompt 的高信任記憶

責任點：

- `rushia_memory/memory_tagger/opencode.py:_graph_ready(...)`
  - 只看 `needs_review`、`support_level`、`confidence_score`、`stability_level`
  - 沒有要求 `source_count >= 2`
- `rushia_memory/indexing.py:_memory_index(...)`
  - 有 `source_count`
  - 但 `graph_ready` 在 group 階段就可能由單一 item 決定
- `rushia_memory/review.py`
  - 只對 `stable_profile` 的 single-source profile 做明確 persona promotion review
  - 但目前大量 category 是 `trait`，不會走同一條 single-source gate

影響：

- 單場 trait 可能被標成 stable
- 對人格記憶而言，穩定性容易被高估
- 後續若把 `graph_ready=true` 直接餵 persona prompt，會有 persona drift 風險

### P2-1. review queue 有標記，但缺少可執行決策資訊

目前 `review_queue.items=10`，全部是：

- `review_type=persona_sensitive_memory`
- `priority=high`
- `review_status=pending`
- `needs_human_review=true`

但每筆 reason 都是同一句：

- `persona-sensitive memory should be reviewed before graph/persona promotion`

缺少：

- 觸發 token / rule
- 敏感類型，例如 `health`、`mental_state`、`relationship`、`possessiveness`、`speculation`
- 建議動作，例如 `approve_as_event_scoped`、`downgrade_to_session`、`reject_persona`
- 對應 memory 摘要快照

影響：

- human reviewer 不能快速知道為什麼要審
- 審完也難回寫成穩定 policy
- review queue 可觀測性不足

### P2-2. index artifact 沒有呈現 KG dropped-note / skipped-note 訊息

目前 audit 能抓到 `atomic_note.object` 缺失，但 `kg_triples_preview.json` 本身只呈現成功建出的 27 條 triple。

缺少：

- skipped note count
- skipped reason
- note id / source path
- missing field summary

影響：

- 看 `kg_triples_preview` 會誤以為 KG 完整
- validator 全綠時更容易漏判
- downstream Graph RAG 不知道 graph coverage 有缺口

## 為什麼 validator 會通過，但問題仍成立

`rushia_memory/validation.py` 目前主要驗：

- artifact root shape
- `schema_version`
- `artifact_type`
- stream summary 必填欄位
- bilingual translation status
- memory `note_id`
- memory `evidence_refs`
- memory `atomic_note_ids` 對齊
- `related_event_ids` 對齊
- index artifact 存在
- `entity_index` 至少有 linked ids

但目前沒有驗：

- `atomic_notes[*].subject / predicate / object` 必填
- `kg_triples_preview` 是否覆蓋所有可建圖 atomic notes
- `memory_index.graph_ready=true` 是否符合 persona promotion gate
- `review_queue` 是否附帶可操作 reason
- secondary entities 是否有 aliases / display metadata
- relation vocabulary 是否落在可控 ontology

因此：

**validator 過關 = 基本 artifact contract 可讀**，不等於 **Graph RAG / persona memory 已可安全使用**。

## 修正計劃

### P0. 補 KG 必填欄位 gate，避免靜默掉 triple

優先修改：

- `rushia_memory/validation.py`
- `rushia_memory/memory_tagger/opencode.py`
- `rushia_memory/indexing.py`
- `tests/test_rushia_memory_validation.py`
- `tests/test_rushia_memory_indexing.py`

修正方向：

1. 在 validator 要求 `atomic_notes[*].subject / predicate / object / claim_zh_tw / evidence_refs`。
2. 在 normalize 階段遇到缺 `object` 時：
   - 可修補才 deterministic repair
   - 不可修補就標 stage error 或丟出明確 validation error
3. 在 KG index 產物加入 skipped note summary，至少記錄 count 與 reason。
4. 補 regression test：缺 `object` 的 memory artifact 必須讓 validator fail。

驗證：

```powershell
python scripts/validate_translation_memory_outputs.py
python reports/data_memory_audit/audit_memory_files.py
python -m unittest tests/test_rushia_memory_validation.py
python -m unittest tests/test_rushia_memory_indexing.py
```

完成條件：

- audit 不再出現 `atomic_note_missing_field`
- `high_risk_files=0`
- validator 不再漏掉 KG 必填欄位缺失

### P1. 拆清 `needs_review` 與 `stage_errors` 的語意

優先修改：

- `rushia_memory/memory_tagger/artifacts.py`
- `rushia_memory/memory_tagger/opencode.py`
- `rushia_memory/review.py`
- `reports/data_memory_audit/audit_memory_files.py`

修正方向：

1. 加入 `review_reasons` 或 `review_flags`。
2. 區分：
   - `stage_errors`: pipeline 執行錯誤
   - `content_review_reasons`: 內容需人工審
   - `persona_review_reasons`: 人格升格需審
3. summary 與 memory 的 `needs_review` scope 要明確寫入 artifact。
4. audit 不應把「內容需審但無 stage_errors」一律當 Medium issue；除非缺 review reason。

完成條件：

- `needs_review=true` 的 artifact 都能說明原因
- summary / memory mismatch 能被解釋或消除
- review queue 可直接給 human reviewer 使用

### P2. 收斂 relation ontology

優先修改：

- `rushia_memory/schemas/constants.py`
- `rushia_memory/indexing.py`
- `rushia_memory/memory_tagger/opencode.py`
- `tests/test_rushia_memory_indexing.py`

修正方向：

1. 擴充 `RELATION_PREDICATE_ALIASES`。
2. 保留 `predicate_raw`，但 graph 使用受控 `predicate` / `relation_type`。
3. 建議 relation family：
   - `mentions`
   - `emotional_state`
   - `preference`
   - `relationship`
   - `performance`
   - `health_state`
   - `self_description`
   - `fan_interaction`
   - `speculation`
   - `event_action`
4. 設定 `related_to` 比例門檻，例如超過 30% 就 audit warning。

完成條件：

- `related_to` 不再吃掉大多數 triple
- 同類 predicate 能聚合
- Graph RAG 可以穩定用 relation_type filter

### P3. 補 secondary entity / wiki context 支撐

優先修改：

- `rushia_memory/wiki_context/*`
- `rushia_memory/schemas/constants.py`
- `rushia_memory/indexing.py`

修正方向：

1. 讓 `wiki_context_pack.canonical_entities` 納入常見 secondary entities。
2. 補 `display_name_zh`、`display_name_ja`、`aliases`。
3. 補 `known_relationships`，例如同期、合作、前輩、演唱會同台。
4. `entity_index` 可從 wiki/context 回填 aliases 與 display metadata。

完成條件：

- `houshou_marine`、`haz_senpai`、`azuki` 不只是裸 ID
- `known_relationships` 不再是 0
- Graph RAG entity expansion 可解釋

### P4. 建立 persona promotion gate

優先修改：

- `rushia_memory/indexing.py`
- `rushia_memory/review.py`
- `rushia_memory/memory_tagger/opencode.py`

修正方向：

1. 把 memory 明確分層：
   - `episodic_memory`
   - `session_scoped_memory`
   - `persona_candidate`
   - `persona_memory`
2. `graph_ready=true` 不應只看單筆 LLM 判斷。
3. 對人格層建議要求：
   - `source_count >= 2`，或
   - wiki/context support，或
   - human approved
4. 所有 single-source `trait` / `relationship` / `health` / `mental_state` 應先進 review，不直接升格人格。

完成條件：

- 單來源 stable trait 不會被誤當長期人格
- `graph_ready` 和 `persona_ready` 分開
- persona prompt 只讀 approved / sufficiently supported memory

### P5. 修 code 後再重建現有 artifacts

只修 code 不會回填既有 `data_memory`。

建議順序：

1. 補 validator / normalization / index tests。
2. 重跑或 deterministic repair 既有 `data_memory/雜談/*.memory.json`。
3. 重建 `data_memory/index/*.json`。
4. 重跑：

```powershell
python scripts/validate_translation_memory_outputs.py
python reports/data_memory_audit/audit_memory_files.py
python -m unittest tests/test_rushia_memory_indexing.py
python -m unittest tests/test_rushia_memory_validation.py
```

完成條件：

- `validate_translation_memory_outputs.py` 仍為 `ok=true`
- `audit_memory_files.py` 不再有 High
- `high_risk_files=0`
- `kg_triples_preview` 有 skipped summary 或完整 coverage
- `review_queue` reason 可操作

## 建議新增的品質指標

下一輪 Graph RAG / persona 品質門檻建議加入：

- KG coverage
  - `atomic_notes_with_spo`
  - `kg_triples_count`
  - `skipped_atomic_notes_count`
  - `skipped_reason_counts`
- Relation quality
  - `related_to_ratio`
  - `relation_type_distribution`
  - `unknown_predicate_count`
- Entity quality
  - `secondary_entity_count`
  - `entities_missing_aliases`
  - `known_relationship_count`
- Persona quality
  - `persona_ready_count`
  - `single_source_stable_count`
  - `human_approved_persona_count`
  - `persona_sensitive_pending_count`
- Review quality
  - `review_items_with_reason`
  - `review_items_with_suggested_action`
  - `review_items_without_target_snapshot`

## 最後判定

本輪確認結果：

- **不是整體 artifact 壞掉**
- **不是 `memory_index` 仍在丟主要語義欄位**
- **不是完全沒有 review gate**
- **確定存在 KG 必填欄位漏驗與靜默掉資料問題**
- **確定 relation ontology 與 secondary entity context 還不足以支撐穩定 Graph RAG**
- **確定目前 memory 仍主要是單來源 episodic/persona candidate，不應直接當長期人格記憶主層**

下一輪應先修 P0：`atomic_note.object` gate 與 KG skipped coverage；再修 P1/P2 的 review reason 與 relation ontology。等 code gate 穩定後，再重建既有 artifacts。
