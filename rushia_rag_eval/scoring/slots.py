"""Canonical values and scoring for closed answer slots."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ..normalization import (
    NormalizationError,
    normalize_boolean,
    normalize_exact_text,
    normalize_numeric,
    normalize_text,
    normalize_text_collection,
    prediction_is_empty,
)
from ..schemas import SchemaValidationError, validate_answer_payload, validate_pair_spec

SUPPORTED_ANSWER_TYPES = frozenset(
    {"scalar", "set", "numeric", "boolean", "ordered_list"}
)
SUPPORTED_MATCH_RULES = frozenset(
    {"exact", "normalized_exact", "set_exact", "numeric_exact"}
)

_DEFAULT_RULE_BY_TYPE = {
    "scalar": "normalized_exact",
    "set": "set_exact",
    "numeric": "numeric_exact",
    "boolean": "exact",
    "ordered_list": "normalized_exact",
}
_ALLOWED_RULES_BY_TYPE = {
    "scalar": {"exact", "normalized_exact"},
    "set": {"set_exact"},
    "numeric": {"numeric_exact"},
    "boolean": {"exact", "normalized_exact"},
    "ordered_list": {"exact", "normalized_exact"},
}


class ScoringError(ValueError):
    """Base class for deterministic scoring contract failures."""


class GoldValidationError(ScoringError):
    """Raised when frozen gold is absent, empty, or internally inconsistent."""


class AnswerSchemaError(ScoringError):
    """Raised when a parsed answer violates the closed-answer schema."""


def _mapping(value: Any, *, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise AnswerSchemaError(f"{name} must be an object")
    return value


def _normalized_pair_spec(pair_spec: Mapping[str, Any]) -> dict[str, Any]:
    try:
        normalized = validate_pair_spec(dict(pair_spec))
    except SchemaValidationError as exc:
        raise GoldValidationError(str(exc)) from exc
    if not isinstance(normalized, Mapping):
        raise GoldValidationError("pair spec validator did not return an object")
    return dict(normalized)


def _slot_answer_type(slot: Mapping[str, Any], pair_spec: Mapping[str, Any]) -> str:
    answer_type = slot.get("answer_type", pair_spec.get("answer_type"))
    if not isinstance(answer_type, str) or answer_type not in SUPPORTED_ANSWER_TYPES:
        raise GoldValidationError("slot has an unsupported answer_type")
    return answer_type


def _slot_match_rule(slot: Mapping[str, Any], answer_type: str) -> str:
    value = (
        slot.get("match_rule")
        or slot.get("scoring_rule")
        or slot.get("match_type")
        or _DEFAULT_RULE_BY_TYPE[answer_type]
    )
    if not isinstance(value, str) or value not in SUPPORTED_MATCH_RULES:
        raise GoldValidationError("slot has an unsupported deterministic match rule")
    if value not in _ALLOWED_RULES_BY_TYPE[answer_type]:
        raise GoldValidationError(
            f"match rule {value!r} is not valid for {answer_type!r}"
        )
    return value


def _gold_values(slot: Mapping[str, Any]) -> list[Any]:
    values = slot.get("accepted_values")
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise GoldValidationError("accepted_values must be a non-empty JSON array")
    values_list = list(values)
    if not values_list:
        raise GoldValidationError("empty gold answer is not scoreable")
    return values_list


def _canonical_scalar(value: Any, rule: str) -> str:
    if rule == "exact":
        return normalize_exact_text(value)
    return normalize_text(value)


def _canonical_gold(
    slot: Mapping[str, Any],
    answer_type: str,
    rule: str,
) -> set[Any]:
    values = _gold_values(slot)
    try:
        if answer_type == "scalar":
            canonical = {_canonical_scalar(value, rule) for value in values}
        elif answer_type == "numeric":
            canonical = {normalize_numeric(value) for value in values}
        elif answer_type == "boolean":
            canonical = {normalize_boolean(value) for value in values}
        elif answer_type == "set":
            canonical = {
                normalize_text_collection(values, normalized=True, ordered=False)
            }
        elif answer_type == "ordered_list":
            canonical = {
                normalize_text_collection(
                    values,
                    normalized=rule == "normalized_exact",
                    ordered=True,
                )
            }
        else:  # pragma: no cover - guarded by _slot_answer_type
            raise GoldValidationError(f"unsupported answer_type: {answer_type}")
    except NormalizationError as exc:
        raise GoldValidationError(str(exc)) from exc

    if not canonical:
        raise GoldValidationError("empty gold answer is not scoreable")
    if answer_type in {"scalar", "set", "ordered_list"}:
        for value in canonical:
            if isinstance(value, str) and not value.strip():
                raise GoldValidationError("empty gold answer is not scoreable")
            if isinstance(value, tuple) and not value:
                raise GoldValidationError("empty gold answer is not scoreable")
    return canonical


def _prediction_canonical(
    values: Sequence[Any],
    answer_type: str,
    rule: str,
) -> Any:
    if answer_type in {"scalar", "numeric", "boolean"}:
        if len(values) != 1:
            raise AnswerSchemaError(f"{answer_type} prediction must contain exactly one value")
        value = values[0]
        if answer_type == "scalar":
            return _canonical_scalar(value, rule)
        if answer_type == "numeric":
            return normalize_numeric(value)
        return normalize_boolean(value)

    if answer_type == "set":
        return normalize_text_collection(values, normalized=True, ordered=False)
    if answer_type == "ordered_list":
        return normalize_text_collection(
            values,
            normalized=rule == "normalized_exact",
            ordered=True,
        )
    raise AnswerSchemaError(f"unsupported answer_type: {answer_type}")


def _metrics(counts: Mapping[str, int]) -> dict[str, float]:
    tp = int(counts.get("tp", 0))
    fp = int(counts.get("fp", 0))
    fn = int(counts.get("fn", 0))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def _sum_counts(items: Iterable[Mapping[str, int]]) -> dict[str, int]:
    total = {"tp": 0, "fp": 0, "fn": 0}
    for item in items:
        for key in total:
            total[key] += int(item.get(key, 0))
    return total


def score_slot(
    slot: Mapping[str, Any],
    prediction_values: Sequence[Any],
    *,
    pair_spec: Mapping[str, Any],
) -> dict[str, Any]:
    """Score one closed slot using binary slot TP/FP/FN accounting.

    A non-empty wrong answer produces one FP and one FN.  An empty prediction is
    a normal zero score (FN only), rather than a parser or schema failure.
    """

    slot_id = slot.get("slot_id")
    if not isinstance(slot_id, str) or not slot_id:
        raise GoldValidationError("slot_id must be a non-empty string")
    answer_type = _slot_answer_type(slot, pair_spec)
    match_rule = _slot_match_rule(slot, answer_type)
    gold = _canonical_gold(slot, answer_type, match_rule)

    if isinstance(prediction_values, (str, bytes)) or not isinstance(
        prediction_values, Sequence
    ):
        raise AnswerSchemaError("answer values must be a JSON array")
    values = list(prediction_values)
    if prediction_is_empty(values, answer_type):
        return {
            "slot_id": slot_id,
            "answer_type": answer_type,
            "match_rule": match_rule,
            "status": "empty_prediction",
            "tp": 0,
            "fp": 0,
            "fn": 1,
        }

    try:
        prediction = _prediction_canonical(values, answer_type, match_rule)
    except NormalizationError as exc:
        raise AnswerSchemaError(str(exc)) from exc
    matched = prediction in gold
    return {
        "slot_id": slot_id,
        "answer_type": answer_type,
        "match_rule": match_rule,
        "status": "matched" if matched else "mismatched",
        "tp": 1 if matched else 0,
        "fp": 0 if matched else 1,
        "fn": 0 if matched else 1,
    }


def _answer_map(payload: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    answers = payload.get("answers")
    if isinstance(answers, (str, bytes)) or not isinstance(answers, Sequence):
        raise AnswerSchemaError("answers must be a JSON array")
    result: dict[str, Mapping[str, Any]] = {}
    for answer in answers:
        entry = _mapping(answer, name="answer entry")
        slot_id = entry.get("slot_id")
        if not isinstance(slot_id, str) or not slot_id:
            raise AnswerSchemaError("answer slot_id must be a non-empty string")
        if slot_id in result:
            raise AnswerSchemaError(f"duplicate answer slot_id: {slot_id}")
        result[slot_id] = entry
    return result


def score_case(
    pair_spec: Mapping[str, Any],
    answer_payload: Mapping[str, Any],
    *,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Score a validated closed-answer payload and return lossless counts."""

    normalized_pair_spec = _normalized_pair_spec(pair_spec)
    try:
        normalized_payload = validate_answer_payload(dict(answer_payload), normalized_pair_spec)
    except SchemaValidationError as exc:
        raise AnswerSchemaError(str(exc)) from exc
    if not isinstance(normalized_payload, Mapping):
        raise AnswerSchemaError("answer validator did not return an object")

    answer_by_slot = _answer_map(normalized_payload)
    slot_scores: list[dict[str, Any]] = []
    for slot_value in normalized_pair_spec.get("slots", []):
        slot = _mapping(slot_value, name="pair slot")
        slot_id = slot.get("slot_id")
        answer = answer_by_slot.get(slot_id)
        if answer is None:
            # A syntactically valid response may explicitly omit all answers.
            # It is an empty prediction (normal zero score), not a runtime or
            # parser failure.  Unknown/duplicate slot IDs remain schema errors.
            values: Any = []
        else:
            values = answer.get("values")
        if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
            raise AnswerSchemaError(f"values for {slot_id} must be a JSON array")
        slot_scores.append(score_slot(slot, values, pair_spec=normalized_pair_spec))

    counts = _sum_counts(slot_scores)
    metrics = _metrics(counts)
    result: dict[str, Any] = {
        "record_type": "score_result",
        "scoreability": {"status": "scorable", "reason": None},
        "error": None,
        "slot_scores": slot_scores,
        "counts": counts,
        "conditional_counts": dict(counts),
        "effective_counts": dict(counts),
        "metrics": metrics,
        "conditional_metrics": dict(metrics),
        "effective_metrics": dict(metrics),
    }
    if metadata:
        for key in ("case_id", "question_pair_id", "track", "suite", "mode"):
            if key in metadata:
                result[key] = metadata[key]
    return result
