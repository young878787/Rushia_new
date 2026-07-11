# OpenCode 翻譯與露西亞記憶標記計劃

## 問題理解

下一階段目標是把 `data_cleaned` 中已清洗的日文轉錄，透過 OpenCode AI 做成可審核、可擴充、可轉知識圖譜的資料層：

- 逐段繁體中文翻譯，保留日文原文
- 雙語對照輸出到 `data_translated/`
- 只先整理「潤羽露西亞」相關內容與特別事蹟
- 建立角色查詢記憶資料庫
- 建立每場直播過程摘要、事件記憶與可追溯記憶項
- 人格層先拆成預留規劃，不作主輸出、不刪除候選資料
- 後續可轉成 knowledge graph 的 entity / event / relation / evidence 結構

本輪決策：`知識抽取` 和 `記憶整理` 可以合併成同一個「統一記憶處理與標記」階段，但 schema 內仍要保留最小 evidence/fact 層。這樣可以減少 pipeline 複雜度，同時保住之後做知識圖譜需要的可追溯來源。

## 2026-07-06 方向更新

目前方向正式修正為：

- 主體：`角色查詢記憶資料庫`
- 輔助：`Graph RAG 檢索層`
- 預留：`Persona Layer`

也就是：

1. 主記憶庫先只負責保存「可查詢、可引用、可回指證據」的角色記憶
2. graph 負責 entity / relation / event 的檢索與關聯展開
3. persona 不直接併進 graph 本體，而是額外拆成後續 publish layer

本輪規劃要求：

- 先把 `persona_memory` 從主記憶庫設計上拆開
- 但 persona 候選資料先保留，不刪除、不覆蓋
- `memory_index` / `graph_memory_publishable` 先作為角色記憶庫主輸出
- persona 相關內容先以 `needs_review`、`persona_sensitive`、`persona_gate` 類訊號保留
- 後續若要發佈人格層，再從保留的候選資料另行導出 `persona_memory_publishable`

### 已確認實作預設

這一輪已確認可直接照以下預設實作：

- 新 artifact 位置：
  - 一律先放在 `data_memory/index/`
- `memory_index.json` 策略：
  - 採 additive 擴充
  - 不破壞既有欄位語意
  - 不把舊欄位重新命名成新 contract
- `graph_memory_publishable.json` gate：
  - 第一版先採保守規則
  - 預設只收 `graph_ready=true` 且 `needs_review=false` 的記憶
- `persona_memory_candidates.json` 收錄規則：
  - 至少收 `persona_sensitive` 項
  - 並可一併保留 `persona_ready=false` 但仍具角色查詢價值的候選資料
- `persona_memory_publishable.json`：
  - 先預留 contract
  - 第一版可先不產出，或產出空集合 artifact
- `valence` / `salience`：
  - 先保留設計方向
  - 這一輪不強制落 code，不阻塞主記憶庫與 graph publish view 實作

這個方向的核心原則是：

- `graph != persona`
- `memory database + graph retrieval + persona overlay`

也因此，後續的完整性檢查不能只看「有沒有 graph」，還要看主記憶庫是否完整、可追溯、可查詢，且 persona 是否已經被安全拆層。

## 影響範圍

這一階段仍建議做成 `data_cleaned` 後面的 post-process，不改 ASR / VAD / punctuation 主流程：

```text
data_cleaned/雜談/*.json
  -> data_translated/雜談/*.bilingual.json
  -> data_memory/雜談/*.memory.json
  -> data_memory/index/*.json
```

保守邊界：

- 不覆蓋 `data_cleaned/雜談/*.json`
- 不修改 `rushia_transcribe/punctuation/opencode.py`
- 不把翻譯 prompt 塞進 ASR 或標點流程
- 不直接寫入長期 agent memory 或 vector DB
- 第一版只輸出 JSON artifact，等 schema 穩定後再接知識圖譜或搜尋索引

## 現況觀察

### data_cleaned/雜談

目前抽樣與統計：

- JSON 檔：59 個
- segment：4572 段
- `text` 總字數：約 2,427,711 字
- 平均每段：約 531 字

可用於下游排程的欄位：

- `segments[].text`
  - 建議視為主要清洗後日文文本
  - 用於翻譯、摘要與記憶標記
- `segments[].raw_text`
  - 建議保留為原始/較少規範化的對照文本
  - 用於人工審核、差異比對、模型對照
- `segments[].timestamp`
  - 用於 evidence refs 與直播過程摘要
- `segments[].cleaning`
  - 用於跳過低價值或風險段

第一版建議只處理：

- `cleaning.skip_for_downstream != true`
- `cleaning.translation_priority in ["high", "normal"]`
- `text` 非空
- `punctuation_failed != true` 優先

`low`、`skip`、`outlier` 段先不送 AI，只統計到 report。若後續發現有漏掉重要事蹟，再做人工指定補跑。

### rushia_wiki

目前已有：

- `rushia_wiki/rushia_ja_zh_vocab.json`
  - 適合做翻譯 glossary、ASR 誤辨提醒、專有名詞固定譯名
- `rushia_wiki/rushia_wiki_zh.json`
  - 適合做人物背景、已知事件、角色設定、關係與專有名詞 context

注意：wiki 只能當輔助 context，不應直接覆蓋直播原文。直播資料抽出的記憶必須標記來源是 transcript 還是 wiki，避免把百科背景和直播實際發言混在一起。

## 核心決策

### 1. 知識抽取與記憶整理合併

可以合併，但不要變成單純 summary。

建議名稱：

- `memory_tagger`
- `memory_marking`
- `memory_enrichment`

它一次負責：

