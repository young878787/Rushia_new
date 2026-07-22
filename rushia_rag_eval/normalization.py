"""Strict parsing and deterministic value normalization for RAG evaluation.

This module intentionally does not try to recover answers from prose.  A model
answer is usable only when it is one complete JSON object (optionally wrapped
in one explicit ``json`` fenced block).  The scoring layer can therefore keep
free-text diagnostics without letting them influence correctness metrics.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any
import unicodedata


class JSONAnswerParseError(ValueError):
    """Raised when a model response is not exactly one legal JSON object."""


class NormalizationError(ValueError):
    """Raised when a closed answer value cannot be normalized safely."""


_JSON_FENCE_RE = re.compile(
    r"\A\s*```[ \t]*json[ \t]*\r?\n(?P<body>[\s\S]*?)\r?\n?```[ \t]*\s*\Z",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise JSONAnswerParseError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def _reject_nonstandard_constant(value: str) -> None:
    raise JSONAnswerParseError(f"non-standard JSON constant: {value}")


def _load_json_object(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonstandard_constant,
        )
    except JSONAnswerParseError:
        raise
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise JSONAnswerParseError("response is not valid JSON") from exc

    if not isinstance(payload, dict):
        raise JSONAnswerParseError("response JSON root must be an object")
    return payload


def parse_unique_json_object(raw_response: str | bytes) -> dict[str, Any]:
    """Parse exactly one JSON object, without prose or object extraction.

    Whitespace around a direct JSON object is allowed.  A response may instead
    contain exactly one fenced block explicitly marked ``json``; text outside
    that block, a second block/object, or an unlabelled code fence is rejected.
    """

    if isinstance(raw_response, bytes):
        try:
            text = raw_response.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise JSONAnswerParseError("response bytes are not UTF-8") from exc
    elif isinstance(raw_response, str):
        text = raw_response
    else:
        raise JSONAnswerParseError("response must be text containing a JSON object")

    fenced = _JSON_FENCE_RE.fullmatch(text)
    if fenced is not None:
        return _load_json_object(fenced.group("body"))
    return _load_json_object(text)


# Small aliases make the strict parser easy to discover from callers without
# introducing a permissive second implementation.
parse_answer_json = parse_unique_json_object
parse_response_json = parse_unique_json_object


def normalize_text(value: Any) -> str:
    """Apply the only text normalization permitted by closed-slot scoring."""

    if not isinstance(value, str):
        raise NormalizationError("text value must be a string")
    return _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", value).strip()).casefold()


def normalize_exact_text(value: Any) -> str:
    """Validate an exact text value without changing its representation."""

    if not isinstance(value, str):
        raise NormalizationError("exact text value must be a string")
    return value


def normalize_numeric(value: Any) -> Decimal:
    """Return a finite Decimal so JSON number spelling cannot affect equality."""

    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise NormalizationError("numeric value must be a JSON number or numeric string")
    if isinstance(value, float) and not math.isfinite(value):
        raise NormalizationError("numeric value must be finite")
    if isinstance(value, str) and not value.strip():
        raise NormalizationError("numeric value cannot be empty")
    try:
        normalized = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise NormalizationError("numeric value is invalid") from exc
    if not normalized.is_finite():
        raise NormalizationError("numeric value must be finite")
    return Decimal(0) if normalized == 0 else normalized.normalize()


def normalize_boolean(value: Any) -> bool:
    """Keep booleans type-safe; strings such as ``\"true\"`` are not guessed."""

    if not isinstance(value, bool):
        raise NormalizationError("boolean value must be true or false")
    return value


def normalize_text_collection(
    values: Sequence[Any],
    *,
    normalized: bool,
    ordered: bool,
) -> tuple[str, ...]:
    """Normalize a closed list/set while preserving the requested semantics."""

    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise NormalizationError("collection value must be a JSON array")
    item_normalizer = normalize_text if normalized else normalize_exact_text
    items = tuple(item_normalizer(value) for value in values)
    if ordered:
        return items
    if len(set(items)) != len(items):
        raise NormalizationError("set value cannot contain duplicate members")
    return tuple(sorted(items))


def prediction_is_empty(values: Sequence[Any], answer_type: str) -> bool:
    """Identify a deliberately empty closed answer without treating 0/false as empty."""

    if not values:
        return True
    if answer_type in {"scalar", "numeric", "boolean"}:
        return len(values) == 1 and isinstance(values[0], str) and not values[0].strip()
    if answer_type in {"set", "ordered_list"}:
        return all(isinstance(value, str) and not value.strip() for value in values)
    return False

