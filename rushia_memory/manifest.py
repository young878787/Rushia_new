from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
from typing import Any

from .io import now_taipei_iso, read_json, sha256_file, stable_text_id
from .schemas import ARTIFACT_INPUT_MANIFEST, SCHEMA_VERSION


VALID_TRANSLATION_PRIORITIES = {"high", "normal"}
R00X_RULE_IDS = {f"R{i:03d}" for i in range(1, 9)}


def _skip_reason(segment: dict[str, Any]) -> str | None:
    text = str(segment.get("text") or "").strip()
    cleaning = segment.get("cleaning") or {}
    priority = cleaning.get("translation_priority")

    if not text:
        return "empty"
    if segment.get("punctuation_failed") is True:
        return "punctuation_failed"
    if cleaning.get("is_template") is True:
        return "is_template"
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
    memory_guard: dict[str, Any],
) -> dict[str, Any]:
    source_cleaning = dict(segment.get("cleaning") or {})
    if memory_guard.get("markers"):
        source_cleaning["memory_guard"] = memory_guard
    return {
        "segment_index": segment_index,
        "segment_uid": f"{stable_text_id(source_stem, input_fingerprint, segment_index)}-s{segment_index:04d}",
        "timestamp": segment.get("timestamp") or {},
        "text": str(segment.get("text") or ""),
        "raw_text": str(segment.get("raw_text") or ""),
        "source_cleaning": source_cleaning,
        "memory_guard": memory_guard,
        "glossary_hits": [],
    }


def build_input_manifest(
    input_dir: str | Path,
    *,
    category: str | None = None,
    limit_files: int | None = None,
    limit_segments: int | None = None,
    limit_segments_per_file: int | None = None,
) -> dict[str, Any]:
    input_path = Path(input_dir)
    json_files, relative_base = _discover_json_files(input_path, category=category)
    if limit_files is not None:
        json_files = json_files[: max(0, limit_files)]

    files: list[dict[str, Any]] = []
    skip_reasons: Counter[str] = Counter()
    selected_total = 0
    skipped_total = 0

    for source_path in json_files:
        data = read_json(source_path)
        input_fingerprint = sha256_file(source_path)
        source_relative_path = _relative_path(source_path, relative_base)
        segments = data.get("segments") or []
        selected_segments: list[dict[str, Any]] = []
        file_skip_reasons: Counter[str] = Counter()

        for segment_index, segment in enumerate(segments):
            reason = _skip_reason(segment)
            if reason is not None:
                file_skip_reasons[reason] += 1
                continue
            memory_guard = _memory_guard(segment)
            if memory_guard.get("skip_translation") is True:
                file_skip_reasons[f"memory_guard_{memory_guard.get('reason') or 'structural'}"] += 1
                continue
            if limit_segments is not None and selected_total >= limit_segments:
                file_skip_reasons["limit_segments"] += 1
                continue
            if limit_segments_per_file is not None and len(selected_segments) >= limit_segments_per_file:
                file_skip_reasons["limit_segments_per_file"] += 1
                continue

            selected_segments.append(
                _selected_segment(source_path.stem, input_fingerprint, segment_index, segment, memory_guard)
            )
            selected_total += 1

        skipped_count = sum(file_skip_reasons.values())
        skipped_total += skipped_count
        skip_reasons.update(file_skip_reasons)
        files.append(
            {
                "source_path": str(source_path),
                "source_relative_path": source_relative_path.as_posix(),
                "source_relative_dir": (
                    "" if source_relative_path.parent == Path(".") else source_relative_path.parent.as_posix()
                ),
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
        "category": category,
        "limit_segments_per_file": limit_segments_per_file,
        "summary": {
            "file_count": len(files),
            "segment_count": sum(file_item["segment_count"] for file_item in files),
            "selected_count": selected_total,
            "skipped_count": skipped_total,
            "skip_reasons": dict(sorted(skip_reasons.items())),
        },
        "files": files,
    }


def _discover_json_files(input_path: Path, *, category: str | None) -> tuple[list[Path], Path]:
    if category:
        scan_path = input_path / category
        return sorted(scan_path.glob("*.json")), input_path

    direct_files = sorted(input_path.glob("*.json"))
    if direct_files:
        if input_path.parent.name == "data_cleaned" or (
            input_path.parent.name == "cleaned" and input_path.parent.parent.name == "data"
        ):
            return direct_files, input_path.parent
        return direct_files, input_path

    return sorted(input_path.rglob("*.json")), input_path


def _relative_path(source_path: Path, relative_base: Path) -> Path:
    try:
        return source_path.relative_to(relative_base)
    except ValueError:
        return Path(source_path.name)


def _memory_guard(segment: dict[str, Any]) -> dict[str, Any]:
    text = str(segment.get("text") or "")
    cleaning = segment.get("cleaning") or {}
    markers: list[str] = []
    skip_translation = False
    skip_for_memory = False
    reason = ""

    if _looks_like_glossary_dump(text, cleaning):
        markers.extend(["glossary_dump", "low_memory_value"])
        skip_translation = True
        skip_for_memory = True
        reason = "glossary_dump"
    elif cleaning.get("is_fan_name_segment") is True:
        markers.extend(["fan_name_rollcall", "low_memory_value"])
        skip_for_memory = True
        reason = "fan_name_rollcall"
    elif _looks_like_gratitude_dense(text):
        markers.extend(["gratitude_dense", "low_memory_value"])
        skip_for_memory = True
        reason = "gratitude_dense"

    return {
        "markers": markers,
        "skip_translation": skip_translation,
        "skip_for_memory": skip_for_memory,
        "needs_review": False,
        "reason": reason,
    }


def _looks_like_glossary_dump(text: str, cleaning: dict[str, Any]) -> bool:
    applied_rules = cleaning.get("applied_rules") or []
    r00x_hits = sum(1 for rule_id in applied_rules if rule_id in R00X_RULE_IDS)
    if r00x_hits < 6 or len(text) < 140:
        return False
    sentence_breaks = sum(text.count(mark) for mark in "。！？!?")
    separator_count = max(text.count("、"), text.count("，"), text.count(","))
    bracket_pairs = min(text.count("（"), text.count("）"))
    katakana_runs = re.findall(r"[ァ-ヴー]{3,}", text)
    return sentence_breaks <= 2 and separator_count < 5 and (bracket_pairs >= 2 or len(katakana_runs) >= 8)


def _looks_like_gratitude_dense(text: str) -> bool:
    lower_text = text.lower()
    thanks_count = text.count("ありがとう") + text.count("ありがとうございました") + lower_text.count("thank you")
    return len(text) >= 180 and thanks_count >= 8
