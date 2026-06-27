# Data Quality Remediation Plan — 2026-06-27

> **對應稽核報告**: `docs/data_quality_audit_2026-06-27.md`
> **修補邊界**: 先以 `run_id=2026-06-27_144022` 的已確認問題為準，不先擴張到全 repo 全量重構
> **目標**: 先讓 translation-memory sample run 從「mixed state + 4/5 memory failure」收斂到「5/5 memory 成功且可明確標示 downstream readiness」

---

## 0. 已確認決策

以下決策已確認，後續實作以此版本為準：

1. **`memory_tagger` 先縮輸出，不先做 batch**
   - 先限制輸出數量與內容密度，目標是讓既有流程先穩定通過。

2. **保留 shared artifact 寫回**
   - 繼續寫回 `data_translated/`、`data_memory/`。
   - 不做 quarantine。
   - 改為補 `ready_for_downstream` 與 retry artifact。

3. **runtime failure 寫入 `logs/translation_memory/<run_id>/`**
   - 以 run-scoped artifact 記錄失敗檔、失敗 stage、原因與重試建議。
   - 不混進 `review_queue.json` / `human_review_log.json`。

4. **glossary dump / 感謝觀眾 / 念名單段先做標記與顯示，不先改 source schema**
   - 先在 `rushia_memory` 入口判斷並標記。
   - 標記方向以 `glossary_dump`、`fan_name_rollcall`、`gratitude_dense`、`low_memory_value` 為主。
   - 先避免使用過度武斷的「雜資料」命名。

5. **本輪實作保守**
   - 優先保持不出錯、可正常跑通、可在後續微調。
   - 不先動 `rushia_transcribe`。
   - 不先改 `data_cleaned` schema。

6. **專名一致性延後**
   - 等 `memory_tagger` 與 runtime contract 穩定後再修。

---

## 1. 修補原則

本輪較適合的修補原則：

1. **先修真實瓶頸**：優先處理 `rushia_memory` 內的 `memory_tagger` 長度問題，不先誤改 `rushia_transcribe`
2. **保留 partial artifacts**：不要急著 quarantine 已成功的翻譯層成果，改為補 readiness / retry contract
3. **在正確邊界補防線**：glossary dump / 感謝觀眾 / 念名單類段落的短期防線先落在 `rushia_memory` 入口，先標記與顯示，不先改 source schema
4. **分清兩種 queue**：runtime failure retry 與 human semantic review 不能混用同一份 log/queue

---

## 2. 優先順序總覽

| 優先 | 問題 | 建議責任點 | 預估工時 | 驗收標準 |
|---|---|---|---|---|
| **P0-A** | `memory_tagger` length failure | `rushia_memory/memory_tagger/*` | 4-8 hr | sample run `5/5 memory_status=ok` |
| **P0-B** | readiness / retry contract 不清楚 | `rushia_memory/cli.py`、report/validator、`logs/translation_memory/<run_id>/` | 2-4 hr | runtime failure 可被明確列出，partial artifacts 不再誤用 |
| **P0-C** | glossary dump / gratitude / rollcall 類段落缺少記憶前防線 | `rushia_memory` 入口防線，必要時回補 cleaning 規則 | 2-4 hr | `【 #こえていくホロライブ 】` 類段落不再送翻或至少不再進 memory；感謝/名單段可被標記顯示 |
| **P1-A** | review log metadata freshness | `rushia_memory/indexing.py` / `review.py` | 0.5-1 hr | preserved log metadata 不再看起來像舊資料 |
| **P1-B** | 專名一致性補強（延後） | translation prompt / post-process | 1-2 hr | 非 canonical 名稱漂移再下降 |

---

## 3. P0-A: 修 `memory_tagger` 長度問題

### 3.1 問題理解

本次已確認的主要 failure 是：

- `translation` 成功
- `stream_summary` 成功
- `memory_tagger` 在 4/5 檔案回傳過長 JSON
- provider 給出 `finish_reason=length`
- 尾端 JSON 被截斷，最後 parse fail

這代表真正瓶頸在：

- `rushia_memory/memory_tagger/opencode.py`
- `tag_stream_memory()` 的輸出規模控制
- 不是 `rushia_transcribe/pipeline.py`

### 3.2 較適合的修法

**優先順序建議**:

