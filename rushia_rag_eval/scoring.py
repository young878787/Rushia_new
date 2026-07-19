"""Deterministic closed-slot scoring for the frozen RAG benchmark.

The functions here deliberately score only structured values already present in
the response JSON.  They never inspect ``answer_text`` or any other free text
for a keyword, so a prose answer cannot accidentally become a benchmark fact.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
import json
from pathlib import Path
from typing import Any

from .normalization import (
    JSONAnswerParseError,
    NormalizationError,
    normalize_boolean,
    normalize_exact_text,
    normalize_numeric,
    normalize_text,
    normalize_text_collection,
    parse_unique_json_object,
    prediction_is_empty,
)
from .schemas import SchemaValidationError, validate_answer_payload, validate_pair_spec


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
_SUCCESS_RUN_STATUSES = frozenset({"ok", "success", "completed", "complete"})
_GRAPH_ASSISTED_MODE_BY_SUITE = {
    "source_local": "mix",
    "global_cross_source": "global",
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


def _error_type(value: Any) -> str:
    if isinstance(value, Mapping):
        value = value.get("type") or value.get("error_type") or value.get("message")
    text = str(value or "runtime_error").strip().casefold()
    if "parse" in text or "json" in text:
        return "parse_error"
    if "schema" in text or "validation" in text or "contract" in text:
        return "schema_error"
    if "timeout" in text:
        return "timeout"
    if "http" in text or "status" in text:
        return "http_error"
    return "runtime_error"


def _schema_error_category(message: str) -> str:
    normalized = message.casefold()
    if "unknown slot" in normalized:
        return "unknown_slot"
    if "repeat" in normalized and "slot" in normalized:
        return "duplicate_slot"
    return "closed_slot_schema"


def _declared_error(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    answer = record.get("answer")
    candidates: list[Any] = [record.get("error"), record.get("errors")]
    if isinstance(answer, Mapping):
        candidates.extend([answer.get("error"), answer.get("errors")])
    for candidate in candidates:
        if candidate in (None, [], ""):
            continue
        if isinstance(candidate, Sequence) and not isinstance(candidate, (str, bytes)):
            candidate = next((item for item in candidate if item not in (None, "")), None)
            if candidate is None:
                continue
        if isinstance(candidate, Mapping):
            return dict(candidate)
        return {"type": _error_type(candidate), "message": str(candidate)}

    run_status = record.get("run_status")
    if isinstance(answer, Mapping) and run_status is None:
        run_status = answer.get("run_status")
    if isinstance(run_status, str) and run_status.casefold() not in _SUCCESS_RUN_STATUSES:
        return {"type": "runtime_error", "message": f"run_status={run_status}"}
    return None


def _metadata_from_record(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: record[key]
        for key in ("case_id", "question_pair_id", "track", "suite", "mode")
        if key in record
    }


def _pair_spec_from_record(record: Mapping[str, Any]) -> Mapping[str, Any]:
    pair_spec = record.get("pair_spec")
    if not isinstance(pair_spec, Mapping):
        case = record.get("case")
        if isinstance(case, Mapping):
            pair_spec = case.get("pair_spec")
    if not isinstance(pair_spec, Mapping):
        raise GoldValidationError("raw result is missing pair_spec")
    return pair_spec


def _canonical_payload_from_slots(
    parsed_slots: Mapping[str, Any],
    *,
    answer_text: str = "",
) -> dict[str, Any]:
    answers: list[dict[str, Any]] = []
    for slot_id, value in parsed_slots.items():
        if isinstance(value, Mapping) and "values" in value:
            values = value.get("values")
            reference_ids = value.get("reference_ids", [])
        else:
            values = value if isinstance(value, list) else [value]
            reference_ids = []
        answers.append(
            {
                "slot_id": slot_id,
                "values": values,
                "reference_ids": reference_ids,
            }
        )
    return {"answer_text": answer_text, "answers": answers}


def _payload_from_record(
    record: Mapping[str, Any],
    *,
    pair_spec: Mapping[str, Any],
) -> Mapping[str, Any]:
    answer = record.get("answer")
    source: Mapping[str, Any] = answer if isinstance(answer, Mapping) else record

    # Prefer the lossless raw response whenever it exists.  A previously parsed
    # field is useful for diagnostics, but it must not bypass strict unique-JSON
    # parsing during a later re-score.
    raw_response = source.get("raw_response", record.get("raw_response"))
    if raw_response is not None:
        if isinstance(raw_response, Mapping):
            if "answers" in raw_response:
                return {
                    "answer_text": raw_response.get("answer_text", ""),
                    "answers": raw_response.get("answers"),
                }
            for key in ("response", "answer", "result", "data"):
                candidate = raw_response.get(key)
                if isinstance(candidate, Mapping) and "answers" in candidate:
                    return {
                        "answer_text": candidate.get("answer_text", ""),
                        "answers": candidate.get("answers"),
                    }
                if isinstance(candidate, (str, bytes)):
                    return parse_unique_json_object(candidate)
            raise AnswerSchemaError("raw response has no structured answer object")
        if isinstance(raw_response, (str, bytes)):
            return parse_unique_json_object(raw_response)
        raise AnswerSchemaError("raw_response must be JSON text or an object")

    for key in ("parsed_output", "parsed_payload", "payload"):
        if key not in source:
            continue
        value = source[key]
        if isinstance(value, Mapping):
            return value
        if isinstance(value, (str, bytes)):
            return parse_unique_json_object(value)
        raise AnswerSchemaError(f"{key} must be an object or JSON text")

    parsed_slots = source.get("parsed_slots")
    if isinstance(parsed_slots, Mapping):
        answer_text = source.get("answer_text", "")
        if not isinstance(answer_text, str):
            raise AnswerSchemaError("answer_text must be a string")
        return _canonical_payload_from_slots(parsed_slots, answer_text=answer_text)

    if "answers" in source:
        answer_text = source.get("answer_text", "")
        return {"answer_text": answer_text, "answers": source.get("answers")}
    raise AnswerSchemaError("answer record is missing parsed output and raw_response")


def _failure_score(
    pair_spec: Mapping[str, Any],
    *,
    metadata: Mapping[str, Any],
    error_type: str,
    message: str,
    source_type: str | None = None,
    source_category: str | None = None,
) -> dict[str, Any]:
    slot_scores: list[dict[str, Any]] = []
    for slot_value in pair_spec.get("slots", []):
        slot = _mapping(slot_value, name="pair slot")
        slot_id = slot.get("slot_id")
        answer_type = _slot_answer_type(slot, pair_spec)
        match_rule = _slot_match_rule(slot, answer_type)
        # Validate frozen gold even when a runtime response did not arrive.
        _canonical_gold(slot, answer_type, match_rule)
        slot_scores.append(
            {
                "slot_id": slot_id,
                "answer_type": answer_type,
                "match_rule": match_rule,
                "status": "not_scored",
                "tp": 0,
                "fp": 0,
                "fn": 1,
            }
        )
    effective_counts = _sum_counts(slot_scores)
    effective_metrics = _metrics(effective_counts)
    result: dict[str, Any] = {
        "record_type": "score_result",
        "scoreability": {"status": "not_scorable", "reason": error_type},
        "error": {
            "type": error_type,
            "message": message,
            "source_type": source_type,
            "source_category": source_category,
        },
        "slot_scores": slot_scores,
        "counts": dict(effective_counts),
        "conditional_counts": {"tp": 0, "fp": 0, "fn": 0},
        "effective_counts": effective_counts,
        "metrics": effective_metrics,
        "conditional_metrics": None,
        "effective_metrics": effective_metrics,
    }
    result.update(metadata)
    return result


def score_raw_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Score one persisted answer record without querying a server again."""

    if not isinstance(record, Mapping):
        raise ScoringError("raw result must be an object")
    pair_spec = _normalized_pair_spec(_pair_spec_from_record(record))
    # Empty gold must reject the run even if a response failed before scoring.
    for slot_value in pair_spec.get("slots", []):
        slot = _mapping(slot_value, name="pair slot")
        answer_type = _slot_answer_type(slot, pair_spec)
        _canonical_gold(slot, answer_type, _slot_match_rule(slot, answer_type))

    metadata = _metadata_from_record(record)
    declared = _declared_error(record)
    if declared is not None:
        source_type = declared.get("type") if isinstance(declared, Mapping) else None
        source_category = declared.get("category") if isinstance(declared, Mapping) else None
        return _failure_score(
            pair_spec,
            metadata=metadata,
            error_type=_error_type(declared),
            message=str(declared.get("message", declared)) if isinstance(declared, Mapping) else str(declared),
            source_type=str(source_type) if source_type is not None else None,
            source_category=str(source_category) if source_category is not None else None,
        )

    try:
        payload = _payload_from_record(record, pair_spec=pair_spec)
    except JSONAnswerParseError as exc:
        return _failure_score(
            pair_spec,
            metadata=metadata,
            error_type="parse_error",
            message=str(exc),
            source_category="non_json_format",
        )
    except AnswerSchemaError as exc:
        return _failure_score(
            pair_spec,
            metadata=metadata,
            error_type="schema_error",
            message=str(exc),
            source_category=_schema_error_category(str(exc)),
        )

    try:
        return score_case(pair_spec, payload, metadata=metadata)
    except AnswerSchemaError as exc:
        return _failure_score(
            pair_spec,
            metadata=metadata,
            error_type="schema_error",
            message=str(exc),
            source_category=_schema_error_category(str(exc)),
        )


