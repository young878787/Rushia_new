from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
from typing import Any

from rushia_memory.io import now_taipei_iso, read_json, stable_text_id, write_json
from rushia_memory.schemas import SCHEMA_VERSION
from rushia_memory.schemas.constants import (
    ARTIFACT_HUMAN_REVIEW_LOG,
    ARTIFACT_REVIEW_DASHBOARD,
    ARTIFACT_REVIEW_HIGHLIGHTS,
)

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
                    {str(claim.get("note_id")) for claim in claims if str(claim.get("note_id") or "").strip()}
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


def approve_all_pending_memory_reviews(
    log_path: str | Path,
    dashboard: dict[str, Any],
    *,
    reviewer: str,
    decision_note: str,
) -> list[dict[str, Any]]:
    """Append human confirmation for every currently pending memory review."""
    path = Path(log_path)
    if path.exists():
        log = read_json(path)
        if not isinstance(log, dict) or log.get("artifact_type") != ARTIFACT_HUMAN_REVIEW_LOG:
            raise ValueError(f"Unsupported human review log shape: {path}")
    else:
        log = build_human_review_log()

    existing_items = [item for item in log.get("items", []) if isinstance(item, dict)]
    existing_review_ids = {
        str(item.get("review_id") or "")
        for item in existing_items
        if str(item.get("review_id") or "").strip()
    }
    reviewed_at = now_taipei_iso()
    appended: list[dict[str, Any]] = []
    for item in dashboard.get("items", []):
        if not isinstance(item, dict):
            continue
        if item.get("target_type") != "memory" or item.get("status") != "pending":
            continue
        review_id = str(item.get("review_id") or "").strip()
        target_id = str(item.get("target_id") or "").strip()
        if not review_id or not target_id or review_id in existing_review_ids:
            continue
        allowed_actions = set(item.get("suggested_actions") or [])
        action = "approve_as_event_scoped"
        if action not in allowed_actions:
            raise ValueError(f"Review {review_id} does not allow {action}")
        decision = {
            "decision_id": f"decision-{stable_text_id(review_id, action, reviewed_at, length=12)}",
            "review_id": review_id,
            "target_type": "memory",
            "target_id": target_id,
            "action": action,
            "selected_candidate": None,
            "decision_note": decision_note,
            "reviewer": reviewer,
            "reviewed_at": reviewed_at,
            "target_fingerprint": item.get("target_fingerprint"),
            "supersedes_decision_id": None,
        }
        existing_items.append(decision)
        existing_review_ids.add(review_id)
        appended.append(decision)

    log["items"] = existing_items
    log["generated_at"] = now_taipei_iso()
    write_json(path, log)
    return appended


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


