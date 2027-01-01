# Rushia Memory：15 段滾動視窗重點擷取修正計劃

## 狀態與目標

狀態：已實作，並於 2026-07-21 加入 detail-preservation / relationship-evidence gate。本文描述目前 `rushia_memory` 的資料流、artifact 契約與驗證範圍；不代表已重建所有既有資料。

目標是讓每一份直播來源的所有可用片段都能進入記憶判斷，改用固定重疊的 rolling windows 做 evidence-bound 重點擷取，並將每個成功窗口產生的合法 `items` 完整保留下來。

本次只做：

1. 全 eligible segment 覆蓋。
2. 每窗口重點擷取。
3. evidence-bound item 正規化。
4. schema v2 canonical artifact 與既有 v2 retrieval index 相容發布。

本次明確不做：

- 不發送全檔 final consolidation AI request。
- 不建立同檔 source-memory ledger，也不把先前窗口結果回灌後續窗口。
- 不做語義 merge、去重、升格、覆寫或矛盾裁決。
- 不新增 event／claim canonical schema，不擴大現有正式 `.memory.json` 的資料責任。
- 不建立、不更新也不發布 Graph、LightRAG 或 KG projection。

## 已收斂決策

### schema v2／v3

取消另立 canonical schema v3。rolling window 是處理流程變更，不另建新的正式資料模型；最終 `*.memory.json` 繼續使用現行 schema v2 與 `items` 欄位，讓 `memory_index.json`、`source_index.json`、`index_manifest.json` 沿用既有 v2 contract。

窗口規劃、截斷資訊、候選對帳、重試與失敗狀態只存在 `data/memory/work/` 與 failure report，不寫進正式 `.memory.json`。indexer 應明確以 canonical `artifact_type + schema_version == 2 + items` 消費正式輸出，並排除 work artifacts。

### 擷取數量

移除 `MAX_MEMORY_ITEMS` 及 prompt 中的 `max_items`。模型可依窗口內容輸出所有具實際 evidence 的重點；normalizer 不再以固定 item 數量截斷結果。

模型回應仍受 provider context/output token 的技術限制。若回應因 token limit 變成不完整 JSON、schema 不完整或 evidence 無法解析，該窗口視為失敗，不接受部分結果，也不得將截斷輸出當成成功窗口。

### merge 與矛盾

每個窗口產生的合法 item 都獨立保留。即使重疊窗口產生相似、相同或看似互相矛盾的內容，本次都不做語義 merge、exact dedupe 或真值判定。

可能矛盾的雙方各自保留自己的 `evidence_refs`；本次不新增 `conflict_candidates`，也不寫入 conflict resolution 狀態。後續如需 merge、跨來源支持、版本更新或矛盾處理，再以獨立計劃設計。

## 現況問題

歷史基線的 `select_memory_prompt_segments()` 曾把可用片段依來源順序取 `eligible[:12]`；目前已改為完整 eligible sequence 加 15/10 rolling windows，第 13 個之後的片段不再被靜默排除。

歷史單次請求曾限制最多五筆 items，因此即使 segment 已送入模型，資訊密集的片段仍可能因 item 上限被省略；目前已移除該上限。

`organize_stream_memory()` 會丟棄 `context_pack`。本次維持不使用其他直播、wiki persona、全域 index 或 Graph/RAG context，也不新增跨窗口 ledger；每個窗口只根據自己的來源 segments 擷取重點。

## 範圍與不變條件

- 只處理 `translation_status == "ok"`、未被 `memory_guard.skip_for_memory` 排除、且有合法 `segment_index` 的片段。
- 證據只能來自目前來源檔案、目前窗口內實際送入模型的 segment。
- 同一來源以 `source_path + input_fingerprint` 隔離；fingerprint 改變時，舊 work artifact 一律失效。
- 不將其他直播、全域 index、wiki persona 或 Graph/RAG 結果放入窗口 prompt。
- 不自動合併語義相近主張；同一直播的重複表達也不視為跨直播獨立支持。
- 不改變現有 item 的 `content_type`、`memory_level`、`subject_role`、`speech_mode`、`temporal_scope`、`evidence_refs` 與選填欄位責任。
- 不新增 event thread、parent event、cause、trigger、outcome 或新的 evidence field contract。

## 新資料流

