"""Run-level scoring entrypoints."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
from pathlib import Path
from typing import Any

from .metrics import (
    _answer_contract_summary,
    _answer_scoreability,
    _endpoint_summary,
    _error_taxonomy,
    _group_summaries,
    aggregate_score_results,
    calculate_mode_lift,
)
from .readiness import calculate_readiness, compute_evidence_metrics
from .records import score_raw_record
from .slots import ScoringError


def score_records(raw_records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Score a persisted run and produce only deterministic aggregate metrics."""

    raw = list(raw_records)
    score_results: list[dict[str, Any]] = []
    for record in raw:
        if record.get("record_type") == "score_result":
            score_results.append(dict(record))
        else:
            score_results.append(score_raw_record(record))
    answer = aggregate_score_results(score_results)
    evidence = compute_evidence_metrics(raw) if raw and raw[0].get("record_type") != "score_result" else {
        "status": "not_scorable",
        "reason": "raw_evidence_artifacts_unavailable",
        "groups": [],
        "overall": None,
    }
    readiness = calculate_readiness(score_results, evidence)
    answer_contract = _answer_contract_summary(score_results)
    return {
        "record_type": "score_summary",
        "case_result_count": len(score_results),
        "answer": answer,
        "endpoint_status": _endpoint_summary(raw),
        "answer_contract": answer_contract,
        "by_track_suite_mode": _group_summaries(score_results),
        "mode_lift": calculate_mode_lift(score_results),
        "evidence": evidence,
        "error_taxonomy": _error_taxonomy(score_results),
        "scoreability": {
            "answer": _answer_scoreability(score_results),
            "answer_contract": {"status": answer_contract["status"], "reason": answer_contract["reason"]},
            "evidence": {"status": evidence["status"], "reason": evidence.get("reason")},
            "readiness": {"status": readiness["status"], "reason_codes": readiness.get("reason_codes", [])},
        },
        "readiness": readiness,
        "score_results": score_results,
    }


def rescore_jsonl(
    raw_qa_path: str | Path,
    score_results_path: str | Path | None = None,
) -> dict[str, Any]:
    """Re-score persisted raw JSONL and optionally write per-case JSONL scores."""

    source = Path(raw_qa_path)
    records: list[dict[str, Any]] = []
    with source.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ScoringError(f"invalid raw JSONL at {source}:{line_number}") from exc
            if not isinstance(value, Mapping):
                raise ScoringError(f"raw JSONL row at {source}:{line_number} must be an object")
            records.append(dict(value))
    summary = score_records(records)
    if score_results_path is not None:
        target = Path(score_results_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            for result in summary["score_results"]:
                json.dump(result, handle, ensure_ascii=False, allow_nan=False)
                handle.write("\n")
    return summary


# Naming aliases used by CLI/reporting callers.  They intentionally share the
# same strict implementation rather than creating a second scoring path.
score_run = score_records
rescore_records = score_records
