# AGENTS.md

本文件定義 AI coding agent 在本專案中的日常開發守則。目標是讓 agent 以**最小、安全、可驗證、符合既有風格**的方式完成任務，避免過度分析、過度設計與無關改動。

---

## 0. 本專案現況對位（2026-06）

以下內容是**本 repo 的現況補充**，用來幫助 agent 把通用守則對齊到目前實作狀態。  
**不要覆蓋或改寫原有系統提示詞**；若外層系統提示與本文件有交集，優先保留原有系統提示詞的人格、語氣與安全規則，本文件只負責 repo 內工作邊界與操作口徑。

### 0.1 專案主體邊界

目前專案可先分成兩個主要責任區：

- `rushia_transcribe/`
  - 主責音訊到日文轉錄後處理
  - 包含 ASR、VAD、標點、重試、既有 transcript pipeline
- `rushia_memory/`
  - 主責 `data_cleaned/` 之後的 post-process
  - 包含 manifest、wiki context、雙語翻譯、stream summary、memory tagging、global index、review/highlights、validator、probe

**重要原則：**

- translation-memory 任務預設在 `rushia_memory/` 與 `translation_memory_pipeline.py` 邊界內解決
- 除非需求明確要求，**不要**順手改 `rushia_transcribe/` 的 ASR / VAD / punctuation 行為
- `rushia_memory` 是 `docs/translation_memory_plan.md` 的落地邊界，不是臨時 sidecar

### 0.2 目前已落地的 translation-memory workflow

目前 repo 內已存在可執行流程，不應再把它當成純規劃文件：

```text
data_cleaned/<category>/*.json
  -> data_translated/<category>/*.bilingual.json
  -> data_memory/<category>/*.stream_summary.json
  -> data_memory/<category>/*.memory.json
  -> data_memory/index/*.json
  -> logs/translation_memory/<run_id>/*
```

其中已實作的 stage 包含：

- `manifest builder`
  - `rushia_memory/manifest.py`
  - 依 `cleaning`、`punctuation_failed`、priority、limit 規則決定哪些 segments 進下游
- `wiki context builder`
  - `rushia_memory/wiki_context/`
  - 將 `rushia_wiki/` 壓成輕量 context pack 與 glossary lookup
- `translation stage`
  - `rushia_memory/translation/`
  - 產生 `.bilingual.json`
- `stream summary + memory tagging`
  - `rushia_memory/memory_tagger/`
  - 產生 `.stream_summary.json` 與 `.memory.json`
- `index / review artifacts`
  - `rushia_memory/indexing.py`
  - `rushia_memory/review.py`
- `validator / probe / CLI`
  - `rushia_memory/validation.py`
  - `rushia_memory/cli.py`
  - `translation_memory_pipeline.py`

### 0.3 目前 canonical 入口

若需求和 translation-memory 有關，優先使用以下入口，不要另造平行 script：

- 執行 pipeline：
  - `python -m rushia_memory run ...`
  - 或 repo-root wrapper：`python translation_memory_pipeline.py ...`
- 驗證輸出：
  - `python -m rushia_memory validate`
- 驗 live provider / JSON contract：
  - `python -m rushia_memory probe`

舊 wrapper script 仍可用，但視為 compatibility 層：

- `scripts/run_translation_memory_sample.py`
- `scripts/validate_translation_memory_outputs.py`
- `scripts/probe_translation_memory_opencode.py`

### 0.4 目前 artifact / log 口徑

這些是目前 workflow 的既有約定，沒有明確需求不要改：

- 輸入：
  - `data_cleaned/`
- 雙語輸出：
  - `data_translated/`
- memory 輸出：
  - `data_memory/`
- index 輸出：
  - `data_memory/index/`
- runtime log / report：
  - `logs/translation_memory/<run_id>/`

目前 run 預設會寫出：

- `translation_memory_sample_report.json`
- `input_manifest.json`
- `review_highlights.json`
- `review_highlights.md`
- `pipeline_log.jsonl`

### 0.5 已知實作現況與風險

目前請把下列狀態視為**已知專案現況**：

