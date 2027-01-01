# 翻譯與記憶整理流程

入口 `python -m rushia_memory run`。決策見 [0002](../decisions/0002-rolling-window-memory.md)、[0008](../decisions/0008-index-without-merge.md)。

## B. 單一來源處理

階段：同步主流程，逐檔處理。

```mermaid
flowchart TD
    Manifest["manifest.build_input_manifest"] --> Resume{"--resume 且已完成？"}
    Resume -- "是" --> Publish["indexing.publish_stream_memory_with_v2_indexes"]
    Resume -- "否" --> Bilingual[["translation.build_bilingual_artifact"]]
    Bilingual --> Organize[["memory_tagger.organize_stream_memory"]]
    Organize --> Windows{"所有視窗成功？"}
    Windows -- "否" --> Fail["❌ 記錄 failure，保留舊產物"]
    Windows -- "是" --> Build["memory_tagger.build_stream_memory_artifact"]
    Build --> Publish
    Publish --> Ok{"三份索引都寫入成功？"}
    Ok -- "否" --> Rollback["❌ 回復舊版本"]
    Ok -- "是" --> Validate["validation.validate_translation_memory_outputs"]
```

之後以 `lightrag_memory_sync.py` 把 `data/memory/index/` 投影到 LightRAG。