- 判斷段落是否與潤羽露西亞相關
- 標記內容類型
- 抽出可保存的 memory item
- 標記是否適合未來轉 knowledge graph
- 保留 evidence refs
- 合併同場直播中的重複資訊

但輸出仍要保留兩種粒度：

- `atomic_notes`
  - 接近 fact/evidence 的最小記憶片段
  - 後續可轉 graph node / edge
- `memory_items`
  - 合併後可讀、可查詢的記憶
  - 給 agent 或人工閱讀使用

這樣表面上是一個階段，資料結構上仍保留可追溯性。

### 2. 翻譯輸出採雙語對照

翻譯輸出只做翻譯與對齊，不做人物記憶整理。

每個 segment 應保留：

- `ja_text`
  - 來自原 JSON 的 `text`
- `ja_raw_text`
  - 來自原 JSON 的 `raw_text`
- `zh_tw_text`
  - 繁中翻譯
- `timestamp`
- `segment_index`
- `source_cleaning`

保留 `text` 和 `raw_text` 很重要，因為：

- `text` 是較適合下游使用的清洗後版本
- `raw_text` 可協助人工查 ASR / 正規化是否改動語氣或專有名詞
- 記憶標記時可讓模型對照兩者，但最終 evidence 要能回指原 segment

### 3. 第一版只整理露西亞與特別事蹟

記憶主體先固定：

- `primary_entity`: `uruha_rushia`
- `display_name_zh`: `潤羽露西亞`
- `display_name_ja`: `潤羽るしあ`

其他人物先作為關聯 entity，不做完整人物檔。

第一版收錄範圍：

- 穩定人物設定
- 喜好、討厭、習慣
- 說話風格、口癖、直播風格
- 重要直播事件
- 每場直播過程摘要
- 與其他人物有明確互動的事件
- 可作為知識圖譜節點或關係的內容

第一版不收錄：

- 純粉絲名單感謝
- 無上下文的短句
- ASR 明顯異常段
- 無法回指來源的模型推論
- 與露西亞無關的泛用聊天內容

### 4. 模型推論可用，但要分級

可以讓模型利用上下文摘要與 wiki context 做推理整理，但不能把推論和原文事實混在一起。

建議分成三層：

- `explicit`
  - 原文直接說出
  - 可直接成為高信心記憶
- `contextual`
  - 需要前後文才能理解
  - 可保存，但要標記上下文來源
- `inferred`
  - 模型整理或歸納出的推論
  - 可保存為低信心或待審核，不可當作硬事實

模型可以使用 thinking / reasoning 來對照原文、翻譯、wiki 與上下文摘要，但輸出檔不應保存完整 chain-of-thought。建議只保存：

- `reasoning_mode`: `disabled | enabled`
- `rationale_summary`: 短理由，例如「由 segment 3-5 連續談到配信時間與邀請觀眾，因此標為 habit」
- `confidence_score`
- `confidence_label`
- `needs_review`

不要保存模型完整思考過程，避免污染資料、增加噪音，也避免後續把不穩定推理當成來源。

## 專業邊界

正式採用 `B：獨立子專案管理`。

建議形態：

```text
rushia_memory/
  __init__.py
  __main__.py
  translation/
  memory_tagger/
  wiki_context/
  schemas/
  io.py
  cli.py

translation_memory_pipeline.py
```

理由：

- `rushia_transcribe` 專注在音訊到清洗後日文轉錄
- `rushia_memory` 專注在雙語翻譯、wiki context、記憶標記、全域合併、KG-ready artifact
- 後續接 graph、RAG、agent memory 時責任不會混亂
- deterministic data workflow 和 LLM enrichment workflow 可放在同一邊界內管理

這不是拆到另一個 repository，而是在目前 repo 內清楚分層：

```text
rushia_transcribe = 音訊到清洗後日文轉錄
rushia_memory     = 雙語翻譯、wiki context、記憶標記、KG-ready artifact
```

`rushia_transcribe/translation/README.md` 可以保留為歷史規劃或改成指向 `rushia_memory`，但新實作不再往 `rushia_transcribe` 裡擴充翻譯/記憶責任。

## 專案骨架

例如：

```text
rushia_memory/
  __init__.py
  __main__.py
  translation/
  memory_tagger/
  wiki_context/
  schemas/
  io.py
  cli.py

translation_memory_pipeline.py
```

## Workflow 與責任收斂

### 先收斂一個核心原則

不是每個 stage 都需要 agent。

這條流程比較適合拆成：

- deterministic steps
  - 掃描輸入
  - 建 manifest
  - 建 wiki context pack
  - 全域合併
  - 矛盾偵測
  - 輸出索引
- LLM stages
  - 雙語翻譯
  - 直播上下文摘要
  - 統一記憶標記
  - 必要時的矛盾審查輔助

原因是：

- 輸入掃描與 skip/filter 是規則型工作，不需要 agent decision
- wiki 載入與 context pack 組裝是 deterministic preprocessing，不需要 agent
- 全域合併與 conflict detection 需要穩定、可重跑、可比較的結果，應以規則引擎為主
- 真正適合用模型的地方，是翻譯、上下文整理、記憶歸納與少量高難度衝突判讀

### Stage 1：輸入 manifest builder

這裡不建議做成 agent，建議做普通 pipeline step 或 CLI。

責任：

- 掃描 `data_cleaned/雜談`
- 套用 skip/filter 規則
- 建立待處理 manifest
- 產生 dry-run report

輸入：

- `data_cleaned/雜談/*.json`

輸出：

- `reports/translation_memory_plan/input_manifest.json`

原因：

- 規則已明確
- 不需要自然語言判斷
- 若做成 agent，反而增加不可重現性

### Stage 2：wiki context builder

這裡也不建議做成 agent，應做成 repo-local tool / module。

