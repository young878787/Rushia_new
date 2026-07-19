# LightRAG RAG 評分全數 `parse_error`：根因分析與修正計劃

日期：2026-07-18  
狀態：分析完成，待實作  
範圍：`rushia_rag_eval` benchmark request、answer contract、scoring/reporting 與 staged rerun  
不在本次範圍：修改 LightRAG 圖譜、重建 `data_memory`、覆寫 frozen dataset、直接重跑 300 筆 baseline

## 1. 結論

`rag-eval-v1-baseline-003` 不能解讀成「LightRAG 的答案 F1 真的是 0」。這次是一次 **answer contract 失效的 benchmark run**：

- 300/300 筆 `/query/data` retrieval request 成功。
- 300/300 筆 `/query` answer request 也成功取得 HTTP response。
- 但 300/300 筆 answer request 都以 `response_type="Multiple Paragraphs"` 送出，且 request query 內沒有要求 closed-slot JSON。
- LightRAG 因而回傳一般自然語言或 Markdown；300 筆中沒有任何一筆 response 是可直接解析的 JSON object。
- runner 的 strict parser 正確地拒絕這些 prose responses，後續 effective score 把每筆失敗記為 `fn`，最終全部成為 `0.0000`。

因此主要根因不是 300 個不同的知識錯誤，而是同一個 request/response contract mismatch 被 300 個 case-mode runs 重複放大。

目前工作樹已存在一個尚未經 live spike 證明的候選修正：`runner.py` 會把 JSON 規格接到 answer query，並改用 `response_type="Valid JSON object only"`。它通過現有 focused unit tests，但 `baseline-003` 的 artifacts 明確顯示該次長時間執行使用的是舊的 in-memory runner；不能用目前檔案內容反推該 run 已套用修正，也不能直接把候選修正視為已完成。

另有兩項獨立問題必須分開處理：

1. `mode_lift` 在 answer 全數不可評分時仍顯示 `scorable`，容易把「失效 run 的 0 減 0」説讀成有效比較。
2. evidence crosswalk 只有 94/180 matched，86/180 not scorable；即使 answer parse 修好，evidence/readiness 仍不會全綠。

## 2. 已驗證證據

### 2.1 `baseline-003` artifact profile

來源：`reports/rag_eval/rag-eval-v1/rag-eval-v1-baseline-003/`

| 檢查項 | 結果 | 判讀 |
|---|---:|---|
| case-mode runs | 300 | 60 pairs、120 language questions 展開後的執行列數，不是 300 題 |
| retrieval endpoint success | 300/300 | `/query/data` transport/runtime 正常 |
| answer endpoint success | 300/300 | `/query` transport/runtime 正常 |
| answer parse success | 0/300 | answer schema boundary 全數失敗 |
| `parse_error` | 300/300 | 與 summary taxonomy 一致 |
| request `response_type="Multiple Paragraphs"` | 300/300 | 明確要求 prose 格式 |
| request 含 structured JSON instruction | 0/300 | answer endpoint 沒收到 closed-slot contract |
| response 本身是 JSON object | 0/300 | strict parser 沒有可接受的輸入 |
| answer 帶 references | 160/300 | 部分 retrieval evidence 仍被保留，不等於 answer 可評分 |

300 筆失敗平均分布在兩個 track、兩個 suite 與各自 modes；不是單一語言、單一 mode 或單一 case 的局部故障。

### 2.2 實際資料流

```text
frozen question case
  ├─ /query/data + original question
  │    └─ HTTP 200，保留 chunks/references
  └─ /query + original question + response_type=Multiple Paragraphs
       └─ HTTP 200，自然語言/Markdown response
            └─ parse_answer_payload()
                 └─ strict standalone JSON check 失敗
                      └─ scoreability=not_scorable
                           └─ effective fn=1、effective F1=0
                                └─ mode lift 顯示 0.0000
```

這條控制流顯示：transport success、retrieval success、answer format success 與 semantic correctness 是四個不同 gate。現有 preflight 只證明前兩層可呼叫，沒有證明 answer format contract 可成立。

### 2.3 現有 scorer 並非主要根因

`score_case()` 對 parse failure 採取以下語義：

- conditional metrics 排除不可解析回答，因此為 `n/a`；
- effective metrics 把失敗視為未答中，因此為 0；
- error taxonomy 保留 `parse_error`。

