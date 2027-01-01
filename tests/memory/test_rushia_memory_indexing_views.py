import json
import tempfile
import unittest
from pathlib import Path

from rushia_memory.indexing import (
    INDEX_FILENAMES,
    build_global_index_artifacts,
    refresh_global_index_artifacts,
)
from rushia_memory.review import approve_all_pending_memory_reviews

from .indexing_fixtures import IndexingFixtures


class RushiaMemoryIndexingViewTests(IndexingFixtures, unittest.TestCase):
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
        self.assertEqual(memory["persona_ready"], False)
        self.assertEqual(memory["persona_gate"], "blocked_single_source")
        self.assertIn("single_source", memory["persona_ready_reasons"])
        self.assertIn("not_stable", memory["persona_ready_reasons"])

    def test_multi_source_stable_memory_can_be_persona_ready(self) -> None:
        memory_item = {
            "category": "trait",
            "title": "開朗互動",
            "summary_zh_tw": "潤羽露西亞在多場直播中開朗地與觀眾互動。",
            "support_level": "explicit",
            "confidence_score": 0.9,
            "stability": "stable",
            "atomic_note_ids": ["n1"],
        }
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    source_path="data_cleaned/雜談/source-a.json",
                    memory_items=[{**memory_item, "memory_id": "m1"}],
                ),
                self._memory_artifact(
                    source_path="data_cleaned/雜談/source-b.json",
                    memory_items=[{**memory_item, "memory_id": "m2"}],
                ),
            ]
        )

        memory = artifacts["memory_index"]["memory_index"][0]

        self.assertEqual(memory["source_count"], 2)
        self.assertEqual(memory["persona_ready"], True)
        self.assertEqual(memory["persona_gate"], "ready_multi_source_stable")
        self.assertEqual(
            memory["persona_ready_reasons"],
            ["multi_source", "stable", "explicit_or_contextual", "confidence_gte_0_75"],
        )

    def test_publishable_and_candidate_views_split_memory_layers(self) -> None:
        graph_only_memory = {
            "memory_id": "m-graph",
            "category": "stable_profile",
            "title": "死靈法師設定",
            "summary_zh_tw": "潤羽露西亞以死靈法師設定介紹自己。",
            "support_level": "explicit",
            "confidence_score": 0.9,
            "stability": "stable",
            "atomic_note_ids": ["n1"],
            "graph_ready": True,
        }
        persona_ready_memory = {
            "category": "trait",
            "title": "開朗互動",
            "summary_zh_tw": "潤羽露西亞在多場直播中開朗地與觀眾互動。",
            "support_level": "explicit",
            "confidence_score": 0.9,
            "stability": "stable",
            "atomic_note_ids": ["n2"],
            "graph_ready": True,
        }
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "mentions", "大空昴"),
                        self._note("n2", "uruha_rushia", "mentions", "赤井心"),
                        self._note("n3", "uruha_rushia", "mentions", "寶鐘瑪琳"),
                        self._note("n4", "uruha_rushia", "mentions", "兔田佩克拉"),
                        self._note("n5", "uruha_rushia", "mentions", "大空スバル"),
                    ],
                    memory_items=[graph_only_memory, {**persona_ready_memory, "memory_id": "m2"}],
                ),
                self._memory_artifact(
                    source_path="data_cleaned/雜談/source-b.json",
                    memory_items=[{**persona_ready_memory, "memory_id": "m3"}],
                ),
            ]
        )

        graph_titles = {item["title"] for item in artifacts["graph_memory_publishable"]["items"]}
        candidate_titles = {item["title"] for item in artifacts["persona_memory_candidates"]["items"]}
        persona_titles = {item["title"] for item in artifacts["persona_memory_publishable"]["items"]}

        self.assertEqual(artifacts["graph_memory_publishable"]["item_count"], 2)
        self.assertEqual(graph_titles, {"死靈法師設定", "開朗互動"})
        self.assertEqual(artifacts["persona_memory_candidates"]["item_count"], 1)
        self.assertEqual(candidate_titles, {"死靈法師設定"})
        self.assertEqual(artifacts["persona_memory_publishable"]["item_count"], 1)
        self.assertEqual(persona_titles, {"開朗互動"})

    def test_empty_kg_triples_block_graph_publishable_view(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    memory_items=[
                        {
                            "memory_id": "m-graph",
                            "category": "trait",
                            "title": "室內派",
                            "summary_zh_tw": "潤羽露西亞自述平常都在房間裡。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "stability": "stable",
                            "atomic_note_ids": ["n1"],
                        }
                    ]
                )
            ]
        )

        memory = artifacts["memory_index"]["memory_index"][0]

        self.assertEqual(memory["graph_ready"], True)
        self.assertEqual(memory["graph_publishable"], False)
        self.assertEqual(memory["graph_publish_gate"], "blocked_empty_kg_triples")
        self.assertEqual(memory["graph_publish_reasons"], ["empty_kg_triples"])
        self.assertEqual(artifacts["graph_memory_publishable"]["items"], [])
        self.assertEqual(artifacts["graph_memory_publishable"]["graph_quality_blockers"], ["empty_kg_triples"])

    def test_single_source_event_scoped_memory_is_not_graph_publishable(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    memory_items=[
                        {
                            "memory_id": "m-event",
                            "category": "trait",
                            "title": "單場直播反應",
                            "summary_zh_tw": "潤羽露西亞在單場直播中表現出害怕反應。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "stability": "stable",
                            "atomic_note_ids": ["n1"],
                            "related_event_ids": ["e1"],
                        }
                    ]
                )
            ]
        )

        memory = artifacts["memory_index"]["memory_index"][0]

        self.assertEqual(memory["source_count"], 1)
        self.assertEqual(memory["graph_ready"], True)
        self.assertEqual(memory["graph_publishable"], False)
        self.assertEqual(memory["graph_publish_gate"], "blocked_single_source_event_scoped")
        self.assertIn("single_source_event_scoped", memory["graph_publish_reasons"])
        self.assertEqual(artifacts["graph_memory_publishable"]["items"], [])

    def test_batch_graph_quality_blocks_graph_publishable_view(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "未定義述語", "文字物件"),
                    ],
                    memory_items=[
                        {
                            "memory_id": "m-graph",
                            "category": "trait",
                            "title": "室內派",
                            "summary_zh_tw": "潤羽露西亞自述平常都在房間裡。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "stability": "stable",
                            "atomic_note_ids": ["n1"],
                        }
                    ],
                )
            ]
        )

        memory = artifacts["memory_index"]["memory_index"][0]
        graph_view = artifacts["graph_memory_publishable"]

        self.assertEqual(memory["graph_ready"], True)
        self.assertEqual(memory["graph_publishable"], False)
        self.assertEqual(memory["graph_publish_gate"], "blocked_high_related_to_ratio")
        self.assertIn("high_related_to_ratio", memory["graph_publish_reasons"])
        self.assertIn("unknown_relation_predicates", memory["graph_publish_reasons"])
        self.assertIn("low_object_entity_link_ratio", memory["graph_publish_reasons"])
        self.assertEqual(graph_view["items"], [])
        self.assertEqual(
            graph_view["graph_quality_blockers"],
            ["high_related_to_ratio", "unknown_relation_predicates", "low_object_entity_link_ratio"],
        )

    def test_translation_coverage_loss_blocks_graph_publishable_view(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "mentions", "大空昴"),
                        self._note("n2", "uruha_rushia", "mentions", "赤井心"),
                        self._note("n3", "uruha_rushia", "mentions", "寶鐘瑪琳"),
                        self._note("n4", "uruha_rushia", "mentions", "兔田佩克拉"),
                        self._note("n5", "uruha_rushia", "mentions", "大空スバル"),
                    ],
                    memory_items=[
                        {
                            "memory_id": "m-graph",
                            "category": "trait",
                            "title": "室內派",
                            "summary_zh_tw": "潤羽露西亞自述平常都在房間裡。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "stability": "stable",
                            "atomic_note_ids": ["n1"],
                        }
                    ],
                )
            ],
            translation_coverage_summary={
                "non_ok_segment_count": 1,
                "memory_coverage_loss_reasons": {"needs_review": 1},
                "source_files_with_translation_gaps": ["data_cleaned/雜談/source-a.json"],
            },
        )

        memory = artifacts["memory_index"]["memory_index"][0]
        graph_view = artifacts["graph_memory_publishable"]

        self.assertEqual(memory["graph_ready"], True)
        self.assertEqual(memory["graph_publishable"], False)
        self.assertEqual(memory["graph_publish_gate"], "blocked_translation_coverage_loss")
        self.assertEqual(memory["graph_publish_reasons"], ["translation_coverage_loss"])
        self.assertEqual(graph_view["items"], [])
        self.assertEqual(graph_view["graph_quality_blockers"], ["translation_coverage_loss"])
        self.assertEqual(graph_view["translation_coverage_summary"]["non_ok_segment_count"], 1)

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
            dashboard = json.loads((index_dir / "review_queue_dashboard.json").read_text(encoding="utf-8"))
            template = json.loads((index_dir / "review_decisions.template.json").read_text(encoding="utf-8"))
            self.assertEqual(dashboard["artifact_type"], "review_dashboard")
            self.assertEqual(dashboard["summary"]["total"], len(artifacts["review_queue"]["items"]))
            self.assertTrue((index_dir / "review_queue_dashboard.md").exists())
            self.assertEqual(len(template["items"]), dashboard["summary"]["pending"])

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
            dashboard = json.loads((index_dir / "review_queue_dashboard.json").read_text(encoding="utf-8"))
            self.assertEqual(dashboard["source_generated_at"]["human_review_log"], existing_log["generated_at"])

    def test_refresh_materializes_approved_memory_review_as_index_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            memory_dir = Path(tmp) / "memory"
            index_dir = Path(tmp) / "index"
            memory_dir.mkdir()
            self._write_json(
                memory_dir / "sample.memory.json",
                self._memory_artifact(
                    memory_items=[
                        {
                            "memory_id": "m1",
                            "category": "stable_profile",
                            "title": "One stream profile",
                            "stability": "event_scoped",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "related_event_ids": ["e1"],
                            "needs_review": True,
                        }
                    ]
                ),
            )

            first = refresh_global_index_artifacts(memory_dir=memory_dir, index_dir=index_dir)
            appended = approve_all_pending_memory_reviews(
                index_dir / "human_review_log.json",
                first["review_dashboard"],
                reviewer="test-reviewer",
                decision_note="Confirmed by test reviewer.",
            )
            refreshed = refresh_global_index_artifacts(memory_dir=memory_dir, index_dir=index_dir)

            self.assertEqual(len(appended), 1)
            memory = refreshed["memory_index"]["memory_index"][0]
            self.assertFalse(memory["needs_review"])
            self.assertEqual(memory["human_review"]["action"], "approve_as_event_scoped")
            self.assertEqual(memory["persona_gate"], "blocked_human_review_approve_as_event_scoped")
            self.assertEqual(refreshed["review_dashboard"]["summary"]["decided"], 1)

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
        self.assertEqual(entities["houshou_marine"]["display_name_zh"], "寶鐘瑪琳")
        self.assertEqual(entities["houshou_marine"]["display_name_ja"], "宝鐘マリン")
        self.assertIn("寶鐘瑪琳", entities["houshou_marine"]["aliases"])
        self.assertEqual(events[0]["participant_entity_ids"], ["uruha_rushia", "houshou_marine"])
        self.assertEqual(triples[0]["subject"], "uruha_rushia")
        self.assertEqual(triples[0]["predicate"], "mentions")
        self.assertEqual(triples[0]["object_entity_id"], "houshou_marine")
        self.assertEqual(triples[0]["object_kind"], "entity")
        self.assertEqual(triples[0]["object_text"], "寶鐘瑪琳因蟲子引發逆流性食道炎")

    def test_haachama_aliases_canonicalize_to_akai_haato(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "haz_senpai", "提到", "潤羽露西亞"),
                        self._note("n2", "uruha_rushia", "提到", "はあちゃま"),
                    ],
                )
            ]
        )

        entities = {item["entity_id"]: item for item in artifacts["entity_index"]["entities"]}
        triples = {item["note_id"]: item for item in artifacts["kg_triples_preview"]["items"]}

        self.assertIn("akai_haato", entities)
        self.assertNotIn("haz_senpai", entities)
        self.assertEqual(entities["akai_haato"]["display_name_zh"], "赤井心")
        self.assertEqual(entities["akai_haato"]["display_name_ja"], "赤井はあと")
        self.assertEqual(triples["n1"]["subject"], "akai_haato")
        self.assertEqual(triples["n2"]["object_entity_id"], "akai_haato")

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
        self.assertIn("relationship", reviews[0]["review_flags"])
        self.assertIn("health", reviews[0]["review_flags"])
        self.assertEqual(
            reviews[0]["suggested_actions"],
            ["approve_as_event_scoped", "downgrade_to_session", "reject_persona"],
        )
        self.assertEqual(reviews[0]["target_snapshot"]["category"], "relationship")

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
        memory = artifacts["memory_index"]["memory_index"][0]

        self.assertEqual(memory["persona_ready"], False)
        self.assertEqual(memory["persona_gate"], "blocked_single_source")
        self.assertIn("single_source", memory["persona_ready_reasons"])
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["review_type"], "persona_promotion_review")


if __name__ == "__main__":
    unittest.main()