責任：

- 讀取 `rushia_ja_zh_vocab.json`
- 讀取 `rushia_wiki_zh.json`
- 萃取輕量 context pack
- 建立 lookup 索引與 canonical mapping
- 避免每次 prompt 塞完整 wiki

context pack 建議分成：

- `glossary`
- `canonical_entities`
- `known_events`
- `known_traits`
- `known_relationships`
- `alias_map`
- `asr_corrections`

輸出：

- `data_memory/index/wiki_context_pack.json`

### Stage 3：雙語翻譯 stage

這裡是第一個真正需要 LLM 的 stage。

責任：

- 將每個有效 segment 翻成繁中
- 保留 `ja_text` / `ja_raw_text`
- 固定專有名詞譯法
- 回傳可 parse JSON

輸出：

- `data_translated/雜談/{stem}.bilingual.json`

### Stage 4：直播摘要 stage

這裡適合用 LLM，但責任要很窄。

責任：

- 對每場直播建立短上下文摘要
- 幫助 memory tagger 理解前後文
- 抽出候選事件與主題段落
- 不取代逐段 evidence

輸出：

- `data_memory/雜談/{stem}.stream_summary.json`

摘要應包含：

- 直播主題
- 主要段落
- 重要事件候選
- 明顯與露西亞設定/喜好/互動相關的區段
- 低信心或疑似 ASR 問題區段

### Stage 5：統一記憶標記 stage

這是主 LLM stage。

責任：

- 使用雙語 segment + stream summary + wiki context
- 一次產生 `atomic_notes`、`event_items` 和 `memory_items`
- 標記未來 KG 所需的 entity、event、relation
- 區分 `explicit` / `contextual` / `inferred`

輸出：

- `data_memory/雜談/{stem}.memory.json`

注意：

- `stream_summary` 是獨立 artifact，不是 `memory_items` 的子型別
- `memory_items` 是可跨場累積與合併的記憶
- 同一場直播可以切出多個 `event_items`

### Stage 6：全域合併 engine

這裡建議以 deterministic merge engine 為主，不要先叫 agent 自由判斷。

責任：

- 跨直播合併同義記憶
- 建 canonical memory key
- 聚合來源、時間、support level、confidence
- 建立全域索引

輸出：

- `data_memory/index/entity_index.json`
- `data_memory/index/event_index.json`
- `data_memory/index/memory_index.json`
- `data_memory/index/kg_triples_preview.json`

### Stage 7：矛盾審查與 review queue

這一層要明確設計，不能只寫 `標記 conflict` 就算完成。

建議輸出：

- `data_memory/index/conflict_queue.json`
- `data_memory/index/merge_decisions.json`
- `data_memory/index/review_queue.json`

建議 conflict 類型：

- `alias_conflict`
  - 同一實體出現不同 canonical mapping
- `role_conflict`
  - 人物設定或身份描述互相衝突
- `preference_conflict`
  - 喜好/討厭內容互相矛盾
- `temporal_conflict`
  - 時序或事件先後不合理
- `relationship_conflict`
  - 關係描述互相衝突
- `wiki_transcript_conflict`
  - wiki 與直播原文描述不一致
- `support_conflict`
  - `inferred` 結論與 `explicit` 原文衝突
- `granularity_conflict`
  - 單次事件被誤提升為穩定設定

建議 review trigger：

- 同一 `subject + predicate` 對應多個不同 `object`
- `stable_profile` 類別在不同直播中互相衝突
- `explicit` 與 `inferred` 對同一命題衝突
- wiki 內容與 transcript 直接衝突
- 同一事件被多次抽出但時間、角色或結果不一致

建議 resolution policy：

- `explicit transcript` 優先於 `contextual transcript`
- `contextual transcript` 優先於 `inferred`
- `transcript` 優先於 `wiki`
- 單次事件不得自動覆蓋穩定人物設定
- 自動無法安全決定時，永遠保留對照並進 `review_queue`

### Stage 8：人工 review stage

`review_queue` 固定由人工裁決，不讓 second-pass LLM 自動定案。

責任：

- 審核 `conflict_queue`
- 選擇 `keep_both`、`resolve_to_a`、`resolve_to_b`、`supersede`
- 記錄人工介入原因
- 保留 wiki 與 transcript 的對照內容

建議輸出：

- `data_memory/index/human_review_log.json`
- `data_memory/index/merge_decisions.json`
- `reports/review_highlights.md`
- `reports/review_highlights.json`

這樣的好處是：

- 爭議資訊不會被模型偷偷蓋掉
- 後續能追查誰在什麼時候做了哪個決定
- 對知識圖譜與長期維護都比較安全

review log 顯示重點建議：

- 先顯示高風險 conflict
- 再顯示本輪新增人工裁決
- 再顯示 wiki vs transcript 對照
- 再顯示被 `supersede` 的記憶項

`review_highlights.md` 建議可視化重點：

- `conflict_type`
- `subject`
- `predicate`
- 雙方 claim 摘要
- 來源類型
- 人工決策
- 決策理由
- reviewed_at

也就是：

- `human_review_log.json` 當完整審計紀錄
- `review_highlights.md` / `review_highlights.json` 當人工閱讀入口

## wiki context：做成 tool 還是 skill

### runtime 層

對這條資料流程來說，wiki context 應先做成 tool / module，不應先做成 skill。

建議形態：

```text
rushia_memory/wiki_context/
  builder.py
  loader.py
  lookup.py
  context_pack.py
```

用途：

- 建立 `wiki_context_pack.json`
- 做 alias lookup
- 提供 glossary hits
- 提供 known event / trait / relationship lookup

原因：