這個 fail-closed 行為符合 deterministic、non-AI final scoring 的目標。若改成從 prose 猜測 slot value，會讓 parser 同時扮演另一個不透明 judge，破壞可重現性。因此應修 request contract 與 run validity gate，不應放寬 parser 去挖自然語言答案。

## 3. 根因與次要缺口

### RC-1：answer request 與 parser contract 相反（已證實，主因）

runner 要求輸出 closed-slot JSON：

```json
{
  "answer_text": "readable answer",
  "answers": [
    {
      "slot_id": "declared slot id",
      "values": [],
      "reference_ids": []
    }
  ]
}
```

但該 run 實際向 LightRAG 要求 `Multiple Paragraphs`，沒有傳入上述 schema、slot IDs 或 JSON-only instruction。上游按要求回 prose，下游按另一份 contract 拒絕，兩邊各自合理，但整體 pipeline 必然失敗。

### RC-2：長時間 run 缺少 code/contract provenance（已證實）

artifact 完成前，工作樹中的 runner 已出現 structured-answer 候選修改；但 300 筆 raw requests 全部仍是舊格式。合理解釋是 benchmark process 啟動後已載入舊 module，之後檔案修改不會改變該 process 的 in-memory code。

現有 `run_manifest.json` 有 dataset、OpenAPI 與 KB fingerprint，卻沒有 runner Git/worktree fingerprint、answer contract version 或 request-template hash。結果是 artifact 無法單靠 manifest 證明到底執行哪版 request builder。

### RC-3：preflight 只測 endpoint readiness，沒測 answer schema readiness（已證實）

`runtime_readiness.ready=true` 的三個 probes 都打 `/query/data`。這能證明 mode 與 retrieval endpoint 可用，不能證明 `/query` 會依 closed-slot schema 回 JSON。因此 preflight 綠燈後仍可能讓 300 筆一起 parse fail。

### RC-4：`mode_lift` 的顯示語義不足（已證實）

`calculate_mode_lift()` 只要 naive 與 comparison mode 有成對 rows，就會用 effective F1 相減並標成 `scorable`。當兩邊全是 parse failure 時，數學上仍可算 `0 - 0 = 0`，但這不是可用的 retrieval/answer quality 比較。

應保留 effective failure penalty，但 report 需增加 run/arm validity gate；至少在任一比較臂沒有可解析答案時，把 lift 標成 `not_scorable: answer_contract_failure`。

### RC-5：frozen question 的語意品質 gate 有缺口（已證實，但非 300 parse 主因）

目前 60 pairs 中有 2 筆 `source_original` question 完全等於某段 evidence 原文，其中包含 `pair-local-001`。它在 request 中看起來像逐字稿，不是問題；同一 pair 的 `translated_zh_tw` 才是清楚問句。

目前 validation 只確認 question 非空、schema/provenance/gold leakage 等 contract，沒有擋住 `question == evidence.text`。此外 frozen artifact 記錄 `review_status="skipped"`。這不會造成 JSON parse failure，但會污染修正後的 source-original benchmark 結果，必須在 full rerun 前補 gate 或完成人工 review。

### RC-6：evidence crosswalk 仍有獨立 blockers（已證實）

`crosswalk_report.json` 顯示：

- total evidence：180
- matched：94
- not scorable：86
- `memory_to_projection` breakpoint：80
- `projection_to_live_inventory` breakpoint：6

這與 answer parse 是不同軸。parse 修正後可以先得到 answer metrics，但 full readiness 與 evidence metrics 仍應維持 fail-closed，直到 crosswalk 補齊或明確定義 answer-only benchmark scope。

## 4. 修正方向決策

### 4.1 保留的邊界

- 保留 strict standalone JSON parser。
- 保留 raw request/response lossless artifacts。
- 保留 `/query/data` 與 `/query` 分開呼叫，避免 retrieval trace 與生成答案混在一起。
- 不把 frozen `accepted_values` 放進 prompt；只可公開 slot ID、required 與 answer type。
- 不修改 LightRAG graph、canonical memory 或 frozen dataset 來掩蓋這次 runtime contract 問題。

### 4.2 不直接採用「把格式指令接到 query」作為最終方案