```text
來源檔案
  -> eligibility reconciliation
  -> eligible segments（保留來源順序）
  -> rolling windows：15 segments / stride 10 / overlap 5
  -> 每窗口獨立 AI 重點擷取
  -> schema/evidence normalization
  -> candidate disposition reconciliation
  -> 依窗口與 item 順序收集全部合法 items（不 merge、不去重）
  -> staged schema v2 canonical stream_memory artifact
  -> staged v2 retrieval/source/manifest index
  -> 驗證後原子發布

Graph / LightRAG / KG projection：本次不處理
```

## Eligibility 與窗口規劃

窗口是依「eligible sequence 的位置」規劃，不直接用可能不連續的絕對 `segment_index` 切片。每個送入模型的 segment 仍保留原始絕對 `segment_index` 作為 evidence reference。

若 eligible sequence 為 `q0...q31`，共 32 筆，窗口必須是：

```text
window-0001 = q0:q15   -> q0...q14   （第 1～15 筆）
window-0002 = q10:q25  -> q10...q24  （第 11～25 筆）
window-0003 = q20:q32  -> q20...q31  （第 21～32 筆）
```

也就是固定由位置 0、10、20……開始；最後一窗保留全部剩餘 eligible segments，不因不足 15 筆而丟棄。32 筆不應再建立只包含 `q30...q31` 的冗餘第四窗，因為最後一筆已被 `q20:q32` 覆蓋。

一般規則：

1. 空 eligible sequence 產生零個窗口。
2. 非空 sequence 一定產生至少一個窗口。
3. 每窗最多 15 筆。
4. 相鄰完整窗口的起點相差 10 筆，因此重疊 5 筆。
5. 最後一窗的結束位置固定延伸至 sequence 尾端。
6. 完成條件是每個 eligible position 至少存在於一個成功窗口。

輸入順序若存在重複 `segment_index`，應在呼叫模型前 fail closed；不可以只靠 set coverage 掩蓋重複。segment index 可以不連號，但 evidence 回查必須唯一。

## 完整來源文字規則（2026-07-21 修正）

為避免重跑時遺失長段落後半、ASR 原文或中文翻譯中的人物/時間/條件細節，記憶窗口完整傳送每個 eligible segment 的 `ja_raw_text`、`ja_text` 與 `zh_tw_text`，不再對 prompt 文字做 500 字截斷。`MEMORY_MAX_TOKENS` 由 client 設定傳入，不能在記憶整理路徑寫死較小值。

work artifact 仍保留長度對帳欄位，讓驗證能確認模型實際看到完整文字：

```json
{
  "segment_index": 12,
  "ja_text_original_chars": 780,
  "ja_text_sent_chars": 780,
  "ja_text_truncated": false,
  "ja_raw_text_original_chars": 760,
  "ja_raw_text_sent_chars": 760,
  "ja_raw_text_truncated": false,
  "zh_tw_text_original_chars": 642,
  "zh_tw_text_sent_chars": 642,
  "zh_tw_text_truncated": false
}
```

`evidence_refs` 仍指向來源 bilingual artifact 的完整 segment；`truncated_segment_count` 在完整傳送時應為 0。若 provider 因 context/output token 失敗，整個窗口仍 fail closed，不接受部分結果。

## 窗口層：獨立重點擷取

每個窗口只輸入目前窗口的最多 15 個 segments，不帶先前窗口摘要、候選、其他來源記憶或任何 source-memory ledger。

模型回應沿用現有最小 contract：

```json
{
  "stream_summary_zh_tw": "本窗口摘要。",
  "items": [
    {
      "summary_zh_tw": "一個 evidence-bound 重點。",
      "content_type": "autobiographical_episode",
      "memory_level": "L2",
      "subject_role": "primary",
      "speech_mode": "direct_self_report",
      "temporal_scope": "past",
      "evidence_segment_indexes": [12]
    }
  ]
}
```

規則：

- `items` 不設固定筆數上限。
- 一個 item 只保留一個主要重點。
- 每個 item 必須引用本窗口實際送入的 `segment_index`。
- 不允許引用重疊窗口的結果作為 evidence。
- 不要求模型標示 duplicate、conflict、event relation 或 merge decision。
- 每個窗口先獨立通過 JSON、欄位、enum、evidence 與 memory-level gate，再進入收集階段。

