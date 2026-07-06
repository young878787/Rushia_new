from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from rushia_memory.io import now_taipei_iso, read_json, stable_text_id, write_json
from rushia_memory.schemas import SCHEMA_VERSION
from rushia_memory.schemas.constants import ARTIFACT_HUMAN_REVIEW_LOG, ARTIFACT_REVIEW_HIGHLIGHTS

CONFLICT_WORTHY_PREDICATE_TOKENS = (
    "like",
    "likes",
    "preference",
    "favorite",
    "喜歡",
    "role",
    "identity",
    "job",
    "職業",
    "身份",
    "relationship",
    "friend",
    "關係",
    "time",
    "date",
    "before",
    "after",
    "時間",
)

PERSONA_SENSITIVE_TOKENS = (
    "健康",
    "醫療",
    "病",
    "逆流性食道炎",
    "身體不適",
    "心理",
    "焦慮",
    "不安",
    "寂寞",
    "粉絲",
    "獨佔",
    "佔有",
    "關係",
    "relationship",
    "轉生",
    "猜測",
    "可能",
)

PERSONA_REVIEW_FLAG_TOKENS = {
    "health": ("健康", "醫療", "病", "逆流性食道炎", "身體不適"),
    "mental_state": ("心理", "焦慮", "不安", "寂寞"),
    "possessiveness": ("粉絲", "獨佔", "佔有"),
    "relationship": ("關係", "relationship"),
    "speculation": ("轉生", "猜測", "可能"),
}


