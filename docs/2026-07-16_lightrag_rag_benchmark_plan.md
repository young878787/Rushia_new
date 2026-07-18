# LightRAG 測試集與檢索模式對照評測計劃（收斂版）

## 1. 文件狀態

- 建立日期：2026-07-16
- 收斂日期：2026-07-17
- 狀態：實作前 contract 已收斂；Phase 0 gates 尚未實作與驗證
- 建議模組：`rushia_rag_eval`
- 最終目標：60 個 paired question concepts，形成 `source_original` 60 題與 `translated_zh_tw` 60 題，共 120 個 language-specific cases
- 第一個實作里程碑：4-pair contract spike；不是直接生成 60 pairs
- 明確邊界：不修改 `lightrag_memory_sync.py`、LightRAG server、`rag_storage/`、Graph schema、live graph、`data_memory/index/` 或 canonical translation-memory artifacts

本文件取代先前把題庫生成、完整 60-pair baseline、Evidence-F1、readiness 與 workspace lifecycle 同時視為第一階段完成條件的版本。後續實作以本收斂版的 gates、切片與完成定義為準。

## 2. 最終決策

1. `data_cleaned` 原始檔案與 segment 是 gold provenance source；`data_memory`、LightRAG graph 與 projection 都只是 linking hint 或受測 read model。
2. 題庫建立與正式測驗分成兩個 CLI：
   - `rushia_rag_eval.question_cli`：source snapshot、建題、驗證、人工決策、freeze。
   - `rushia_rag_eval.benchmark_cli`：preflight、唯讀 query、score、report。
3. 最終 benchmark 維持 60 pairs：每個 language track 各 30 local + 30 global；但先通過 4-pair spike 與 12-pair pilot 才可擴到 60 pairs。
4. `naive` 是 vector-only baseline；`mix` / `global` 是 graph-assisted modes。兩者差值稱為 **mode lift**，不可直接宣稱是純 graph 因果貢獻。
5. 最終 correctness 不使用 AI judge。主分數只接受 deterministic、closed structured answer slots；任意 free-text 摘要只作 smoke / 診斷，不進 headline score。
6. OpenCode Go `deepseek-v4-pro` 只用於 translation draft、candidate question 與 candidate gold；所有 gold、accepted values、pair semantics 都需人工核准後 freeze。
7. Evidence-F1、gold retrieval Recall@K 與 readiness 必須先通過 source-to-LightRAG crosswalk gate；缺 crosswalk 時明確標記 `not_scorable`，不可猜測、補 0 或重配權重。
8. `/query/data` 與 `/query` 是兩次獨立呼叫。前者量 retrieval probe，後者量 answer/citations；不得假設兩次 retrieval trace 完全相同。
9. `global` timeout / error 如實記錄；`mix` 只作診斷，不可替代 `global` 主結果。
10. 所有 run 保存 raw request、raw response、references、parsed output、typed error 與可重算 score；報告不得只留總分。

## 3. 原計劃的矛盾與收斂方式

