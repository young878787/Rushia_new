import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rushia_memory.indexing.publish as indexing_module
from rushia_memory.indexing import (
    V2_INDEX_FILENAMES,
    build_global_index_artifacts,
    publish_stream_memory_with_v2_indexes,
    refresh_memory_index_v2,
    write_memory_index_v2_artifacts,
)
from rushia_memory.validation.index_views import _validate_index_artifacts

from .indexing_fixtures import IndexingFixtures


class RushiaMemoryIndexingTests(IndexingFixtures, unittest.TestCase):
    def test_canonical_publish_rolls_back_when_index_publish_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            memory_dir = root / "data" / "memory"
            index_dir = memory_dir / "index"
            memory_path = memory_dir / "sample.memory.json"
            index_dir.mkdir(parents=True)
            old_canonical = {"schema_version": 2, "artifact_type": "stream_memory", "input_fingerprint": "sha256:old", "items": []}
            self._write_json(memory_path, old_canonical)
            old_indexes = {key: {"previous": key} for key in V2_INDEX_FILENAMES}
            for key, filename in V2_INDEX_FILENAMES.items():
                self._write_json(index_dir / filename, old_indexes[key])
            staged = {
                "schema_version": 2,
                "artifact_type": "stream_memory",
                "source_path": "data/cleaned/sample.json",
                "bilingual_path": "data/translated/sample.bilingual.json",
                "input_fingerprint": "sha256:new",
                "stream_summary_zh_tw": "相容摘要",
                "counts": {"eligible_segment_count": 0, "selected_segment_count": 0, "unprocessed_segment_count": 0, "item_count": 0, "l0_count": 0, "l1_count": 0, "l2_count": 0, "l3_count": 0, "confirmed_memory_count": 0},
                "items": [],
            }
            with patch("rushia_memory.indexing.publish.write_memory_index_v2_artifacts", side_effect=OSError("index publish failed")):
                with self.assertRaisesRegex(OSError, "index publish failed"):
                    publish_stream_memory_with_v2_indexes(
                        staged,
                        memory_path=memory_path,
                        memory_dir=memory_dir,
                        index_dir=index_dir,
                        repo_root=root,
                    )
            self.assertEqual(json.loads(memory_path.read_text(encoding="utf-8")), old_canonical)
            for key, filename in V2_INDEX_FILENAMES.items():
                self.assertEqual(json.loads((index_dir / filename).read_text(encoding="utf-8")), old_indexes[key])

    def test_v2_write_rolls_back_all_formal_files_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index_dir = root / "index"
            index_dir.mkdir()
            old_payloads = {key: {"previous": key} for key in V2_INDEX_FILENAMES}
            for key, filename in V2_INDEX_FILENAMES.items():
                self._write_json(index_dir / filename, old_payloads[key])
            artifacts = {
                "memory_index": {"item_count": 0, "items": []},
                "source_index": {"item_count": 0, "items": []},
                "index_manifest": {"reconciliation": {"source_records": 0, "retrieval_records": 0, "l0_records": 0, "unexplained_loss_count": 0}},
            }
            original = indexing_module._atomic_write_json

            def fail_source(path: str | Path, data: dict) -> None:
                if Path(path).name == "source_index.json":
                    raise OSError("simulated write failure")
                original(path, data)

            with patch("rushia_memory.indexing.publish._atomic_write_json", side_effect=fail_source):
                with self.assertRaisesRegex(OSError, "simulated write failure"):
                    write_memory_index_v2_artifacts(artifacts, index_dir=index_dir)
            for key, filename in V2_INDEX_FILENAMES.items():
                self.assertEqual(json.loads((index_dir / filename).read_text(encoding="utf-8")), old_payloads[key])

    def test_v2_index_collects_normalized_items_and_writes_three_formal_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            memory_dir = root / "data" / "memory" / "雜談"
            bilingual_dir = root / "data" / "translated" / "雜談"
            memory_dir.mkdir(parents=True)
            bilingual_dir.mkdir(parents=True)
            self._write_json(
                bilingual_dir / "sample.bilingual.json",
                {"schema_version": 1, "artifact_type": "bilingual_transcript", "segments": [{"segment_index": 3}]},
            )
            self._write_json(
                memory_dir / "sample.memory.json",
                {
                    "schema_version": 2,
                    "artifact_type": "stream_memory",
                    "source_path": "data/cleaned/雜談/sample.json",
                    "bilingual_path": "data/translated/雜談/sample.bilingual.json",
                    "input_fingerprint": "sha256:fixture",
                    "items": [
                        {
                            "memory_id": "mem-item-1",
                            "summary_zh_tw": "主播在本場直播分享童年養狗經驗。",
                            "content_type": "autobiographical_episode",
                            "memory_level": "L1",
                            "subject_role": "primary",
                            "speech_mode": "direct_self_report",
                            "temporal_scope": "past",
                            "evidence_refs": [{"segment_index": 3, "field": "text"}],
                        },
                        {
                            "memory_id": "mem-item-2",
                            "summary_zh_tw": "觀眾分享自己的經驗。",
                            "memory_level": "L0",
                            "subject_role": "external",
                            "speech_mode": "quoted_external_statement",
                            "temporal_scope": "past",
                            "exclusion_reason": "external_subject",
                            "evidence_refs": [{"segment_index": 3, "field": "text"}],
                        },
                    ],
                },
            )

            artifacts = refresh_memory_index_v2(memory_dir=root / "data" / "memory", index_dir=root / "data" / "memory" / "index", repo_root=root)
            issues: list[dict[str, str]] = []
            _validate_index_artifacts(root / "data" / "memory" / "index", issues, memory_dir=root / "data" / "memory")

            self.assertEqual(artifacts["memory_index"]["item_count"], 1)
            self.assertEqual(artifacts["source_index"]["item_count"], 2)
            self.assertEqual(artifacts["index_manifest"]["reconciliation"]["unexplained_loss_count"], 0)
            self.assertEqual(set(artifacts["written_paths"]), set(V2_INDEX_FILENAMES))
            self.assertEqual(issues, [])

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
        self.assertEqual(conflicts[0]["predicate"], "food_preference")
        self.assertEqual(conflicts[0]["candidates"], ["ice cream", "sweet curry"])
        self.assertEqual(conflicts[0]["needs_human_review"], True)
        self.assertEqual(len(artifacts["review_queue"]["items"]), 1)

    def test_preference_predicates_are_subtyped_before_conflict_grouping(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "喜歡", "Re:從零開始的異世界生活"),
                        self._note("n2", "uruha_rushia", "喜歡", "恐怖遊戲"),
                        self._note("n3", "uruha_rushia", "喜歡", "馬鈴薯味噌湯"),
                    ]
                )
            ]
        )

        triples = {item["note_id"]: item for item in artifacts["kg_triples_preview"]["items"]}

        self.assertEqual(triples["n1"]["predicate"], "work_preference")
        self.assertEqual(triples["n2"]["predicate"], "game_preference")
        self.assertEqual(triples["n3"]["predicate"], "food_preference")
        self.assertTrue(all(item["relation_type"] == "preference" for item in triples.values()))
        self.assertEqual(artifacts["conflict_queue"]["items"], [])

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
        skipped = artifacts["kg_triples_preview"]["skipped_atomic_notes"]

        self.assertEqual(len(triples), 1)
        self.assertEqual(triples[0]["note_id"], "n1")
        self.assertEqual(triples[0]["object"], "necromancer")
        self.assertEqual(triples[0]["object_kind"], "text")
        self.assertEqual(triples[0]["object_text"], "necromancer")
        self.assertEqual(triples[0]["object_entity_id"], "")
        self.assertEqual(triples[0]["predicate"], "role")
        self.assertEqual(triples[0]["predicate_raw"], "role")
        self.assertEqual(triples[0]["relation_type"], "role")
        self.assertEqual(skipped["count"], 2)
        self.assertEqual(skipped["reason_counts"], {"missing_required_kg_field": 2})
        self.assertEqual(skipped["missing_field_counts"], {"object": 1, "predicate": 1})
        self.assertEqual([item["note_id"] for item in skipped["items"]], ["n2", "n3"])

    def test_relation_predicate_aliases_are_normalized_for_graph_filtering(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "表達", "自信"),
                        self._note("n2", "uruha_rushia", "演唱", "歌曲"),
                        self._note("n3", "uruha_rushia", "推測", "遊戲機制"),
                        self._note("n4", "uruha_rushia", "與", "寶鐘瑪琳"),
                        self._note("n5", "uruha_rushia", "表達自信", "「絕對不會被抓到所以放心」"),
                        self._note("n6", "uruha_rushia", "對遊戲機制感到困惑", "遊戲中的門與路線"),
                        self._note("n7", "uruha_rushia", "對遊戲角色死亡感到驚訝", "角色突然死亡"),
                        self._note("n8", "uruha_rushia", "對遊戲場景感到興奮", "遠方可見的物體"),
                        self._note("n9", "uruha_rushia", "對遊戲旁白感到不滿", "旁白的貶低語氣"),
                        self._note("n10", "uruha_rushia", "被遊戲旁白貶低", "被旁白稱為愚蠢"),
                        self._note("n11", "uruha_rushia", "請求遊戲顯示遠方物體", "遠方景物"),
                        self._note("n12", "uruha_rushia", "展現", "自信"),
                        self._note("n13", "uruha_rushia", "被營運告知", "活動規則"),
                        self._note("n14", "uruha_rushia", "做了關於", "奇怪的夢"),
                        self._note("n15", "uruha_rushia", "患有", "逆流性食道炎"),
                        self._note("n16", "uruha_rushia", "遊玩", "遊戲"),
                        self._note("n17", "uruha_rushia", "長時間", "耐久直播"),
                        self._note("n18", "uruha_rushia", "自嘲", "自己是沒人性的傢伙"),
                        self._note("n19", "uruha_rushia", "感到害怕", "遊戲中的音效與怪物"),
                        self._note("n20", "uruha_rushia", "被稱為", "強陣組"),
                        self._note("n21", "uruha_rushia", "選擇", "放鬆的歌曲"),
                        self._note("n22", "uruha_rushia", "刻意壓低", "音量"),
                        self._note("n23", "uruha_rushia", "進行自我介紹", "潤羽露西亞"),
                        self._note("n24", "uruha_rushia", "感嘆", "世界依然美好"),
                        self._note("n25", "uruha_rushia", "收集", "靈魂碎片"),
                        self._note("n26", "uruha_rushia", "共鳴", "寶鐘瑪琳的經驗"),
                        self._note("n27", "uruha_rushia", "談論", "赤井心吃狼蛛的話題"),
                        self._note("n28", "uruha_rushia", "為自己打氣", "不會被抓到"),
                        self._note("n29", "uruha_rushia", "猶豫是否", "放棄直播"),
                        self._note("n30", "uruha_rushia", "感到困惑", "遊戲中的門與路線"),
                        self._note("n31", "uruha_rushia", "記住", "遊戲捷徑"),
                        self._note("n32", "uruha_rushia", "喜歡赤井心的舞蹈", "赤井心的轉圈舞蹈"),
                        self._note("n33", "uruha_rushia", "回顧", "達成百萬訂閱的心路歷程"),
                        self._note("n34", "uruha_rushia", "承認", "嫉妒粉絲關注其他女孩"),
                        self._note("n35", "uruha_rushia", "決定", "直播標籤為「露西亞live」"),
                        self._note("n36", "uruha_rushia", "公布", "可愛部位排行榜第二名"),
                        self._note("n37", "uruha_rushia", "對「強陣組」稱呼感到不滿", "強陣組稱呼"),
                        self._note("n38", "uruha_rushia", "平常不出門", "平常都窩在房間裡"),
                        self._note("n39", "uruha_rushia", "逐漸習慣", "遊戲節奏"),
                        self._note("n40", "uruha_rushia", "吃了赤井心的料理後身體不適", "黑芝麻蝦捲漢堡排"),
                    ]
                )
            ]
        )

        triples = {item["note_id"]: item for item in artifacts["kg_triples_preview"]["items"]}

        self.assertEqual(triples["n1"]["predicate"], "mentions")
        self.assertEqual(triples["n1"]["predicate_raw"], "表達")
        self.assertEqual(triples["n2"]["relation_type"], "performance")
        self.assertEqual(triples["n3"]["relation_type"], "speculation")
        self.assertEqual(triples["n4"]["relation_type"], "relationship")
        self.assertEqual(triples["n5"]["predicate"], "self_description")
        self.assertEqual(triples["n5"]["predicate_raw"], "表達自信")
        for note_id in ("n6", "n7", "n8", "n9"):
            self.assertEqual(triples[note_id]["relation_type"], "emotional_state")
        for note_id in ("n10", "n11"):
            self.assertEqual(triples[note_id]["relation_type"], "event_action")
        self.assertEqual(triples["n12"]["relation_type"], "mentions")
        for note_id in ("n13", "n14"):
            self.assertEqual(triples[note_id]["relation_type"], "event_action")
        self.assertEqual(triples["n15"]["relation_type"], "health_state")
        self.assertEqual(triples["n16"]["relation_type"], "event_action")
        self.assertEqual(triples["n17"]["relation_type"], "temporal")
        for note_id in ("n18", "n23"):
            self.assertEqual(triples[note_id]["relation_type"], "self_description")
        for note_id in ("n19", "n24", "n28", "n30"):
            self.assertEqual(triples[note_id]["relation_type"], "emotional_state")
        for note_id in ("n20", "n26"):
            self.assertEqual(triples[note_id]["relation_type"], "relationship")
        for note_id in ("n21", "n22", "n25"):
            self.assertEqual(triples[note_id]["relation_type"], "event_action")
        self.assertEqual(triples["n27"]["relation_type"], "mentions")
        self.assertEqual(triples["n29"]["relation_type"], "speculation")
        for note_id in ("n31", "n33"):
            self.assertEqual(triples[note_id]["relation_type"], "mentions")
        self.assertEqual(triples["n32"]["predicate"], "preference")
        self.assertEqual(triples["n32"]["relation_type"], "preference")
        for note_id in ("n35", "n36", "n39"):
            self.assertEqual(triples[note_id]["relation_type"], "event_action")
        self.assertEqual(triples["n34"]["relation_type"], "mentions")
        self.assertEqual(triples["n37"]["relation_type"], "emotional_state")
        self.assertEqual(triples["n38"]["relation_type"], "self_description")
        self.assertEqual(triples["n40"]["relation_type"], "health_state")
        self.assertNotIn("related_to", {triples[f"n{index}"]["relation_type"] for index in range(31, 41)})

    def test_transcript_discovered_subaru_entity_gets_canonical_metadata(self) -> None:
        artifacts = build_global_index_artifacts(
            [
                self._memory_artifact(
                    atomic_notes=[
                        self._note("n1", "uruha_rushia", "mentions", "大空昴送了插畫"),
                    ]
                )
            ]
        )

        entities = {item["entity_id"]: item for item in artifacts["entity_index"]["entities"]}
        triple = artifacts["kg_triples_preview"]["items"][0]

        self.assertEqual(triple["object_entity_id"], "oozora_subaru")
        self.assertEqual(entities["oozora_subaru"]["display_name_zh"], "大空昴")
        self.assertEqual(entities["oozora_subaru"]["display_name_ja"], "大空スバル")
        self.assertIn("subaru", entities["oozora_subaru"]["aliases"])


if __name__ == "__main__":
    unittest.main()