目前候選修正把 JSON instruction 接在 semantic query 後面。它可能讓 answer endpoint 的 retrieval 階段也吃到 schema、slot ID 與英文格式文字，造成 query embedding、keyword extraction 或 graph retrieval 被污染；這會讓 `/query/data` 與 `/query` 不再針對完全相同的語意問題。

OpenAPI 已提供 `user_prompt`，其用途是覆寫 query 的生成 prompt。實作時應優先驗證下列 separation：

- `query`：維持 frozen question 原文，作為 retrieval semantic input。
- `user_prompt`：承載 JSON-only、closed-slot schema 與 declared public slots。
- `response_type`：只作格式提示，不把任意字串視為 schema enforcement。

在改碼前先用 `only_need_prompt=true` 檢查 LightRAG 1.5.4 實際組出的 final prompt，確認 context、question、slot contract 都存在，且 gold values 不存在。若 live 版本的 `user_prompt` 語義不足，再選擇最小替代方案；不可在未檢查 generated prompt 前直接假設。

## 5. 分階段實作計劃

### Phase 0：封存失敗 run，禁止覆寫

1. 保留 `rag-eval-v1-baseline-003` 作為 incident evidence。
2. 後續每次 spike/pilot/full run 使用新 `run_id`。
3. 在新 manifest 記錄：runner source fingerprint、dirty-worktree flag、answer contract version、request template SHA-256、OpenAPI SHA-256 與 KB semantic fingerprint。

驗收：任一 artifact 都能回答「哪份 dataset、哪份 KB、哪版 request contract、哪份程式碼」產生它。

### Phase 1：建立單一 answer request builder

1. 把 retrieval request 與 answer request 的共同欄位、差異欄位明確拆開。
2. `query` 永遠保留 frozen question，不串接格式指令。
3. 以 `user_prompt` 傳 closed-slot JSON contract；公開 slot metadata，但禁止 `accepted_values`、evidence excerpts 或其他 gold 資料外洩。
4. `response_type` 使用穩定、可記錄的格式值，但不依賴它單獨保證 JSON。
5. 在 answer artifact 額外記錄 `answer_contract_version` 與 template hash。

驗收：同一 case 的 `/query/data` 與 `/query` request 中 `query` 完全一致；只有 answer request 多出 generation-format contract。

### Phase 2：把 answer-schema probe 納入 preflight

依序執行：

1. OpenAPI gate：確認 `/query` 仍支援 `user_prompt`、`only_need_prompt`、`response_type` 與必要 modes。
2. Prompt assembly gate：用 `only_need_prompt=true` 取回 server 組出的 prompt，驗證 question、context placeholder/內容、所有 declared slot IDs 與 JSON-only contract 都存在，且沒有 gold leakage。
3. One-case live gate：挑一筆核准 case，實際呼叫 `/query`，必須成功 parse 並通過 `validate_answer_payload()`。
4. 若任一步失敗，停止 run，不建立 300 筆執行計劃。

驗收：preflight 不只回 `runtime_ready`，還要明確輸出 `answer_contract_ready=true`；否則 `run` fail closed。

### Phase 3：強化 error taxonomy 與 report validity

1. 區分 transport/HTTP error、non-JSON format error、JSON schema error、unknown/duplicate slot error 與 semantic zero score。
2. 新增 run-level `answer_contract_status` 與 parse success rate。
3. mode lift 只有在兩個比較臂都通過 answer-contract gate 時才標 `scorable`。
4. report 同時呈現：endpoint success、parse success、schema success、semantic score；不可只顯示最終 0。
5. effective F1 可繼續把個別 runtime failure 記為 0，但 100% systemic contract failure 必須讓整體 comparison `not_scorable`。

驗收：用 `baseline-003` 重新執行純離線 score/report 時，應明確顯示 `not_scorable: answer_contract_failure`，不再把四列 lift 標成可評分。

### Phase 4：補 frozen question semantic gate

1. validation 新增 `question == evidence.text/zh_tw_text` 的 exact-match blocker。
2. 增加近似逐字稿檢查，只進 review queue，不自動改題。
3. 重新檢查已知 2 筆 exact-match cases。
4. full baseline 前，要求 review decisions 對這些 blocker 有明確 edit/reject；不得用 `review_status=skipped` 直接通過。

驗收：source-original 與 translated track 都是可直接詢問的問題，且仍對應同一 `pair_spec` 與 evidence provenance。

### Phase 5：分離並修復 evidence crosswalk

