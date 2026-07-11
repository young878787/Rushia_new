from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from rushia_memory.io import now_taipei_iso, read_json, stable_text_id, write_json
from rushia_memory.review import (
    build_conflict_queue,
    build_human_review_log,
    build_review_queue,
    review_target_fingerprint,
    write_review_dashboard_artifacts,
)
from rushia_memory.schemas import SCHEMA_VERSION
from rushia_memory.schemas.constants import (
    ARTIFACT_CONFLICT_QUEUE,
    ARTIFACT_ENTITY_INDEX,
    ARTIFACT_EVENT_INDEX,
    ARTIFACT_GRAPH_MEMORY_PUBLISHABLE,
    ARTIFACT_GLOBAL_MEMORY_INDEX,
    ARTIFACT_HUMAN_REVIEW_LOG,
    ARTIFACT_KG_TRIPLES_PREVIEW,
    ARTIFACT_MERGE_DECISIONS,
    ARTIFACT_PERSONA_MEMORY_CANDIDATES,
    ARTIFACT_PERSONA_MEMORY_PUBLISHABLE,
    ARTIFACT_REVIEW_QUEUE,
    ENTITY_ALIAS_TO_ID,
    ENTITY_METADATA,
    MEMORY_CATEGORIES,
    RELATION_PREDICATE_ALIASES,
    STABILITY_LEVELS,
)

ALLOWED_MEMORY_CATEGORIES = {category.casefold(): category for category in MEMORY_CATEGORIES}
ALLOWED_STABILITY_LEVELS = {level.casefold(): level for level in STABILITY_LEVELS}


INDEX_FILENAMES = {
    "entity_index": "entity_index.json",
    "event_index": "event_index.json",
    "memory_index": "memory_index.json",
    "graph_memory_publishable": "graph_memory_publishable.json",
    "persona_memory_candidates": "persona_memory_candidates.json",
    "persona_memory_publishable": "persona_memory_publishable.json",
    "kg_triples_preview": "kg_triples_preview.json",
    "merge_decisions": "merge_decisions.json",
    "conflict_queue": "conflict_queue.json",
    "review_queue": "review_queue.json",
    "human_review_log": "human_review_log.json",
}