窗口 artifact 置於 `data/memory/work/<source-key>/` 或等價的非 `*.memory.json` 固定路徑。只保留相同 source fingerprint 與 prompt/window contract 的最近一次 work 狀態，不建立歷史 run 目錄。

不新增獨立 candidate ID schema。沿用現有 `memory_id` 正規化方式，但 normalizer 的 deterministic namespace 必須納入 `window_id`，避免重疊窗口產生相同摘要與 evidence 時發生 ID collision；正式欄位與 ID 格式維持不變。

## 候選對帳

移除 final AI selection 後，不再由模型回傳 `retrieval_items` 清單。所有通過 normalizer 的窗口 items 依 `window_id`、窗口內 item 順序收集；不因內容相似而捨棄。

work report 必須逐窗口記錄：

- `raw_candidate_count`
- `accepted_item_count`
- `rejected_item_count`
- 每筆 rejected item 的 `window_id`、窗口內 ordinal 與固定 `reason_code`
- `response_truncated`／`schema_valid`／`evidence_valid`

發布前必須滿足：

```text
raw_candidate_count
= accepted_item_count
+ rejected_item_count
```

任一 rejected item 若是因 provider 截斷、JSON 不完整或無法判斷 evidence，而不是明確的 deterministic schema rejection，該窗口整體失敗，不得以剩餘部分發布。正式 canonical `.memory.json` 不新增 disposition 欄位。

## Canonical artifact 與 schema v2 index

最終 `*.memory.json` 維持 schema v2，不新增 `windowing`、`consolidation`、`key_points`、`event_claims`、`conflict_candidates` 或 ledger 欄位。

正式欄位仍為：

```text
schema_version
artifact_type
source_path
bilingual_path
input_fingerprint
generated_at
stream_summary_zh_tw
counts
items
```

其中：

- `items`：依窗口順序物化所有合法 item，不 merge、不去重。
- `stream_summary_zh_tw`：不再代表全檔 AI consolidation；保留為相容欄位，使用 deterministic 狀態文字，明確指出完整重點以 `items` 為準。
- `counts.eligible_segment_count`：eligible sequence 的唯一 segment 數。
- `counts.selected_segment_count`：所有窗口成功時等於 `eligible_segment_count`，表示唯一 segment 已完整覆蓋，不計 overlap 重複出現次數。
- `counts.unprocessed_segment_count`：成功發布時必須為 0。
- overlap appearance count、window count、truncation count 與 failure count 只留在 work/failure report。

現有 `data/memory/index/{memory_index,source_index,index_manifest}.json` 只消費最終 canonical `items`。L0 仍保留在 source lineage，不進 model retrieval；L1～L3 依既有 v2 規則進 retrieval index。

由於本次不 merge，同內容或同 evidence 的窗口 items 可以各自形成 source record。index reconciliation 必須滿足 source item 一對一，不可因標題、摘要、evidence 或語義相似而安靜減少筆數。

## 失敗、重試與原子發布

每個 work artifact 的有效 key 至少包含：

- `source_path`
- `input_fingerprint`
- eligible segment fingerprint
- `window_size`／`stride`／`overlap`
- window prompt version
- provider/model contract

fingerprint 或 contract 任一改變時，不得重用舊窗口結果。重跑時可重用同 key 且已通過驗證的成功窗口；失敗窗口必須重新執行。

若任一窗口失敗：

- 新 canonical artifact 不得覆寫既有成功版本。
- failure report 必須列出 failed window 與未被任何成功窗口覆蓋的 segment indexes。
- 不接受部分窗口組成的新 canonical artifact。

發布流程：

1. 所有窗口成功並完成 coverage/candidate reconciliation。
2. 在 staging 產生 schema v2 canonical artifact。
3. 使用 staging canonical snapshot 建立三份 v2 index。
4. 驗證 canonical、source index、memory index 與 manifest 的 fingerprint、引用與筆數對帳。
5. 保存既有 canonical 與三份 index bytes。
6. atomic replace canonical，再使用既有三檔 rollback writer 發布 index。
7. 任一步失敗時，回復 canonical 與三份 index 的舊版本。

只有 canonical 與三份 index 全部發布成功，該來源才算完成。

## 實作接點

