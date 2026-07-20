"""Deterministic source-evidence to live LightRAG crosswalk support.

The crosswalk deliberately does *not* use file-name similarity, natural-language
similarity, or model inference.  A record becomes ``matched`` only when an
explicit evidence handle can be derived from source provenance/artifact IDs and
the exact ``data://`` handle is present in the read-only live inventory.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


_HANDLE_RE = re.compile(r"^data://(?P<kind>memory|triple|entity|event)/(?P<identifier>[^/\s]+)$")
_KNOWN_HANDLE_KEYS = frozenset(
    {
        "data_handle",
        "data_handles",
        "projection_handle",
        "projection_handles",
        "projection_source",
        "projection_sources",
        "live_source",
        "live_sources",
        "source_handle",
        "source_handles",
        "file_source",
        "file_sources",
        "file_path",
    }
)


class CrosswalkError(RuntimeError):
    """Input or output error while building a read-only evidence crosswalk."""


@dataclass(frozen=True)
class CrosswalkResult:
    records: tuple[dict[str, Any], ...]
    report: dict[str, Any]


def _normalise_relative_source_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip().replace("\\", "/")
    candidate = candidate.removeprefix("./")
    lower = candidate.lower()
    for prefix in ("data/cleaned/", "data_cleaned/"):
        if lower.startswith(prefix):
            candidate = candidate[len(prefix) :]
            break
    candidate = candidate.strip("/")
    if not candidate or any(part in {"", ".", ".."} for part in candidate.split("/")):
        return None
    return candidate


def _first_text(mapping: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _evidence_source_path(evidence: Mapping[str, Any]) -> str | None:
    direct = _first_text(evidence, "source_relative_path", "source_path", "path")
    if direct:
        return _normalise_relative_source_path(direct)
    source = evidence.get("source")
    if isinstance(source, Mapping):
        return _normalise_relative_source_path(
            _first_text(source, "source_relative_path", "source_path", "path")
        )
    return None


def _evidence_fingerprint(evidence: Mapping[str, Any]) -> str | None:
    direct = _first_text(evidence, "input_fingerprint", "source_fingerprint")
    if direct:
        return direct
    source = evidence.get("source")
    return _first_text(source, "input_fingerprint", "source_fingerprint") if isinstance(source, Mapping) else None


def _evidence_segment_index(evidence: Mapping[str, Any]) -> int | None:
    values: list[Any] = [evidence.get("segment_index")]
    source = evidence.get("source")
    if isinstance(source, Mapping):
        values.append(source.get("segment_index"))
    for value in values:
        if isinstance(value, bool):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _handle(kind: str, identifier: Any) -> str | None:
    text = str(identifier or "").strip()
    if not text or "/" in text or any(character.isspace() for character in text):
        return None
    candidate = f"data://{kind}/{text}"
    return candidate if _HANDLE_RE.fullmatch(candidate) else None


def _add_handle(handles: set[str], value: Any) -> None:
    if isinstance(value, str) and _HANDLE_RE.fullmatch(value.strip()):
        handles.add(value.strip())
    elif isinstance(value, list):
        for item in value:
            _add_handle(handles, item)


def _explicit_handles(evidence: Mapping[str, Any]) -> set[str]:
    handles: set[str] = set()
    for key in _KNOWN_HANDLE_KEYS:
        _add_handle(handles, evidence.get(key))
    for key, kind in (
        ("triple_id", "triple"),
        ("note_id", "triple"),
        ("entity_id", "entity"),
        ("event_id", "event"),
        ("canonical_memory_id", "memory"),
        ("memory_id", "memory"),
    ):
        candidate = _handle(kind, evidence.get(key))
        if candidate:
            handles.add(candidate)
    return handles


def _safe_read_json(path: Path) -> Mapping[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, Mapping) else None


def load_memory_artifacts(memory_root: str | Path) -> dict[str, list[dict[str, Any]]]:
    """Load only category-relative memory artifacts indexed by exact source path.

    Invalid JSON is deliberately skipped rather than guessed around.  Its source
    remains not-scorable when it later appears in frozen evidence.
    """

    root = Path(memory_root)
    artifacts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if not root.exists():
        return {}
    for pattern in ("*.memory.json", "*.stream_summary.json"):
        for path in sorted(root.rglob(pattern), key=lambda item: item.as_posix()):
            payload = _safe_read_json(path)
            if payload is None:
                continue
            source_relative_path = _normalise_relative_source_path(payload.get("source_path"))
            if source_relative_path is None:
                continue
            artifacts[source_relative_path].append(
                {
                    "artifact_path": path.as_posix(),
                    "artifact_type": str(payload.get("artifact_type") or ""),
                    "source_relative_path": source_relative_path,
                    "input_fingerprint": _first_text(payload, "input_fingerprint"),
                    "payload": payload,
                }
            )
    source_index_path = root / "index" / "source_index.json"
    for entry in _v2_memory_source_entries(root / "index"):
        for source_relative_path in entry["source_paths"]:
            artifacts[source_relative_path].append(
                {
                    "artifact_path": source_index_path.as_posix(),
                    "artifact_type": "memory_source_index",
                    "source_relative_path": source_relative_path,
                    "input_fingerprint": entry["input_fingerprint"],
                    "payload": entry,
                }
            )
    return {key: value for key, value in artifacts.items()}


def _note_matches_segment(note: Mapping[str, Any], segment_index: int) -> bool:
    evidence_refs = note.get("evidence_refs")
    if not isinstance(evidence_refs, list):
        return False
    for reference in evidence_refs:
        if not isinstance(reference, Mapping) or isinstance(reference.get("segment_index"), bool):
            continue
        try:
            if int(reference.get("segment_index")) == segment_index:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _source_segment_key(source_path: Any, segment_index: Any) -> tuple[str, int] | None:
    """Return an exact category-relative source/segment key, if valid."""

    normalised_path = _normalise_relative_source_path(source_path)
    if normalised_path is None or isinstance(segment_index, bool):
        return None
    try:
        return normalised_path, int(segment_index)
    except (TypeError, ValueError):
        return None


def _index_items(path: Path, *keys: str) -> list[Mapping[str, Any]]:
    payload = _safe_read_json(path)
    if payload is None:
        return []
    for key in keys:
        items = payload.get(key)
        if isinstance(items, list):
            return [item for item in items if isinstance(item, Mapping)]
    return []


def _source_index_paths(item: Mapping[str, Any]) -> tuple[str, ...]:
    """Return v2 source paths only after exact path normalisation."""

    source_paths = item.get("source_paths")
    if not isinstance(source_paths, Mapping):
        return ()
    return tuple(
        sorted(
            {
                normalised
                for value in source_paths.values()
                if (normalised := _normalise_relative_source_path(value)) is not None
            }
        )
    )


def _v2_memory_source_entries(index_dir: Path) -> list[dict[str, Any]]:
    """Join v2 model memories to their source-index evidence without inference."""

    memory_by_source_id: dict[str, str] = {}
    duplicate_source_ids: set[str] = set()
    for item in _index_items(index_dir / "memory_index.json", "items"):
        source_id = _first_text(item, "source_id")
        memory_id = _first_text(item, "memory_id")
        if source_id is None or memory_id is None:
            continue
        if source_id in memory_by_source_id:
            duplicate_source_ids.add(source_id)
            continue
        memory_by_source_id[source_id] = memory_id

    entries: list[dict[str, Any]] = []
    for item in _index_items(index_dir / "source_index.json", "items"):
        source_id = _first_text(item, "source_id")
        output_memory_id = _first_text(item, "output_memory_id")
        if (
            source_id is None
            or source_id in duplicate_source_ids
            or output_memory_id is None
            or memory_by_source_id.get(source_id) != output_memory_id
        ):
            continue
        source_paths = _source_index_paths(item)
        evidence_refs = item.get("evidence_refs")
        if not source_paths or not isinstance(evidence_refs, list):
            continue
        segment_indexes = {
            segment_index
            for reference in evidence_refs
            if isinstance(reference, Mapping)
            and (segment_index := _evidence_segment_index(reference)) is not None
        }
        if not segment_indexes:
            continue
        entries.append(
            {
                "memory_id": output_memory_id,
                "source_id": source_id,
                "source_paths": source_paths,
                "input_fingerprint": _first_text(item, "input_fingerprint"),
                "segment_indexes": tuple(sorted(segment_indexes)),
            }
        )
    return entries


def load_projection_handle_indexes(
    memory_root: str | Path,
) -> tuple[dict[tuple[str, int], set[str]], set[str]]:
    """Load exact handles which the local LightRAG projection can emit.

    LightRAG's document inventory currently stores ``file_path`` as a bare
    identifier (for example ``triple-...``), even though the import supplied
    ``data://triple/triple-...``.  This index permits that legacy representation
    only when its identifier exactly exists in the current local projection.
    """

    index_dir = Path(memory_root) / "index"
    handles_by_source_segment: dict[tuple[str, int], set[str]] = defaultdict(set)
    known_handles: set[str] = set()

    for entry in _v2_memory_source_entries(index_dir):
        handle = _handle("memory", entry["memory_id"])
        if handle is None:
            continue
        known_handles.add(handle)
        for source_path in entry["source_paths"]:
            for segment_index in entry["segment_indexes"]:
                handles_by_source_segment[(source_path, segment_index)].add(handle)

    triple_items = _index_items(index_dir / "kg_triples_preview.json", "items", "triples")
    for item in triple_items:
        if item.get("needs_review") is True:
            continue
        handle = _handle("triple", item.get("triple_id"))
        claim = _first_text(item, "claim_zh_tw")
        if handle is None or claim is None:
            continue
        known_handles.add(handle)
        evidence_ref = item.get("evidence_ref")
        if isinstance(evidence_ref, Mapping):
            key = _source_segment_key(item.get("source_path"), evidence_ref.get("segment_index"))
            if key is not None:
                handles_by_source_segment[key].add(handle)

    for filename, keys, identifier_keys, kind in (
        ("memory_index.json", ("memory_index", "items"), ("canonical_memory_id",), "memory"),
        ("entity_index.json", ("entities", "entity_index", "items"), ("entity_id", "canonical_entity_id"), "entity"),
        ("event_index.json", ("event_index", "events", "items"), ("event_id",), "event"),
    ):
        for item in _index_items(index_dir / filename, *keys):
            if item.get("needs_review") is True:
                continue
            identifier = _first_text(item, *identifier_keys)
            handle = _handle(kind, identifier)
            if handle is not None:
                known_handles.add(handle)

    return dict(handles_by_source_segment), known_handles


def _artifact_handles_for_evidence(artifact: Mapping[str, Any], evidence: Mapping[str, Any]) -> set[str]:
    """Derive only exact ID/segment links exposed by a matching artifact."""

    payload = artifact.get("payload")
    if not isinstance(payload, Mapping):
        return set()
    handles: set[str] = set()
    segment_index = _evidence_segment_index(evidence)
    explicit_note_ids = {
        str(value)
        for value in (evidence.get("note_id"), evidence.get("triple_id"))
        if isinstance(value, str) and value.strip()
    }
    explicit_event_ids = {
        str(evidence.get("event_id"))
    } if isinstance(evidence.get("event_id"), str) and evidence.get("event_id").strip() else set()
    explicit_memory_ids = {
        str(value)
        for value in (evidence.get("canonical_memory_id"), evidence.get("memory_id"))
        if isinstance(value, str) and value.strip()
    }

    notes = payload.get("atomic_notes")
    if isinstance(notes, list):
        for note in notes:
            if not isinstance(note, Mapping):
                continue
            note_id = _first_text(note, "note_id", "triple_id")
            if note_id and (note_id in explicit_note_ids or (segment_index is not None and _note_matches_segment(note, segment_index))):
                candidate = _handle("triple", note_id)
                if candidate:
                    handles.add(candidate)

    memory_items = payload.get("memory_items")
    if isinstance(memory_items, list):
        for item in memory_items:
            if not isinstance(item, Mapping):
                continue
            memory_id = _first_text(item, "canonical_memory_id", "memory_id")
            note_ids = {str(value) for value in item.get("atomic_note_ids", []) if isinstance(value, str)}
            if memory_id and (memory_id in explicit_memory_ids or bool(note_ids & explicit_note_ids)):
                candidate = _handle("memory", memory_id)
                if candidate:
                    handles.add(candidate)

    events = payload.get("event_items")
    if isinstance(events, list):
        for event in events:
            if not isinstance(event, Mapping):
                continue
            event_id = _first_text(event, "event_id")
            related_notes = {str(value) for value in event.get("related_note_ids", []) if isinstance(value, str)}
            if event_id and (event_id in explicit_event_ids or bool(related_notes & explicit_note_ids)):
                candidate = _handle("event", event_id)
                if candidate:
                    handles.add(candidate)

    # A stream summary only records deterministic event IDs; it never creates
    # a text-similarity mapping to a live source.
    if isinstance(payload.get("event_candidate_ids"), list) and explicit_event_ids:
        for event_id in payload["event_candidate_ids"]:
            if str(event_id) in explicit_event_ids:
                candidate = _handle("event", event_id)
                if candidate:
                    handles.add(candidate)
    return handles


def _handles_from_inventory_document(
    document: Mapping[str, Any],
    *,
    legacy_handle_aliases: Mapping[str, set[str]],
) -> set[str]:
    """Read explicit source fields only; never search prose for a handle."""

    handles: set[str] = set()
    source_keys = _KNOWN_HANDLE_KEYS | {"source", "source_id", "source_path", "document_source"}
    for key in source_keys:
        value = document.get(key)
        _add_handle(handles, value)
        if isinstance(value, str):
            handles.update(legacy_handle_aliases.get(value.strip(), set()))
    metadata = document.get("metadata")
    if isinstance(metadata, Mapping):
        for key in source_keys:
            value = metadata.get(key)
            _add_handle(handles, value)
            if isinstance(value, str):
                handles.update(legacy_handle_aliases.get(value.strip(), set()))
    return handles


def inventory_handle_index(
    document_inventory: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    known_handles: Iterable[str] = (),
) -> dict[str, list[dict[str, Any]]]:
    """Index exact ``data://`` sources that the server returned in inventory."""

    if isinstance(document_inventory, Mapping):
        documents = document_inventory.get("documents", [])
    else:
        documents = document_inventory
    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    legacy_handle_aliases: dict[str, set[str]] = defaultdict(set)
    for handle in known_handles:
        match = _HANDLE_RE.fullmatch(handle)
        if match:
            legacy_handle_aliases[match.group("identifier")].add(handle)
    if not isinstance(documents, Sequence) or isinstance(documents, (str, bytes)):
        return {}
    for position, document in enumerate(documents):
        if not isinstance(document, Mapping):
            continue
        descriptor = {
            "inventory_index": position,
            "document_id": _first_text(document, "doc_id", "document_id", "id", "track_id"),
        }
        for handle in _handles_from_inventory_document(document, legacy_handle_aliases=legacy_handle_aliases):
            result[handle].append(descriptor)
    return {handle: entries for handle, entries in result.items()}