| 原計劃問題 | 為何會影響實作或結論 | 收斂後決策 |
|---|---|---|
| 把 `naive` 對 `mix/global` 稱為 Graph-off/on 因果比較 | modes 同時改變 keyword extraction、context composition、retrieval path 與可能的 LLM 行為，差值不只來自 graph | 對外可保留「Graph 前後」口語，但指標與報告一律命名 `mode_lift`；若未來需要因果結論，另做相同 pipeline 的真正 graph ablation |
| 不用 AI judge，卻要對任意 free-text 做 Fact-F1 | JSON 格式只能保證結構，無法把任意同義自然語句可靠映射成 gold fact | v1 只評 closed answer slots：`scalar`、`set`、`numeric`、`boolean`、`ordered_list`；只用 frozen `accepted_values` 與 deterministic normalization |
| 兩個 language tracks 各自獨立出題，卻把分數差當 paired language delta | 獨立題目會混入措辭、難度與範圍差異，無法隔離語言效果 | 先 freeze 共用 `pair_spec`（intent、slots、facts、evidence），再渲染兩個語言表面；人工 gate 必須確認語意與回答範圍等價 |
| Evidence-F1 是 readiness 的 25%，但 crosswalk 未定義 | 目前 LightRAG 文件來源是 `data://memory|triple|entity|event/<id>`，不是直接的 `data_cleaned` segment；跑完整 benchmark 仍可能全部 `not_scorable` | Phase 0 先建立並量測 crosswalk；未過門檻不得實作 readiness headline |
| 只看 `/health` 與 document counts 就宣稱 frozen source 對應 live KB | `processed=128` 無法證明這 128 documents 正是題目 evidence 所在的 projection generation | preflight 增加唯讀 document inventory，保存 live KB fingerprint；每題 evidence 必須先通過 KB inclusion gate |
| 把 `/query/data` trace 當成 `/query` 回答的同一次 retrieval | 兩個 endpoint 會各自執行 request；provider、cache 或 keyword generation 可造成差異 | retrieval score 與 answer/citation score 分開；只把 `/query` 自帶 references 綁到回答 |
| `build_input_manifest()` 整份 JSON hash 被當成穩定 source identity | manifest 包含 `generated_at`，而且目前 top-level 只保存 `limit_segments_per_file`；重跑相同來源也可能有不同 file hash | raw manifest SHA 只代表該 frozen file；另建排除時間欄位的 `source_semantic_hash`，包含三種 limits、相對路徑、fingerprints、segment UID 與 text hash |
| 一開始就要求 60 approved pairs、雙語、雙 mode、完整報告 | 在 schema、parser、crosswalk 與 live query contract 尚未證明前，會把錯誤放大成大量人工返工 | 4-pair contract spike → 12-pair pilot → 60-pair baseline，逐 gate 擴充 |
| 固定要求從 10 檔補足 30 個 global pairs | sampled universe 不一定存在足夠、可證實且不重複的跨來源 facts，可能形成無限補題 | 先產生 `feasibility_report.json`；不足時 fail with shortfall，不可降低 evidence gate 或無限重試 AI |
| 把一次 latency 當可比較效能 | cache、mode 執行順序與 provider 抖動會主導單次 latency | v1 latency 只作診斷；mode 順序 counterbalance、記錄 cold/warm 狀態。要做效能結論時另跑重複測量 |

## 4. 已確認的目前 contract

### 4.1 Source sampling

既有入口：

```powershell
uv run translation_memory_pipeline.py `
  --input-dir data_cleaned `
  --category 雜談 `
  --limit-files 10 `
  --limit-segments-per-file 10
```

`translation_memory_pipeline.py` 是 wrapper，真實 sampling owner 是 `rushia_memory.manifest.build_input_manifest()`，由 `rushia_memory.cli.run_translation_memory_sample()` 呼叫。

目前 selection contract：

- `--limit-files`：依 discovery 順序取前 N 個檔案。
- `--limit-segments-per-file`：每個檔案最多取 N 個合格 segments。
- `--limit-segments`：跨檔案全域上限。
- 排除空文字、`punctuation_failed`、template、`skip_for_downstream`、outlier、無效 translation priority 與 glossary-dump translation guard。
- selected segment 具 `source_path`、`input_fingerprint`、`segment_index`、`segment_uid`、`text` 與 source cleaning metadata。

`question_cli source` 只委派 `build_input_manifest()`，不得呼叫完整 translation-memory pipeline，也不得寫 canonical translated/memory/index roots。

### 4.2 Current LightRAG read-only surface

2026-07-17 唯讀確認：

- `/health` 回 `healthy`。
- pipeline idle，`busy=false`、`destructive_busy=false`、`pending_enqueues=0`。
- documents 為 `processed=128`、`failed=0`、`all=128`。
- `QueryRequest.mode` 支援 `local`、`global`、`hybrid`、`naive`、`mix`、`bypass`。
- 本計劃使用 `query`、`mode`、`response_type`、`top_k`、`chunk_top_k`、`max_total_tokens`、`include_references`、`include_chunk_content` 與 `stream`。

這些是 current snapshot，不是 frozen benchmark identity。正式 run 必須重新 preflight 並保存 OpenAPI schema hash、server metadata、document inventory hash 與 status counts。

## 5. Phase 0：實作前 gates

Phase 0 只做 read-only discovery、schema spike 與 synthetic tests；不生成完整題庫。

### G0：Stable source identity

