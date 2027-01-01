"""indexing 測試共用的 artifact 建構 helper。"""
from __future__ import annotations

import json
from pathlib import Path


class IndexingFixtures:
    def _memory_artifact(
        self,
        *,
        source_path: str = "data_cleaned/雜談/sample.json",
        atomic_notes: list[dict] | None = None,
        event_items: list[dict] | None = None,
        memory_items: list[dict] | None = None,
    ) -> dict:
        return {
            "schema_version": 1,
            "artifact_type": "stream_memory",
            "source_path": source_path,
            "provenance_refs": [{"source_type": "transcript", "path": source_path}],
            "atomic_notes": atomic_notes or [],
            "event_items": event_items or [],
            "memory_items": memory_items or [],
        }

    def _note(
        self,
        note_id: str,
        subject: str,
        predicate: str,
        object_value: str,
        *,
        support_level: str = "explicit",
    ) -> dict:
        return {
            "note_id": note_id,
            "subject": subject,
            "predicate": predicate,
            "object": object_value,
            "claim_zh_tw": object_value,
            "support_level": support_level,
            "confidence_score": 0.8,
            "evidence_refs": [{"segment_index": 0}],
        }

    def _write_json(self, path: Path, data: dict | list) -> None:
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
