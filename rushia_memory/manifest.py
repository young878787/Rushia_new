from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .io import now_taipei_iso, read_json, sha256_file, stable_text_id
from .schemas import ARTIFACT_INPUT_MANIFEST, SCHEMA_VERSION


VALID_TRANSLATION_PRIORITIES = {"high", "normal"}


def _skip_reason(segment: dict[str, Any]) -> str | None:
    text = str(segment.get("text") or "").strip()
    cleaning = segment.get("cleaning") or {}
    priority = cleaning.get("translation_priority")

    if not text:
        return "empty"
    if segment.get("punctuation_failed") is True:
        return "punctuation_failed"
    if cleaning.get("skip_for_downstream") is True:
        return "skip_for_downstream"
    if cleaning.get("status") == "outlier":
        return "outlier"
    if priority not in VALID_TRANSLATION_PRIORITIES:
        return f"translation_priority_{priority or 'missing'}"
    return None


def _selected_segment(
    source_stem: str,
    input_fingerprint: str,
    segment_index: int,
    segment: dict[str, Any],
) -> dict[str, Any]:
    return {
        "segment_index": segment_index,
        "segment_uid": f"{stable_text_id(source_stem, input_fingerprint, segment_index)}-s{segment_index:04d}",
        "timestamp": segment.get("timestamp") or {},
        "text": str(segment.get("text") or ""),
        "raw_text": str(segment.get("raw_text") or ""),
        "source_cleaning": segment.get("cleaning") or {},
        "glossary_hits": [],
    }


def build_input_manifest(
    input_dir: str | Path,
    *,
    limit_files: int | None = None,
    limit_segments: int | None = None,
) -> dict[str, Any]:
    input_path = Path(input_dir)
    json_files = sorted(input_path.glob("*.json"))
    if limit_files is not None:
        json_files = json_files[: max(0, limit_files)]

    files: list[dict[str, Any]] = []
    skip_reasons: Counter[str] = Counter()
    selected_total = 0
    skipped_total = 0

    for source_path in json_files:
        data = read_json(source_path)
        input_fingerprint = sha256_file(source_path)
        segments = data.get("segments") or []
        selected_segments: list[dict[str, Any]] = []
        file_skip_reasons: Counter[str] = Counter()

        for segment_index, segment in enumerate(segments):
            reason = _skip_reason(segment)
            if reason is not None:
                file_skip_reasons[reason] += 1
                continue
            if limit_segments is not None and selected_total >= limit_segments:
                file_skip_reasons["limit_segments"] += 1
                continue

            selected_segments.append(_selected_segment(source_path.stem, input_fingerprint, segment_index, segment))
            selected_total += 1

        skipped_count = sum(file_skip_reasons.values())
        skipped_total += skipped_count
        skip_reasons.update(file_skip_reasons)
        files.append(
            {
                "source_path": str(source_path),
                "source_stem": source_path.stem,
                "input_fingerprint": input_fingerprint,
                "segment_count": len(segments),
                "selected_count": len(selected_segments),
                "skipped_count": skipped_count,
                "skip_reasons": dict(sorted(file_skip_reasons.items())),
                "selected_segments": selected_segments,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_INPUT_MANIFEST,
        "generated_at": now_taipei_iso(),
        "input_dir": str(input_path),
        "summary": {
            "file_count": len(files),
            "segment_count": sum(file_item["segment_count"] for file_item in files),
            "selected_count": selected_total,
            "skipped_count": skipped_total,
            "skip_reasons": dict(sorted(skip_reasons.items())),
        },
        "files": files,
    }
