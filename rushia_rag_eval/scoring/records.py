"""Scoring for one raw benchmark record, including failed runs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..normalization import JSONAnswerParseError, parse_unique_json_object
from .slots import (
    AnswerSchemaError,
    GoldValidationError,
    ScoringError,
    _canonical_gold,
    _mapping,
    _metrics,
    _normalized_pair_spec,
    _slot_answer_type,
    _slot_match_rule,
    _sum_counts,
    score_case,
)

_SUCCESS_RUN_STATUSES = frozenset({"ok", "success", "completed", "complete"})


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