1. 對 80 筆 `memory_to_projection` 與 6 筆 `projection_to_live_inventory` 分別輸出 case/evidence 清單。
2. 先確認缺失是 projection handle 沒生成、handle 未保留，或 live inventory 版本不同。
3. 若本輪只驗 answer correctness，manifest/report 必須標成 answer-only，evidence/readiness 不得偽裝成可評分。
4. 若目標是完整 baseline，需在 full run 前讓 crosswalk 達到計劃書既定門檻。

驗收：answer scoreability 與 evidence scoreability 各自有獨立 status、reason 與 count reconciliation。

### Phase 6：gated rerun，不直接重跑 300 列

| Gate | Pair 組成 | Case-mode runs | Go 條件 |
|---|---|---:|---|
| one-case probe | 1 筆已審核 case、其必要 modes | 依 suite 而定 | parse/schema 100% 成功 |
| 4-pair spike | 2 local + 2 global，兩個 tracks | 20 | 20/20 parse/schema 成功；無 gold leakage；query 未被格式文字污染 |
| 12-pair pilot | 6 local + 6 global，兩個 tracks | 60 | answer contract 100% 成功；report gate 正確；錯誤 taxonomy 可解釋 |
| 60-pair baseline | 30 local + 30 global，120 questions | 300 | 前三 gate 全過；使用新 run ID；crosswalk scope 已定案 |

任何 gate 出現 systemic parse/schema failure，立即停止擴大，不靠 retries 重複呼叫相同錯誤 contract。

### Phase 7：新增分流的 operational LOG 與狀態紀錄

目前題目建立流程只有 terminal progress 與 `workspace` 內的資料 artifacts；benchmark 雖有 `run_progress.json`，但它只保留最新快照，並與評分報告放在同一 run directory。兩者都不足以回答「哪個階段何時開始、嘗試幾次、在哪一筆失敗、失敗後留下哪些 artifacts」。

LOG 應與 canonical dataset、workspace drafts、raw QA 與正式 reports 分離，固定使用兩個不同 roots：

```text
logs/rag_eval/
├─ question_generation/
│  └─ <dataset_id>/<generation_id>/
│     ├─ status.json
│     ├─ events.jsonl
│     ├─ provider_calls.jsonl
│     └─ summary.md
└─ benchmark_runs/
   └─ <dataset_id>/<run_id>/
      ├─ status.json
      ├─ events.jsonl
      ├─ provider_calls.jsonl
      └─ summary.md
```

兩條 LOG 流不得共用同一檔案，也不得把題目 generation ID 當成 benchmark run ID。各 pipeline root 可額外維護一個原子更新的 `latest.json`，只記錄最近一次 execution path，不複製事件內容。

#### 7.1 題目建立 LOG

`question_cli new|build|validate|freeze` 都寫入 `question_generation/<dataset_id>/<generation_id>/`，同一 generation 的多個 CLI invocation 以 `invocation_id` 區分，事件採 append-only：

- lifecycle：`command_started`、`command_succeeded`、`command_failed`、`command_blocked`。
- source：snapshot 建立、source count、category/file/segment eligibility counts、semantic hash。
- generation：local/global phase、目前 pair、source-original candidate、translated candidate、attempt/retry counts。
- validation：schema/provenance/gold-leak/semantic-question issue counts。
- review/freeze：pending/approve/edit/reject counts、freeze blocker、frozen artifact refs。
- provider ledger：provider/model、call purpose、attempt、latency、finish reason、token usage（若 provider 有提供）、success/error type。

題目 LOG 不保存 API key，也不重複寫入完整 evidence、accepted values、完整 prompt 或完整 provider response。這些 canonical/draft 資料仍由 workspace artifacts 管理；LOG 只記 IDs、counts、hashes、bounded redacted error 與 artifact paths，避免讓 LOG 變成第二份 gold source。

#### 7.2 Benchmark 測試 LOG

`benchmark_cli preflight|run|score|report|evaluate` 寫入 `benchmark_runs/<dataset_id>/<run_id>/`，事件至少涵蓋：