def build_review_dashboard(
    review_queue: dict[str, Any],
    conflict_queue: dict[str, Any],
    human_review_log: dict[str, Any],
    memory_index: dict[str, Any],
    graph_memory_publishable: dict[str, Any],
    persona_memory_candidates: dict[str, Any],
    persona_memory_publishable: dict[str, Any],
) -> dict[str, Any]:
    """Build the complete, read-only human review projection."""
    memories = {
        str(item.get("canonical_memory_id")): item
        for item in memory_index.get("memory_index", [])
        if isinstance(item, dict) and item.get("canonical_memory_id")
    }
    conflicts = {
        str(item.get("conflict_id")): item
        for item in conflict_queue.get("items", [])
        if isinstance(item, dict) and item.get("conflict_id")
    }
    graph_ids = _artifact_memory_ids(graph_memory_publishable)
    persona_candidate_ids = _artifact_memory_ids(persona_memory_candidates)
    persona_publishable_ids = _artifact_memory_ids(persona_memory_publishable)
    decisions = _latest_decisions_by_review(human_review_log)

    items: list[dict[str, Any]] = []
    for queued in review_queue.get("items", []):
        if not isinstance(queued, dict):
            continue
        review_id = str(queued.get("review_id") or "")
        target_type = str(queued.get("target_type") or "")
        target_id = str(queued.get("target_id") or "")
        target = memories.get(target_id) if target_type == "memory" else conflicts.get(target_id)
        warnings: list[str] = []
        if target is None:
            warnings.append(f"missing_{target_type or 'unknown'}_target")
        fingerprint = review_target_fingerprint(queued, target)
        decision = decisions.get(review_id)
        status = "pending"
        if target is None:
            status = "orphaned"
        elif decision:
            recorded_fingerprint = str(decision.get("target_fingerprint") or "")
            if recorded_fingerprint and recorded_fingerprint != fingerprint:
                status = "stale"
                warnings.append("target_fingerprint_mismatch")
            else:
                status = "decided"

        dashboard_item = {
            "review_id": review_id,
            "review_type": queued.get("review_type"),
            "target_type": target_type,
            "target_id": target_id,
            "priority": queued.get("priority", "medium"),
            "status": status,
            "reason": queued.get("reason"),
            "review_flags": list(queued.get("review_flags") or []),
            "suggested_actions": list(queued.get("suggested_actions") or []),
            "target": _dashboard_target(target_type, target, queued),
            "gates": _dashboard_gates(
                target_type,
                target,
                target_id,
                graph_ids,
                persona_candidate_ids,
                persona_publishable_ids,
            ),
            "current_decision": decision,
            "target_fingerprint": fingerprint,
            "warnings": warnings,
        }
        items.append(dashboard_item)

    items.sort(key=_dashboard_sort_key)
    summary = _dashboard_summary(items)
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_REVIEW_DASHBOARD,
        "generated_at": now_taipei_iso(),
        "source_generated_at": {
            "review_queue": review_queue.get("generated_at"),
            "memory_index": memory_index.get("generated_at"),
            "human_review_log": human_review_log.get("generated_at"),
        },
        "summary": summary,
        "items": items,
    }


def write_review_dashboard_json(path: str | Path, dashboard: dict[str, Any]) -> None:
    write_json(path, dashboard)


def write_review_dashboard_markdown(
    path: str | Path,
    dashboard: dict[str, Any],
    *,
    status: str | None = None,
    priority: str | None = None,
    review_type: str | None = None,
    target_type: str | None = None,
) -> None:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    summary = dashboard.get("summary", {})
    source_times = dashboard.get("source_generated_at", {})
    lines = [
        "# Review Queue Dashboard",
        "",
        "> Read-only projection. Formal decisions must be appended to `human_review_log.json` through structured input.",
        "",
        "## Summary",
        "",
        f"- generated_at: {dashboard.get('generated_at') or ''}",
        f"- source_review_queue_generated_at: {source_times.get('review_queue') or ''}",
    ]
    for key in ("total", "pending", "decided", "stale", "orphaned", "graph_blocked", "persona_blocked"):
        lines.append(f"- {key}: {summary.get(key, 0)}")
    lines.extend(["", "## Statistics", ""])
    lines.extend(_markdown_stat_table(summary))

    visible = [
        item
        for item in dashboard.get("items", [])
        if isinstance(item, dict)
        and (status is None or item.get("status") == status)
        and (priority is None or item.get("priority") == priority)
        and (review_type is None or item.get("review_type") == review_type)
        and (target_type is None or item.get("target_type") == target_type)
    ]
    lines.extend(["", f"## Review Items ({len(visible)})", ""])
    if not visible:
        lines.extend(["No review items match the current filters.", ""])
    for item in visible:
        lines.extend(_markdown_review_card(item))
    output_path.write_text("\n".join(lines), encoding="utf-8")


def build_review_decisions_template(dashboard: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": "review_decisions_template",
        "generated_at": dashboard.get("generated_at"),
        "human_review_log_source": "human_review_log.json",
        "items": [
            {
                "review_id": item.get("review_id"),
                "target_type": item.get("target_type"),
                "target_id": item.get("target_id"),
                "action": None,
                "selected_candidate": None,
                "decision_note": None,
                "reviewer": None,
                "target_fingerprint": item.get("target_fingerprint"),
                "supersedes_decision_id": None,
                "allowed_actions": item.get("suggested_actions", []),
            }
            for item in dashboard.get("items", [])
            if isinstance(item, dict) and item.get("status") in {"pending", "stale"}
        ],
    }


