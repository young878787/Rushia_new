# Rushia Memory Post-Process

`rushia_memory` is the post-process boundary for `docs/translation_memory_plan.md`.
It reads cleaned Japanese transcript JSON from `data_cleaned/`, writes bilingual
and memory artifacts, then materializes deterministic index/review artifacts.

It does not modify `rushia_transcribe`, ASR, VAD, or punctuation behavior.

## Environment

Live OpenCode calls share the existing OpenCode URL and API key. Translation
uses its own model controls so punctuation and translation can switch models,
thinking mode, timeout, and token budgets independently:

```text
OPENCODE_GO_API_KEY=
OPENCODE_GO_CHAT_COMPLETIONS_URL=https://opencode.ai/zen/go/v1/chat/completions
TRANSLATION_MODEL=deepseek-v4-flash
TRANSLATION_THINKING=disabled
TRANSLATION_TIMEOUT=180
TRANSLATION_MAX_TOKENS=4096
```

`PUNCTUATION_MODEL`, `PUNCTUATION_THINKING`, `PUNCTUATION_TIMEOUT`, and
`PUNCTUATION_MAX_TOKENS` remain for punctuation only. Legacy `OPENCODE_*` model
control keys are still accepted as fallbacks during migration.

## Commands

Dry-run sample, no OpenCode calls:

```powershell
python scripts\run_translation_memory_sample.py --dry-run --limit-files 1 --limit-segments 1
```

Live sample, requires `OPENCODE_GO_API_KEY`:

```powershell
python scripts\run_translation_memory_sample.py --limit-files 1 --limit-segments 1
```

Probe live OpenCode auth and JSON contract:

```powershell
python scripts\probe_translation_memory_opencode.py
```

Validate generated artifacts:

```powershell
python scripts\validate_translation_memory_outputs.py
```

Focused tests:

```powershell
python -m unittest discover -s tests -p "test_rushia_memory*.py"
```

## Generated Artifacts

Generated files are ignored by Git:

- `data_translated/雜談/*.bilingual.json`
- `data_memory/雜談/*.stream_summary.json`
- `data_memory/雜談/*.memory.json`
- `data_memory/index/*.json`
- `reports/translation_memory_sample_report.json`
- `reports/review_highlights.json`
- `reports/review_highlights.md`

Dry-run artifacts use `translation_status="skipped"` and must not be treated as
completed translation. Live provider failures are written as `translation_status="failed"`
or `stage_errors`, and the sample report uses `overall_status="partial"` when that happens.