1. **先縮輸出，不先只拉 token，也不先做 batch**
   - 在 prompt 明確限制 `atomic_notes` / `event_items` / `memory_items` 上限
   - 要模型只保留最重要、最可復用、最有 evidence 的項目
   - 避免它把整場直播拆成過多 note
   - 先以最小變更讓 sample run 穩定通過

2. **只有在縮輸出仍失敗時，再考慮 batch memory tagging**
   - 依 segment window、event candidate、或 summary topic 分批呼叫
   - 每批各自 parse 後再 deterministic merge
   - 這比單純賭 `max_tokens` 更穩

3. **最後才考慮提高 token budget**
   - 將 `memory_tagger` token budget 抽成獨立 env/config
   - 不要直接沿用 translation 的 `TRANSLATION_MAX_TOKENS` 概念

### 3.3 不建議的做法

- 不建議第一步就改 `rushia_transcribe`
- 不建議只把 `max_tokens` 硬拉高後就當修好
- 不建議接受「parse fail 但照寫空殼 memory」當正常完成

### 3.4 驗收標準

- [ ] `run_id` 重跑後 `5/5 memory_status=ok`
- [ ] `llm_diagnostic_count=0`
- [ ] `llm_response_failures.jsonl` 不再出現 `finish_reason=length`
- [ ] 5 份 `.memory.json` 都有非空內容

---

## 4. P0-B: 補 readiness / retry contract，不做 quarantine

### 4.1 問題理解

現在的問題不是「不應寫 artifact」，而是：

- 已成功的 `bilingual.json` 有價值
- 但沒有明確告訴下游「這份檔案是否已完整通過 memory stage」
- runtime failure 只能靠 `stage_errors` / sample report 回推

### 4.2 較適合的修法

**建議方向**:

1. **保留 partial artifacts**
   - `bilingual.json` / `stream_summary.json` / `memory.json` 照寫
   - 不把翻譯成功資料搬去 quarantine

2. **新增顯式 readiness 訊號**
   - 在 sample report 與每檔 output record 明確帶：
     - `memory_status`
     - `ready_for_downstream`
     - `retry_recommended`
   - 必要時也可在 artifact root 加 `ready_for_downstream`

3. **新增 dedicated runtime failure artifact**
   - 例如 `logs/translation_memory/<run_id>/retry_candidates.json`
   - 專門列出失敗檔、失敗 stage、建議重跑原因
   - 錯誤明細保留在同一個 run 的 logs 內，不另外污染 review schema

4. **validator 同步收斂**
   - `memory_tagger_failed` 應被視為 partial / not-ready
   - 不讓下游把它誤判成可直接用的完整資料

### 4.3 不建議的做法

- 不建議把 `review_queue.json` 當 retry queue
- 不建議把 runtime failure 直接寫進 `human_review_log.json`
- 不建議把所有 partial output 直接移出 shared 目錄

### 4.4 驗收標準

- [ ] 每個失敗檔都可從 dedicated runtime artifact 找到
- [ ] 下游不需自行 parse `stage_errors` 才知道能不能用
- [ ] 成功翻譯但失敗記憶的檔案仍可被後續重試重用

---

## 5. P0-C: 補 glossary dump / gratitude / rollcall 類段落的記憶前防線

### 5.1 問題理解

`【 #こえていくホロライブ 】` 的問題證明：

- 現有 `is_template` 機制不是完全沒有
- 但目前規則太窄，會漏掉「無大量頓號、但本質上是 glossary dump」的段落
- 此外像「高密度感謝觀眾」或「長串念名字」段，未必是壞資料，但通常 **memory value 低、很吃輸出預算**

### 5.2 較適合的修法

**短期防線（建議優先）**:

- 在 `rushia_memory` 入口加一層 **structural guard**
- 對疑似 glossary dump / 感謝觀眾 / 念名單段落先做 **標記與顯示**
- 這一層先不要回寫 `data_cleaned`
- 這一層不用回頭依賴重新產生整批 `data_cleaned`

可考慮的訊號：

- 過高的專名/alias 密度
- 長串 glossary-like token 但幾乎沒有正常句法
- 括號別名、片假名、固有名詞高度集中
- `ありがとう` / 感謝語高密度重複
- 大量名字樣 token 串列，但事件/敘事密度很低

**建議標記名稱**:

- `glossary_dump`
- `fan_name_rollcall`
- `gratitude_dense`
- `low_memory_value`

**建議作用方式**:

