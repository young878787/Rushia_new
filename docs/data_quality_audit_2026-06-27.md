# Data Quality Audit Report — 2026-06-27 (Run-Scoped Verification)

> **稽核邊界**: `run_id=2026-06-27_144022`，`category=雜談`，`limit_segments_per_file=5`
> **稽核範圍**: `logs/translation_memory/2026-06-27_144022/*`、對應 `data_translated/雜談/*.bilingual.json`、`data_memory/雜談/*.stream_summary.json`、`data_memory/雜談/*.memory.json`、`data_memory/index/*.json`、以及必要的 `data_cleaned/雜談/*.json`
> **稽核方法**: 以單次 run 為邊界，交叉比對 sample report、pipeline log、LLM failure log、輸出 artifact 與上游 cleaned input
> **抽樣基數**: 5 個檔案 / 25 個 selected segments（非全 repo 全量掃描）
> **稽核評分**: **4.5 / 10**

---

## 1. 執行摘要

本報告修正了先前把「單次 run 的失敗快照」誤寫成「目前整體工作樹 5/5 全面失敗」的問題。實際確認結果如下：

- **翻譯層**: 5/5 檔案都完成，25/25 selected segments `translation_status=ok`
- **stream summary**: 5/5 檔案都成功
- **memory_tagger**: 4/5 檔案因 `finish_reason=length` 失敗，1/5 檔案成功
- **目前工作樹狀態**: shared output 目錄已成為 **mixed state**，不是「全空」也不是「全成功」

最重要的確認結論：

1. 這次主要瓶頸是 **`rushia_memory` 邊界內的 `memory_tagger` 輸出過長**，不是 `rushia_transcribe` 的翻譯失敗。
2. `review_queue.json` / `human_review_log.json` **不是** runtime failure queue；它們目前為空，並不代表 pipeline 沒有失敗。
3. `【 #こえていくホロライブ 】...` 的 glossary dump 問題確實存在，但它是 **template/tag-list 偵測漏接**，不是因為 `chunking` 層完全沒有旗標能力。

---

## 2. 已確認問題總覽

| # | 問題 ID | 等級 | 標題 | 證據 |
|---|---|---|---|---|
| 1 | **S1** | 🔴 P0 | `memory_tagger` 在 4/5 檔案命中 `finish_reason=length` | `run_id=2026-06-27_144022` 的 4 筆 `memory_status=failed` 且 `llm_response_failures.jsonl` 帶 `finish_reason=length` |
| 2 | **S2** | 🔴 P0 | shared output 目錄呈現 mixed state，不可直接視為完整資料集 | 5 份 `bilingual.json` 都成功，但只有 1 份 `.memory.json` 有內容；global index 也只反映該成功檔 |
| 3 | **S3** | 🟠 P1 | glossary / tag-list 段落有 false negative，漏進翻譯流程 | `【 #こえていくホロライブ 】` segment 1 在 `data_cleaned` 內 `is_template=false`、`skip_for_downstream=false`、`translation_priority=high` |
| 4 | **S4** | 🟠 P1 | 缺少 dedicated runtime retry / readiness artifact | 4 個 runtime failure 只能從 `stage_errors` / sample report 推回，`review_queue` / `human_review_log` 都不承擔這個責任 |
| 5 | **S5** | 🟡 P2 | `human_review_log.json` 的 metadata freshness 不一致 | `human_review_log.generated_at` 比同次 refresh 寫出的其他 index artifact 舊約 16 小時 |

---

## 3. 細項發現

### S1. `memory_tagger` 在 4/5 檔案命中 `finish_reason=length` 🔴 P0

本次 run 的逐檔結果：

| 檔案 | translation | summary | memory | 診斷 |
|---|---|---|---|---|
| `ASMRでぺっこぱん...` | `ok` | `ok` | `failed` | `finish_reason=length, content_len=10998` |
| `ch登録１００万人...` | `ok` | `ok` | `failed` | `finish_reason=length, content_len=10750` |
| `NG【ホロライブ⧸潤羽るしあ】...` | `ok` | `ok` | `failed` | `finish_reason=length, content_len=11299` |
| `【 #こえていくホロライブ 】...` | `ok` | `ok` | `ok` | 無 failure |
| `【 #汚部屋訪問 】...` | `ok` | `ok` | `failed` | `finish_reason=length, content_len=11146` |