def _aggregate_variant(
    score_results: Sequence[Mapping[str, Any]],
    *,
    effective: bool,
) -> dict[str, Any]:
    if effective:
        selected = list(score_results)
        count_key = "effective_counts"
        metric_key = "effective_metrics"
    else:
        selected = [
            result
            for result in score_results
            if result.get("scoreability", {}).get("status") == "scorable"
        ]
        count_key = "conditional_counts"
        metric_key = "conditional_metrics"
    if not selected:
        return {
            "status": "not_scorable",
            "reason": "no_scorable_results",
            "case_count": 0,
            "counts": {"tp": 0, "fp": 0, "fn": 0},
            "micro": None,
            "macro": None,
            "macro_unit": "case",
        }

    counts = _sum_counts(
        result.get(count_key, {}) if isinstance(result.get(count_key), Mapping) else {}
        for result in selected
    )
    micro = _metrics(counts)
    metric_rows = [
        result.get(metric_key)
        for result in selected
        if isinstance(result.get(metric_key), Mapping)
    ]
    macro = {
        key: sum(float(row[key]) for row in metric_rows) / len(metric_rows)
        for key in ("precision", "recall", "f1")
    }
    return {
        "status": "scorable",
        "reason": None,
        "case_count": len(selected),
        "counts": counts,
        "micro": micro,
        "macro": macro,
        "macro_unit": "case",
    }


