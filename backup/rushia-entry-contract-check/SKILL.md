---
name: rushia-entry-contract-check
description: Use before changing Rushia_new pipeline, CLI, wrapper, helper, retry, ASR, translation-memory, artifact, or log behavior. Trigger when a task mentions transcribe_pipeline.py, translation_memory_pipeline.py, rushia_transcribe, rushia_memory, batch_report.json, retry_report.json, chunk_results.jsonl, pipeline_log.jsonl, source of truth, thin wrapper, contract migration, or asks to trace real control flow before editing.
---

# Rushia Entry Contract Check

## Overview

Use this skill as a pre-edit guardrail for Rushia_new pipeline work. Its job is to stop stale assumptions, wrapper edits, and artifact/log contract drift before code changes begin.

## Required First Step

Read `references/entry-contract-checklist.md` before task actions when the requested change touches any of these areas:

- `transcribe_pipeline.py`, `rushia_transcribe/`, ASR, punctuation, retry, chunking, transcript output, or transcribe logs.
- `translation_memory_pipeline.py`, `rushia_memory/`, translation-memory CLI/runtime, review artifacts, validation, or translation-memory logs.
- Any generated artifact/log contract such as `batch_report.json`, `retry_report.json`, `chunk_results.jsonl`, `pipeline_log.jsonl`, `data/**/*.json`, `logs/transcribe_runs/**`, or `logs/translation_memory/**`.
- Any request that says to inspect real flow, source of truth, wrapper, helper, contract, migration, or "不要猜".

## Workflow

1. Classify the user-named file as wrapper, CLI, orchestration, request builder, parser, output writer, artifact reader, or test/probe.
2. Trace from entrypoint to the real behavior owner with current code, using `rg` and direct file reads.
3. Identify the source of truth for CLI args, request/response shape, artifact/log writes, and validation.
4. State the intended edit location before editing when the named file is likely only a wrapper.
5. Keep the change at the behavior owner; update wrapper files only when their contract truly changes.
6. Verify with the narrowest relevant test, compile check, dry-run, or probe. Do not report live/API verification unless it was actually run.

## Hard Rules

- Treat memory and old docs as hints, not current truth. Re-check current files before editing.
- Do not move logic into root wrapper scripts to satisfy a task that actually belongs in package modules.
- Do not change artifact/log shape without finding the writer, reader, tests, and downstream validation path.
- Do not broaden retry, ASR, translation, memory-tagging, or log semantics while doing an observability-only or cleanup-only task.
- If the request is a contract migration, follow project instructions: plan first, then implement the smallest safe slice.

## Output Before Substantial Edits

For non-trivial changes, briefly report:

```md
- 入口：
- 真正責任層：
- artifact/log source of truth：
- 修改落點：
- 驗證：
```