產出 `source_snapshot/input_manifest.json` 與 `generation_manifest.json`，其中：

```text
source_semantic_hash = SHA256(
  schema_version
  + resolved input/category
  + limit_files/limit_segments_per_file/limit_segments
  + ordered relative source paths
  + source fingerprints
  + ordered segment_uid/text_sha256
)
```

`generated_at` 與 absolute machine-specific path 不進 semantic hash。raw manifest SHA-256 仍保存作檔案稽核。

驗收：相同資料與參數重建得到相同 semantic hash；任一 source content、順序、limit 或 selected segment 改變都會變更 hash。

### G1：Live KB inclusion 與 crosswalk

建立唯讀 document inventory，並嘗試形成：

```text
data_cleaned source + segment
  -> canonical memory/triple/entity/event evidence
  -> data://<type>/<id> projection source
  -> live LightRAG document/reference/chunk
```

產出：

- `live_kb_inventory.json`
- `live_kb_fingerprint.json`
- `evidence_crosswalk.jsonl`
- `crosswalk_report.json`

Gate：

- 4-pair spike 的所有 gold facts 必須 100% 有 source evidence。
- 至少 95% gold evidence 可 deterministic 對到 live document source，否則 Evidence-F1 與 readiness 暫停。
- 無法對到的 evidence 必須列出斷點層級，不得用檔名字串或語意相似度猜測。

### G2：Structured answer scoreability

v1 問題必須宣告 `answer_type` 與 slots：

```json
{
  "question_pair_id": "pair-local-001",
  "suite": "source_local",
  "pair_spec": {
    "intent": "詢問一個可由證據直接支持的偏好",
    "answer_type": "set",
    "slots": [
      {
        "slot_id": "slot-01",
        "required": true,
        "accepted_values": ["沉穩的曲子"],
        "evidence_ids": ["ev-001"]
      }
    ]
  }
}
```

受測回答：

```json
{
  "answer_text": "可讀回答",
  "answers": [
    {
      "slot_id": "slot-01",
      "values": ["沉穩的曲子"],
      "reference_ids": ["1"]
    }
  ]
}
```

規則：

- slot ID 可公開，但 gold values、accepted values 與 evidence 內容不可放進 request。
- 只允許 `exact`、`normalized_exact`、`set_exact`、`numeric_exact`。
- parser 只抽唯一合法 JSON；不得從 free-text 用關鍵字猜 facts。
- 無法自然轉為 closed slots 的摘要題只進 qualitative smoke，不進 Fact-F1 或 readiness。

Gate：synthetic + 4-pair live spike 的 schema parse success rate 必須 100%；否則先修 prompt/response contract，不擴題。

### G3：Paired semantic equivalence

每個 pair 先 freeze 共用 `pair_spec`、fact/evidence IDs、answer type 與 slots，再各自產生 `source_original`、`translated_zh_tw` 的 question wording。

人工 decision 必須確認：

- 兩側詢問相同 facts 與相同回答範圍。
- 兩側沒有額外提示或難度差。
- accepted values 只做語言表面差異，不新增 facts。

未通過 G3 的結果只能稱 language-track comparison，不可計 `paired_language_delta`。

### G4：Global suite feasibility

在 AI 出題前先用 deterministic candidate packs 統計：

- 有多少跨 2 個以上 `source_path` 的 evidence combinations。
- 每組是否有至少 2 個不同 `source_path` 的 evidence；`cross_source_link` 可作為額外 metadata，但不是凍結必要條件。
- 是否能滿足來源覆蓋、重複度與 answer-slot contract。

不足時輸出 shortfall 並停止，不可讓 AI 無限補題或放寬 gold evidence provenance。

## 6. Dataset 設計

### 6.1 Suites

| Suite | 60-pair baseline 配額 | Evidence contract | 受測 modes |
|---|---:|---|---|
| `source_local` | 30 pairs | 單一來源或單一 cluster；每個 slot 有直接 evidence | `naive` vs `mix` |
| `global_cross_source` | 30 pairs | 至少 2 個不同 source paths；每個 slot 各自有 evidence | `naive` vs `global`；`mix` 診斷 |

每個 pair 形成兩個 language-specific cases，所以 60 pairs 共 120 cases。兩個 tracks 分開報分，不平均成單一總分。

