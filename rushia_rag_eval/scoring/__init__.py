"""Deterministic closed-slot scoring for the frozen RAG benchmark.

The functions here deliberately score only structured values already present in
the response JSON.  They never inspect ``answer_text`` or any other free text
for a keyword, so a prose answer cannot accidentally become a benchmark fact.
"""

from __future__ import annotations

from .metrics import aggregate_score_results, calculate_mode_lift
from .readiness import calculate_readiness, compute_evidence_metrics
from .records import score_raw_record
from .slots import (
    AnswerSchemaError,
    GoldValidationError,
    SUPPORTED_ANSWER_TYPES,
    SUPPORTED_MATCH_RULES,
    ScoringError,
    score_case,
    score_slot,
)
from .summary import rescore_jsonl, rescore_records, score_records, score_run

__all__ = [
    "AnswerSchemaError",
    "GoldValidationError",
    "SUPPORTED_ANSWER_TYPES",
    "SUPPORTED_MATCH_RULES",
    "ScoringError",
    "aggregate_score_results",
    "calculate_mode_lift",
    "calculate_readiness",
    "compute_evidence_metrics",
    "rescore_jsonl",
    "rescore_records",
    "score_case",
    "score_raw_record",
    "score_records",
    "score_run",
    "score_slot",
]