def _breakpoint(stage: str, reason: str) -> dict[str, str]:
    return {"stage": stage, "reason": reason}


def crosswalk_evidence(
    evidence: Mapping[str, Any],
    *,
    artifacts_by_source: Mapping[str, Sequence[Mapping[str, Any]]],
    live_handles: Mapping[str, Sequence[Mapping[str, Any]]],
    projection_handles_by_source_segment: Mapping[tuple[str, int], set[str]],
) -> dict[str, Any]:
    """Crosswalk one frozen evidence record without any semantic fallback."""

    evidence_id = _first_text(evidence, "evidence_id", "id") or "unidentified-evidence"
    source_relative_path = _evidence_source_path(evidence)
    fingerprint = _evidence_fingerprint(evidence)
    candidate_handles = _explicit_handles(evidence)
    artifact_paths: list[str] = []
    breakpoint: dict[str, str] | None = None
    fingerprint_mismatch = False

    if source_relative_path:
        source_artifacts = list(artifacts_by_source.get(source_relative_path, []))
        if not source_artifacts:
            breakpoint = _breakpoint("source_to_memory", "no_category_relative_memory_artifact")
        else:
            matching_artifacts = source_artifacts
            if fingerprint:
                matching_artifacts = [
                    artifact
                    for artifact in source_artifacts
                    if artifact.get("input_fingerprint") == fingerprint
                ]
                if not matching_artifacts:
                    breakpoint = _breakpoint("source_to_memory", "input_fingerprint_mismatch")
                    fingerprint_mismatch = True
            for artifact in matching_artifacts:
                artifact_path = artifact.get("artifact_path")
                if isinstance(artifact_path, str):
                    artifact_paths.append(artifact_path)
                candidate_handles.update(_artifact_handles_for_evidence(artifact, evidence))
            source_segment_key = _source_segment_key(source_relative_path, _evidence_segment_index(evidence))
            if source_segment_key is not None and matching_artifacts:
                candidate_handles.update(projection_handles_by_source_segment.get(source_segment_key, set()))
    elif not candidate_handles:
        breakpoint = _breakpoint("source_to_memory", "missing_source_path_and_explicit_handle")

    inventory_candidate_handles = sorted(handle for handle in candidate_handles if handle in live_handles)
    matched_handles = inventory_candidate_handles if not fingerprint_mismatch else []
    if matched_handles:
        status = "matched"
        not_scorable = False
        breakpoint = None
    else:
        status = "not_scorable"
        not_scorable = True
        if breakpoint is None:
            breakpoint = _breakpoint(
                "memory_to_projection" if not candidate_handles else "projection_to_live_inventory",
                "no_deterministic_projection_handle" if not candidate_handles else "live_inventory_missing_exact_handle",
            )

    return {
        "record_type": "evidence_crosswalk",
        "schema_version": 1,
        "case_id": _first_text(evidence, "case_id"),
        "question_pair_id": _first_text(evidence, "question_pair_id"),
        "evidence_id": evidence_id,
        "source_relative_path": source_relative_path,
        "input_fingerprint": fingerprint,
        "segment_uid": _first_text(evidence, "segment_uid"),
        "segment_index": _evidence_segment_index(evidence),
        "status": status,
        "not_scorable": not_scorable,
        "candidate_handles": sorted(candidate_handles),
        "candidate_handles_present_in_inventory": inventory_candidate_handles,
        "matched_handles": matched_handles,
        "live_inventory_matches": {handle: list(live_handles[handle]) for handle in matched_handles},
        "artifact_paths": sorted(set(artifact_paths)),
        "breakpoint": breakpoint,
    }