- 這是執行期資料處理需求
- 需要 deterministic output
- 需要被 translation / memory tagger / merge engine 共用


## 整體工作流建議

建議整體順序如下：

1. `manifest builder`
   - 決定哪些 segment 進下游
2. `wiki context builder`
   - 產生固定 context pack
3. `translation stage`
   - 產出 bilingual JSON
4. `stream context summary stage`
   - 產出單場直播摘要
5. `unified memory tagger`
   - 產出單場 memory JSON
6. `global merge engine`
   - 跨檔整合 memory
7. `conflict detector`
   - 產出 review queue
8. `human review`
   - 人工裁決高風險衝突並記錄決策
9. `publish indices / kg preview`
   - 產出全域 artifact

這樣的好處是：

- 可重跑
- 容易 cache
- 每層責任單純
- 哪一層品質有問題比較容易定位
- 後續接 knowledge graph 比較自然

## 建議輸出 schema

### schema 設計原則

第一版 schema 建議遵守：

- 同一類欄位的型別要固定
  - 不要同時出現 `confidence: 0.94` 和 `confidence: "high"` 這種混用
- ID 要可重算、可重跑、可追溯
  - `note_id`、`memory_id`、`event_id` 不能只靠模型自由生成
- 每個 artifact 都要能回指來源版本
  - 至少保留 `schema_version`、`prompt_version`、`context_pack_version`、`input_fingerprint`
- 每個 merge 結果都要有 provenance
  - 不能只留最終答案，還要保留 `merge_decisions`
- schema 要先偏寬鬆可擴充，但 enum 要明確
  - 尤其是 `source_type`、`support_level`、`stability`、`needs_review`

### 1. 雙語對照

```json
{
  "schema_version": 1,
  "artifact_type": "bilingual_transcript",
  "source_path": "data_cleaned/雜談/example.json",
  "input_fingerprint": "sha256:...",
  "generated_at": "2026-06-24T00:00:00+08:00",
  "provider": "opencode",
  "model": "deepseek-v4-flash",
  "prompt_version": "translation-v1",
  "context_pack_version": "wiki-pack-v1",
  "segments": [
    {
      "segment_index": 0,
      "segment_uid": "example-s0000",
      "timestamp": {
        "start": "00:00:13.218",
        "end": "00:02:12.318"
      },
      "ja_text": "清洗後日文 text",
      "ja_raw_text": "原 raw_text",
      "zh_tw_text": "繁體中文翻譯",
      "translation_status": "ok",
      "source_cleaning": {
        "status": "normalized",
        "translation_priority": "normal",
        "skip_for_downstream": false
      },
      "glossary_hits": [
        {
          "ja": "ネクロマンサー",
          "zh": "死靈法師"
        }
      ]
    }
  ]
}
```

### 2. 單場直播記憶

```json
{
  "schema_version": 1,
  "artifact_type": "stream_summary",
  "source_path": "data_cleaned/雜談/example.json",
  "bilingual_path": "data_translated/雜談/example.bilingual.json",
  "input_fingerprint": "sha256:...",
  "primary_entity": "uruha_rushia",
  "generated_at": "2026-06-24T00:00:00+08:00",
  "provider": "opencode",
  "model": "deepseek-v4-flash",
  "prompt_version": "stream-summary-v1",
  "context_pack_version": "wiki-pack-v1",
  "summary_id": "example-summary",
  "title": "自我介紹",
  "summary_zh_tw": "本場主要是露西亞介紹自己的身份、喜好與平常配信時間。",
  "key_topics": ["自我介紹", "喜好", "配信時間"],
  "event_candidate_ids": ["example-e0001", "example-e0002"],
  "needs_review": false
}
```

### 3. 單場直播記憶

```json
{
  "schema_version": 1,
  "artifact_type": "stream_memory",
  "source_path": "data_cleaned/雜談/example.json",
  "bilingual_path": "data_translated/雜談/example.bilingual.json",
  "stream_summary_path": "data_memory/雜談/example.stream_summary.json",
  "input_fingerprint": "sha256:...",
  "primary_entity": "uruha_rushia",
  "generated_at": "2026-06-24T00:00:00+08:00",
  "provider": "opencode",
  "model": "deepseek-v4-flash",
  "prompt_version": "memory-tagger-v1",
  "context_pack_version": "wiki-pack-v1",
  "reasoning_mode": "enabled",
  "provenance_refs": [
    {
      "source_type": "transcript",
      "path": "data_cleaned/雜談/example.json"
    },
    {
      "source_type": "wiki",
      "path": "rushia_wiki/rushia_wiki_zh.json",
      "context_pack_version": "wiki-pack-v1"
    }
  ],
  "atomic_notes": [
    {
      "note_id": "example-n0001",
      "type": "profile",
      "subject": "uruha_rushia",
      "predicate": "has_role",
      "object": "necromancer_princess",
      "claim_zh_tw": "露西亞自稱是死靈法師公主。",
      "claim_ja": "こちらは完全体ネクロマンサープリンセスるしあです。",
      "support_level": "explicit",
      "confidence_score": 0.94,
      "evidence_refs": [
        {
          "segment_index": 0,
          "timestamp_start": "00:00:13.218",
          "timestamp_end": "00:02:12.318",
          "field": "text"
        }
      ],
      "kg_hint": {
        "node_type": "character_profile",
        "edge_type": "has_role"
      },
      "needs_review": false
    }
  ],
  "event_items": [
    {
      "event_id": "example-e0001",
      "event_type": "stream_topic",
      "title": "自我介紹與設定說明",
      "summary_zh_tw": "露西亞集中介紹自己的角色設定與興趣。",
      "support_level": "contextual",
      "confidence_score": 0.89,
      "confidence_label": "high",
      "participant_entity_ids": ["uruha_rushia"],
      "related_entities": [],
      "related_note_ids": ["example-n0001"],
      "start_segment_index": 0,
      "end_segment_index": 0,
      "needs_review": false
    },
    {
      "event_id": "example-e0002",
      "event_type": "schedule_mention",
      "title": "提到平常配信時間",
      "summary_zh_tw": "露西亞提到平常大多在傍晚到晚間配信。",
      "support_level": "explicit",
      "confidence_score": 0.93,
      "confidence_label": "high",
      "participant_entity_ids": ["uruha_rushia"],
      "related_entities": ["fandead_audience"],
      "related_note_ids": [],
      "start_segment_index": 0,
      "end_segment_index": 0,
      "needs_review": false
    }
  ],
  "memory_items": [
    {
      "memory_id": "rushia-profile-necromancer-princess",
      "category": "stable_profile",
      "title": "死靈法師公主設定",
      "summary_zh_tw": "露西亞在自我介紹中以死靈法師公主的形象介紹自己。",
      "stability": "stable",
      "source_type": "transcript",
      "support_level": "explicit",
      "confidence_score": 0.94,
      "confidence_label": "high",
      "atomic_note_ids": ["example-n0001"],
      "related_entities": [],
      "related_event_ids": ["example-e0001"],
      "tags": ["人物設定", "自我介紹", "死靈法師"],
      "graph_ready": true,
      "needs_review": false,
      "rationale_summary": "原文直接自稱為ネクロマンサープリンセス，且出現在自我介紹段落。"
    }
  ]
}
```

