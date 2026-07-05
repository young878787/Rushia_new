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
        self.assertEqual(conflicts[0]["predicate"], "preference")
        self.assertEqual(conflicts[0]["candidates"], ["ice cream", "sweet curry"])
        self.assertEqual(conflicts[0]["needs_human_review"], True)
        self.assertEqual(len(artifacts["review_queue"]["items"]), 1)

    def test_generic_transcript_only_predicate_does_not_create_conflict_queue_noise(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "提及", "深夜時段", support_level="explicit"),
                        self._note("n2", "uruha_rushia", "提及", "逆流性食道炎", support_level="explicit"),
                    ]
                )
            ]
        )

        self.assertEqual(artifacts["conflict_queue"]["items"], [])
        self.assertEqual(artifacts["review_queue"]["items"], [])

    def test_generic_predicate_with_mixed_support_levels_still_creates_conflict(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "提及", "深夜時段", support_level="explicit"),
                        self._note("n2", "uruha_rushia", "提及", "逆流性食道炎", support_level="inferred"),
                    ]
                )
            ]
        )

        conflicts = artifacts["conflict_queue"]["items"]

        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["conflict_type"], "support_conflict")
        self.assertEqual(conflicts[0]["predicate"], "mentions")

    def test_role_predicate_conflict_still_queues_without_support_level_difference(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "role", "necromancer", support_level="explicit"),
                        self._note("n2", "uruha_rushia", "role", "princess", support_level="explicit"),
                    ]
                )
            ]
        )

        conflicts = artifacts["conflict_queue"]["items"]

        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["conflict_type"], "role_conflict")
        self.assertEqual(conflicts[0]["candidates"], ["necromancer", "princess"])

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
        self.assertEqual(triples[0]["predicate"], "role")
        self.assertEqual(triples[0]["predicate_raw"], "role")
        self.assertEqual(triples[0]["relation_type"], "role")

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

    def test_memory_index_preserves_persona_retrieval_fields(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    memory_items=[
                        {
                            "memory_id": "m1",
                            "category": "relationship",
                            "title": "與寶鐘瑪琳的逆流性食道炎共鳴",
                            "summary_zh_tw": "潤羽露西亞觀看寶鐘瑪琳直播後，提到自己也曾有逆流性食道炎。",
                            "support_level": "explicit",
                            "confidence_score": 0.8,
                            "atomic_note_ids": ["n1"],
                            "related_event_ids": ["e1"],
                            "related_entities": ["寶鐘瑪琳"],
                            "tags": ["health", "relationship"],
                        }
                    ],
                )
            ]
        )

        memory = artifacts["memory_index"]["memory_index"][0]

        self.assertEqual(memory["summary_zh_tw"], "潤羽露西亞觀看寶鐘瑪琳直播後，提到自己也曾有逆流性食道炎。")
        self.assertEqual(memory["related_entities"], ["houshou_marine"])
        self.assertEqual(memory["tags"], ["health", "relationship"])
        self.assertEqual(memory["stability_levels"], ["event_scoped"])

    def test_invalid_category_is_normalized_to_uncertain_in_memory_index(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    memory_items=[
                        {
                            "memory_id": "m1",
                            "category": "self_intro",
                            "title": "自我介紹",
                            "support_level": "explicit",
                            "confidence_score": 0.8,
                            "atomic_note_ids": ["n1"],
                        }
                    ]
                )
            ]
        )

        memory_index = artifacts["memory_index"]["memory_index"]

        self.assertEqual(len(memory_index), 1)
        self.assertEqual(memory_index[0]["category"], "uncertain")
        self.assertIn("category_title|uncertain|", memory_index[0]["merge_group_key"])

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
        self.assertEqual(entities["usada_pekora"]["event_ids"], ["e1"])
        self.assertEqual(entities["usada_pekora"]["atomic_note_ids"], [])
        self.assertEqual(entities["usada_pekora"]["memory_ids"], [])

    def test_entity_index_canonicalizes_display_names_and_preserves_aliases(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note(
                            "n1",
                            "潤羽露西亞",
                            "提到",
                            "寶鐘瑪琳因蟲子引發逆流性食道炎",
                        )
                    ],
                    event_items=[
                        {
                            "event_id": "e1",
                            "title": "談論寶鐘瑪琳",
                            "summary_zh_tw": "露西亞談到寶鐘瑪琳。",
                            "related_entities": ["寶鐘瑪琳"],
                            "related_note_ids": ["n1"],
                        }
                    ],
                )
            ]
        )

        entities = {item["entity_id"]: item for item in artifacts["entity_index"]["entities"]}
        events = artifacts["event_index"]["event_index"]
        triples = artifacts["kg_triples_preview"]["items"]

        self.assertIn("houshou_marine", entities)
        self.assertIn("寶鐘瑪琳", entities["houshou_marine"]["aliases"])
        self.assertEqual(events[0]["participant_entity_ids"], ["uruha_rushia", "houshou_marine"])
        self.assertEqual(triples[0]["subject"], "uruha_rushia")
        self.assertEqual(triples[0]["predicate"], "mentions")

    def test_persona_sensitive_relationship_memory_goes_to_review_queue(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    memory_items=[
                        {
                            "memory_id": "m1",
                            "category": "relationship",
                            "title": "與寶鐘瑪琳的逆流性食道炎共鳴",
                            "summary_zh_tw": "這是一筆健康與關係記憶。",
                            "support_level": "explicit",
                            "confidence_score": 0.8,
                            "atomic_note_ids": ["n1"],
                            "related_entities": ["寶鐘瑪琳"],
                        }
                    ]
                )
            ]
        )

        reviews = artifacts["review_queue"]["items"]

        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["review_type"], "persona_sensitive_memory")

    def test_single_source_stable_profile_goes_to_persona_promotion_review(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    memory_items=[
                        {
                            "memory_id": "m1",
                            "category": "stable_profile",
                            "title": "死靈法師設定",
                            "summary_zh_tw": "潤羽露西亞以死靈法師設定介紹自己。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "atomic_note_ids": ["n1"],
                        }
                    ]
                )
            ]
        )

        reviews = artifacts["review_queue"]["items"]

        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["review_type"], "persona_promotion_review")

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