def write_review_dashboard_artifacts(
    index_dir: str | Path,
    index_artifacts: dict[str, Any],
) -> dict[str, Any]:
    """Write the canonical review read model after an index rebuild."""
    output_dir = Path(index_dir)
    dashboard = build_review_dashboard(
        index_artifacts["review_queue"],
        index_artifacts["conflict_queue"],
        index_artifacts["human_review_log"],
        index_artifacts["memory_index"],
        index_artifacts["graph_memory_publishable"],
        index_artifacts["persona_memory_candidates"],
        index_artifacts["persona_memory_publishable"],
    )
    write_review_dashboard_json(output_dir / "review_queue_dashboard.json", dashboard)
    write_review_dashboard_markdown(output_dir / "review_queue_dashboard.md", dashboard)
    write_json(
        output_dir / "review_decisions.template.json",
        build_review_decisions_template(dashboard),
    )
    return dashboard


def _artifact_memory_ids(artifact: dict[str, Any]) -> set[str]:
    return {
        str(item.get("canonical_memory_id"))
        for item in artifact.get("items", [])
        if isinstance(item, dict) and item.get("canonical_memory_id")
    }


def _latest_decisions_by_review(log: dict[str, Any]) -> dict[str, dict[str, Any]]:
    decisions: dict[str, dict[str, Any]] = {}
    for item in log.get("items", []):
        if not isinstance(item, dict):
            continue
        review_id = str(item.get("review_id") or "")
        if review_id:
            decisions[review_id] = item
    return decisions


def review_target_fingerprint(queued: dict[str, Any], target: dict[str, Any] | None) -> str:
    if queued.get("target_type") == "conflict":
        target_content = {
            key: (target or {}).get(key)
            for key in ("subject", "predicate", "candidates", "preserved_claims", "evidence_note_ids")
        }
    else:
        target_content = {
            key: (target or queued.get("target_snapshot") or {}).get(key)
            for key in ("title", "summary_zh_tw", "category", "support_levels", "stability_levels")
        }
    payload = {
        "review_id": queued.get("review_id"),
        "target_type": queued.get("target_type"),
        "target_id": queued.get("target_id"),
        "review_flags": queued.get("review_flags") or [],
        "suggested_actions": queued.get("suggested_actions") or [],
        "target": target_content,
    }
    return f"sha256:{stable_text_id(json.dumps(payload, ensure_ascii=False, sort_keys=True), length=64)}"


def _dashboard_target(target_type: str, target: dict[str, Any] | None, queued: dict[str, Any]) -> dict[str, Any]:
    source = target or queued.get("target_snapshot") or {}
    if target_type == "conflict":
        return {key: source.get(key) for key in (
            "subject", "predicate", "candidates", "preserved_claims", "evidence_note_ids"
        )}
    return {key: source.get(key) for key in (
        "title", "summary_zh_tw", "category", "support_levels", "stability_levels",
        "confidence_score", "source_count", "source_paths", "atomic_note_ids", "related_event_ids",
    )}


def _dashboard_gates(
    target_type: str,
    target: dict[str, Any] | None,
    target_id: str,
    graph_ids: set[str],
    persona_candidate_ids: set[str],
    persona_publishable_ids: set[str],
) -> dict[str, Any]:
    if target_type != "memory" or target is None:
        return {}
    return {
        "needs_review": target.get("needs_review"),
        "graph_ready": target.get("graph_ready"),
        "graph_publishable": target_id in graph_ids,
        "graph_publish_gate": target.get("graph_publish_gate"),
        "graph_publish_reasons": list(target.get("graph_publish_reasons") or []),
        "persona_ready": target.get("persona_ready"),
        "persona_candidate": target_id in persona_candidate_ids,
        "persona_publishable": target_id in persona_publishable_ids,
        "persona_gate": target.get("persona_gate"),
        "persona_ready_reasons": list(target.get("persona_ready_reasons") or []),
    }


def _dashboard_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    status_rank = {"orphaned": 0, "stale": 1, "pending": 2, "decided": 3}
    priority_rank = {"high": 0, "medium": 1, "low": 2}
    return (
        status_rank.get(str(item.get("status")), 9),
        priority_rank.get(str(item.get("priority")), 9),
        str(item.get("review_type") or ""),
        str(item.get("review_id") or ""),
    )