def build_crosswalk(
    evidence_records: Iterable[Mapping[str, Any]],
    *,
    document_inventory: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    memory_root: str | Path = "data/memory",
) -> CrosswalkResult:
    """Build a deterministic JSONL-ready crosswalk and feasibility report."""

    artifacts = load_memory_artifacts(memory_root)
    projection_handles_by_source_segment, known_handles = load_projection_handle_indexes(memory_root)
    live_handles = inventory_handle_index(document_inventory, known_handles=known_handles)
    records = tuple(
        crosswalk_evidence(
            record,
            artifacts_by_source=artifacts,
            live_handles=live_handles,
            projection_handles_by_source_segment=projection_handles_by_source_segment,
        )
        for record in evidence_records
        if isinstance(record, Mapping)
    )
    statuses = Counter(str(record["status"]) for record in records)
    breakpoints = Counter(
        str((record.get("breakpoint") or {}).get("stage"))
        for record in records
        if isinstance(record.get("breakpoint"), Mapping)
    )
    total = len(records)
    matched = statuses.get("matched", 0)
    report = {
        "schema_version": 1,
        "total_evidence": total,
        "matched_evidence": matched,
        "not_scorable_evidence": statuses.get("not_scorable", 0),
        "match_rate": (matched / total) if total else None,
        "all_scorable": bool(total) and matched == total,
        "evidence_metrics_scorable": bool(total) and matched == total,
        "status_counts": dict(sorted(statuses.items())),
        "breakpoint_counts": dict(sorted(breakpoints.items())),
        "inventory_handle_count": len(live_handles),
        "local_projection_handle_count": len(known_handles),
        "local_projection_source_segment_count": len(projection_handles_by_source_segment),
        "memory_artifact_source_count": len(artifacts),
    }
    return CrosswalkResult(records=records, report=report)


