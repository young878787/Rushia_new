"""人工審查決定與 graph／persona 發布守門。"""

from __future__ import annotations

from typing import Any

from rushia_memory.io import now_taipei_iso
from rushia_memory.review import review_target_fingerprint
from rushia_memory.schemas import SCHEMA_VERSION
from rushia_memory.schemas.constants import (
    ARTIFACT_GLOBAL_MEMORY_INDEX,
    ARTIFACT_GRAPH_MEMORY_PUBLISHABLE,
    ARTIFACT_PERSONA_MEMORY_CANDIDATES,
    ARTIFACT_PERSONA_MEMORY_PUBLISHABLE,
)

from .common import _append_unique, _confidence, _dict_list


def _memory_view_artifact(
    artifact_type: str,
    generated_at: str,
    items: list[dict[str, Any]],
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cloned_items = [dict(item) for item in items if isinstance(item, dict)]
    artifact = {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": artifact_type,
        "generated_at": generated_at,
        "source_artifact_type": ARTIFACT_GLOBAL_MEMORY_INDEX,
        "item_count": len(cloned_items),
        "items": cloned_items,
    }
    if extra:
        artifact.update(extra)
    return artifact


def _graph_publish_view_metadata(
    graph_quality_blockers: list[str],
    *,
    translation_coverage_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"graph_quality_blockers": graph_quality_blockers}
    if translation_coverage_summary is not None:
        metadata["translation_coverage_summary"] = dict(translation_coverage_summary)
    return metadata


def _persona_memory_candidates(
    memory_index: list[dict[str, Any]],
    review_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    candidate_ids = {
        str(item.get("target_id") or "").strip()
        for item in review_items
        if item.get("target_type") == "memory" and str(item.get("target_id") or "").strip()
    }
    return [
        dict(item)
        for item in _dict_list(memory_index)
        if str(item.get("canonical_memory_id") or "").strip() in candidate_ids
    ]


def _materialize_memory_review_decisions(artifacts: dict[str, Any]) -> None:
    """Apply valid human decisions as an index-only overlay.

    Raw stream-memory artifacts remain immutable; the overlay is rebuilt from the
    append-only review log every time the global index is refreshed.
    """
    memory_items = _dict_list(artifacts.get("memory_index", {}).get("memory_index"))
    memories = {
        str(item.get("canonical_memory_id") or ""): item
        for item in memory_items
        if str(item.get("canonical_memory_id") or "").strip()
    }
    review_items = _dict_list(artifacts.get("review_queue", {}).get("items"))
    review_by_id = {
        str(item.get("review_id") or ""): item
        for item in review_items
        if str(item.get("review_id") or "").strip()
    }
    decisions_by_review: dict[str, dict[str, Any]] = {}
    for decision in _dict_list(artifacts.get("human_review_log", {}).get("items")):
        review_id = str(decision.get("review_id") or "").strip()
        if review_id:
            decisions_by_review[review_id] = decision

    applied_review_ids: set[str] = set()
    for review_id, decision in decisions_by_review.items():
        queued = review_by_id.get(review_id)
        if not queued or queued.get("target_type") != "memory":
            continue
        target_id = str(queued.get("target_id") or "").strip()
        memory = memories.get(target_id)
        if memory is None:
            continue
        if decision.get("target_type") != "memory" or str(decision.get("target_id") or "") != target_id:
            continue
        action = str(decision.get("action") or "").strip()
        if action not in set(queued.get("suggested_actions") or []):
            continue
        recorded_fingerprint = str(decision.get("target_fingerprint") or "")
        if recorded_fingerprint and recorded_fingerprint != review_target_fingerprint(queued, memory):
            continue
        if action == "keep_pending":
            continue

        memory["needs_review"] = False
        memory["human_review"] = {
            "review_id": review_id,
            "decision_id": decision.get("decision_id"),
            "action": action,
            "reviewer": decision.get("reviewer"),
            "reviewed_at": decision.get("reviewed_at"),
        }
        if action == "downgrade_to_session":
            memory["effective_stability_level"] = "session_scoped"
        if action in {"approve_as_event_scoped", "downgrade_to_session", "reject_persona"}:
            memory["persona_review_override"] = action
        applied_review_ids.add(review_id)

    graph_quality_blockers = list(
        artifacts.get("graph_memory_publishable", {}).get("graph_quality_blockers") or []
    )
    generated_at = str(artifacts.get("memory_index", {}).get("generated_at") or now_taipei_iso())
    for memory in memory_items:
        if memory.get("human_review"):
            _refresh_effective_memory_gates(memory, graph_quality_blockers=graph_quality_blockers)

    for decision in _dict_list(artifacts.get("merge_decisions", {}).get("decisions")):
        memory = memories.get(str(decision.get("canonical_memory_id") or ""))
        if memory is not None:
            decision["needs_review"] = bool(memory.get("needs_review"))

    artifacts["graph_memory_publishable"] = _memory_view_artifact(
        ARTIFACT_GRAPH_MEMORY_PUBLISHABLE,
        generated_at,
        [item for item in memory_items if item.get("graph_publishable") is True],
        extra=_graph_publish_view_metadata(
            graph_quality_blockers,
            translation_coverage_summary=artifacts.get("graph_memory_publishable", {}).get(
                "translation_coverage_summary"
            ),
        ),
    )
    pending_review_items = [
        item for item in review_items if str(item.get("review_id") or "") not in applied_review_ids
    ]
    artifacts["persona_memory_candidates"] = _memory_view_artifact(
        ARTIFACT_PERSONA_MEMORY_CANDIDATES,
        generated_at,
        _persona_memory_candidates(memory_items, pending_review_items),
    )
    artifacts["persona_memory_publishable"] = _memory_view_artifact(
        ARTIFACT_PERSONA_MEMORY_PUBLISHABLE,
        generated_at,
        [item for item in memory_items if item.get("persona_ready") is True and item.get("needs_review") is not True],
    )


def _refresh_effective_memory_gates(memory: dict[str, Any], *, graph_quality_blockers: list[str]) -> None:
    support_levels = set(memory.get("support_levels") or [])
    stability_levels = set(memory.get("stability_levels") or [])
    if memory.get("effective_stability_level"):
        stability_levels = {str(memory["effective_stability_level"])}
    memory["graph_ready"] = bool(
        memory.get("needs_review") is not True
        and "inferred" not in support_levels
        and _confidence(memory.get("confidence_score")) >= 0.75
        and "stable" in stability_levels
    )
    graph_gate = _graph_publish_gate(memory, graph_quality_blockers=graph_quality_blockers)
    memory["graph_publishable"] = graph_gate["ready"]
    memory["graph_publish_gate"] = graph_gate["status"]
    memory["graph_publish_reasons"] = graph_gate["reasons"]

    persona_override = str(memory.get("persona_review_override") or "")
    if persona_override:
        memory["persona_ready"] = False
        memory["persona_gate"] = f"blocked_human_review_{persona_override}"
        memory["persona_ready_reasons"] = [f"human_review_{persona_override}"]
        return
    persona_gate = _persona_gate(memory)
    memory["persona_ready"] = persona_gate["ready"]
    memory["persona_gate"] = persona_gate["status"]
    memory["persona_ready_reasons"] = persona_gate["reasons"]


def _graph_publish_gate(item: dict[str, Any], *, graph_quality_blockers: list[str] | None = None) -> dict[str, Any]:
    reasons: list[str] = []
    if item.get("graph_ready") is not True:
        reasons.append("not_graph_ready")
    if item.get("needs_review") is True:
        reasons.append("needs_review")
    if int(item.get("source_count") or 0) < 2:
        stability_levels = set(item.get("stability_levels") or [])
        if item.get("related_event_ids") or "event_scoped" in stability_levels:
            reasons.append("single_source_event_scoped")
    for reason in graph_quality_blockers or []:
        _append_unique(reasons, reason)
    if reasons:
        return {
            "ready": False,
            "status": f"blocked_{reasons[0]}",
            "reasons": reasons,
        }
    return {
        "ready": True,
        "status": "ready_graph_publishable",
        "reasons": ["graph_ready", "review_clear"],
    }


def _is_persona_ready_memory(item: dict[str, Any]) -> bool:
    return bool(_persona_gate(item)["ready"])


def _persona_gate(item: dict[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    if item.get("needs_review") is True:
        reasons.append("needs_review")
    if int(item.get("source_count") or 0) < 2:
        reasons.append("single_source")
    if _confidence(item.get("confidence_score")) < 0.75:
        reasons.append("low_confidence")
    if "inferred" in set(item.get("support_levels") or []):
        reasons.append("inferred_support")
    if "stable" not in set(item.get("stability_levels") or []):
        reasons.append("not_stable")
    if item.get("category") not in {"stable_profile", "preference", "trait", "habit"}:
        reasons.append("category_not_persona_promotable")
    if reasons:
        return {
            "ready": False,
            "status": f"blocked_{reasons[0]}",
            "reasons": reasons,
        }
    return {
        "ready": True,
        "status": "ready_multi_source_stable",
        "reasons": ["multi_source", "stable", "explicit_or_contextual", "confidence_gte_0_75"],
    }
