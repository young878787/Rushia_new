import json
import tempfile
import unittest
from pathlib import Path

from rushia_memory.indexing import INDEX_FILENAMES, build_global_index_artifacts, refresh_global_index_artifacts


class RushiaMemoryIndexingTests(unittest.TestCase):
    def test_subject_predicate_multiple_objects_goes_to_conflict_queue(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "likes_food", "ice cream", support_level="explicit"),
                        self._note("n2", "uruha_rushia", "likes_food", "sweet curry", support_level="inferred"),
                    ]
                )
            ]
        )

        conflicts = artifacts["conflict_queue"]["items"]

        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["subject"], "uruha_rushia")
        self.assertEqual(conflicts[0]["predicate"], "likes_food")
        self.assertEqual(conflicts[0]["candidates"], ["ice cream", "sweet curry"])
        self.assertEqual(conflicts[0]["needs_human_review"], True)
        self.assertEqual(len(artifacts["review_queue"]["items"]), 1)

    def test_kg_preview_only_uses_atomic_notes_with_spo(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "role", "necromancer"),
                        {"note_id": "n2", "subject": "uruha_rushia", "predicate": "role"},
                        {"note_id": "n3", "subject": "uruha_rushia", "object": "princess"},
                    ]
                )
            ]
        )

        triples = artifacts["kg_triples_preview"]["items"]

        self.assertEqual(len(triples), 1)
        self.assertEqual(triples[0]["note_id"], "n1")
        self.assertEqual(triples[0]["object"], "necromancer")

    def test_duplicate_memory_does_not_duplicate_index(self) -> None:
        memory_item = {
            "memory_id": "m1",
            "category": "stable_profile",
            "title": "Necromancer princess",
            "stability": "stable",
            "support_level": "explicit",
            "confidence_score": 0.9,
            "graph_ready": True,
            "atomic_note_ids": ["n1"],
        }
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(memory_items=[memory_item, dict(memory_item)]),
                self._memory_artifact(memory_items=[dict(memory_item)]),
            ]
        )

        memory_index = artifacts["memory_index"]["memory_index"]
        decisions = artifacts["merge_decisions"]["decisions"]

        self.assertEqual(len(memory_index), 1)
        self.assertEqual(memory_index[0]["memory_ids"], ["m1"])
        self.assertEqual(decisions[0]["merged_from"], ["m1"])

    def test_human_review_log_empty_schema_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            memory_dir = Path(tmp) / "memory"
            index_dir = Path(tmp) / "index"
            memory_dir.mkdir()
            self._write_json(memory_dir / "sample.memory.json", self._memory_artifact())

            artifacts = refresh_global_index_artifacts(memory_dir=memory_dir, index_dir=index_dir)

            self.assertEqual(artifacts["human_review_log"]["artifact_type"], "human_review_log")
            self.assertEqual(artifacts["human_review_log"]["items"], [])
            for filename in INDEX_FILENAMES.values():
                payload = json.loads((index_dir / filename).read_text(encoding="utf-8"))
                self.assertEqual(payload["schema_version"], 1)

    def test_event_scoped_stable_profile_goes_to_review_queue(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    memory_items=[
                        {
                            "memory_id": "m1",
                            "category": "stable_profile",
                            "title": "One stream trait",
                            "stability": "event_scoped",
                            "support_level": "contextual",
                            "confidence_score": 0.8,
                            "related_event_ids": ["e1"],
                        }
                    ]
                )
            ]
        )

        reviews = artifacts["review_queue"]["items"]

        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["review_type"], "granularity_conflict")

    def test_refresh_preserves_existing_human_review_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            memory_dir = Path(tmp) / "memory"
            index_dir = Path(tmp) / "index"
            memory_dir.mkdir()
            index_dir.mkdir()
            existing_log = {
                "schema_version": 1,
                "artifact_type": "human_review_log",
                "generated_at": "2026-06-24T00:00:00+08:00",
                "items": [{"review_id": "review-0001", "conflict_id": "conflict-0001"}],
            }
            self._write_json(memory_dir / "sample.memory.json", self._memory_artifact())
            self._write_json(index_dir / "human_review_log.json", existing_log)

            artifacts = refresh_global_index_artifacts(memory_dir=memory_dir, index_dir=index_dir)

            self.assertEqual(artifacts["human_review_log"], existing_log)
            persisted = json.loads((index_dir / "human_review_log.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["items"], existing_log["items"])

    def test_entity_index_backfills_links_from_subject_related_entities_and_participants(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        {
                            "note_id": "n1",
                            "subject": "uruha_rushia",
                            "predicate": "greets",
                            "object": "fandead",
                            "claim_zh_tw": "潤羽露西亞和粉絲打招呼。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "evidence_refs": [{"segment_index": 0}],
                            "related_entities": ["fandead_audience"],
                        }
                    ],
                    event_items=[
                        {
                            "event_id": "e1",
                            "title": "聯動事件",
                            "summary_zh_tw": "潤羽露西亞與同伴一起直播。",
                            "participant_entity_ids": ["uruha_rushia", "pekora"],
                            "related_entities": ["fandead_audience"],
                            "related_note_ids": ["n1"],
                        }
                    ],
                    memory_items=[
                        {
                            "memory_id": "m1",
                            "subject": "uruha_rushia",
                            "category": "stable_profile",
                            "title": "和粉絲互動熱絡",
                            "support_level": "explicit",
                            "confidence_score": 0.8,
                            "atomic_note_ids": ["n1"],
                            "related_event_ids": ["e1"],
                            "related_entities": ["fandead_audience"],
                        }
                    ],
                )
            ]
        )

        entities = {item["entity_id"]: item for item in artifacts["entity_index"]["entities"]}

        self.assertEqual(entities["uruha_rushia"]["atomic_note_ids"], ["n1"])
        self.assertEqual(entities["uruha_rushia"]["event_ids"], ["e1"])
        self.assertEqual(entities["uruha_rushia"]["memory_ids"], ["m1"])
        self.assertEqual(entities["fandead_audience"]["atomic_note_ids"], ["n1"])
        self.assertEqual(entities["fandead_audience"]["event_ids"], ["e1"])
        self.assertEqual(entities["fandead_audience"]["memory_ids"], ["m1"])
        self.assertEqual(entities["pekora"]["event_ids"], ["e1"])
        self.assertEqual(entities["pekora"]["atomic_note_ids"], [])
        self.assertEqual(entities["pekora"]["memory_ids"], [])

    def _memory_artifact(
        self,
        *,
        atomic_notes: list[dict] | None = None,
        event_items: list[dict] | None = None,
        memory_items: list[dict] | None = None,
    ) -> dict:
        return {
            "schema_version": 1,
            "artifact_type": "stream_memory",
            "source_path": "data_cleaned/雜談/sample.json",
            "provenance_refs": [{"source_type": "transcript", "path": "data_cleaned/雜談/sample.json"}],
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


if __name__ == "__main__":
    unittest.main()