- 先標記
- 在翻譯與 memory 階段可分別決定：
  - `skip_translation`
  - `skip_for_memory`
  - `needs_review`

其中本輪建議優先採：

- glossary dump：可直接不送翻或不送 memory
- gratitude / rollcall：先標成 `low_memory_value` 或 `skip_for_memory`

**中期修補**:

- 回補 `scripts/cleaning/run_cleaning.py` 的 `R016`
- 讓未來輸出的 `data_cleaned` 更早帶上 `is_template=true`

### 5.3 不建議的做法

- 不建議先回去改 `rushia_transcribe/chunking.py`
- 不建議把所有長段都粗暴視為 template
- 不建議為了這個問題先全面重跑全部 cleaning 輸出

### 5.4 驗收標準

- [ ] `【 #こえていくホロライブ 】` 那類 glossary dump 不再進翻譯或至少不再進 memory
- [ ] 感謝觀眾 / 念名單類段落可在 logs / artifact 內明確看見標記
- [ ] 同類結構性段落能在 sample run 被穩定攔下或降權
- [ ] 正常長段對話不會被大量誤殺

---

## 6. P1-A: 修 `human_review_log` metadata freshness

### 6.1 問題理解

目前更像是：

- `refresh_global_index_artifacts()` 保留舊 `human_review_log`
- 但沒有刷新該 artifact 的 `generated_at`

這會讓使用者誤以為：

- review log 時區錯了
- 或本次 run 根本沒刷新 index

### 6.2 建議修法

二選一即可：

1. **refresh 時更新 preserved log 的 metadata**
2. **將 log 區分為 `created_at` / `updated_at`**

### 6.3 驗收標準

- [ ] preserved `human_review_log` 不再顯示明顯過舊的 `generated_at`
- [ ] 使用者可一眼分辨「舊 log 被保留」和「本次 run 未刷新」

---

## 7. P1-B: 專名一致性補強

這不是本輪第一優先，明確延後到主流程穩定後再做：

- translation prompt 注入 glossary canonical values
- translation 後做較保守的 canonicalization
- 與現有 `memory_tagger` 內的 display-name normalization 對齊

**注意**:

- 先把 `memory_tagger` 穩定度修好，再談細部譯名一致性
- 否則會變成在 partial dataset 上優化次要問題

---

## 8. 這輪明確不建議的修法

以下方向目前不建議作為主方案：

1. **先改 `rushia_transcribe`**
   - 本輪問題核心不在那裡

2. **把 `bilingual.json` 全部 quarantine**
   - 會浪費已成功翻譯的結果

3. **把 runtime failure 寫進 `review_queue` / `human_review_log`**
   - 會混掉 semantic review 與 runtime retry 兩種責任

4. **現在就做 `missing_segment_indices`**
   - sample 跳號目前不足以證明是 upstream data loss

5. **現在就把 glossary / 感謝 / 名單段硬寫回 `data_cleaned` schema**
   - 本輪先在 `rushia_memory` 入口標記，降低 source-of-truth 變更風險

---

## 9. 驗證計畫

建議用同一組 sample 條件驗證修補：

```powershell
python translation_memory_pipeline.py --input-dir data_cleaned --category 雜談 --limit-files 5 --limit-segments-per-file 5 --run-id qa-rerun --no-progress
```

再檢查：

1. `logs/translation_memory/qa-rerun/translation_memory_sample_report.json`
2. `logs/translation_memory/qa-rerun/pipeline_log.jsonl`
3. `logs/translation_memory/qa-rerun/llm_response_failures.jsonl`
4. `data_memory/雜談/*.memory.json`
5. `data_memory/index/*.json`

**本輪最小驗收集**:

- [ ] 5/5 `memory_status=ok`
- [ ] 沒有 `finish_reason=length`
- [ ] glossary dump 不再進翻譯或至少不再進 memory
- [ ] 感謝 / rollcall 類段落有清楚標記
- [ ] partial / retry / ready 狀態能被明確讀出

---

## 10. 建議實作順序

1. `P0-A`：先把 `memory_tagger` 的輸出規模收斂
2. `P0-B`：補 run readiness / retry contract
3. `P0-C`：補 glossary dump 防線
4. `P1-A`：修 review log metadata freshness
5. `P1-B`：再做專名一致性補強

---

**計劃產生時間**: 2026-06-27  
**下次檢視**: `P0-A` 完成後，使用同一組 sample run 重驗
