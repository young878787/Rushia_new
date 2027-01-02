# ASR 轉譯流程

入口 `python transcribe_pipeline.py`。清洗（`scripts/cleaning/`）是之後的獨立步驟。

## A. 單一音檔轉譯

階段：asyncio 主流程；vLLM 與標點為併發 worker，writer 只有一個。

```mermaid
flowchart TD
    Vad["segmentation.vad.vad_detect_segments"] --> Merge["segmentation.chunking.merge_segments_to_chunks"]
    Merge --> Export["segmentation.chunking.export_chunks"]
    Export --> AsrQueue[("transcribe_queue<br/>maxsize=queue_limit")]
    AsrQueue --> Asr[["asr.transcribe_chunk_async（vLLM）"]]
    Asr --> HasText{"有有效文字？"}
    HasText -- "否，未達 vllm_max_retries" --> AsrQueue
    HasText -- "否，已達上限" --> Failed["❌ 保存失敗 chunk"]
    HasText -- "是" --> Punct[["punctuation.add_punctuation_async"]]
    Punct --> Punctuated{"標點成功？"}
    Punctuated -- "否，未達上限" --> Punct
    Punctuated -- "否，已達上限" --> Raw["⚠️ 改用 ASR 原文"]
    Punctuated -- "是" --> Writer["artifacts.output.append_chunk_log_output"]
    Raw --> Writer
    Failed --> Writer
    Writer --> Final["artifacts.output.write_json_outputs"]
    Final --> Verify["artifacts.verification.verify_completeness"]
```

標點用全專案共用的模型（`rushia_model.post_chat`），回應先經 `rushia_model.strip_thinking` 去掉思考內容。

失敗的 chunk 用 `--retry-run` 單獨重跑（`retry_failed.retry_failed_chunks_async`）。