def build_conflict_queue(triples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for triple in triples:
        subject = _norm_text(triple.get("subject"))
        predicate = _norm_text(triple.get("predicate"))
        object_value = _norm_text(triple.get("object"))
        if not subject or not predicate or not object_value:
            continue
        grouped[(subject, predicate)].append(triple)

    for (subject, predicate), claims in sorted(grouped.items()):
        objects = sorted({_norm_text(claim.get("object")) for claim in claims if _norm_text(claim.get("object"))})
        if len(objects) <= 1:
            continue
        preserved_claims = [_preserved_claim(claim) for claim in claims]
        if not _should_queue_conflict(predicate, preserved_claims):
            continue
        conflict_id = f"conflict-{stable_text_id(subject, predicate, *objects, length=12)}"
        conflicts.append(
            {
                "conflict_id": conflict_id,
                "conflict_type": _conflict_type(predicate, preserved_claims),
                "subject": subject,
                "predicate": predicate,
                "candidates": objects,
                "evidence_note_ids": sorted(
                    {
                        str(claim.get("note_id"))
                        for claim in claims
                        if str(claim.get("note_id") or "").strip()
                    }
                ),
                "preserved_claims": preserved_claims,
                "resolver": "deterministic",
                "review_status": "pending",
                "needs_human_review": True,
            }
        )
    return conflicts


def build_review_queue(
    conflicts: list[dict[str, Any]],
    memory_index: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for conflict in conflicts:
        items.append(
            {
                "review_id": f"review-{stable_text_id(conflict.get('conflict_id'), length=12)}",
                "review_type": conflict.get("conflict_type", "conflict"),
                "target_type": "conflict",
                "target_id": conflict.get("conflict_id"),
                "reason": "same subject+predicate has multiple objects; deterministic merge preserved all claims",
                "review_flags": ["conflicting_claims"],
                "suggested_actions": ["approve_candidate", "merge_claims", "keep_pending"],
                "priority": "high",
                "review_status": "pending",
                "needs_human_review": True,
            }
        )

    queued_memory_ids: set[str] = set()
    for memory in memory_index:
        support_levels = set(memory.get("support_levels") or [])
        stability_levels = set(memory.get("stability_levels") or [])
        confidence_score = float(memory.get("confidence_score") or 0.0)
        has_event_scope = bool(memory.get("related_event_ids")) or "event_scoped" in stability_levels
        has_inferred = bool(support_levels.intersection({"inferred"}))
        is_low_confidence = confidence_score < 0.5
        is_stable_profile = memory.get("category") == "stable_profile"
        is_single_source_profile = is_stable_profile and int(memory.get("source_count") or 0) < 2

        if is_stable_profile and (has_event_scope or has_inferred or is_low_confidence):
            items.append(
                {
                    "review_id": f"review-{stable_text_id(memory.get('canonical_memory_id'), 'granularity', length=12)}",
                    "review_type": "granularity_conflict",
                    "target_type": "memory",
                    "target_id": memory.get("canonical_memory_id"),
                    "reason": "stable_profile candidate is event-scoped, inferred, or low confidence; do not auto-promote",
                    "review_flags": _memory_review_flags(memory),
                    "suggested_actions": ["approve_as_event_scoped", "downgrade_to_session", "reject_persona"],
                    "target_snapshot": _memory_review_snapshot(memory),
                    "priority": "medium",
                    "review_status": "pending",
                    "needs_human_review": True,
                }
            )
            queued_memory_ids.add(str(memory.get("canonical_memory_id")))
            continue

        if is_single_source_profile:
            items.append(
                {
                    "review_id": f"review-{stable_text_id(memory.get('canonical_memory_id'), 'persona-promotion', length=12)}",
                    "review_type": "persona_promotion_review",
                    "target_type": "memory",
                    "target_id": memory.get("canonical_memory_id"),
                    "reason": "single-source stable_profile candidate needs review before long-term persona promotion",
                    "review_flags": _memory_review_flags(memory),
                    "suggested_actions": ["approve_as_persona", "downgrade_to_session", "reject_persona"],
                    "target_snapshot": _memory_review_snapshot(memory),
                    "priority": "medium",
                    "review_status": "pending",
                    "needs_human_review": True,
                }
            )
            queued_memory_ids.add(str(memory.get("canonical_memory_id")))
            continue

        if str(memory.get("canonical_memory_id")) in queued_memory_ids:
            continue
        if _is_persona_sensitive(memory):
            items.append(
                {
                    "review_id": f"review-{stable_text_id(memory.get('canonical_memory_id'), 'persona-sensitive', length=12)}",
                    "review_type": "persona_sensitive_memory",
                    "target_type": "memory",
                    "target_id": memory.get("canonical_memory_id"),
                    "reason": "persona-sensitive memory should be reviewed before graph/persona promotion",
                    "review_flags": _memory_review_flags(memory),
                    "suggested_actions": ["approve_as_event_scoped", "downgrade_to_session", "reject_persona"],
                    "target_snapshot": _memory_review_snapshot(memory),
                    "priority": "high",
                    "review_status": "pending",
                    "needs_human_review": True,
                }
            )

    return sorted(items, key=lambda item: (str(item.get("priority")), str(item.get("review_id"))))


def build_human_review_log(items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_HUMAN_REVIEW_LOG,
        "generated_at": now_taipei_iso(),
        "items": items or [],
    }


def append_human_review_decision(
    log_path: str | Path,
    *,
    conflict_id: str,
    decision: str,
    decision_note: str,
    reviewer: str = "human",
    reviewed_at: str | None = None,
) -> dict[str, Any]:
    path = Path(log_path)
    if path.exists():
        log = read_json(path)
        if not isinstance(log, dict) or log.get("artifact_type") != ARTIFACT_HUMAN_REVIEW_LOG:
            raise ValueError(f"Unsupported human review log shape: {path}")
        items = [item for item in log.get("items", []) if isinstance(item, dict)]
    else:
        items = []
        log = build_human_review_log(items)

    review_item = {
        "review_id": f"review-{stable_text_id(conflict_id, decision, decision_note, reviewed_at or '', length=12)}",
        "conflict_id": conflict_id,
        "decision": decision,
        "reviewer": reviewer,
        "decision_note": decision_note,
        "reviewed_at": reviewed_at or now_taipei_iso(),
    }
    items.append(review_item)
    log["items"] = items
    log["generated_at"] = now_taipei_iso()
    write_json(path, log)
    return log


def build_review_highlights(
    conflict_queue: dict[str, Any],
    human_review_log: dict[str, Any],
) -> dict[str, Any]:
    decisions_by_conflict = {
        str(item.get("conflict_id")): item
        for item in human_review_log.get("items", [])
        if isinstance(item, dict) and item.get("conflict_id")
    }
    highlights = []
    for conflict in conflict_queue.get("items", []):
        if not isinstance(conflict, dict):
            continue
        decision = decisions_by_conflict.get(str(conflict.get("conflict_id")))
        highlights.append(
            {
                "conflict_id": conflict.get("conflict_id"),
                "conflict_type": conflict.get("conflict_type"),
                "subject": conflict.get("subject"),
                "predicate": conflict.get("predicate"),
                "candidates": conflict.get("candidates", []),
                "preserved_claims": conflict.get("preserved_claims", []),
                "review_status": "approved" if decision else conflict.get("review_status", "pending"),
                "human_decision": decision.get("decision") if decision else None,
                "decision_note": decision.get("decision_note") if decision else None,
                "reviewed_at": decision.get("reviewed_at") if decision else None,
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_REVIEW_HIGHLIGHTS,
        "generated_at": now_taipei_iso(),
        "items": highlights,
    }


def write_review_highlights(
    conflict_queue: dict[str, Any],
    human_review_log: dict[str, Any],
    *,
    json_path: str | Path = "reports/review_highlights.json",
    md_path: str | Path = "reports/review_highlights.md",
) -> dict[str, Any]:
    highlights = build_review_highlights(conflict_queue, human_review_log)
    write_json(json_path, highlights)
    _write_review_highlights_markdown(md_path, highlights)
    return highlights


def _preserved_claim(claim: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_type": str(claim.get("source_type") or "transcript"),
        "source_path": claim.get("source_path"),
        "support_level": claim.get("support_level"),
        "claim": claim.get("claim_zh_tw") or claim.get("object"),
        "note_id": claim.get("note_id"),
    }


def _conflict_type(predicate: str, preserved_claims: list[dict[str, Any]]) -> str:
    source_types = {str(claim.get("source_type")) for claim in preserved_claims}
    support_levels = {str(claim.get("support_level")) for claim in preserved_claims}
    predicate_lower = predicate.lower()
    if {"wiki", "transcript"}.issubset(source_types):
        return "wiki_transcript_conflict"
    if {"explicit", "inferred"}.issubset(support_levels):
        return "support_conflict"
    if any(token in predicate_lower for token in ("like", "likes", "preference", "favorite", "喜歡")):
        return "preference_conflict"
    if any(token in predicate_lower for token in ("role", "identity", "job", "職業", "身份")):
        return "role_conflict"
    if any(token in predicate_lower for token in ("relationship", "friend", "關係")):
        return "relationship_conflict"
    if any(token in predicate_lower for token in ("time", "date", "before", "after", "時間")):
        return "temporal_conflict"
    return "support_conflict"


def _should_queue_conflict(predicate: str, preserved_claims: list[dict[str, Any]]) -> bool:
    source_types = {str(claim.get("source_type")) for claim in preserved_claims}
    support_levels = {str(claim.get("support_level")) for claim in preserved_claims}
    if {"wiki", "transcript"}.issubset(source_types):
        return True
    if len(support_levels) > 1:
        return True
    predicate_lower = predicate.lower()
    return any(token in predicate_lower for token in CONFLICT_WORTHY_PREDICATE_TOKENS)


def _is_persona_sensitive(memory: dict[str, Any]) -> bool:
    if memory.get("category") == "relationship":
        return True
    text = " ".join(
        [
            str(memory.get("title") or ""),
            str(memory.get("summary_zh_tw") or ""),
            " ".join(str(tag) for tag in memory.get("tags") or []),
        ]
    ).casefold()
    return any(token.casefold() in text for token in PERSONA_SENSITIVE_TOKENS)


def _memory_review_flags(memory: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    if memory.get("category") == "relationship":
        flags.append("relationship")
    text = " ".join(
        [
            str(memory.get("title") or ""),
            str(memory.get("summary_zh_tw") or ""),
            " ".join(str(tag) for tag in memory.get("tags") or []),
        ]
    ).casefold()
    for flag, tokens in PERSONA_REVIEW_FLAG_TOKENS.items():
        if any(token.casefold() in text for token in tokens) and flag not in flags:
            flags.append(flag)
    if not flags:
        flags.append("persona_sensitive")
    return flags


def _memory_review_snapshot(memory: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": memory.get("title"),
        "summary_zh_tw": memory.get("summary_zh_tw"),
        "category": memory.get("category"),
        "support_levels": memory.get("support_levels", []),
        "stability_levels": memory.get("stability_levels", []),
        "source_count": memory.get("source_count"),
        "confidence_score": memory.get("confidence_score"),
    }


def _norm_text(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _write_review_highlights_markdown(path: str | Path, highlights: dict[str, Any]) -> None:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Review Highlights", ""]
    items = highlights.get("items", [])
    if not items:
        lines.extend(["No review conflicts in the current artifacts.", ""])
    for item in items:
        lines.extend(
            [
                f"## {item.get('conflict_id')}",
                "",
                f"- conflict_type: {item.get('conflict_type')}",
                f"- subject: {item.get('subject')}",
                f"- predicate: {item.get('predicate')}",
                f"- candidates: {', '.join(str(value) for value in item.get('candidates', []))}",
                f"- review_status: {item.get('review_status')}",
                f"- human_decision: {item.get('human_decision') or ''}",
                f"- decision_note: {item.get('decision_note') or ''}",
                "",
            ]
        )
    output_path.write_text("\n".join(lines), encoding="utf-8")