def aggregate_score_results(score_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate persisted per-case scores into conditional/effective metrics."""

    results = list(score_results)
    return {
        "conditional": _aggregate_variant(results, effective=False),
        "effective": _aggregate_variant(results, effective=True),
    }


def _group_key(record: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(record.get("track", "unknown")),
        str(record.get("suite", "unknown")),
        str(record.get("mode", "unknown")),
    )


def _group_summaries(score_results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for result in score_results:
        grouped[_group_key(result)].append(result)
    summaries: list[dict[str, Any]] = []
    for (track, suite, mode), results in sorted(grouped.items()):
        summaries.append(
            {
                "track": track,
                "suite": suite,
                "mode": mode,
                "answer": aggregate_score_results(results),
            }
        )
    return summaries


def calculate_mode_lift(score_results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compute paired graph-assisted minus naive *effective* F1 by suite/track."""

    grouped: dict[tuple[str, str], dict[str, list[Mapping[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for result in score_results:
        track, suite, mode = _group_key(result)
        grouped[(track, suite)][mode].append(result)

    lifts: list[dict[str, Any]] = []
    for (track, suite), by_mode in sorted(grouped.items()):
        comparison_mode = _GRAPH_ASSISTED_MODE_BY_SUITE.get(suite)
        base = by_mode.get("naive", [])
        comparison = by_mode.get(comparison_mode, []) if comparison_mode else []
        item: dict[str, Any] = {
            "track": track,
            "suite": suite,
            "baseline_mode": "naive",
            "comparison_mode": comparison_mode,
            "metric": "effective_f1",
            "status": "not_scorable",
            "reason": None,
            "paired_case_count": 0,
            "baseline_effective_f1": None,
            "comparison_effective_f1": None,
            "mode_lift": None,
            "baseline_answer_contract": None,
            "comparison_answer_contract": None,
        }
        if comparison_mode is None:
            item["reason"] = "suite_has_no_primary_graph_assisted_mode"
            lifts.append(item)
            continue
        if not base or not comparison:
            item["reason"] = "missing_required_mode"
            lifts.append(item)
            continue

        def as_case_map(rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]] | None:
            mapped: dict[str, Mapping[str, Any]] = {}
            for row in rows:
                case_id = row.get("case_id")
                if not isinstance(case_id, str) or not case_id:
                    return None
                if case_id in mapped:
                    return None
                mapped[case_id] = row
            return mapped

        base_map = as_case_map(base)
        comparison_map = as_case_map(comparison)
        if base_map is None or comparison_map is None:
            item["reason"] = "missing_or_duplicate_case_id"
            lifts.append(item)
            continue
        shared = sorted(set(base_map).intersection(comparison_map))
        if not shared:
            item["reason"] = "no_paired_case_results"
            lifts.append(item)
            continue
        base_contract = _answer_contract_summary([base_map[case_id] for case_id in shared])
        comparison_contract = _answer_contract_summary(
            [comparison_map[case_id] for case_id in shared]
        )
        item["paired_case_count"] = len(shared)
        item["baseline_answer_contract"] = base_contract
        item["comparison_answer_contract"] = comparison_contract
        if base_contract["status"] != "passed" or comparison_contract["status"] != "passed":
            item["reason"] = "answer_contract_failure"
            lifts.append(item)
            continue
        base_summary = aggregate_score_results([base_map[case_id] for case_id in shared])
        comparison_summary = aggregate_score_results(
            [comparison_map[case_id] for case_id in shared]
        )
        baseline_f1 = base_summary["effective"]["micro"]["f1"]
        comparison_f1 = comparison_summary["effective"]["micro"]["f1"]
        item.update(
            {
                "status": "scorable",
                "baseline_effective_f1": baseline_f1,
                "comparison_effective_f1": comparison_f1,
                "mode_lift": comparison_f1 - baseline_f1,
            }
        )
        lifts.append(item)
    return lifts


def _explicit_ids(value: Any) -> list[str]:
    """Read identifiers only from declared ID fields; never parse prose/text."""

    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        for key in (
            "evidence_id",
            "reference_id",
            "source_id",
            "document_id",
            "chunk_id",
            "id",
        ):
            if key in value:
                return _explicit_ids(value[key])
        return []
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        result: list[str] = []
        for item in value:
            result.extend(_explicit_ids(item))
        return result
    return []


def _ids_from_container(container: Mapping[str, Any], keys: Sequence[str]) -> list[str] | None:
    for key in keys:
        if key in container:
            return _explicit_ids(container[key])
    return None


def _crosswalk_passed(record: Mapping[str, Any]) -> bool:
    crosswalk = record.get("crosswalk")
    if isinstance(crosswalk, Mapping):
        return crosswalk.get("status") == "passed"
    return record.get("crosswalk_status") == "passed"


def _gold_live_evidence_ids(record: Mapping[str, Any]) -> list[str] | None:
    """Resolve frozen source evidence to exact live handles through crosswalk.

    The source-side ``gold_evidence`` object remains untouched.  When runtime
    crosswalk records exist, only their explicit ``matched_handles`` are valid
    retrieval/citation targets; no filename or text similarity fallback occurs.
    Synthetic artifacts that intentionally omit a crosswalk record may use
    explicitly supplied evidence IDs directly.
    """

    crosswalk = record.get("crosswalk")
    if isinstance(crosswalk, Mapping) and "records" in crosswalk:
        records = crosswalk.get("records")
        if isinstance(records, (str, bytes)) or not isinstance(records, Sequence) or not records:
            return None
        handles: list[str] = []
        for item in records:
            if not isinstance(item, Mapping) or item.get("status") != "matched":
                return None
            values = item.get("matched_handles")
            if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
                return None
            explicit = _explicit_ids(values)
            if not explicit:
                return None
            handles.extend(explicit)
        return handles
    return _explicit_ids(record.get("gold_evidence"))


def _evidence_group_metrics(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not records:
        return {"status": "not_scorable", "reason": "no_records"}
    if not all(_crosswalk_passed(record) for record in records):
        return {"status": "not_scorable", "reason": "crosswalk_not_passed"}
    if any(_declared_error(record) is not None for record in records):
        return {"status": "not_scorable", "reason": "runtime_or_endpoint_error"}

    evidence_counts = {"tp": 0, "fp": 0, "fn": 0}
    retrieval_tp = 0
    retrieval_gold = 0
    fully_covered_cases = 0
    for record in records:
        gold_ids = _gold_live_evidence_ids(record)
        if not gold_ids:
            return {"status": "not_scorable", "reason": "missing_crosswalk_live_evidence_ids"}
        gold = set(gold_ids)

        retrieval = record.get("retrieval")
        answer = record.get("answer")
        if not isinstance(retrieval, Mapping) or not isinstance(answer, Mapping):
            return {"status": "not_scorable", "reason": "missing_endpoint_artifact"}
        retrieval_ids = _ids_from_container(
            retrieval,
            ("references", "evidence_ids", "document_ids", "chunks", "results"),
        )
        citation_ids = _ids_from_container(
            answer,
            ("references", "reference_ids", "citation_ids"),
        )
        if retrieval_ids is None or citation_ids is None:
            return {"status": "not_scorable", "reason": "missing_explicit_evidence_ids"}

        retrieved = set(retrieval_ids)
        cited = set(citation_ids)
        retrieval_matches = gold.intersection(retrieved)
        citation_matches = gold.intersection(cited)
        retrieval_tp += len(retrieval_matches)
        retrieval_gold += len(gold)
        fully_covered_cases += int(gold.issubset(retrieved))
        evidence_counts["tp"] += len(citation_matches)
        evidence_counts["fp"] += len(cited - gold)
        evidence_counts["fn"] += len(gold - cited)

    evidence = _metrics(evidence_counts)
    return {
        "status": "scorable",
        "reason": None,
        "case_count": len(records),
        "evidence_counts": evidence_counts,
        "evidence_precision": evidence["precision"],
        "evidence_recall": evidence["recall"],
        "evidence_f1": evidence["f1"],
        "gold_retrieval_recall_at_k": retrieval_tp / retrieval_gold if retrieval_gold else 0.0,
        "gold_evidence_coverage": fully_covered_cases / len(records),
        "citation_alignment_rate": evidence["precision"],
        "_retrieval_tp": retrieval_tp,
        "_retrieval_gold": retrieval_gold,
        "_covered_cases": fully_covered_cases,
    }


def compute_evidence_metrics(raw_records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute evidence metrics only where the strict crosswalk gate passed."""

    records = list(raw_records)
    grouped: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        grouped[_group_key(record)].append(record)
    if not grouped:
        return {"status": "not_scorable", "reason": "no_records", "groups": [], "overall": None}

    groups: list[dict[str, Any]] = []
    for key, rows in sorted(grouped.items()):
        track, suite, mode = key
        result = _evidence_group_metrics(rows)
        groups.append({"track": track, "suite": suite, "mode": mode, **result})
    scorable = [item for item in groups if item["status"] == "scorable"]
    if len(scorable) != len(groups):
        return {
            "status": "not_scorable",
            "reason": "one_or_more_groups_not_scorable",
            "groups": groups,
            "overall": None,
        }

    counts = _sum_counts(item["evidence_counts"] for item in scorable)
    metrics = _metrics(counts)
    retrieval_tp = sum(int(item["_retrieval_tp"]) for item in scorable)
    retrieval_gold = sum(int(item["_retrieval_gold"]) for item in scorable)
    covered = sum(int(item["_covered_cases"]) for item in scorable)
    case_count = sum(int(item["case_count"]) for item in scorable)
    overall = {
        "status": "scorable",
        "reason": None,
        "case_count": case_count,
        "evidence_counts": counts,
        "evidence_precision": metrics["precision"],
        "evidence_recall": metrics["recall"],
        "evidence_f1": metrics["f1"],
        "gold_retrieval_recall_at_k": retrieval_tp / retrieval_gold if retrieval_gold else 0.0,
        "gold_evidence_coverage": covered / case_count if case_count else 0.0,
        "citation_alignment_rate": metrics["precision"],
    }
    return {"status": "scorable", "reason": None, "groups": groups, "overall": overall}


def _summary_by_group(
    group_summaries: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    return {
        (str(item["track"]), str(item["suite"]), str(item["mode"])): item
        for item in group_summaries
    }


def _evidence_by_group(
    evidence: Mapping[str, Any],
) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    groups = evidence.get("groups", [])
    if not isinstance(groups, Sequence):
        return {}
    return {
        (str(item["track"]), str(item["suite"]), str(item["mode"])): item
        for item in groups
        if isinstance(item, Mapping)
    }


def calculate_readiness(
    score_results: Sequence[Mapping[str, Any]],
    evidence_metrics: Mapping[str, Any],
) -> dict[str, Any]:
    """Calculate the readiness index only for a fully scorable 60-pair run."""

    results = list(score_results)
    pair_ids = {
        str(result["question_pair_id"])
        for result in results
        if isinstance(result.get("question_pair_id"), str) and result["question_pair_id"]
    }
    group_summaries = _group_summaries(results)
    group_map = _summary_by_group(group_summaries)
    evidence_map = _evidence_by_group(evidence_metrics)

    track_names = sorted({str(result.get("track", "unknown")) for result in results})
    components: dict[str, dict[str, Any]] = {}
    graph_answer_results: list[Mapping[str, Any]] = []
    graph_evidence_groups: list[Mapping[str, Any]] = []
    global_answer_results: list[Mapping[str, Any]] = []

    for track in track_names:
        for suite, mode in _GRAPH_ASSISTED_MODE_BY_SUITE.items():
            group = group_map.get((track, suite, mode))
            evidence_group = evidence_map.get((track, suite, mode))
            if group is None or group["answer"]["effective"]["status"] != "scorable":
                continue
            graph_answer_results.extend(
                [
                    result
                    for result in results
                    if _group_key(result) == (track, suite, mode)
                ]
            )
            if suite == "global_cross_source":
                global_answer_results.extend(
                    [
                        result
                        for result in results
                        if _group_key(result) == (track, suite, mode)
                    ]
                )
            if evidence_group is not None and evidence_group.get("status") == "scorable":
                graph_evidence_groups.append(evidence_group)

    expected_graph_group_count = len(track_names) * len(_GRAPH_ASSISTED_MODE_BY_SUITE)
    actual_graph_group_count = len(
        {
            _group_key(result)
            for result in graph_answer_results
        }
    )
    if actual_graph_group_count == expected_graph_group_count and graph_answer_results:
        graph_answer = aggregate_score_results(graph_answer_results)["effective"]
        components["graph_assisted_effective_answer_f1"] = {
            "status": "scorable",
            "value": graph_answer["micro"]["f1"],
        }
    else:
        components["graph_assisted_effective_answer_f1"] = {
            "status": "not_scorable",
            "value": None,
        }

    if len(graph_evidence_groups) == expected_graph_group_count and graph_evidence_groups:
        evidence_counts = _sum_counts(
            group["evidence_counts"] for group in graph_evidence_groups
        )
        evidence_stats = _metrics(evidence_counts)
        retrieval_tp = sum(int(group["_retrieval_tp"]) for group in graph_evidence_groups)
        retrieval_gold = sum(
            int(group["_retrieval_gold"]) for group in graph_evidence_groups
        )
        components["graph_assisted_effective_evidence_f1"] = {
            "status": "scorable",
            "value": evidence_stats["f1"],
        }
        components["gold_retrieval_recall_at_k"] = {
            "status": "scorable",
            "value": retrieval_tp / retrieval_gold if retrieval_gold else 0.0,
        }
    else:
        components["graph_assisted_effective_evidence_f1"] = {
            "status": "not_scorable",
            "value": None,
        }
        components["gold_retrieval_recall_at_k"] = {
            "status": "not_scorable",
            "value": None,
        }

    expected_global_group_count = len(track_names)
    actual_global_group_count = len(
        {_group_key(result) for result in global_answer_results}
    )
    if actual_global_group_count == expected_global_group_count and global_answer_results:
        global_answer = aggregate_score_results(global_answer_results)["effective"]
        components["global_cross_source_effective_answer_f1"] = {
            "status": "scorable",
            "value": global_answer["micro"]["f1"],
        }
    else:
        components["global_cross_source_effective_answer_f1"] = {
            "status": "not_scorable",
            "value": None,
        }

    reasons: list[str] = []
    if len(pair_ids) != 60:
        reasons.append("requires_exactly_60_pairs")
    if not components or any(value["status"] != "scorable" for value in components.values()):
        reasons.append("required_component_not_scorable")
    if reasons:
        return {
            "status": "not_scorable",
            "reason_codes": reasons,
            "pair_count": len(pair_ids),
            "components": components,
            "index": None,
        }

    index = (
        0.35 * components["graph_assisted_effective_answer_f1"]["value"]
        + 0.25 * components["graph_assisted_effective_evidence_f1"]["value"]
        + 0.20 * components["gold_retrieval_recall_at_k"]["value"]
        + 0.20 * components["global_cross_source_effective_answer_f1"]["value"]
    )
    return {
        "status": "scorable",
        "reason_codes": [],
        "pair_count": len(pair_ids),
        "components": components,
        "index": index,
    }


def _error_taxonomy(score_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    for result in score_results:
        error = result.get("error")
        if isinstance(error, Mapping):
            counts[str(error.get("type", "runtime_error"))] += 1
            category = error.get("source_category")
            if isinstance(category, str) and category:
                categories[category] += 1
    return {
        "total": sum(counts.values()),
        "counts": dict(sorted(counts.items())),
        "categories": dict(sorted(categories.items())),
    }


def _answer_scoreability(score_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total = len(score_results)
    scorable = sum(
        result.get("scoreability", {}).get("status") == "scorable"
        for result in score_results
    )
    if not total or not scorable:
        status = "not_scorable"
    elif scorable == total:
        status = "scorable"
    else:
        status = "partial"
    return {"status": status, "total": total, "scorable": scorable, "not_scorable": total - scorable}


def _answer_contract_summary(score_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Separate endpoint/format/schema availability from semantic F1."""

    total = len(score_results)
    scorable = sum(
        result.get("scoreability", {}).get("status") == "scorable"
        for result in score_results
    )
    error_types = Counter(
        str(error.get("type", "runtime_error"))
        for result in score_results
        for error in [result.get("error")]
        if isinstance(error, Mapping)
    )
    parse_errors = error_types.get("parse_error", 0)
    schema_errors = error_types.get("schema_error", 0)
    if not total:
        status = "not_scorable"
        reason = "no_case_results"
    elif scorable == total:
        status = "passed"
        reason = None
    elif scorable == 0 and parse_errors + schema_errors == total:
        status = "failed"
        reason = "answer_contract_failure"
    else:
        status = "partial"
        reason = "one_or_more_answer_contract_failures"
    return {
        "status": status,
        "reason": reason,
        "total": total,
        "parse_success": total - parse_errors,
        "schema_success": scorable,
        "format_error": parse_errors,
        "schema_error": schema_errors,
    }


def _endpoint_summary(raw_records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Reconcile persisted transport traces without inferring semantic quality."""

    result: dict[str, Any] = {}
    for field in ("retrieval", "answer"):
        statuses: Counter[str] = Counter()
        for record in raw_records:
            trace = record.get(field)
            if isinstance(trace, Mapping):
                statuses[str(trace.get("status", "unknown"))] += 1
        total = sum(statuses.values())
        result[field] = {
            "total": total,
            "success": statuses.get("success", 0),
            "error": statuses.get("error", 0),
            "status_counts": dict(sorted(statuses.items())),
        }
    return result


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
