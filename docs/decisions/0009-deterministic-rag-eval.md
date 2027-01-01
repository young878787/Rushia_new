# 0009 RAG 評測唯讀、題庫凍結、確定性評分

- 狀態：採用
- 日期：2026-07-17
- 來源：`git show d17e1d0^:docs/2026-07-16_lightrag_rag_benchmark_plan.md` §2、§3；commit `e7aa5f0`。事後追溯（2027-01-01）

## 背景

原版計畫用 free-text 算分，同義句無法可靠對應成 gold fact；兩語言各自出題，分數差混入措辭與難度差異。

## 決定

1. 建題（`question_cli`）與評測（`benchmark_cli`）分成兩個 CLI；評測不呼叫任何寫入端點。
2. 主分數只接受確定性的 closed answer slots，不用 AI judge。
3. AI 只產生草稿；gold 與可接受值要人工核准後凍結。
4. 缺 source-to-LightRAG crosswalk 的指標標記 `not_scorable`，不補 0。

## 後果

- 開放式摘要只能當 smoke／診斷，不進 headline score。