### 4. 全域索引

```json
{
  "schema_version": 1,
  "artifact_type": "global_memory_index",
  "entity": {
    "entity_id": "uruha_rushia",
    "display_name_zh": "潤羽露西亞",
    "display_name_ja": "潤羽るしあ",
    "aliases": ["潤羽露西婭", "るしあ", "るーしー"]
  },
  "memory_index": [
    {
      "memory_id": "rushia-profile-necromancer-princess",
      "category": "stable_profile",
      "source_count": 1,
      "latest_source_path": "data_cleaned/雜談/example.json",
      "graph_ready": true
    }
  ]
}
```

### merge / conflict schema 建議

除了 main artifact，也建議先定義：

```json
{
  "schema_version": 1,
  "artifact_type": "merge_decisions",
  "generated_at": "2026-06-24T00:00:00+08:00",
  "decisions": [
    {
      "decision_id": "merge-0001",
      "canonical_memory_id": "rushia-profile-necromancer-princess",
      "merged_from": ["file1-n0004", "file2-n0009"],
      "decision_type": "merged",
      "reason": "same subject/predicate/object after alias normalization",
      "resolver": "deterministic",
      "needs_review": false
    }
  ]
}
```

```json
{
  "schema_version": 1,
  "artifact_type": "conflict_queue",
  "generated_at": "2026-06-24T00:00:00+08:00",
  "items": [
    {
      "conflict_id": "conflict-0001",
      "conflict_type": "preference_conflict",
      "subject": "uruha_rushia",
      "predicate": "likes_food",
      "candidates": ["sweet_curry", "ice_cream"],
      "evidence_note_ids": ["a1", "b2"],
      "preserved_claims": [
        {
          "source_type": "transcript",
          "claim": "喜歡甜口咖哩",
          "note_id": "a1"
        },
        {
          "source_type": "wiki",
          "claim": "喜歡冰淇淋",
          "note_id": "b2"
        }
      ],
      "resolver": "deterministic",
      "review_status": "pending",
      "needs_human_review": true
    }
  ]
}
```

```json
{
  "schema_version": 1,
  "artifact_type": "human_review_log",
  "generated_at": "2026-06-24T00:00:00+08:00",
  "items": [
    {
      "review_id": "review-0001",
      "conflict_id": "conflict-0001",
      "decision": "keep_both",
      "reviewer": "human",
      "decision_note": "兩者都保留，但標記 wiki 與 transcript 來源不同，不做互斥覆蓋。",
      "reviewed_at": "2026-06-24T00:10:00+08:00"
    }
  ]
}
```

### 建議先明確的 enum

第一版最好把 enum 寫死，避免後續 drift：

- `source_type`
  - `transcript`
  - `wiki`
  - `mixed`
- `support_level`
  - `explicit`
  - `contextual`
  - `inferred`
- `stability`
  - `stable`
  - `event_scoped`
  - `session_scoped`
- `review_status`
  - `pending`
  - `approved`
  - `rejected`
- `translation_status`
  - `ok`
  - `skipped`
  - `failed`
  - `needs_review`
- `resolver`
  - `deterministic`
  - `llm_assisted`
  - `human`

## 記憶分類

第一版分類建議：

- `stable_profile`
  - 身份、角色設定、基本人物資料
- `preference`
  - 喜歡/討厭的食物、作品、遊戲、天氣、活動
- `trait`
  - 性格、說話風格、情緒反應、直播風格
- `habit`
  - 作息、配信時間、常做的事
- `special_event`
  - 已被提升為可跨場引用的重要事件記憶
- `relationship`
  - 與其他人物的互動或關係
- `quote`
  - 口癖、代表性發言
- `uncertain`
  - 有價值但需要人工確認

### 欄位責任整理

- `stream_summary`
  - 單場直播摘要 artifact
  - 只負責 session-level 概覽
  - 不直接承擔跨場記憶責任
- `memory_items`
  - 可跨場累積、可全域合併的記憶
  - 重點是穩定設定、偏好、習慣、可重用關係
- `event_items`
  - 單場直播中可切出的多個事件
  - 一場直播可以有 0 到多個 `event_items`
