# Rushia Memory Post-Process

`rushia_memory` is the post-process boundary for `docs/translation_memory_plan.md`.
It reads cleaned Japanese transcript JSON from `data/cleaned/`, writes bilingual
and memory artifacts, then materializes deterministic index/review artifacts.

It does not modify `rushia_transcribe`, ASR, VAD, or punctuation behavior.

## Environment

Live OpenCode calls share the existing OpenCode URL and API key. Translation
and memory organization use independent model controls, so punctuation,
translation, and memory can switch models, thinking mode, timeout, and token
budgets independently:

```text
OPENCODE_GO_API_KEY=
OPENCODE_GO_CHAT_COMPLETIONS_URL=https://opencode.ai/zen/go/v1/chat/completions
TRANSLATION_MODEL=deepseek-v4-flash
TRANSLATION_THINKING=disabled
TRANSLATION_TIMEOUT=180
TRANSLATION_MAX_TOKENS=4096
TRANSLATION_TEMPERATURE=0
MEMORY_MODEL=deepseek-v4-pro
MEMORY_THINKING=disabled
MEMORY_TIMEOUT=600
MEMORY_MAX_TOKENS=32768
MEMORY_TEMPERATURE=0
```

`PUNCTUATION_MODEL`, `PUNCTUATION_THINKING`, `PUNCTUATION_TIMEOUT`, and
`PUNCTUATION_MAX_TOKENS` remain for punctuation only. Legacy `OPENCODE_*` model
control keys are still accepted as fallbacks during migration. If `MEMORY_*` is
not set, memory organization temporarily falls back to the matching
`TRANSLATION_*` value.

Translation uses a five-segment sliding context window (two preceding, target,
two following segments). Context is supplied only for disambiguation; each
bilingual artifact segment still contains exactly one translation for its own
target segment.

Memory organization uses independent 15-segment windows with stride 10. Each
window receives the complete `ja_raw_text`, `ja_text`, and `zh_tw_text` for its
eligible segments, and the configured `MEMORY_MAX_TOKENS` is passed through to
the provider. Items are evidence-bound; relationship claims without explicit
source evidence are rejected during normalization.

## Commands

Canonical package CLI:

```powershell
python -m rushia_memory run --input-dir data/cleaned --category 雜談 --dry-run --limit-files 5 --limit-segments-per-file 3
```

Repo-root convenience wrapper:

```powershell
python translation_memory_pipeline.py --input-dir data/cleaned --category 雜談 --dry-run --limit-files 5 --limit-segments-per-file 3
```

Runtime reports default to `logs/translation_memory/<run_id>/` and the terminal
stays compact by default: a visible `tqdm` progress bar plus the final summary.
Use `--no-progress` when you want a fully quiet run, or override paths with
`--report-path` / `--manifest-path` / `--review-highlights-json-path` /
`--review-highlights-md-path`.

Live 5-file full workflow sample, requires `OPENCODE_GO_API_KEY`:

```powershell
python -m rushia_memory run --input-dir data/cleaned --category 雜談 --limit-files 5
```

Use `--limit-segments-per-file` for human-friendly sampling across several
files. Use `--limit-segments` only for cheaper global segment-level probes.
Omit both segment limits when the goal is to review complete per-file
translation, stream summary, and memory tagging quality.

Probe live OpenCode auth and JSON contract:

```powershell
python -m rushia_memory probe
```

Validate generated artifacts:

```powershell
python -m rushia_memory validate
```

By default, `validate` reads the latest run report from
`logs/translation_memory/`. Use `--run-id <id>` or explicit `--report-path`
when you want to validate a specific run.

Legacy compatibility wrappers remain available:

```powershell
python scripts\run_translation_memory_sample.py --dry-run --limit-files 1
python scripts\probe_translation_memory_opencode.py
python scripts\validate_translation_memory_outputs.py
```

Focused tests:

```powershell
python -m unittest discover -s tests -p "test_rushia_memory*.py"
```

## Generated Artifacts

Generated files are ignored by Git:

- `data/translated/雜談/*.bilingual.json`
- `data/memory/雜談/*.stream_summary.json`
- `data/memory/雜談/*.memory.json`
- `data/memory/index/*.json`
- `logs/translation_memory/<run_id>/translation_memory_sample_report.json`
- `logs/translation_memory/<run_id>/input_manifest.json`
- `logs/translation_memory/<run_id>/review_highlights.json`
- `logs/translation_memory/<run_id>/review_highlights.md`
- `logs/translation_memory/<run_id>/pipeline_log.jsonl`

Dry-run artifacts use `translation_status="skipped"` and must not be treated as
completed translation. Live provider failures are written as `translation_status="failed"`
or `stage_errors`, and the sample report uses `overall_status="partial"` when that happens.