- preflight：OpenAPI、KB fingerprint、runtime readiness、answer-contract readiness。
- crosswalk：matched/not-scorable counts 與 breakpoint taxonomy。
- execution：planned/completed/remaining case-mode runs、active concurrency、heartbeat、endpoint status counts。
- answer contract：parse success、schema success、format/schema error counts。
- scoring/reporting：scoreable/not-scorable groups、mode-lift gate、summary/report artifact refs。
- provider ledger：endpoint、mode、case ID、attempt、latency、HTTP status、bounded error；不得記 API key。

現有 report run directory 仍保存 `raw_qa.jsonl`、`score_results.jsonl`、`run_manifest.json` 與最終 `run_progress.json`，作為可重現 artifacts。新的 benchmark LOG 是執行期間的 observability stream；完成時把最終 `status.json` hash/path 寫回 manifest，而不是把 raw QA 再複製一份到 `logs/`。

#### 7.3 共用 event/status contract

`events.jsonl` 每列至少包含：

```json
{
  "schema_version": 1,
  "sequence": 12,
  "timestamp": "2026-07-18T10:00:00Z",
  "pipeline": "question_generation | benchmark_run",
  "dataset_id": "rag-eval-v1",
  "execution_id": "generation_id or run_id",
  "invocation_id": "unique CLI invocation id",
  "command": "build | run | score | ...",
  "phase": "candidate_generation | execution | scoring | ...",
  "state": "started | running | succeeded | failed | blocked",
  "completed": 10,
  "total": 60,
  "elapsed_ms": 1234.5,
  "counts": {},
  "latest_item": {},
  "error": null,
  "artifact_refs": []
}
```

規則：

- `events.jsonl` append-only；`sequence` 在單一 execution 內單調遞增。
- `status.json` 只保存最新狀態，以 temporary file + atomic replace 更新。
- `summary.md` 採 summary-first：先列最終狀態、主要錯誤、counts 與 artifacts，再列 phase timeline；不放大量 raw payload。
- worker threads 不直接競爭寫檔；由單一 sink/aggregator 排序寫入，確保 JSONL 不交錯破損。
- 即使 command 中途 exception，也要在 `finally` 寫入 `failed/blocked` terminal event 與最後 `status.json`。
- `--no-progress` 只停用 terminal progress bar，不停用 persistent LOG。
- LOG 是觀測紀錄，不是恢復流程的 source of truth；題目狀態仍以 workspace/manifest 為準，benchmark 結果仍以 report artifacts 為準。
- 預設 `--log-root logs/rag_eval`，允許顯式指定其他安全路徑；所有 dataset/generation/run IDs 仍套用既有 path-safety validation。

#### 7.4 LOG 驗收門檻

- 建立題目後，只在 `question_generation` 出現該 generation 的 LOG，不得寫進 `benchmark_runs`。
- 執行測試後，只在 `benchmark_runs` 出現該 run 的 LOG，不得混入 question provider calls。
- 成功、validation blocker、provider error、parse error 與未捕捉 exception 都有 terminal event。
- `status.json`、`events.jsonl`、terminal summary 與 canonical artifacts 的 totals 完全一致。
- `--no-progress` 下仍會產生完整 persistent LOG。
- LOG 掃描不得出現 API key、authorization header、accepted values、完整 evidence 或未遮蔽 raw provider payload。
- 重複執行同一 generation 的 `build/validate/freeze` 會 append 新 invocation，不會截斷舊事件；重複使用已有 benchmark `run_id` 則沿用既有 fail-closed overwrite 規則。

## 6. 預計修改範圍

實作階段預計只需最小修改下列邊界：

- `rushia_rag_eval/runner.py`：answer request builder、contract metadata、parse taxonomy。
- `rushia_rag_eval/benchmark_cli.py`：preflight gate、manifest provenance、staged run 入口。
- `rushia_rag_eval/lightrag_client.py`：若目前 validator 未完整保留/驗證 `user_prompt` 與 `only_need_prompt`，補最小支援。
- `rushia_rag_eval/scoring.py`：mode-lift validity gate。
- `rushia_rag_eval/reporting.py`：分層呈現 endpoint/parse/schema/semantic status。
- `rushia_rag_eval/dataset_builder.py` 或 `schemas.py`：question-evidence exact-match blocker。
- `rushia_rag_eval/progress.py` 或新的小型共用 log sink：統一 redaction、append-only events、atomic status 與 summary projection。
- `rushia_rag_eval/question_cli.py`：接入 question-generation lifecycle/provider/status events。
- `rushia_rag_eval/benchmark_cli.py` 與 `runner.py`：接入 benchmark lifecycle、heartbeat、answer-contract 與 scoring events。
- 對應的 runtime、scoring、question workflow focused tests。