### 6.2 Rollout size

| 階段 | Pair 數 | 目的 | 擴充條件 |
|---|---:|---|---|
| Contract spike | 4（2 local + 2 global） | 驗 schema、crosswalk、query、parser、score、raw artifacts | G0-G4 全通過 |
| Pilot | 12（6 local + 6 global） | 驗配額、人工 review、resume、報告與 failure taxonomy | 無 contract blocker；人工返工量可接受 |
| Baseline v1 | 60（30 local + 30 global） | 建第一個 frozen comparison baseline | pilot frozen 且 full matrix 可重跑 |

至少覆蓋 8/10 個 sampled source files、單一來源最多 6 pairs、global 不可重複使用完全相同 evidence set。若 feasibility 不足，調整 source sample 是新的明確 generation，不可偷偷換來源。

## 7. 模組與 artifacts

`data_cleaned` 與 `data_memory` 採相同的 **category-relative hierarchy**。同一份來源必須保留相同的 `<category>/<source_stem>`，不得在 benchmark source snapshot、題庫或 crosswalk 中攤平成單層：

```text
data_cleaned/
  <category>/
    <source_stem>.json

data_memory/
  <category>/
    <source_stem>.stream_summary.json
    <source_stem>.memory.json
  index/
    memory_index.json
    kg_triples_preview.json
    entity_index.json
    event_index.json
    ...
  evaluation/<dataset_id>/
    ...
```

路徑對應 contract：

```text
data_cleaned/<category>/<source_stem>.json
  -> data_memory/<category>/<source_stem>.stream_summary.json
  -> data_memory/<category>/<source_stem>.memory.json
```

- `source_relative_path` 必須包含 category，例如 `雜談/<source_stem>.json`。
- `source_snapshot/` 與 crosswalk 必須保存 category、relative path、source stem、input fingerprint 與 segment identity。
- 自訂 `--input-dir` 仍沿用相同 relative hierarchy；不可只用 basename join，以免不同 category 的同名檔案碰撞。
- 「架構相同」指 category 與 source-relative path 的鏡像關係；artifact 類型不相同。`data_memory/index/` 與 `data_memory/evaluation/` 是 memory/read-model 專屬層，不要求在 `data_cleaned/` 建立同名目錄。

```text
rushia_rag_eval/
  question_cli.py
  benchmark_cli.py
  path_config.py
  workspace_manager.py
  schemas.py
  source_sampler.py
  crosswalk.py
  translation_builder.py
  dataset_builder.py
  opencode_client.py
  lightrag_client.py
  runner.py
  normalization.py
  scoring.py
  reporting.py
  progress.py
  workspace/<dataset_id>/{staging,current,history}/

data_memory/evaluation/<dataset_id>/
  benchmark_manifest.json
  source_snapshot/
  translations.approved.jsonl
  question_pairs.approved.jsonl
  questions.source_original.approved.jsonl
  questions.translated_zh_tw.approved.jsonl
  question_review_decisions.json

reports/rag_eval/<run_id>/
  run_manifest.json
  live_kb_inventory.json
  evidence_crosswalk.jsonl
  retrieval_results.jsonl
  answer_results.jsonl
  raw_qa.jsonl
  score_results.jsonl
  review_queue.jsonl
  summary.json
  summary.md
```

`workspace/`、真實題目、evidence excerpts 與 raw model outputs 不進 Git；tests 只使用 synthetic fixtures。`data_memory/evaluation/` 與 `data_memory/index/` 是不同責任邊界，benchmark 不可寫 index。

## 8. CLI contract

### 8.1 Question CLI

```powershell
uv run python -m rushia_rag_eval.question_cli new `
  --dataset-id rag-eval-v1 `
  --generation-id rag-eval-v1-gen-001 `
  --input-dir data_cleaned `
  --translated-input-dir data_translated `
  --category 雜談 `
  --limit-files 10 `
  --limit-segments-per-file 10 `
  --limit-segments 100 `
  --question-pairs 4