- `related_entities`
  - 關係或事件涉及的其他實體
  - 不是資料來源
- `provenance_refs`
  - 上游資料來源與 context 來源
  - 例如 transcript、wiki、glossary、context pack
- `evidence_refs`
  - 最小證據定位
  - 指向 segment、timestamp、field
- `source_type`
  - 說明知識是來自 transcript、wiki 或 mixed
  - 不是拿來替代 `provenance_refs`
- `memory_index`
  - 角色查詢記憶資料庫的主索引
  - 允許保留高風險/待審核記憶，但必須帶 gate 與 review 訊號
- `graph_memory_publishable`
  - 給 Graph RAG / query engine 使用的發布視圖
  - 不等於全部 `memory_index`
- `persona_memory_candidates`
  - 由 `memory_index` 中 persona-sensitive 或待升格項目組成
  - 先保留，不刪除，不直接拿去當 persona
- `persona_memory_publishable`
  - 只包含人工核准或多來源 corroborated 的 persona 資料
  - 屬於額外層，不應直接等於 graph 本體

### 角色查詢記憶庫關鍵維度

若目標是角色查詢，而不是單純存摘要，主記憶庫至少應保留以下維度：

- `事情 / 事件`
  - 發生了什麼
  - 對應 `event_items`、`event_type`、`related_event_ids`
- `對象 / 實體`
  - 跟誰有關
  - 對應 `subject`、`related_entities`、`participant_entity_ids`
- `好壞 / 態度`
  - 對某人、某事、某物是正向、負向、中性還是混合
  - 建議規劃 `valence` 或等價欄位，至少支援 `positive | negative | neutral | mixed`
- `情緒 / 狀態`
  - 焦慮、開心、緊張、不適、感謝等
  - 不應全部折成泛用 relation
- `重要性 / 關鍵程度`
  - 哪些是可忽略片段，哪些是值得跨場保存的 key memory
  - 建議規劃 `salience` 或等價欄位
- `時間範圍`
  - `stable`、`event_scoped`、`session_scoped`
  - 決定能不能跨場引用
- `敏感性`
  - 是否屬於 persona-sensitive、健康、心理、猜測、關係邊界
  - 這些可以保留在主記憶庫，但不能直接升格為 persona
- `證據與可信度`
  - `evidence_refs`
  - `support_level`
  - `confidence_score`
  - `needs_review`

如果缺少這些維度，最後就會只剩「有摘要的記憶 JSON」，而不是可查詢的角色記憶資料庫。

### Persona 拆分原則

本輪建議不要刪掉 persona 相關資料，而是改成：

1. `memory_items` 與 `memory_index` 照常保留所有可用角色記憶
2. persona-sensitive 項目只做標記與分流，不從主記憶庫硬刪
3. `graph_memory_publishable` 只吃通過 graph/query gate 的資料
4. `persona_memory_publishable` 只吃通過 persona gate 的資料

這樣可以同時保住：

- 記憶可回溯性
- Graph RAG 查詢完整性
- 後續 persona 設計空間

## 知識圖譜準備

記憶資料應該從第一版就保留 KG hint，但不要第一版就直接導入 graph DB。

建議 graph 基本元素：

- entity
  - `uruha_rushia`
  - hololive 成員
  - 作品、遊戲、歌曲、事件
- event
  - 直播事件
  - 里程碑
  - 合作
- relation
  - `has_preference`
  - `has_trait`
  - `participated_in`
  - `mentioned`
  - `collaborated_with`
  - `has_fan_name`
  - `has_quote`
- evidence
  - source file
  - segment index
  - timestamp
  - text field

第一版只產生 `kg_triples_preview.json`，例如：

```json
{
  "subject": "uruha_rushia",
  "predicate": "likes_food",
  "object": "sweet_curry",
  "evidence_ref": {
    "source_path": "data_cleaned/雜談/example.json",
    "segment_index": 0
  },
  "confidence": 0.92
}
```

## Prompt contract

### 翻譯 prompt

要求：

- 翻成自然繁體中文
- 保留 `ja_text` 與 `ja_raw_text`
- 保留人名、團體名、作品名、遊戲名等專有名詞
- 優先採用 `rushia_ja_zh_vocab.json` 的固定譯名
- 不摘要、不補充、不評論
- 不修正事實
- 回傳 JSON

### 記憶標記 prompt

要求：

- 只整理潤羽露西亞相關內容
- 可以使用 wiki context 輔助辨識專有名詞與已知事件
- 必須區分 transcript source 與 wiki source
- 必須保留 evidence refs
- `related_entities` 只標關聯實體，不可拿來代替 provenance
- 可以做上下文歸納，但要標 `support_level`
- 推論項必須標 `inferred` 且 `needs_review=true`
- 不輸出完整 chain-of-thought
- 僅輸出 JSON

## 實作步驟

1. 建立 `rushia_memory/` 子專案骨架
   - 驗證：可 import package，無副作用

2. 建立 input manifest builder
   - 掃描 `data_cleaned/雜談`
   - 套用 skip/filter
   - 驗證：dry-run report 列出處理與跳過數量

3. 建立 wiki context tool/module
   - 讀取 vocab 與 wiki
   - 萃取 glossary、entity、known events、alias map
   - 驗證：context pack 可 parse，且不塞入過長全文

4. 建立 OpenCode translation client
   - 參考 punctuation provider 的 request shape
   - 但使用獨立 env 與 prompt version
   - 驗證：單段 probe 可產生 bilingual JSON

5. 產生 `data_translated/`
   - 保留 `ja_text` / `ja_raw_text` / `zh_tw_text`
   - 驗證：segment index、timestamp、來源欄位對齊