| 檔案 | 變更責任 |
| --- | --- |
| `rushia_memory/memory_tagger/opencode.py` | 使用 15/10 rolling window planner；移除 `MAX_MEMORY_ITEMS`、`max_items` 與 prompt 500 字截斷；傳送完整三種來源文字、使用 client token 設定、加入 detail/relationship prompt 與 evidence gate；逐窗口獨立呼叫與正規化。 |
| `rushia_memory/memory_tagger/artifacts.py` | 維持 schema v2 canonical 欄位；收集全部合法窗口 items；建立 deterministic compatibility summary 與正確的 unique coverage counts。 |
| `rushia_memory/cli.py` | 執行「翻譯完成 -> 多窗口重點擷取 -> 對帳 -> staging canonical/index -> 原子發布」；支援成功窗口 resume 與 failure report。 |
| `rushia_memory/io.py` | 提供 canonical artifact 的 atomic replace 與 rollback 所需 helper。 |
| `rushia_memory/validation.py` | 驗證 schema v2 canonical、完整 unique coverage、evidence、item ID 唯一性與三份 index 對帳；work report 另驗證窗口與截斷資訊。 |
| `rushia_memory/indexing.py` | 維持只讀取 schema v2 canonical `items`；明確排除 work artifacts；不做 merge，不新增 Graph projection。 |
| `tests/test_rushia_memory_llm_contract.py` | 驗證多窗口獨立 prompt、無 item 上限、完整來源文字、client token/temperature 設定、deterministic item order/ID 與人物關係 evidence gate。 |
| `tests/test_rushia_memory_cli.py`、`tests/test_rushia_memory_validation.py`、`tests/test_rushia_memory_indexing.py` | 驗證 coverage、candidate reconciliation、resume、原子發布、rollback 與 schema v2 index 一對一相容性。 |

## 驗證計劃

1. 窗口邊界：0、1、14、15、16、24、25、26、32、36 個 eligible segments 的窗口數、起迄位置與 coverage 正確。
2. 32 段案例：只產生 `q0:q15`、`q10:q25`、`q20:q32` 三窗，最後 `q20...q31` 全部送入，不另建 `q30:q32` 冗餘窗。
3. 36 段案例：產生 `q0:q15`、`q10:q25`、`q20:q35`、`q30:q36` 四窗，總 unique coverage 為 36。
4. Eligibility 對帳：translation failed、guard skipped、非法或重複 segment index 都有明確結果，不被算成成功 coverage。
5. 無 item 上限：單窗口模型回傳超過 5 筆合法 items 時全部保留並通過 normalizer。
6. 完整文字測試：超過 500 字仍完整送入 `ja_raw_text`、`ja_text`、`zh_tw_text`，work artifact 的 original/sent chars 相等、truncated flags 為 false，canonical 不新增欄位。
7. Evidence 測試：每個 accepted item 的 `evidence_refs` 都能回查本來源、本窗口的 segment；跨窗引用被拒絕。
8. 不 merge 測試：重疊窗口輸出相似、相同或互相矛盾的 items 時全部保留，各自具有唯一 `memory_id` 與 `evidence_refs`。
9. 候選對帳：每個 raw candidate 都是 accepted 或有固定 rejection reason，無 unexplained loss。
10. Provider 截斷：不完整 JSON 或 token 截斷使整窗失敗，不發布部分結果。
11. 失敗與 resume：中間窗口失敗時不覆寫舊 canonical；重跑只重用 contract/fingerprint 相同的成功窗口。
12. 原子發布：canonical 或任一 index 寫入失敗時，canonical 與三份 index 全部回復舊版本。
13. 相容性：正式 `.memory.json` 仍為 schema v2；v2 source index item count 與 canonical item count 一對一，work artifacts 不被 glob 掃入。
14. 實際回歸：先對單一來源做真實 LLM smoke test，人工確認窗口覆蓋、超過五筆輸出、截斷報告與 evidence，再另行決定是否重建其餘資料。

## 執行順序

1. 先完成 window planner、無 item 上限、work report 與 focused contract tests，不呼叫外部 AI。
2. 完成 schema v2 canonical 收集、candidate reconciliation、index 一對一對帳與驗證。
3. 完成 staging、atomic replace、rollback 與 resume。
4. 對單一來源做真實 LLM smoke test。
5. 經確認後才重建現有 generated artifacts；資料重建仍需另行明確執行。