**確認事項**:

- 問題點在 `memory_tagger`，不是 translation stage
- 這次 run 的 `reasoning_mode` 是 `disabled`，因此與先前 `thinking=enabled` 的空內容問題不同
- 4 個失敗檔案都由 `llm_response_failures.jsonl` 記錄為截斷後的 JSON parse failure

**問題本質**:

- `rushia_memory/memory_tagger/opencode.py` 目前要求模型一次回完整 `atomic_notes + event_items + memory_items`
- 對內容密度較高的檔案，輸出長度撞到 provider cap，雖然前段 JSON 看似合理，但尾端被截斷，最後 parse fail
- 這不是「全部永遠失敗」；至少有 1 檔在同一組設定下成功，代表失敗與輸出規模高度相關

---

### S2. shared output 目錄呈現 mixed state 🔴 P0

這次 run 寫回 shared output 後，目前工作樹狀態是：

| 類型 | 狀態 |
|---|---|
| `data_translated/雜談/*.bilingual.json` | 5/5 都有成功翻譯內容 |
| `data_memory/雜談/*.stream_summary.json` | 5/5 都有 summary |
| `data_memory/雜談/*.memory.json` | 4/5 空殼 + `stage_errors`，1/5 有實質內容 |
| `data_memory/index/*.json` | 只反映成功的那 1 檔，因此不是空，但也不是完整覆蓋 |

目前可直接確認：

- `.memory.json` **不是 5/5 全空**
- index 也**不是全空**
- 但 shared 目錄已經混合了「翻譯成功但記憶失敗」與「整條鏈成功」兩種狀態

**下游風險**:

- 如果下游只看 `data_translated`，會以為 5/5 都可用
- 如果下游只看 `data_memory/index`，會以為目前全域只存在 1 個 source 的記憶
- 問題不是「不該寫 artifact」，而是 **缺少明確的 ready / partial / retry contract**

---

### S3. glossary / tag-list false negative 漏進翻譯流程 🟠 P1

最明確案例：`【 #こえていくホロライブ 】...` 的 segment 1。

在 `data_cleaned` 裡，這段已經是：

- `status=normalized`
- `applied_rules=[R001..R008]`
- `is_template=false`
- `skip_for_downstream=false`
- `translation_priority=high`

但實際內容是一整串 glossary / alias / tag dump，後續又被完整送進翻譯，造成：

1. 佔掉 selected segment 名額
2. 顯著增加下游 `memory_tagger` 輸入資訊密度
3. 讓翻譯結果夾帶大量低語意密度的專名列表

**確認重點**:

- 問題存在，但責任點不是「沒有 template 機制」
- 真正的問題是現行 `R016` 類型規則過窄，只抓到有大量分隔符的 tag-list
- 這個案例屬於 **無明顯頓號的 glossary dump**，因此漏判

---

### S4. 缺少 dedicated runtime retry / readiness artifact 🟠 P1

這次 run 的 runtime failure 有 4 檔，但目前要靠以下訊號自行拼回：

- `translation_memory_sample_report.json` 的 `memory_status`
- `pipeline_log.jsonl` 的 `file_completed.stage_errors`
- 各 `.memory.json` 內的 `stage_errors`

而目前 index 層狀態是：

| 檔案 | 狀態 |
|---|---|
| `review_queue.json` | 空 |
| `human_review_log.json` | 空 |
| `review_highlights.json` | 空 |

**這不是 index bug 本身**。  
現行 schema 下：

- `review_queue` 是 conflict / granularity review 的 derived artifact
- `human_review_log` 是人工決策 log

所以真正缺的是：

- runtime failure queue
- retry candidate manifest
- 或 artifact-level `ready_for_downstream` 訊號

---

### S5. `human_review_log.json` metadata freshness 不一致 🟡 P2

目前 `data_memory/index/human_review_log.json` 的內容是空的，但 `generated_at` 為：

- `2026-06-26T22:51:50+08:00`

同一次 refresh 寫出的其他 index artifact 則是：

- `2026-06-27T14:47:29+08:00`

這代表目前比較像是：