6. 建立 stream context summary stage
   - 每場直播產生短摘要
   - 驗證：摘要獨立成 artifact，不可取代 evidence，不可產生無來源設定

7. 建立 unified memory tagger
   - 產生 `atomic_notes` + `event_items` + `memory_items`
   - 驗證：每個 memory item 至少有一個 evidence ref；同場可切多個 event

8. 建立 global merge engine
   - 跨檔合併同義記憶
   - 聚合 source、support level、confidence
   - 驗證：同一來源重跑不重複新增 memory item

9. 建立 conflict detector 與 review queue
   - 依 subject/predicate/object 與 source_type 檢查矛盾
   - 保留 wiki / transcript 對照
   - 驗證：衝突項會進 `conflict_queue` 而不是默默覆蓋

10. 建立 graph publish view 與 persona reserve view
   - 由 `memory_index` 導出 `graph_memory_publishable`
   - 另行保留 `persona_memory_candidates`
   - `memory_index` 只做 additive 擴充，不破壞既有欄位語意
   - 驗證：persona-sensitive 記憶會被分流，但不會從主記憶庫消失

11. 建立 human review log
   - 人工裁決 review queue
   - 產出 review highlights 供人工快速閱讀
   - 驗證：每筆人工決策都有 review log 與時間戳，且可在 highlights 中快速定位重點 conflict

12. 建立全域索引與 KG preview
   - 產生 index、merge decisions、kg preview
   - 驗證：graph-ready item 可回指原始 evidence

## 驗證方式

最低驗證：

- JSON parse
- schema version 存在
- `segment_index` 對齊
- `timestamp` 對齊
- bilingual segment 數與輸入有效 segment 數對齊
- 每個 `memory_item` 至少有一個 `atomic_note_id`
- 每個 `atomic_note` 至少有一個 `evidence_ref`
- `support_level=inferred` 時必須 `needs_review=true`
- wiki-derived 記憶不得偽裝成 transcript-derived
- `stream_summary` 與 `memory_items` 必須分屬不同 artifact
- `related_entities` 不得承擔 provenance 職責
- 一場直播允許 0 到多個 `event_items`
- 同一 `subject + predicate` 多個 object 時必須產生 conflict record
- auto-merge 後必須保留 `merge_decisions`
- wiki 衝突必須保留對照 claim，不可直接覆蓋掉其中一方
- `review_queue` 的裁決結果必須寫入 `human_review_log`
- `stable_profile` 不得被單一低信心事件覆蓋

Graph RAG 記憶庫完整建立條件：

- artifact 完整
  - `bilingual`
  - `stream_summary`
  - `memory`
  - `memory_index`
  - `kg_triples_preview`
  - `review_queue`
  - `human_review_log`
- link 完整
  - `atomic_note -> event -> memory -> index` 可追蹤
  - graph-ready memory 可回指 evidence
  - entity / relation / event 不是各自孤立 JSON
- query 完整
  - 能查「發生什麼事」
  - 能查「對誰、對什麼有什麼態度」
  - 能查「哪些是重要事件」
  - 能查「哪些內容仍待審核」
- persona 拆分完整
  - persona-sensitive 記憶已被標記與分流
  - persona 候選資料保留、不刪除
  - persona 發布層不直接等於 graph 發布層

人工抽查：

- 翻譯是否忠於原文
- 專有名詞是否採用 glossary
- 穩定人物設定是否有明確來源
- 直播摘要是否沒有幻想補完
- 特別事蹟是否可回指 timestamp
- 推論是否有被標記，而不是混入硬事實
- conflict queue 是否真的抓到 wiki 與 transcript 的矛盾項
- review queue 是否把單次事件誤升格成 stable profile 的 case 擋下來
- review highlights 是否能在不讀完整 JSON 的情況下看懂本輪重點衝突與人工決策

## 風險與對策

- 風險：合併知識抽取與記憶整理後，模型可能直接寫漂亮摘要但少 evidence。
  - 對策：schema 強制 `atomic_notes` 與 `evidence_refs`。

- 風險：wiki context 污染 transcript 記憶。
  - 對策：每個 note 標 `source_type=transcript|wiki|mixed`。

- 風險：thinking 產生的推論被當作事實。
  - 對策：只保存 `rationale_summary`，推論一律標 `inferred` 與 `needs_review`。

- 風險：翻譯與記憶標記混在同一次呼叫，品質難以定位。
  - 對策：翻譯與記憶標記仍分兩個 stage。

- 風險：子專案過早做太大。
  - 對策：第一切片只做 sample runner、bilingual output、單場 memory JSON。

## 已定案

以下項目本輪正式定案：

1. `confidence` 採雙欄
   - `confidence_score: float`
   - `confidence_label: low|medium|high`

2. `memory_id` / `note_id` / `event_id` 採 deterministic 規則生成
   - 不依賴模型自由命名

3. `stream_summary` 與 `memory_items` 視為不同 artifact
   - 前者是 session-level 摘要
   - 後者是可跨場累積記憶

4. 一場直播可切多個 `event_items`

5. `related_entities` 是關聯實體
   - 不承擔資料來源職責

6. `wiki` 衝突永遠保留對照
   - 允許人工介入並記錄

7. `review_queue` 固定人工裁決

## 剩餘實作細節

這份文件目前在架構層面已足夠開工。剩下的不是方向阻塞，而是實作時要定的細節：

1. deterministic ID 的正規化規則細節
   - 例如 object normalization 是否要做 alias collapse、大小寫統一、標點清理
   - 這會直接影響 merge 命中率

2. `related_entities` 是否第一版就全面納入
   - 若之後要做知識圖譜，建議第一版就留：
     - `related_entities`
     - `related_event_ids`
   - 即使先不完整，也比之後補 schema 容易