```

子命令：`new`、`source`、`build`、`validate`、`freeze`。

- `new` 同時凍結 `data_cleaned` 的原文 evidence 與 `data_translated` 中相同 segment UID 的 `translation_status=ok` 繁中 evidence；缺檔、fingerprint 或原文不一致必須 fail closed。未通過翻譯審核的 segment 不可進雙語候選池。
- `build` / `validate` 預設續用 current，不重抽 source。
- `build --generate-candidates` 先由原文 evidence 建立共用 `pair_spec` 與 `source_original` 題面，再以凍結的繁中 evidence 獨立產生 `translated_zh_tw` 題面；`translations.draft.jsonl` 必須有每個 pair 一筆草稿與翻譯 evidence hash。不得只把原文題面翻譯成繁中。
- `validate` 不呼叫 AI、不改 draft，只更新 validation report 與未完成 decision template。
- `freeze` 若提供 decision JSON，會套用所有 translation、pair spec 與兩個 tracks 的結構化 approve/edit/reject decision；未提供時保留 current drafts 原樣凍結，並在 frozen artifact 標記 `review_status=skipped`。
- 只有人工 decision JSON 是正式輸入；Markdown 只供閱讀。

### 8.2 Benchmark CLI

```powershell
uv run python -m rushia_rag_eval.benchmark_cli evaluate `
  --dataset-id rag-eval-v1 `
  --run-id rag-eval-v1-spike-001 `
  --base-url http://127.0.0.1:9621 `
  --concurrency 2 `
  --timeout 240 `
  --retries 1
```

子命令：`preflight`、`run`、`score`、`report`、`evaluate`。

- `benchmark_cli` 不接受 sampling/build flags，不修改 frozen dataset。
- `score` / `report` 只讀 raw artifacts，不重新 query。
- partial run 可產生 partial report，但不可標成 baseline。
- progress 只寫 stderr；stdout 保留 machine-readable summary；`--no-progress` 不停寫 logs。

## 9. Read-only runtime contract

允許 endpoints：

- `GET /health`
- `GET /documents/pipeline_status`
- `GET /documents/status_counts`
- `POST /documents/paginated`（只讀 inventory）
- `POST /query/data`
- `POST /query`

禁止所有 document import/delete/reset、cache clear、entity merge/delete 與 graph mutation endpoints。

每題每個 mode：

1. 以相同 query parameters 呼叫 `/query/data`，保存 retrieval probe。
2. 呼叫 `/query`，保存 answer 與該 response 自帶 references。
3. 各自保存 HTTP status、elapsed、raw body、typed error 與 request hash。

共同參數在 run manifest 凍結；實際送出欄位必須先由 current OpenAPI 驗證：

```json
{
  "top_k": 10,
  "chunk_top_k": 5,
  "max_total_tokens": 4000,
  "include_references": true,
  "include_chunk_content": true,
  "stream": false
}
```

mode 執行順序按 pair counterbalance，避免所有題固定先 `naive` 再 graph-assisted。latency 在單次 baseline 只列診斷，不作 readiness 權重。

## 10. Scoring 與報告

### 10.1 Headline metrics

- Answer slot micro/macro Precision、Recall、F1。
- `mode_lift = graph_assisted_f1 - naive_f1`。
- endpoint、parse、schema success rate。
- typed error count/rate。
- conditional F1：只看成功且可評分結果。
- effective F1：runtime/parse/schema failure 以 0 計入。

### 10.2 Evidence metrics

只有 G1 通過才計：

- gold source Recall@K。
- gold evidence coverage。
- citation alignment rate。
- Evidence Precision / Recall / F1。

`/query/data` retrieval evidence 與 `/query` answer citations 分開列，不做跨 endpoint 的強制一對一假設。

### 10.3 Readiness

readiness 不是 contract spike 或 pilot 的必要產物。只有 60-pair baseline、G1 通過且所有組成指標可算時才產生：

```text
RAG readiness index =
  35% graph-assisted effective Answer F1
  25% graph-assisted effective Evidence-F1
  20% gold retrieval recall
  20% global_cross_source effective Answer F1