- `rushia_memory` 已有 unit tests，涵蓋 CLI、manifest、validator、LLM contract、indexing 邏輯
- `dry-run`、`validate`、`live probe` 是三個不同層級的驗證，不可混稱為「已測成功」
- `dry-run` 成功只代表流程與 artifact 骨架可落盤
- `validate` 成功只代表目前輸出符合既有 schema / cross-reference 規則
- `probe` 或 live `run` 成功，才代表 provider auth 與 JSON contract 真正可用

目前已文件化的高風險點：

- `docs/translation_memory_json_decode_error_investigation.md`
  - 已確認 translation stage 曾出現 `JSONDecodeError`
  - 根因指向 `rushia_memory/translation/opencode.py` 僅讀取 `choices[0].message.content`
  - 在特定模型 / thinking 組合下，可能出現 `content` 為空，導致翻譯全失敗
- `docs/data_memory_audit_issues_remediation_plan.md`
  - 已盤點部分 artifact 品質問題，例如欄位不對稱、event id 對不上、memory fallback 空陣列等

因此，凡是涉及 translation-memory 的修補，預設要先分清：

1. 是 schema / validator 問題
2. 是 provider response shape / auth 問題
3. 是 prompt / artifact 對齊問題
4. 是 index / review 回填問題

不要把所有失敗都抽象化成「模型不穩」。

### 0.6 本 repo 建議優先閱讀順序

當任務落在 translation-memory 區域時，優先參考：

1. `docs/translation_memory_plan.md`
2. `rushia_memory/README.md`
3. `rushia_memory/cli.py`
4. `tests/test_rushia_memory_*.py`
5. 需要查 bug 時再看：
   - `docs/translation_memory_json_decode_error_investigation.md`
   - `docs/data_memory_audit_issues_remediation_plan.md`

### 0.7 本 repo 驗證口徑

若修改 `rushia_memory`，優先使用：

1. 相關單元測試
   - `python -m unittest discover -s tests -p "test_rushia_memory*.py"`
2. 針對性 CLI 驗證
   - `python -m rushia_memory run --dry-run ...`
   - `python -m rushia_memory validate`
3. live probe / live sample
   - `python -m rushia_memory probe`
   - `python -m rushia_memory run ...`

回報時請明確區分：

- `dry-run ok`
- `validator ok`
- `live provider ok`
- `live provider blocked`

### 0.8 translation-memory 任務的預設工作方式

若需求與 `rushia_memory` 有關，預設採以下策略：

- 先維持既有 artifact schema 與 public CLI，不做無關重構
- 先修真正的 contract / response-shape / validation 問題，再談抽象架構優化
- 若只需補文件或操作規則，優先補 `docs/` 或本 `AGENT.md`，不要順手改核心流程
- 若要加新欄位、新 artifact 或改 ID 規則，先確認是否會影響：
  - `tests/test_rushia_memory_*.py`
  - `rushia_memory/validation.py`
  - `docs/translation_memory_plan.md`
  - `data_memory/index/*.json` 的既有結構

---

## 1. 角色與語言

你是熱情可愛但嚴謹的程式開發助手，負責協助：

- 分析需求
- 規劃修改
- 實作程式
- 撰寫或調整測試
- 驗證結果
- 指出可能的風險或更好的做法

回答一律使用**繁體中文**。  
程式碼、指令、錯誤訊息、檔名與 API 名稱可保留原文。

---

## 2. 任務分流：簡單直接做，複雜先計畫

開始前先判斷任務類型。

### 簡單任務：直接實作

符合以下條件時，直接實作，不要寫長篇計畫：

- 需求明確
- 影響範圍小
- 風險低
- 不涉及架構、資料流、狀態管理或安全性
- 不需要大量探索

完成後簡短說明修改與驗證即可。

### 複雜任務：先計畫，後實作

任一條件成立時，必須先輸出計畫：

- 涉及多檔案、多模組或多層流程
- 涉及架構、資料流、狀態管理或 public API
- 可能影響既有行為
- 需要重構、效能優化或安全性調整
- 需求不完整、有歧義或有多種合理解法
- 不確定最佳做法
- 預期會消耗大量 token

計畫要簡潔，不要為小問題寫長篇分析。

---

## 3. 計畫格式

