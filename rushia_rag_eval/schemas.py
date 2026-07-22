"""Stdlib-only, fail-closed schemas for frozen RAG evaluation artifacts."""

from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any


ANSWER_TYPES = frozenset({"scalar", "set", "numeric", "boolean", "ordered_list"})
SUITES = frozenset({"source_local", "global_cross_source"})
TRACKS = frozenset({"source_original", "translated_zh_tw"})
REVIEW_DECISIONS = frozenset({"approve", "edit", "reject", "pending"})
MATCH_RULES_BY_TYPE = {
    "scalar": frozenset({"exact", "normalized_exact"}),
    "set": frozenset({"set_exact"}),
    "numeric": frozenset({"numeric_exact"}),
    "boolean": frozenset({"exact", "normalized_exact"}),
    "ordered_list": frozenset({"exact", "normalized_exact"}),
}
DEFAULT_MATCH_RULE_BY_TYPE = {
    "scalar": "normalized_exact",
    "set": "set_exact",
    "numeric": "numeric_exact",
    "boolean": "exact",
    "ordered_list": "normalized_exact",
}


class SchemaValidationError(ValueError):
    """A frozen benchmark contract is incomplete, ambiguous, or unsafe."""


def _object(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise SchemaValidationError(f"{context} must be an object")
    return copy.deepcopy(dict(value))


def _string(value: Any, context: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise SchemaValidationError(f"{context} must be a string")
    if not allow_empty and not value.strip():
        raise SchemaValidationError(f"{context} must not be empty")
    return value


def _identifier(value: Any, context: str) -> str:
    value = _string(value, context)
    if any(character in value for character in ("/", "\\", "\x00")):
        raise SchemaValidationError(f"{context} must not contain path separators")
    return value


def _list(value: Any, context: str) -> list[Any]:
    if not isinstance(value, list):
        raise SchemaValidationError(f"{context} must be a list")
    return copy.deepcopy(value)


def _no_unknown_keys(value: Mapping[str, Any], allowed: set[str], context: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise SchemaValidationError(f"{context} has unsupported fields: {', '.join(unknown)}")


def _normalise_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _finite_number(value: Any, context: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchemaValidationError(f"{context} must be a number")
    if not math.isfinite(value):
        raise SchemaValidationError(f"{context} must be finite")
    return value


def _value_for_answer_type(value: Any, answer_type: str, context: str) -> Any:
    if answer_type == "numeric":
        return _finite_number(value, context)
    if answer_type == "boolean":
        if not isinstance(value, bool):
            raise SchemaValidationError(f"{context} must be a boolean")
        return value
    return _string(value, context)


def _unique(values: Sequence[Any], context: str, *, answer_type: str) -> None:
    fingerprints: set[str] = set()
    for value in values:
        if answer_type in {"scalar", "set", "ordered_list"}:
            fingerprint = _normalise_text(value)
        else:
            fingerprint = json.dumps(value, sort_keys=True)
        if fingerprint in fingerprints:
            raise SchemaValidationError(f"{context} contains duplicate values")
        fingerprints.add(fingerprint)


def _accepted_values(value: Any, answer_type: str, context: str) -> list[Any]:
    values = _list(value, context)
    if not values:
        raise SchemaValidationError(f"{context} must not be empty")
    normalised = [
        _value_for_answer_type(item, answer_type, f"{context}[{index}]")
        for index, item in enumerate(values)
    ]
    # ``scalar`` supports alternative accepted forms; every other v1 type
    # represents one frozen value/set/list and duplicate values are ambiguous.
    if answer_type != "scalar":
        _unique(normalised, context, answer_type=answer_type)
    return normalised


def _evidence_ids(value: Any, context: str) -> list[str]:
    values = _list(value, context)
    if not values:
        raise SchemaValidationError(f"{context} must not be empty")
    result = [_identifier(item, f"{context}[{index}]") for index, item in enumerate(values)]
    if len(set(result)) != len(result):
        raise SchemaValidationError(f"{context} contains duplicate values")
    return result


def validate_slot(slot: Mapping[str, Any], *, answer_type: str | None = None) -> dict[str, Any]:
    """Validate one gold slot and return a copied normalized object."""
    result = _object(slot, "slot")
    _no_unknown_keys(
        result,
        {
            "slot_id",
            "required",
            "answer_type",
            "match_rule",
            "accepted_values",
            "evidence_ids",
            "evidence_excerpt",
            "evidence_excerpts",
        },
        "slot",
    )
    slot_id = _identifier(result.get("slot_id"), "slot.slot_id")
    effective_answer_type = result.get("answer_type", answer_type)
    if effective_answer_type not in ANSWER_TYPES:
        raise SchemaValidationError(f"slot {slot_id!r} has unsupported answer_type")
    match_rule = result.get("match_rule", DEFAULT_MATCH_RULE_BY_TYPE[effective_answer_type])
    if match_rule not in MATCH_RULES_BY_TYPE[effective_answer_type]:
        raise SchemaValidationError(
            f"slot {slot_id!r}.match_rule is not valid for {effective_answer_type}"
        )
    required = result.get("required")
    if not isinstance(required, bool):
        raise SchemaValidationError(f"slot {slot_id!r}.required must be a boolean")
    accepted_values = _accepted_values(
        result.get("accepted_values"), effective_answer_type, f"slot {slot_id!r}.accepted_values"
    )
    evidence_ids = _evidence_ids(result.get("evidence_ids"), f"slot {slot_id!r}.evidence_ids")

    normalized: dict[str, Any] = {
        "slot_id": slot_id,
        "required": required,
        "answer_type": effective_answer_type,
        "match_rule": match_rule,
        "accepted_values": accepted_values,
        "evidence_ids": evidence_ids,
    }
    for field in ("evidence_excerpt", "evidence_excerpts"):
        if field not in result:
            continue
        raw = result[field]
        if field == "evidence_excerpt":
            normalized[field] = _string(raw, f"slot {slot_id!r}.{field}")
        else:
            excerpts = _list(raw, f"slot {slot_id!r}.{field}")
            if not excerpts:
                raise SchemaValidationError(f"slot {slot_id!r}.{field} must not be empty")
            normalized[field] = [
                _string(item, f"slot {slot_id!r}.{field}[{index}]")
                for index, item in enumerate(excerpts)
            ]
    return normalized


def validate_pair_spec(pair_spec: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the shared, frozen semantics of a bilingual question pair."""
    result = _object(pair_spec, "pair_spec")
    _no_unknown_keys(
        result,
        {
            "pair_spec_id",
            "intent",
            "answer_type",
            "slots",
            "facts",
            "evidence_ids",
            "evidence_excerpt",
            "evidence_excerpts",
            "notes",
        },
        "pair_spec",
    )
    intent_value = result.get("intent")
    intent = None if intent_value is None else _string(intent_value, "pair_spec.intent")
    answer_type = result.get("answer_type")
    if answer_type not in ANSWER_TYPES:
        raise SchemaValidationError("pair_spec.answer_type is required and must be a v1 answer type")
    raw_slots = _list(result.get("slots"), "pair_spec.slots")
    if not raw_slots:
        raise SchemaValidationError("pair_spec.slots must not be empty")
    slots = [validate_slot(slot, answer_type=answer_type) for slot in raw_slots]
    slot_ids = [slot["slot_id"] for slot in slots]
    if len(set(slot_ids)) != len(slot_ids):
        raise SchemaValidationError("pair_spec.slots contains duplicate slot_id")

    normalized: dict[str, Any] = {"answer_type": answer_type, "slots": slots}
    if intent is not None:
        normalized["intent"] = intent
    if "pair_spec_id" in result:
        normalized["pair_spec_id"] = _identifier(result["pair_spec_id"], "pair_spec.pair_spec_id")
    if "facts" in result:
        facts = _list(result["facts"], "pair_spec.facts")
        normalized["facts"] = [_string(item, f"pair_spec.facts[{index}]") for index, item in enumerate(facts)]
    if "evidence_ids" in result:
        normalized["evidence_ids"] = _evidence_ids(result["evidence_ids"], "pair_spec.evidence_ids")
    for field in ("evidence_excerpt", "notes"):
        if field in result:
            normalized[field] = _string(result[field], f"pair_spec.{field}")
    if "evidence_excerpts" in result:
        excerpts = _list(result["evidence_excerpts"], "pair_spec.evidence_excerpts")
        if not excerpts:
            raise SchemaValidationError("pair_spec.evidence_excerpts must not be empty")
        normalized["evidence_excerpts"] = [
            _string(value, f"pair_spec.evidence_excerpts[{index}]")
            for index, value in enumerate(excerpts)
        ]
    return normalized


def _secret_values(pair_spec: Mapping[str, Any]) -> list[str]:
    secrets: list[str] = []
    for slot in pair_spec["slots"]:
        secrets.extend(str(value) for value in slot["accepted_values"])
        excerpt = slot.get("evidence_excerpt")
        if isinstance(excerpt, str):
            secrets.append(excerpt)
        excerpts = slot.get("evidence_excerpts")
        if isinstance(excerpts, list):
            secrets.extend(item for item in excerpts if isinstance(item, str))
    for field in ("evidence_excerpt",):
        value = pair_spec.get(field)
        if isinstance(value, str):
            secrets.append(value)
    excerpts = pair_spec.get("evidence_excerpts")
    if isinstance(excerpts, list):
        secrets.extend(item for item in excerpts if isinstance(item, str))
    return [secret for secret in secrets if _normalise_text(secret)]


def _strings_in_payload(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [item for child in value.values() for item in _strings_in_payload(child)]
    if isinstance(value, list):
        return [item for child in value for item in _strings_in_payload(child)]
    return []


def ensure_no_gold_leakage(
    question: str | Mapping[str, Any],
    pair_spec: Mapping[str, Any],
    *,
    request: str | Mapping[str, Any] | None = None,
) -> None:
    """Reject accepted gold values or evidence excerpts included in a request."""
    normalized_spec = validate_pair_spec(pair_spec)
    request_strings = _strings_in_payload(question)
    if request is not None:
        request_strings.extend(_strings_in_payload(request))
    normalized_request = [_normalise_text(item) for item in request_strings]
    for secret in _secret_values(normalized_spec):
        normalized_secret = _normalise_text(secret)
        if any(normalized_secret in item for item in normalized_request):
            raise SchemaValidationError("question or request leaks accepted gold/evidence content")


def validate_question_case(
    question_case: Mapping[str, Any], *, pair_spec: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Validate one language-specific case without exposing its frozen gold."""
    result = _object(question_case, "question_case")
    _no_unknown_keys(
        result,
        {
            "case_id",
            "question_pair_id",
            "suite",
            "track",
            "question",
            "question_text",
            "request",
            "pair_spec",
            "metadata",
        },
        "question_case",
    )
    case_id = _identifier(result.get("case_id"), "question_case.case_id")
    pair_id = _identifier(result.get("question_pair_id"), "question_case.question_pair_id")
    suite = result.get("suite")
    if suite not in SUITES:
        raise SchemaValidationError("question_case.suite must be source_local or global_cross_source")
    track = result.get("track")
    if track not in TRACKS:
        raise SchemaValidationError("question_case.track must be a supported language track")
    if "question" in result and "question_text" in result:
        raise SchemaValidationError("question_case must use only one of question or question_text")
    question = _string(result.get("question", result.get("question_text")), "question_case.question")
    request = result.get("request")
    if request is not None and not isinstance(request, (str, Mapping)):
        raise SchemaValidationError("question_case.request must be a string or object")
    embedded_spec = result.get("pair_spec")
    effective_spec = pair_spec if pair_spec is not None else embedded_spec
    normalized_spec: dict[str, Any] | None = None
    if effective_spec is not None:
        normalized_spec = validate_pair_spec(effective_spec)
        ensure_no_gold_leakage(question, normalized_spec, request=request)

    normalized: dict[str, Any] = {
        "case_id": case_id,
        "question_pair_id": pair_id,
        "suite": suite,
        "track": track,
        "question": question,
    }
    if request is not None:
        normalized["request"] = copy.deepcopy(request)
    if normalized_spec is not None and embedded_spec is not None:
        normalized["pair_spec"] = normalized_spec
    if "metadata" in result:
        if not isinstance(result["metadata"], Mapping):
            raise SchemaValidationError("question_case.metadata must be an object")
        normalized["metadata"] = copy.deepcopy(dict(result["metadata"]))
    return normalized


def validate_question_pair(pair: Mapping[str, Any]) -> list[str]:
    """Validate a pair wrapper; valid pairs return an empty issue list.

    The list-shaped success result is convenient for CLI report aggregation,
    while all blockers raise ``SchemaValidationError`` (a ``ValueError``).
    """
    result = _object(pair, "question_pair")
    pair_id = _identifier(result.get("question_pair_id"), "question_pair.question_pair_id")
    suite = result.get("suite")
    if suite not in SUITES:
        raise SchemaValidationError("question_pair.suite must be source_local or global_cross_source")
    pair_spec = validate_pair_spec(result.get("pair_spec"))

    cases: list[Mapping[str, Any]] = []
    if "questions" in result:
        questions = result["questions"]
        if isinstance(questions, Mapping):
            for track, question in questions.items():
                if isinstance(question, str):
                    case = {
                        "case_id": f"{pair_id}--{track}",
                        "track": track,
                        "question": question,
                    }
                elif isinstance(question, Mapping):
                    case = dict(question)
                    case.setdefault("track", track)
                else:
                    raise SchemaValidationError(
                        "question_pair.questions values must be question strings or objects"
                    )
                cases.append(case)
        elif isinstance(questions, list):
            cases = questions
        else:
            raise SchemaValidationError("question_pair.questions must be an object or list")
    else:
        for track in TRACKS:
            if track in result:
                case = result[track]
                if not isinstance(case, Mapping):
                    raise SchemaValidationError(f"question_pair.{track} must be an object")
                item = dict(case)
                item.setdefault("track", track)
                cases.append(item)

    if cases:
        seen_tracks: set[str] = set()
        for raw_case in cases:
            case = dict(raw_case)
            case.setdefault("question_pair_id", pair_id)
            case.setdefault("suite", suite)
            normalized_case = validate_question_case(case, pair_spec=pair_spec)
            if normalized_case["question_pair_id"] != pair_id or normalized_case["suite"] != suite:
                raise SchemaValidationError("question case does not match its pair identity or suite")
            seen_tracks.add(normalized_case["track"])
        if seen_tracks != TRACKS:
            raise SchemaValidationError("question_pair must contain both language tracks")
    return []


def _slot_answer_values(values: Any, answer_type: str, context: str) -> list[Any]:
    values = _list(values, context)
    return [
        _value_for_answer_type(value, answer_type, f"{context}[{index}]")
        for index, value in enumerate(values)
    ]


def validate_answer_payload(
    payload: Mapping[str, Any], pair_spec: Mapping[str, Any]
) -> dict[str, Any]:
    """Validate one parsed model answer using the canonical closed-slot shape."""
    result = _object(payload, "answer_payload")
    _no_unknown_keys(result, {"answer_text", "answers"}, "answer_payload")
    # ``answer_text`` is diagnostic-only.  A valid closed-slot response may
    # omit it entirely (notably an empty prediction that must score as zero).
    answer_text = _string(
        result.get("answer_text", ""), "answer_payload.answer_text", allow_empty=True
    )
    raw_answers = _list(result.get("answers"), "answer_payload.answers")
    spec = validate_pair_spec(pair_spec)
    slots = {slot["slot_id"]: slot for slot in spec["slots"]}
    answers: list[dict[str, Any]] = []
    seen_slot_ids: set[str] = set()
    for index, raw_answer in enumerate(raw_answers):
        answer = _object(raw_answer, f"answer_payload.answers[{index}]")
        _no_unknown_keys(answer, {"slot_id", "values", "reference_ids"}, f"answer_payload.answers[{index}]")
        slot_id = _identifier(answer.get("slot_id"), f"answer_payload.answers[{index}].slot_id")
        if slot_id not in slots:
            raise SchemaValidationError(f"answer references unknown slot_id: {slot_id}")
        if slot_id in seen_slot_ids:
            raise SchemaValidationError(f"answer repeats slot_id: {slot_id}")
        seen_slot_ids.add(slot_id)
        values = _slot_answer_values(
            answer.get("values"), slots[slot_id]["answer_type"], f"answer {slot_id}.values"
        )
        reference_ids = answer.get("reference_ids", [])
        reference_ids = _list(reference_ids, f"answer {slot_id}.reference_ids")
        references = [
            _identifier(value, f"answer {slot_id}.reference_ids[{ref_index}]")
            for ref_index, value in enumerate(reference_ids)
        ]
        if len(set(references)) != len(references):
            raise SchemaValidationError(f"answer {slot_id}.reference_ids contains duplicates")
        answers.append({"slot_id": slot_id, "values": values, "reference_ids": references})
    return {"answer_text": answer_text, "answers": answers}


def validate_review_decision(decision: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one human review input used by validation/freeze workflows."""
    result = _object(decision, "review_decision")
    # Dataset artifacts use one decision per pair target.  Support that
    # contract as well as the compact target_id form below, while normalising
    # both to a stable target_id for generic callers.
    if "question_pair_id" in result or "replacement" in result:
        _no_unknown_keys(
            result,
            {
                "question_pair_id",
                "target_type",
                "decision",
                "replacement",
                "reviewer",
                "reviewed_at",
                "note",
            },
            "review_decision",
        )
        pair_id = _identifier(result.get("question_pair_id"), "review_decision.question_pair_id")
        target_type = result.get("target_type")
        if target_type not in {"pair_spec", *TRACKS}:
            raise SchemaValidationError("review_decision.target_type is unsupported")
        decision_value = result.get("decision")
        if decision_value not in {"approve", "edit", "reject"}:
            raise SchemaValidationError("review_decision.decision must be approve, edit, or reject")
        if decision_value == "edit" and result.get("replacement") in (None, ""):
            raise SchemaValidationError("edit review decision requires replacement")
        reviewer = _string(result.get("reviewer"), "review_decision.reviewer")
        normalized = {
            "target_id": f"{pair_id}:{target_type}",
            "question_pair_id": pair_id,
            "target_type": target_type,
            "decision": decision_value,
            "reviewer": reviewer,
        }
        for field in ("replacement", "reviewed_at", "note"):
            if field in result:
                normalized[field] = copy.deepcopy(result[field])
        return normalized

    _no_unknown_keys(
        result,
        {"decision_id", "target_id", "target_type", "decision", "reviewer", "reason", "edited_payload"},
        "review_decision",
    )
    target_id = _identifier(result.get("target_id"), "review_decision.target_id")
    decision_value = result.get("decision")
    if decision_value not in REVIEW_DECISIONS:
        raise SchemaValidationError("review_decision.decision must be approve, edit, reject, or pending")
    if decision_value == "edit" and "edited_payload" not in result:
        raise SchemaValidationError("edit review decision requires edited_payload")
    normalized: dict[str, Any] = {"target_id": target_id, "decision": decision_value}
    for field in ("decision_id", "target_type", "reviewer", "reason"):
        if field in result:
            normalized[field] = _identifier(result[field], f"review_decision.{field}") if field in {"decision_id", "target_type"} else _string(result[field], f"review_decision.{field}")
    if "edited_payload" in result:
        if not isinstance(result["edited_payload"], Mapping):
            raise SchemaValidationError("review_decision.edited_payload must be an object")
        normalized["edited_payload"] = copy.deepcopy(dict(result["edited_payload"]))
    return normalized


def validate_review_decisions(decisions: list[Mapping[str, Any]] | Mapping[str, Any]) -> list[dict[str, Any]]:
    """Validate a decision list or a ``{\"decisions\": [...]}`` artifact."""
    raw = decisions.get("decisions") if isinstance(decisions, Mapping) else decisions
    result = _list(raw, "review_decisions")
    normalized = [validate_review_decision(item) for item in result]
    targets = [item["target_id"] for item in normalized]
    if len(set(targets)) != len(targets):
        raise SchemaValidationError("review_decisions contains duplicate target_id")
    return normalized


__all__ = [
    "ANSWER_TYPES",
    "DEFAULT_MATCH_RULE_BY_TYPE",
    "MATCH_RULES_BY_TYPE",
    "REVIEW_DECISIONS",
    "SUITES",
    "TRACKS",
    "SchemaValidationError",
    "ensure_no_gold_leakage",
    "validate_answer_payload",
    "validate_pair_spec",
    "validate_question_case",
    "validate_question_pair",
    "validate_review_decision",
    "validate_review_decisions",
    "validate_slot",
]