```

此指數只代表 frozen dataset 上的 benchmark maturity，不代表 production readiness。任一組成項 `not_scorable` 時，整個 index 也是 `not_scorable`。

### 10.4 Raw artifact requirement

每筆 case 必須自含：pair/case ID、track、suite、原始問題、實際 request、mode、raw response、raw references、parsed slots、retrieval probe、latency、error type、TP/FP/FN 與 score。`summary.md` 只作閱讀入口，`raw_qa.jsonl` 與 `score_results.jsonl` 是 lossless truth。

## 11. 實作切片

### Slice 1：Phase 0 contracts

- schemas、path containment、stable semantic hash。
- read-only LightRAG client 與 OpenAPI/preflight。
- live document inventory、crosswalk feasibility。
- 4-pair synthetic/live contract spike。

驗收：G0-G4 有機器可讀結果；任何 blocker 會 fail closed，且 canonical/live state hashes 不變。

### Slice 2：Question workspace 與 pilot builder

- staging/current/history 與 atomic promote。
- translation draft、共用 pair spec、兩個 language renderings。
- structured review decisions、validate/freeze。
- 12-pair pilot。

驗收：interrupt/resume 不覆寫 current；兩個 tracks 語意 gate 通過；所有 frozen slots 都可 deterministic score。

### Slice 3：Runner、score、report

- `/query/data` 與 `/query` 分離記錄。
- counterbalanced modes、bounded concurrency、timeout/retry、typed errors。
- Answer F1、可選 Evidence-F1、mode lift、raw artifacts 與 partial report。

驗收：mock allowlist tests 證明無 mutation method；4-pair live run 可完整重算。

### Slice 4：60-pair baseline

- feasibility 通過後擴到 30 local + 30 global pairs。
- 凍結兩個 language tracks。
- 跑完整 matrix，人工分類負向 lift、citation mismatch、crosswalk gap 與 runtime failures。

驗收：完整 baseline 可由 frozen dataset + raw run artifacts 重算；不修改 GraphRAG、LightRAG documents 或 canonical indexes。

## 12. 驗證重點

- CLI parser/help 與責任邊界。
- 三種 sampling limits 的既有順序與語義。
- `data_cleaned/<category>/<source_stem>.json` 與 `data_memory/<category>/<source_stem>.*.json` 的 category-relative path 鏡像；不同 category 的同名 source 不可碰撞。
- stable semantic hash 排除 `generated_at`，但包含 source/order/limits/segment content。
- source sampling 不觸發 translation-memory pipeline 或 canonical writes。
- path traversal、canonical-root write 與 dataset ID containment fail closed。
- staging 失敗、Ctrl+C、同名 generation、current 已存在時不丟資料。
- pair spec、translation、兩個 tracks、slots 與 evidence IDs 對齊。
- question/gold leakage checks。
- exact/normalized/set/numeric scoring edge cases。
- empty gold 拒跑；empty prediction 正常計 0；parse/runtime errors 分流。
- `/query/data` 與 `/query` artifacts 不互相冒充。
- endpoint allowlist 無 mutation surface。
- raw Unicode、換行、references round-trip 不截斷。
- conditional/effective F1、mode lift 與可選 readiness 可由 per-case counts 重算。
- full run 前後 `data_memory/index/*.json` hashes、LightRAG document inventory/counts 一致。
- logs 不保存 API key、Authorization header 或未遮蔽環境變數。

## 13. 完成定義

### 第一個可實作完成點：contract spike

- 兩個 CLI 可執行並有獨立 help。
- G0-G4 皆有 machine-readable report。
- 4 pairs / 8 language-specific cases 可 freeze。
- 每個 case 可跑 vector-only 與 graph-assisted mode，保存 retrieval/answer raw artifacts。
- closed answer slots 可 deterministic score；無 AI judge。
- canonical indexes 與 live LightRAG documents 未被修改。

### 最終 v1 baseline

- 60 approved pairs，形成兩組各 60 題，共 120 cases。
- 每個 track 30 local + 30 global，且通過來源覆蓋與 feasibility gates。
- 所有 gold facts 回到 frozen `data_cleaned` source evidence。
- G1 通過時提供 Evidence-F1/readiness；未通過則明確 `not_scorable`，不得宣稱 readiness level。
- 報告使用 `mode_lift`，不把 `naive` 對 `mix/global` 說成純 graph 因果效果。
- raw Q&A、score、review queue、failure taxonomy 與 run manifest 完整且可重算。
- full run 前後 GraphRAG、LightRAG documents、`data_memory/index` 與 canonical translation-memory artifacts 均未修改。