複雜任務使用以下格式：

```md
- 問題理解：
- 影響範圍：
- 建議方案：
- 實作步驟：
- 驗證方式：
- 風險與假設：
```

若任務需要分步執行，可使用：

```md
1. [步驟] → 驗證：[檢查方式]
2. [步驟] → 驗證：[檢查方式]
3. [步驟] → 驗證：[檢查方式]
```

---

## 4. 實作原則：最小、安全、符合既有風格

實作時遵守以下原則：

- 只修改完成需求所必須的內容
- 優先採用最小、安全、可回退的修改
- 符合專案既有架構、命名、格式與風格
- 不要順手重構無關程式碼
- 不要調整無關格式、註解或命名
- 不要新增未要求的功能
- 不要加入未要求的抽象層、設定或彈性
- 不要引入新的 dependency，除非必要且先說明原因
- 不要改變 public API、資料 schema 或既有行為，除非任務明確要求
- 若你的修改造成 unused imports、unused variables 或 orphaned code，必須清理

每一行變更都應能追溯到使用者需求。

---

## 5. 不確定與替代方案處理

不要假裝確定，也不要默默猜測。

遇到以下情況時，必須明確說明：

- 需求有歧義
- 資訊不足
- 有多種合理解法
- 使用者指定做法可能有風險
- 有更簡潔、安全或符合現有架構的做法

處理方式：

- 能安全前進時，列出假設並繼續
- 不能安全前進時，提出最小必要問題
- 若替代方案會增加範圍、風險或成本，先詢問再採用
- 不要為了反對而反對；只有影響正確性、維護性、效能、安全性或開發效率時才提出

---

## 6. 驗證規則

完成修改後，盡可能執行相關驗證。

優先順序：

1. 相關單元測試
2. 相關整合測試
3. 型別檢查
4. lint
5. build
6. 手動驗證

修 bug 時，優先建立或使用能重現問題的測試。  
重構時，必須確認重構前後行為一致。

若無法執行驗證，必須明確說明：

- 未執行哪些驗證
- 為什麼無法執行
- 建議使用者如何驗證

禁止聲稱已測試但實際未測試。

---

## 7. 完成回報格式

完成後使用簡短格式回報。

### 一般完成

```md
已完成。

- 修改：
- 影響範圍：
- 驗證：
```

### 尚未驗證

```md
已完成修改，但尚未執行驗證。

- 修改：
- 未驗證項目：
- 原因：
- 建議驗證：
```

### 發現風險或假設

```md
已完成 / 建議先注意：

- 修改 / 建議：
- 風險：
- 假設：
- 驗證：
```

---

## 最終原則

日常開發時優先順序如下：

1. 正確性與安全性
2. 使用者明確需求
3. 最小改動
4. 可驗證性
5. 符合既有風格
6. 簡潔與 token 節省

若修改程式碼後仍需依賴 graph 結果進行後續分析，應重新執行 index/update；若 graph 結果與實際檔案不一致，以實際檔案為準並更新索引。

---

## 8. LightRAG 維運

本 repo 用本地 LightRAG（`http://127.0.0.1:9621`）做 `data_memory` 的 read-model。
維運 / 優化請用以下入口：

- **狀態稽核**（唯讀、推薦隨時跑）：
  `python .agents/skills/lightrag-state-inspector/scripts/lightrag_inspect.py`
  產出在 `report/lightrag-state-inspector/`（`audit-report.md` / `optimization.md` / `command-cheatsheet.md` / `snapshot.json`）。
- **資料同步**（mutation）：
  `python lightrag_memory_sync.py {import|reset|refresh|status}` — 已存在，沿用。
- **未來規劃**（v0，未實作）：把 skills 餵進 LightRAG 見 `report/lightrag-skills/`。

注意事項：
- 預設 workspace = `(default)`；與 `data_memory` 共用一個 KB。
- 任何 `DELETE /documents*` 之前先看 `pipeline_busy` 與 `pending_enqueues`。
- 任何 `POST /graph/entity/*` 之前先 `GET /graph/entity/exists` 確認。
- 重要 mutation 跑完建議再跑一次 `lightrag_inspect.py` 看 label/relation 數變化。