"""人工審查決定的紀錄與套用。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import now_taipei_iso, read_json, stable_text_id, write_json
from rushia_memory.schemas import SCHEMA_VERSION
from rushia_memory.schemas.constants import ARTIFACT_HUMAN_REVIEW_LOG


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