def refresh_global_index_artifacts(
    *,
    memory_dir: str | Path = "data_memory",
    index_dir: str | Path = "data_memory/index",
    translation_coverage_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    memory_paths = sorted(Path(memory_dir).rglob("*.memory.json"))
    memory_artifacts = [read_json(path) for path in memory_paths]
    artifacts = build_global_index_artifacts(
        memory_artifacts,
        translation_coverage_summary=translation_coverage_summary,
    )
    output_dir = Path(index_dir)
    existing_review_log = _read_existing_human_review_log(output_dir / INDEX_FILENAMES["human_review_log"])
    if existing_review_log is not None:
        artifacts["human_review_log"] = existing_review_log
        _materialize_memory_review_decisions(artifacts)
    for key, filename in INDEX_FILENAMES.items():
        write_json(output_dir / filename, artifacts[key])
    artifacts["review_dashboard"] = write_review_dashboard_artifacts(output_dir, artifacts)
    return artifacts


def build_global_index_artifacts(
    memory_artifacts: list[dict[str, Any]],
    *,
    translation_coverage_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    generated_at = now_taipei_iso()
    records = _collect_records(memory_artifacts)
    entity_index = _entity_index(records, generated_at)
    event_index = _event_index(records, generated_at)
    kg_triples = _kg_triples_preview(records, generated_at)
    graph_quality_blockers = _graph_quality_blockers(
        kg_triples["items"],
        translation_coverage_summary=translation_coverage_summary,
    )
    memory_index, merge_decisions = _memory_index(
        records,
        generated_at,
        graph_quality_blockers=graph_quality_blockers,
    )
    conflicts = build_conflict_queue(kg_triples["items"])
    review_queue = _queue_artifact(
        ARTIFACT_REVIEW_QUEUE,
        generated_at,
        "items",
        build_review_queue(conflicts, memory_index["memory_index"]),
    )
    graph_memory_publishable = _memory_view_artifact(
        ARTIFACT_GRAPH_MEMORY_PUBLISHABLE,
        generated_at,
        [item for item in _dict_list(memory_index.get("memory_index")) if item.get("graph_publishable") is True],
        extra=_graph_publish_view_metadata(
            graph_quality_blockers,
            translation_coverage_summary=translation_coverage_summary,
        ),
    )
    persona_memory_candidates = _memory_view_artifact(
        ARTIFACT_PERSONA_MEMORY_CANDIDATES,
        generated_at,
        _persona_memory_candidates(memory_index["memory_index"], review_queue["items"]),
    )
    persona_memory_publishable = _memory_view_artifact(
        ARTIFACT_PERSONA_MEMORY_PUBLISHABLE,
        generated_at,
        [
            item
            for item in _dict_list(memory_index.get("memory_index"))
            if item.get("persona_ready") is True and item.get("needs_review") is not True
        ],
    )

    return {
        "entity_index": entity_index,
        "event_index": event_index,
        "memory_index": memory_index,
        "graph_memory_publishable": graph_memory_publishable,
        "persona_memory_candidates": persona_memory_candidates,
        "persona_memory_publishable": persona_memory_publishable,
        "kg_triples_preview": kg_triples,
        "merge_decisions": _queue_artifact(ARTIFACT_MERGE_DECISIONS, generated_at, "decisions", merge_decisions),
        "conflict_queue": _queue_artifact(ARTIFACT_CONFLICT_QUEUE, generated_at, "items", conflicts),
        "review_queue": review_queue,
        "human_review_log": build_human_review_log(),
    }


def _collect_records(memory_artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for artifact in memory_artifacts:
        if not isinstance(artifact, dict):
            continue
        source_path = str(artifact.get("source_path") or "")
        artifact_source_type = _artifact_source_type(artifact)
        for note in _dict_list(artifact.get("atomic_notes")):
            records.append(
                {
                    "kind": "atomic_note",
                    "item": note,
                    "source_path": source_path,
                    "source_type": str(note.get("source_type") or artifact_source_type),
                }
            )
        for event in _dict_list(artifact.get("event_items")):
            records.append(
                {
                    "kind": "event",
                    "item": event,
                    "source_path": source_path,
                    "source_type": str(event.get("source_type") or artifact_source_type),
                }
            )
        for memory in _dict_list(artifact.get("memory_items")):
            records.append(
                {
                    "kind": "memory",
                    "item": memory,
                    "source_path": source_path,
                    "source_type": str(memory.get("source_type") or artifact_source_type),
                }
            )
    return records


def _entity_index(records: list[dict[str, Any]], generated_at: str) -> dict[str, Any]:
    entities: dict[str, dict[str, Any]] = {}

    def ensure(
        entity_id: str,
        *,
        source_path: str | None = None,
        atomic_note_id: str | None = None,
        event_id: str | None = None,
        memory_id: str | None = None,
    ) -> None:
        raw_entity_id = str(entity_id or "").strip()
        entity_id = _canonical_entity_id(raw_entity_id)
        if not entity_id:
            return
        entity = entities.setdefault(
            entity_id,
            {
                "entity_id": entity_id,
                "display_name_zh": None,
                "display_name_ja": None,
                "aliases": [],
                "source_paths": [],
                "atomic_note_ids": [],
                "event_ids": [],
                "memory_ids": [],
            },
        )
        metadata = ENTITY_METADATA.get(entity_id) or {}
        if metadata:
            entity["display_name_zh"] = metadata.get("display_name_zh")
            entity["display_name_ja"] = metadata.get("display_name_ja")
            for alias in _string_list(metadata.get("aliases")):
                _append_unique(entity["aliases"], alias)
        if raw_entity_id and raw_entity_id != entity_id:
            _append_unique(entity["aliases"], raw_entity_id)
        _append_unique(entity["source_paths"], source_path)
        _append_unique(entity["atomic_note_ids"], atomic_note_id)
        _append_unique(entity["event_ids"], event_id)
        _append_unique(entity["memory_ids"], memory_id)

    for record in records:
        item = record["item"]
        source_path = record["source_path"]
        atomic_note_id = None
        event_id = None
        memory_id = None
        if record["kind"] == "atomic_note":
            atomic_note_id = str(item.get("note_id") or "").strip() or None
        elif record["kind"] == "event":
            event_id = str(item.get("event_id") or "").strip() or None
        elif record["kind"] == "memory":
            memory_id = str(item.get("memory_id") or "").strip() or None

        for entity_id in _entity_refs_for_record(item):
            ensure(
                entity_id,
                source_path=source_path,
                atomic_note_id=atomic_note_id,
                event_id=event_id,
                memory_id=memory_id,
            )

    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_ENTITY_INDEX,
        "generated_at": generated_at,
        "entities": sorted(entities.values(), key=lambda item: item["entity_id"]),
    }


def _event_index(records: list[dict[str, Any]], generated_at: str) -> dict[str, Any]:
    events: dict[str, dict[str, Any]] = {}
    for record in records:
        if record["kind"] != "event":
            continue
        item = record["item"]
        event_id = str(item.get("event_id") or "").strip()
        if not event_id or event_id in events:
            continue
        events[event_id] = {
            "event_id": event_id,
            "title": item.get("title"),
            "summary_zh_tw": item.get("summary_zh_tw"),
            "source_path": record["source_path"],
            "support_level": item.get("support_level"),
            "confidence_score": _confidence(item.get("confidence_score")),
            "participant_entity_ids": _entity_ids_for_record(item),
            "related_note_ids": _string_list(item.get("related_note_ids")),
            "needs_review": bool(item.get("needs_review", False)),
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_EVENT_INDEX,
        "generated_at": generated_at,
        "event_index": sorted(events.values(), key=lambda item: item["event_id"]),
    }


def _memory_index(
    records: list[dict[str, Any]],
    generated_at: str,
    *,
    graph_quality_blockers: list[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    grouped: dict[str, dict[str, Any]] = {}
    seen_memory_ids: set[str] = set()
    for record in records:
        if record["kind"] != "memory":
            continue
        item = record["item"]
        memory_id = str(item.get("memory_id") or "").strip()
        if memory_id and memory_id in seen_memory_ids:
            continue
        if memory_id:
            seen_memory_ids.add(memory_id)
        key = _canonical_memory_key(item)
        group = grouped.setdefault(
            key,
            {
                "canonical_memory_id": f"memory-{stable_text_id(key, length=12)}",
                "merge_group_key": key,
                "category": _normalize_memory_category(item.get("category")),
                "title": str(item.get("title") or item.get("object") or key),
                "summary_zh_tw": "",
                "summaries_zh_tw": [],
                "related_entities": [],
                "tags": [],
                "memory_ids": [],
                "source_paths": [],
                "source_types": [],
                "support_levels": [],
                "stability_levels": [],
                "confidence_score": 0.0,
                "graph_ready": False,
                "graph_publishable": False,
                "graph_publish_gate": "blocked_not_graph_ready",
                "graph_publish_reasons": [],
                "persona_ready": False,
                "persona_gate": "blocked_single_source",
                "persona_ready_reasons": [],
                "atomic_note_ids": [],
                "related_event_ids": [],
                "needs_review": False,
            },
        )
        _append_unique(group["memory_ids"], memory_id)
        _append_unique(group["source_paths"], record["source_path"])
        _append_unique(group["source_types"], record["source_type"])
        _append_unique(group["support_levels"], item.get("support_level"))
        _append_unique(group["stability_levels"], _stability_level(item))
        group["confidence_score"] = max(group["confidence_score"], _confidence(item.get("confidence_score")))
        group["graph_ready"] = bool(group["graph_ready"] or _is_graph_ready_candidate(item))
        group["needs_review"] = bool(group["needs_review"] or item.get("needs_review", False))
        summary = str(item.get("summary_zh_tw") or "").strip()
        _append_unique(group["summaries_zh_tw"], summary)
        if summary and (not group["summary_zh_tw"] or len(summary) > len(group["summary_zh_tw"])):
            group["summary_zh_tw"] = summary
        for entity_id in _string_list(item.get("related_entities")):
            _append_unique(group["related_entities"], _canonical_entity_id(entity_id))
        for tag in _string_list(item.get("tags")):
            _append_unique(group["tags"], _norm_key(tag))
        for note_id in _string_list(item.get("atomic_note_ids")):
            _append_unique(group["atomic_note_ids"], note_id)
        for event_id in _string_list(item.get("related_event_ids")):
            _append_unique(group["related_event_ids"], event_id)

    memory_index = []
    merge_decisions = []
    for index, group in enumerate(sorted(grouped.values(), key=lambda item: item["canonical_memory_id"]), start=1):
        group["source_count"] = len(group["source_paths"])
        group["latest_source_path"] = group["source_paths"][-1] if group["source_paths"] else None
        graph_publish_gate = _graph_publish_gate(group, graph_quality_blockers=graph_quality_blockers or [])
        group["graph_publishable"] = graph_publish_gate["ready"]
        group["graph_publish_gate"] = graph_publish_gate["status"]
        group["graph_publish_reasons"] = graph_publish_gate["reasons"]
        persona_gate = _persona_gate(group)
        group["persona_ready"] = persona_gate["ready"]
        group["persona_gate"] = persona_gate["status"]
        group["persona_ready_reasons"] = persona_gate["reasons"]
        memory_index.append(group)
        merged_from = group["memory_ids"] or [group["merge_group_key"]]
        merge_decisions.append(
            {
                "decision_id": f"merge-{index:04d}",
                "canonical_memory_id": group["canonical_memory_id"],
                "merged_from": merged_from,
                "decision_type": "merged" if len(merged_from) > 1 else "indexed",
                "reason": "same canonical memory key after deterministic normalization",
                "resolver": "deterministic",
                "needs_review": bool(group["needs_review"]),
            }
        )

    return (
        {
            "schema_version": SCHEMA_VERSION,
            "artifact_type": ARTIFACT_GLOBAL_MEMORY_INDEX,
            "generated_at": generated_at,
            "memory_index": memory_index,
        },
        merge_decisions,
    )


def _kg_triples_preview(records: list[dict[str, Any]], generated_at: str) -> dict[str, Any]:
    triples: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen_note_ids: set[str] = set()
    for record in records:
        if record["kind"] != "atomic_note":
            continue
        item = record["item"]
        note_id = str(item.get("note_id") or "").strip()
        subject = _canonical_entity_id(item.get("subject"))
        predicate_raw = _norm_key(item.get("predicate"))
        object_value = _norm_key(item.get("object"))
        missing_fields = []
        if not subject:
            missing_fields.append("subject")
        if not predicate_raw:
            missing_fields.append("predicate")
        if not object_value:
            missing_fields.append("object")
        if missing_fields:
            skipped.append(_skipped_atomic_note(record, item, note_id, "missing_required_kg_field", missing_fields))
            continue

        predicate = _normalize_relation(predicate_raw, object_value=object_value)
        relation_type = _relation_type(predicate_raw)
        object_entity_id = _object_entity_id(object_value, subject=subject)
        if not predicate:
            skipped.append(_skipped_atomic_note(record, item, note_id, "missing_required_kg_field", ["predicate"]))
            continue
        note_id = note_id or stable_text_id(subject, predicate, object_value)
        if note_id in seen_note_ids:
            skipped.append(_skipped_atomic_note(record, item, note_id, "duplicate_note_id", []))
            continue
        seen_note_ids.add(note_id)
        triples.append(
            {
                "triple_id": f"triple-{stable_text_id(note_id, subject, predicate, object_value, length=12)}",
                "subject": subject,
                "predicate": predicate,
                "predicate_raw": predicate_raw,
                "relation_type": relation_type,
                "object": object_value,
                "object_kind": "entity" if object_entity_id else "text",
                "object_text": object_value,
                "object_entity_id": object_entity_id,
                "evidence_ref": _first_evidence_ref(item),
                "confidence_score": _confidence(item.get("confidence_score")),
                "support_level": item.get("support_level"),
                "source_type": str(item.get("source_type") or record["source_type"]),
                "source_path": record["source_path"],
                "note_id": note_id,
                "claim_zh_tw": item.get("claim_zh_tw"),
                "needs_review": bool(item.get("needs_review", False)),
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_KG_TRIPLES_PREVIEW,
        "generated_at": generated_at,
        "items": sorted(triples, key=lambda item: item["triple_id"]),
        "skipped_atomic_notes": _skipped_atomic_notes_summary(skipped),
    }


def _queue_artifact(
    artifact_type: str, generated_at: str, item_key: str, items: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": artifact_type,
        "generated_at": generated_at,
        item_key: items,
    }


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


def _skipped_atomic_note(
    record: dict[str, Any],
    item: dict[str, Any],
    note_id: str,
    reason: str,
    missing_fields: list[str],
) -> dict[str, Any]:
    return {
        "note_id": note_id or None,
        "source_path": record["source_path"],
        "reason": reason,
        "missing_fields": missing_fields,
        "claim_zh_tw": item.get("claim_zh_tw"),
    }


def _skipped_atomic_notes_summary(skipped: list[dict[str, Any]]) -> dict[str, Any]:
    reason_counts = Counter(str(item.get("reason") or "unknown") for item in skipped)
    missing_field_counts = Counter(field for item in skipped for field in item.get("missing_fields", []))
    return {
        "count": len(skipped),
        "reason_counts": dict(sorted(reason_counts.items())),
        "missing_field_counts": dict(sorted(missing_field_counts.items())),
        "items": sorted(skipped, key=lambda item: (str(item.get("source_path")), str(item.get("note_id")))),
    }


def _read_existing_human_review_log(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    payload = read_json(path)
    if not isinstance(payload, dict):
        return None
    if payload.get("artifact_type") != ARTIFACT_HUMAN_REVIEW_LOG:
        return None
    if not isinstance(payload.get("items"), list):
        return None
    return payload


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


def _canonical_memory_key(item: dict[str, Any]) -> str:
    subject = _norm_key(item.get("subject"))
    predicate = _norm_key(item.get("predicate"))
    object_value = _norm_key(item.get("object"))
    if subject and predicate and object_value:
        return "|".join(("spo", subject, predicate, object_value))
    category = _norm_key(_normalize_memory_category(item.get("category")))
    title = _norm_key(item.get("title") or item.get("memory_id"))
    return "|".join(("category_title", category, title))


def _artifact_source_type(artifact: dict[str, Any]) -> str:
    refs = _dict_list(artifact.get("provenance_refs"))
    source_types = {str(ref.get("source_type")) for ref in refs if str(ref.get("source_type") or "").strip()}
    if source_types == {"wiki"}:
        return "wiki"
    if "transcript" in source_types:
        return "transcript"
    if len(source_types) > 1:
        return "mixed"
    return next(iter(source_types), "transcript")


def _first_evidence_ref(item: dict[str, Any]) -> dict[str, Any] | None:
    evidence_refs = _dict_list(item.get("evidence_refs"))
    if not evidence_refs:
        return None
    return evidence_refs[0]


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _entity_ids_for_record(item: dict[str, Any]) -> list[str]:
    entity_ids: list[str] = []
    for entity_id in _entity_refs_for_record(item):
        _append_unique(entity_ids, _canonical_entity_id(entity_id))
    return entity_ids


def _entity_refs_for_record(item: dict[str, Any]) -> list[str]:
    entity_ids: list[str] = []
    _append_unique(entity_ids, str(item.get("subject") or "uruha_rushia").strip())
    _append_unique(entity_ids, _object_entity_id(item.get("object"), subject=item.get("subject")))
    _append_unique(entity_ids, item.get("object_entity_id"))
    for entity_id in _string_list(item.get("related_entities")):
        _append_unique(entity_ids, entity_id)
    for entity_id in _string_list(item.get("participant_entity_ids")):
        _append_unique(entity_ids, entity_id)
    return entity_ids


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _append_unique(items: list[Any], value: Any) -> None:
    if value is None or value == "":
        return
    if value not in items:
        items.append(value)


def _confidence(value: Any) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.0
    return min(1.0, max(0.0, score))


def _canonical_entity_id(value: Any) -> str:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return ""
    alias = ENTITY_ALIAS_TO_ID.get(text) or ENTITY_ALIAS_TO_ID.get(text.casefold())
    if alias:
        return alias
    normalized = text.casefold().replace("-", "_")
    if normalized.replace("_", "").isalnum() and normalized.isascii():
        return normalized
    return f"entity-{stable_text_id(text, length=12)}"


def _object_entity_id(value: Any, *, subject: Any = None) -> str:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return ""
    exact = ENTITY_ALIAS_TO_ID.get(text) or ENTITY_ALIAS_TO_ID.get(text.casefold())
    if exact:
        return exact

    subject_id = _canonical_entity_id(subject)
    matches: set[str] = set()
    casefold_text = text.casefold()
    for alias, entity_id in ENTITY_ALIAS_TO_ID.items():
        alias_text = str(alias).strip()
        if len(alias_text) < 2:
            continue
        if alias_text.casefold() in casefold_text:
            matches.add(entity_id)
    if subject_id:
        matches.discard(subject_id)
    return next(iter(matches)) if len(matches) == 1 else ""


def _normalize_relation(value: Any, *, object_value: Any = None) -> str:
    text = _norm_key(value)
    if not text:
        return ""
    relation = RELATION_PREDICATE_ALIASES.get(text) or RELATION_PREDICATE_ALIASES.get(text.casefold()) or text
    if relation == "preference":
        return _preference_predicate_subtype(object_value)
    return relation


def _preference_predicate_subtype(object_value: Any) -> str:
    text = _norm_key(object_value)
    if any(token in text for token in ("恐怖遊戲", "遊戲")):
        return "game_preference"
    if any(token in text for token in ("re:", "re：", "獵人", "蟻王篇", "作品", "動漫")):
        return "work_preference"
    if any(token in text for token in ("味噌湯", "漢堡排", "咖哩", "料理", "食物", "食品", "ice cream", "curry")):
        return "food_preference"
    return "preference"


def _relation_type(value: Any) -> str:
    text = _norm_key(value)
    if not text:
        return ""
    return RELATION_PREDICATE_ALIASES.get(text) or RELATION_PREDICATE_ALIASES.get(text.casefold()) or "related_to"


def _normalize_memory_category(value: Any) -> str:
    normalized = str(value or "").strip().casefold()
    if not normalized:
        return "uncertain"
    return ALLOWED_MEMORY_CATEGORIES.get(normalized, "uncertain")


def _stability_level(item: dict[str, Any]) -> str:
    explicit = str(item.get("stability") or item.get("stability_level") or "").strip().casefold()
    if explicit:
        return ALLOWED_STABILITY_LEVELS.get(explicit, "session_scoped")
    if _string_list(item.get("related_event_ids")):
        return "event_scoped"
    category = _normalize_memory_category(item.get("category"))
    if category in {"stable_profile", "preference", "trait", "habit", "relationship"}:
        return "stable"
    return "session_scoped"


def _is_graph_ready_candidate(item: dict[str, Any]) -> bool:
    if item.get("needs_review") is True:
        return False
    if _support_level(item.get("support_level")) == "inferred":
        return False
    if _confidence(item.get("confidence_score")) < 0.75:
        return False
    return _stability_level(item) == "stable"


def _graph_quality_blockers(
    kg_triples: list[dict[str, Any]],
    *,
    translation_coverage_summary: dict[str, Any] | None = None,
) -> list[str]:
    blockers: list[str] = []
    if int((translation_coverage_summary or {}).get("non_ok_segment_count") or 0) > 0:
        blockers.append("translation_coverage_loss")
    if not kg_triples:
        blockers.append("empty_kg_triples")
        return blockers
    total = len(kg_triples)
    related_to_count = sum(1 for item in kg_triples if item.get("relation_type") == "related_to")
    unknown_predicate_count = sum(
        1
        for item in kg_triples
        if item.get("relation_type") == "related_to"
        and str(item.get("predicate_raw") or item.get("predicate") or "").strip()
        and str(item.get("predicate_raw") or item.get("predicate") or "").strip() != "related_to"
    )
    object_entity_link_count = sum(1 for item in kg_triples if item.get("object_entity_id"))
    if related_to_count / total > 0.2:
        blockers.append("high_related_to_ratio")
    if unknown_predicate_count > 0:
        blockers.append("unknown_relation_predicates")
    if object_entity_link_count / total < 0.2:
        blockers.append("low_object_entity_link_ratio")
    return blockers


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


def _support_level(value: Any) -> str:
    text = str(value or "contextual")
    if text not in {"explicit", "contextual", "inferred"}:
        return "contextual"
    return text


def _norm_key(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())