- refresh 流程保留了舊 `human_review_log`
- 但沒有同步刷新該 artifact 的 metadata

**暫時不建議**直接把這件事定性為 `now()` / `utcnow()` 混用。  
從 `rushia_memory` 現況來看，artifact timestamp 大多已統一走 `now_taipei_iso()`，這更像 lifecycle / refresh contract 問題。

---

## 4. 已排除或需要修正的先前假設

以下說法不應再作為本輪修補依據：

### 4.1 「5/5 全面失敗、4/5 全空」不是目前 repo 的正確總結

正確說法應為：

- 本次 `run_id=2026-06-27_144022` 是 **4/5 memory_tagger failed, 1/5 success**
- 目前 shared output 因為覆寫同一路徑，所以呈現 mixed state

### 4.2 `review_queue.json` 空，不等於「應有 4 筆 pending 卻沒寫進去」

目前 code contract 下，`review_queue` 不是 runtime failure queue。  
若要追蹤這 4 個失敗檔，應新增 dedicated runtime artifact，而不是把它們塞進現有 review schema。

### 4.3 segment 跳號，不足以推論 VAD 漏資料

在本 pipeline 內：

- `segment_index` 保留原始 index
- `limit_segments_per_file`
- `skip_for_downstream`
- `punctuation_failed`

都可能讓 sample 輸出只保留部分原始 segment，因此看到 `0,1,2,5,7` 這種序列，不能直接推成「上游漏段」。

---

## 5. 模組評分

| 模組 | 評分 | 說明 |
|---|---|---|
| 翻譯層完成度 | **6 / 10** | 25/25 selected segments 翻譯成功，但缺乏更強的 template 防護 |
| stream summary 穩定度 | **7 / 10** | 本次 5/5 成功 |
| memory_tagger 穩定度 | **3 / 10** | 4/5 命中 length failure |
| artifact readiness signaling | **3 / 10** | partial / retry / ready 邊界不夠清楚 |
| template / tag-list 過濾 | **4 / 10** | 已有機制，但 false negative 明顯 |
| index / review metadata 一致性 | **5 / 10** | review contract 本身不算壞，但 runtime failure 與 freshness 訊號不足 |

**整體判斷**:  
translation-memory pipeline 已經不再是「完全不能跑」，但距離可穩定下游使用仍有明顯差距；目前最需要修的不是翻譯本身，而是 `memory_tagger` 的輸出規模控制與 artifact contract。

---

## 6. 結論與後續

### 6.1 先修的問題

1. **S1**: 在 `rushia_memory` 邊界內縮小或分批 `memory_tagger` 輸出
2. **S2 / S4**: 保留 partial artifacts，但補上明確的 retry / readiness contract
3. **S3**: 補一層 glossary dump / tag-list false negative 防護

### 6.2 後修的問題

1. **S5**: `human_review_log` metadata freshness
2. 專名一致性與更細的 prompt/normalization 調整

### 6.3 這輪不建議先做

- 不建議先去改 `rushia_transcribe` 或 `chunking.py`
- 不建議把 `bilingual.json` 全部丟進 quarantine
- 不建議把 runtime failure 直接塞進 `review_queue` / `human_review_log`
- 不建議現在就為 sample 跳號新增 `missing_segment_indices`

---

## 7. 主要證據檔案

- `logs/translation_memory/2026-06-27_144022/translation_memory_sample_report.json`
- `logs/translation_memory/2026-06-27_144022/pipeline_log.jsonl`
- `logs/translation_memory/2026-06-27_144022/llm_response_failures.jsonl`
- `logs/translation_memory/2026-06-27_144022/input_manifest.json`
- `data_translated/雜談/*.bilingual.json`
- `data_memory/雜談/*.stream_summary.json`
- `data_memory/雜談/*.memory.json`
- `data_memory/index/*.json`
- `data_cleaned/雜談/【 #こえていくホロライブ 】急遽！はあ×るしでLIVE感想会【潤羽るしあ⧸ホロライブ】 (2)_(Vocals).json`

---

**報告產生時間**: 2026-06-27  
**稽核者**: AI Subagent（run-scoped verification mode）  
**下次稽核建議**: 依同一組 sample 條件重跑 `run_id` 比對修補前後差異
