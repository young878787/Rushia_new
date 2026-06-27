from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from rushia_memory.io import now_taipei_iso, read_json, stable_text_id, write_json
from rushia_memory.review import build_conflict_queue, build_human_review_log, build_review_queue
from rushia_memory.schemas import SCHEMA_VERSION
from rushia_memory.schemas.constants import (
    ARTIFACT_CONFLICT_QUEUE,
    ARTIFACT_ENTITY_INDEX,
    ARTIFACT_EVENT_INDEX,
    ARTIFACT_GLOBAL_MEMORY_INDEX,
    ARTIFACT_HUMAN_REVIEW_LOG,
    ARTIFACT_KG_TRIPLES_PREVIEW,
    ARTIFACT_MERGE_DECISIONS,
    ARTIFACT_REVIEW_QUEUE,
)


INDEX_FILENAMES = {
    "entity_index": "entity_index.json",
    "event_index": "event_index.json",
    "memory_index": "memory_index.json",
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
) -> dict[str, Any]:
    memory_paths = sorted(Path(memory_dir).rglob("*.memory.json"))
    memory_artifacts = [read_json(path) for path in memory_paths]
    artifacts = build_global_index_artifacts(memory_artifacts)
    output_dir = Path(index_dir)
    existing_review_log = _read_existing_human_review_log(output_dir / INDEX_FILENAMES["human_review_log"])
    if existing_review_log is not None:
        artifacts["human_review_log"] = existing_review_log
    for key, filename in INDEX_FILENAMES.items():
        write_json(output_dir / filename, artifacts[key])
    return artifacts


def build_global_index_artifacts(memory_artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    generated_at = now_taipei_iso()
    records = _collect_records(memory_artifacts)
    entity_index = _entity_index(records, generated_at)
    event_index = _event_index(records, generated_at)
    memory_index, merge_decisions = _memory_index(records, generated_at)
    kg_triples = _kg_triples_preview(records, generated_at)
    conflicts = build_conflict_queue(kg_triples["items"])
    review_items = build_review_queue(conflicts, memory_index["memory_index"])

    return {
        "entity_index": entity_index,
        "event_index": event_index,
        "memory_index": memory_index,
        "kg_triples_preview": kg_triples,
        "merge_decisions": _queue_artifact(ARTIFACT_MERGE_DECISIONS, generated_at, "decisions", merge_decisions),
        "conflict_queue": _queue_artifact(ARTIFACT_CONFLICT_QUEUE, generated_at, "items", conflicts),
        "review_queue": _queue_artifact(ARTIFACT_REVIEW_QUEUE, generated_at, "items", review_items),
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
        entity_id = _norm_key(entity_id)
        if not entity_id:
            return
        entity = entities.setdefault(
            entity_id,
            {
                "entity_id": entity_id,
                "source_paths": [],
                "atomic_note_ids": [],
                "event_ids": [],
                "memory_ids": [],
            },
        )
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

        for entity_id in _entity_ids_for_record(item):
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
            "participant_entity_ids": _string_list(item.get("participant_entity_ids")),
            "related_note_ids": _string_list(item.get("related_note_ids")),
            "needs_review": bool(item.get("needs_review", False)),
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_EVENT_INDEX,
        "generated_at": generated_at,
        "event_index": sorted(events.values(), key=lambda item: item["event_id"]),
    }


def _memory_index(records: list[dict[str, Any]], generated_at: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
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
                "category": str(item.get("category") or "uncertain"),
                "title": str(item.get("title") or item.get("object") or key),
                "memory_ids": [],
                "source_paths": [],
                "source_types": [],
                "support_levels": [],
                "stability_levels": [],
                "confidence_score": 0.0,
                "graph_ready": False,
                "atomic_note_ids": [],
                "related_event_ids": [],
                "needs_review": False,
            },
        )
        _append_unique(group["memory_ids"], memory_id)
        _append_unique(group["source_paths"], record["source_path"])
        _append_unique(group["source_types"], record["source_type"])
        _append_unique(group["support_levels"], item.get("support_level"))
        _append_unique(group["stability_levels"], item.get("stability") or item.get("stability_level"))
        group["confidence_score"] = max(group["confidence_score"], _confidence(item.get("confidence_score")))
        group["graph_ready"] = bool(group["graph_ready"] or item.get("graph_ready", False))
        group["needs_review"] = bool(group["needs_review"] or item.get("needs_review", False))
        for note_id in _string_list(item.get("atomic_note_ids")):
            _append_unique(group["atomic_note_ids"], note_id)
        for event_id in _string_list(item.get("related_event_ids")):
            _append_unique(group["related_event_ids"], event_id)

    memory_index = []
    merge_decisions = []
    for index, group in enumerate(sorted(grouped.values(), key=lambda item: item["canonical_memory_id"]), start=1):
        group["source_count"] = len(group["source_paths"])
        group["latest_source_path"] = group["source_paths"][-1] if group["source_paths"] else None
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
    seen_note_ids: set[str] = set()
    for record in records:
        if record["kind"] != "atomic_note":
            continue
        item = record["item"]
        subject = _norm_key(item.get("subject"))
        predicate = _norm_key(item.get("predicate"))
        object_value = _norm_key(item.get("object"))
        if not subject or not predicate or not object_value:
            continue
        note_id = str(item.get("note_id") or stable_text_id(subject, predicate, object_value)).strip()
        if note_id in seen_note_ids:
            continue
        seen_note_ids.add(note_id)
        triples.append(
            {
                "triple_id": f"triple-{stable_text_id(note_id, subject, predicate, object_value, length=12)}",
                "subject": subject,
                "predicate": predicate,
                "object": object_value,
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
    }


def _queue_artifact(artifact_type: str, generated_at: str, item_key: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": artifact_type,
        "generated_at": generated_at,
        item_key: items,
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


def _canonical_memory_key(item: dict[str, Any]) -> str:
    subject = _norm_key(item.get("subject"))
    predicate = _norm_key(item.get("predicate"))
    object_value = _norm_key(item.get("object"))
    if subject and predicate and object_value:
        return "|".join(("spo", subject, predicate, object_value))
    category = _norm_key(item.get("category") or "uncertain")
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
    _append_unique(entity_ids, str(item.get("subject") or "uruha_rushia").strip())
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


def _norm_key(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())