def _dashboard_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    def counts(key: str) -> dict[str, int]:
        values: dict[str, int] = defaultdict(int)
        for item in items:
            values[str(item.get(key) or "unknown")] += 1
        return dict(sorted(values.items()))

    return {
        "total": len(items),
        "pending": sum(item.get("status") == "pending" for item in items),
        "decided": sum(item.get("status") == "decided" for item in items),
        "stale": sum(item.get("status") == "stale" for item in items),
        "orphaned": sum(item.get("status") == "orphaned" for item in items),
        "high_priority": sum(item.get("priority") == "high" for item in items),
        "medium_priority": sum(item.get("priority") == "medium" for item in items),
        "by_review_type": counts("review_type"),
        "by_priority": counts("priority"),
        "by_target_type": counts("target_type"),
        "by_status": counts("status"),
        "graph_blocked": sum(
            item.get("target_type") == "memory" and not item.get("gates", {}).get("graph_publishable")
            for item in items
        ),
        "persona_blocked": sum(
            item.get("target_type") == "memory" and not item.get("gates", {}).get("persona_publishable")
            for item in items
        ),
    }


def _markdown_stat_table(summary: dict[str, Any]) -> list[str]:
    lines = ["| dimension | value | count |", "| --- | --- | ---: |"]
    for dimension in ("by_review_type", "by_priority", "by_target_type", "by_status"):
        for value, count in summary.get(dimension, {}).items():
            lines.append(f"| {dimension.removeprefix('by_')} | {_md(value)} | {count} |")
    return lines


def _markdown_review_card(item: dict[str, Any]) -> list[str]:
    target = item.get("target", {})
    gates = item.get("gates", {})
    decision = item.get("current_decision") or {}
    lines = [
        f"### [{str(item.get('priority') or '').upper()}][{str(item.get('status') or '').upper()}] {_md(item.get('review_id'))}",
        "",
        f"- review_type: {_md(item.get('review_type'))}",
        f"- target: {_md(item.get('target_type'))}:{_md(item.get('target_id'))}",
        f"- reason: {_md(item.get('reason'))}",
        f"- flags: {_md(', '.join(str(value) for value in item.get('review_flags', [])))}",
        f"- graph: {_md(gates.get('graph_publish_gate') or 'n/a')}",
        f"- persona: {_md(gates.get('persona_gate') or 'n/a')}",
        f"- target_fingerprint: `{_md(item.get('target_fingerprint'))}`",
        "",
    ]
    if item.get("target_type") == "conflict":
        lines.extend(["#### Conflict", ""])
        for key in ("subject", "predicate", "candidates", "evidence_note_ids"):
            lines.append(f"- {key}: {_md(_display_value(target.get(key)))}")
        lines.extend(["", "##### Preserved claims", ""])
        for claim in target.get("preserved_claims") or []:
            lines.append(f"- {_md(claim.get('claim'))} (`{_md(claim.get('note_id'))}`)")
    else:
        lines.extend(["#### Memory", ""])
        for key in ("title", "category", "summary_zh_tw", "stability_levels", "support_levels", "confidence_score", "source_count"):
            lines.append(f"- {key}: {_md(_display_value(target.get(key)))}")
        lines.extend(["", "#### Gate reasons", ""])
        for key in ("graph_publish_gate", "graph_publish_reasons", "persona_gate", "persona_ready_reasons"):
            lines.append(f"- {key}: {_md(_display_value(gates.get(key)))}")
    lines.extend(["", "#### Suggested actions", ""])
    lines.extend(f"- {_md(action)}" for action in item.get("suggested_actions", []))
    lines.extend([
        "",
        "#### Current decision",
        "",
        f"- action: {_md(decision.get('action') or decision.get('decision'))}",
        f"- reviewer: {_md(decision.get('reviewer'))}",
        f"- reviewed_at: {_md(decision.get('reviewed_at'))}",
        f"- note: {_md(decision.get('decision_note'))}",
        "",
    ])
    if item.get("warnings"):
        lines.extend(["#### Warnings", ""])
        lines.extend(f"- {_md(warning)}" for warning in item["warnings"])
        lines.append("")
    return lines


def _display_value(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value or "")


def _md(value: Any) -> str:
    return " ".join(str(value or "").replace("|", "\\|").split())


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