def evidence_records_from_cases(cases: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Flatten frozen case evidence while retaining the case/pair provenance."""

    records: list[dict[str, Any]] = []
    for case in cases:
        if not isinstance(case, Mapping):
            continue
        evidence_items = case.get("evidence", case.get("gold_evidence", []))
        if not isinstance(evidence_items, list):
            continue
        for index, item in enumerate(evidence_items):
            evidence = dict(item) if isinstance(item, Mapping) else {"evidence_id": str(item)}
            evidence.setdefault("evidence_id", f"{case.get('case_id', case.get('question_pair_id', 'case'))}:ev-{index + 1}")
            pair_id = case.get("question_pair_id")
            track = case.get("track", case.get("language_track"))
            derived_case_id = f"{pair_id}:{track}" if isinstance(pair_id, str) and isinstance(track, str) else pair_id
            evidence["case_id"] = case.get("case_id") or derived_case_id
            evidence["question_pair_id"] = case.get("question_pair_id")
            records.append(evidence)
    return records


def write_crosswalk_artifacts(result: CrosswalkResult, output_dir: str | Path) -> dict[str, str]:
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    jsonl_path = root / "evidence_crosswalk.jsonl"
    report_path = root / "crosswalk_report.json"
    with jsonl_path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in result.records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
    report_path.write_text(json.dumps(result.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"evidence_crosswalk": str(jsonl_path), "crosswalk_report": str(report_path)}


__all__ = [
    "CrosswalkError",
    "CrosswalkResult",
    "build_crosswalk",
    "crosswalk_evidence",
    "evidence_records_from_cases",
    "inventory_handle_index",
    "load_memory_artifacts",
    "write_crosswalk_artifacts",
]
