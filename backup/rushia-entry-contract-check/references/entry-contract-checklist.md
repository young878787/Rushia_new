# Rushia Entry And Contract Checklist

Use this checklist before changing Rushia_new pipeline behavior. Prefer current code evidence over memory, old notes, or filename intuition.

## 1. Identify The Real Entry

Ask:

- Is the user-named file a root wrapper, CLI parser, orchestration layer, helper, artifact writer, or probe?
- Does it call into a package module immediately?
- Where are CLI arguments actually parsed?
- Where is the async/runtime flow actually executed?

Useful probes:

```powershell
Get-Content -LiteralPath transcribe_pipeline.py -TotalCount 80
Get-Content -LiteralPath translation_memory_pipeline.py -TotalCount 80
rg -n "def main|def main_async|run_main|argparse|add_argument|click" rushia_transcribe rushia_memory *.py
```

Current high-confidence hints to verify each time:

- `transcribe_pipeline.py` is expected to be a convenience wrapper around `rushia_transcribe`.
- `translation_memory_pipeline.py` is expected to be a convenience wrapper around `rushia_memory`.

## 2. Find The Contract Owner

For transcribe work, check the relevant current files before editing:

- CLI and runtime: `rushia_transcribe/cli.py`, `rushia_transcribe/pipeline.py`
- ASR payload and cleaning: `rushia_transcribe/audio.py`, `rushia_transcribe/asr.py`
- Paths and logs: `rushia_transcribe/paths.py`, `rushia_transcribe/run_log.py`
- Transcript/chunk artifacts: `rushia_transcribe/output.py`
- Retry behavior: `rushia_transcribe/retry_failed.py`
- Provider/punctuation probes: `scripts/test_opencode_go_punctuation.py`
- Focused regression tests: `tests/test_asr_cleaning.py`, `tests/test_retry_failed.py`, `tests/test_migration.py`

For translation-memory work, check the relevant current files before editing:

- CLI/runtime: `rushia_memory/cli.py`
- Manifest/input selection: `rushia_memory/manifest.py`
- Translation provider/artifacts: `rushia_memory/translation/`
- Memory tagging provider/artifacts: `rushia_memory/memory_tagger/`
- Index/review/validation: `rushia_memory/indexing.py`, `rushia_memory/validation.py`
- Root scripts and probes: `scripts/run_translation_memory_sample.py`, `scripts/validate_translation_memory_outputs.py`, `scripts/probe_translation_memory_opencode.py`
- Focused regression tests: `tests/test_rushia_memory*.py`

Useful probes:

```powershell
rg -n "batch_report|retry_report|chunk_results|pipeline_log|runtime_log|run_completed|write_json|write_text|open\(" rushia_transcribe rushia_memory scripts tests -g "*.py"
rg -n "build_asr_request_payload|clean_asr_text|retry_failed|write_json_data|rebuild_final_json|chat_json|parse_json|review_highlights" rushia_transcribe rushia_memory scripts tests -g "*.py"
```

## 3. Confirm Artifact And Log Source Of Truth

Before changing a generated file shape, answer:

- Which function writes it?
- Which function reads it back?
- Which tests or validators lock its fields?
- Is it an append-only runtime log, a final report, a sidecar artifact, or user-facing output?
- Is the path run-scoped, file-scoped, retry-scoped, or latest-run resolved?

Common artifact families to trace:

- Transcribe run reports: `logs/transcribe_runs/**/batch_report.json`
- Transcribe chunk logs: `logs/transcribe_runs/**/chunk_results.jsonl`
- Retry reports: `logs/retry/**/retry_report.json`
- Transcript outputs: `data/**/*.json`
- Translation-memory run logs: `logs/translation_memory/**/pipeline_log.jsonl`
- Translation-memory reports/review artifacts under the run log directory or configured output path

## 4. Decide The Edit Location

Use this rule of thumb:

- Wrapper imports and immediately calls another function -> edit the called package module.
- CLI flag behavior -> edit CLI parser plus tests/probes that invoke it.
- Request shape -> edit payload builder and dry-run/probe expectations.
- Response cleanup/parsing -> edit parser/cleaner and focused parser tests.
- Output fields or paths -> edit output/path/log writer plus reader/validator tests.
- Retry semantics -> edit retry owner, not unrelated main-run code.
- Observability-only request -> add logging/reporting without changing processing semantics.

## 5. Pre-Edit Note For The User

For substantial changes, state this before patching:

```md
- 入口：
- 真正責任層：
- artifact/log source of truth：
- 修改落點：
- 驗證：
```

Keep it short. The point is to show the trace, not write a design document.

## 6. Verification Menu

Choose the narrowest relevant verification:

```powershell
python -m py_compile transcribe_pipeline.py
python -m unittest discover -s tests -p "test_rushia_memory*.py"
python translation_memory_pipeline.py --input-dir data_cleaned --category 雜談 --dry-run --limit-files 1 --limit-segments-per-file 1 --run-id smoke-test --no-progress
python scripts/validate_translation_memory_outputs.py
```

For transcribe package syntax checks on PowerShell, expand files explicitly instead of relying on shell wildcard behavior:

```powershell
Get-ChildItem rushia_transcribe -Filter *.py -Recurse | ForEach-Object { python -m py_compile $_.FullName }
```

Only claim a live ASR/provider/API run if the command actually contacted that service and succeeded. If the service is unavailable, report local validation separately from live verification.