3. context pack 刷新策略
   - `rushia_wiki` 更新後，是否自動重建 `context_pack`
   - 或由 CLI 明確控制
   - 我建議先採明確 CLI 重建，比較可控

4. `special_event` 何時升格成全域記憶
   - 所有 `event_items` 都進 global index
   - 或只有高信心、跨場可引用的事件才升格

5. 人工 review 的記錄粒度
   - 只記最終 decision
   - 還是連保留理由、覆核人、覆核時間都記
   - 我建議全部保留

## schema 可再優化的細節

以下不是現在就一定要做，但如果你想把第一版做得更耐用，值得一起考慮：

- 加 `artifact_type`
  - 讓不同 JSON 類型在讀取時更安全
- 加 `input_fingerprint`
  - 方便 cache、resume、重跑比對
- 加 `context_pack_version`
  - 方便追查 wiki 更新是否影響結果
- 加 `segment_uid`
  - 後續跨檔搬移、切分、重排時比較穩
- 加 `temporal_scope`
  - 幫助區分 stable / session / event
- 加 `normalization_notes`
  - 記錄 alias normalize 或 wiki 對齊過程
- 加 `review_status`
  - `pending|approved|rejected`
  - 對 review queue 與人工覆核比較有用
- 加 `supersedes`
  - 若某記憶後續被更高信心記憶取代，可保留 lineage
- 加 `entity_alias_source`
  - 區分 alias 來自 transcript、wiki、manual glossary
- 加 `merge_group_key`
  - 方便 debug global merge engine
- 加 `stream_summary_path`
  - 避免把摘要再塞回 memory artifact 造成責任混淆
- 加 `human_review_ref`
  - 讓 conflict、memory、merge decision 可以互相回指人工裁決結果

## 本地 PostgreSQL 評估

### 結論

這種資料狀態，長期來看用資料庫管理會更好；但現在不建議讓 PostgreSQL 直接取代 JSON artifact。

我比較建議：

- `JSON artifact` 當 canonical source of truth
- `local PostgreSQL` 當查詢、全域合併、review queue、人工決策、未來 KG export 的操作層

也就是採 `artifact-first, db-second`。

### 為什麼 PostgreSQL 會有價值

當你開始有：

- deterministic `memory_id` / `note_id` / `event_id`
- 多場直播、多個 `event_items`
- `related_entities` 關聯查詢
- `conflict_queue`
- `merge_decisions`
- `human_review_log`

用檔案管理仍然可以做，但會越來越不方便：

- 跨檔查詢慢
- 很難做人工 review workflow
- 很難追蹤某個 `memory_id` 經過哪些 merge 與人工決策
- 很難做「show me all transcript-vs-wiki conflicts about profile」

這些正是 PostgreSQL 擅長的。

### 為什麼現在不該讓 DB 取代 JSON

目前 schema 還在收斂期：

- artifact 類型還在補強
- deterministic ID 規則還沒真正實作
- event / memory / summary 的邊界剛剛才定案

如果現在直接以 DB 當唯一真相來源，之後 schema 改動會變重，也會讓 migration 成本提前爆出來。

### 最適合的做法

分三階段：

1. 第一階段
   - 只產 JSON artifact
   - 先跑翻譯與 memory artifact
   - 驗證 schema 與 workflow

2. 第二階段
   - 保留 JSON 當 canonical source
   - 在翻譯與 memory artifact 穩定後，新增 local PostgreSQL ingestion
   - 把 artifact materialize 進 DB

3. 第三階段
   - DB 負責 query、review、merge、dashboard、graph export
   - JSON 繼續保留作 audit snapshot 與重建來源

### PostgreSQL 適合管理的資料

若要上本地 PostgreSQL，我建議最先進 DB 的表是：

- `bilingual_segments`
- `stream_summaries`
- `atomic_notes`
- `event_items`
- `memory_items`
- `memory_entity_links`
- `evidence_refs`
- `conflict_queue`
- `merge_decisions`
- `human_review_log`
- `context_pack_versions`

### 什麼時候值得正式上 PostgreSQL

符合以下任兩到三項，就很值得：

- sample 不再只是少量，而是要跑完整 `data_cleaned/雜談`
- 開始頻繁做全域 merge / conflict review
- 想查詢跨直播事件與人物關係
- 想保留人工介入與審核歷史
- 準備接 knowledge graph 或 RAG

### 我現在的建議

最務實的路線是：

1. 先照目前文件做 `rushia_memory/` 與 JSON artifact workflow
2. 先完成翻譯後的 bilingual / stream summary / memory artifact
3. 在 schema 穩定後，再加一個 `postgres materializer`
4. PostgreSQL 先當 read model / review store，不要一開始就當唯一資料來源

## 建議第一個實作切片

第一個切片建議：

```text
rushia_memory/
translation_memory_pipeline.py
```

功能：

- 讀取 `data_cleaned/雜談`
- 指定 `--limit-files`、`--limit-segments`
- 建立 wiki context pack
- 呼叫 OpenCode 做繁中翻譯
- 產生 `data_translated/雜談/*.bilingual.json`
- 對同一批 sample 產生 `data_memory/雜談/*.memory.json`
- 產生 `reports/translation_memory_sample_report.json`

第一輪推薦 sample：

- 自我介紹影片
- 一場一般雜談
- 一場合作或感想會
- 一場可能含特別事件的直播

成功標準：

- 能保留日文 `text` 與 `raw_text`
- 翻譯自然且不改事實
- 記憶只聚焦潤羽露西亞
- 每個記憶都能回指來源
- 推論與明確事實分開
- 結構能自然轉成 knowledge graph preview