不應修改：LightRAG graph contents、`rag_storage`、canonical `data_memory/index`、`baseline-003` raw artifacts。

## 7. 測試與驗收矩陣

### Unit / contract tests

- answer request 的 `query` 與 frozen question byte-for-byte 相同。
- `user_prompt` 含全部 public slot IDs/types，不含任何 accepted value。
- 純 prose、Markdown fence、多 JSON objects、duplicate keys 仍被 strict parser 拒絕。
- 合法 closed-slot JSON 通過 parser 與 schema validator。
- 缺 slot、未知 slot、重複 slot、錯誤 value type 分別落入可辨識 taxonomy。
- 100% parse failure 的 mode lift 為 `not_scorable`。
- 混合少量個別 runtime failures 時，conditional/effective metrics 保持原定語義。
- `question == evidence text` 被 dataset validation 擋住。
- question-generation 與 benchmark events 寫入不同 roots，且 sequence 單調遞增。
- atomic `status.json` 更新失敗時不留下半份 JSON 或 `.tmp` 殘留。
- redaction 會遮蔽 API key、authorization、provider raw secrets 與 gold-bearing fields。

### Integration tests

- `only_need_prompt` 能證明 server 最終 prompt 含 context、question 與 answer contract。
- one-case response 可直接由 strict parser 解析，不需 post-hoc prose extraction。
- `/query/data` 與 `/query` 使用相同 semantic query。
- artifacts 不寫入 API key、gold values 或未遮蔽敏感設定。
- `--no-progress` 不顯示 terminal bar，但兩條 workflow 仍各自寫入 persistent LOG。
- provider/validation/parse exception 都會留下 final failed/blocked event 與可讀 summary。

### Artifact reconciliation

- run summary 的 total = success + partial + failed。
- endpoint success count、parse success count、schema success count與 error taxonomy 可逐筆回查 raw JSONL。
- pairs、questions、mode 展開列數分開計數：60 pairs、120 questions、300 full case-mode runs。
- 新 run 不覆寫舊 run，且 manifest fingerprints 可重現。
- question LOG totals 可與 generation/workspace artifacts reconciliation；benchmark LOG totals 可與 raw QA/score/report reconciliation。

## 8. Go / No-Go 最終門檻

只有同時滿足以下條件，才允許產生新的 full baseline：

- answer contract preflight 通過。
- 4-pair spike 與 12-pair pilot 的 parse/schema success 皆為 100%。
- frozen question exact-match blockers 已清零或被明確 reject。
- report 不再把 systemic contract failure 顯示為 scorable lift。
- answer-only 或 full evidence scope 已在 manifest 明確定案。
- 若宣稱 full benchmark ready，crosswalk/readiness 必須符合既定 evidence gate；否則只能標示 answer-only。
- 新 run 使用新 ID，保留 `baseline-003` 作為失敗對照。
- question-generation 與 benchmark LOG 已分流，且所有 gate failures 都有可回查的 terminal event、status snapshot 與 artifact refs。

## 9. 本次分析驗證紀錄

- 直接解析 `baseline-003` 的 300 筆 `answer_results.jsonl`：確認 endpoint success 300、native JSON 0、structured instruction 0、`Multiple Paragraphs` 300。
- 對照 `raw_qa.jsonl`、`score_results.jsonl`、`run_manifest.json`、`crosswalk_report.json` 與 `summary.md`，完成 count reconciliation。
- 對照 OpenAPI：`QueryRequest` 支援 `user_prompt`、`only_need_prompt` 與 `response_type`。
- 檢查目前 working tree 的 structured-answer 候選修改；它不在該次 run 的 raw requests 中。
- 檢查目前 observability：question generation 只有 terminal progress；benchmark 只有 report 目錄內的最新 `run_progress.json`，尚無分流的 append-only lifecycle LOG。
- 執行 focused tests：`python -m unittest tests.test_rushia_rag_eval_runtime tests.test_rushia_rag_eval_scoring`，20 tests passed。
- `pytest`/`uv run pytest` 在目前環境不可用，原因是 pytest 未安裝；已使用專案可用的 `unittest` fallback 完成 focused 驗證。
