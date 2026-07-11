import json
import tempfile
import unittest
from pathlib import Path

from rushia_memory.cli import run_translation_memory_sample
from rushia_memory.manifest import build_input_manifest
from rushia_memory.memory_tagger.opencode import normalize_memory_payload
from rushia_memory.wiki_context.builder import (
    build_wiki_context_pack,
    find_glossary_hits,
)


class RushiaMemoryManifestTests(unittest.TestCase):
    def test_manifest_skips_is_template_segments(self) -> None:
        """cleaning.is_template=True 的段（深度防護）也應被 skip。"""
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp)
            self._write_json(
                input_dir / "sample.json",
                {
                    "segments": [
                        self._segment("ネクロマンサーです。", priority="normal"),
                        self._segment("R016 標記但 priority 仍 normal", priority="normal", is_template=True),
                    ]
                },
            )

            manifest = build_input_manifest(input_dir)

            self.assertEqual(manifest["summary"]["segment_count"], 2)
            self.assertEqual(manifest["summary"]["selected_count"], 1)
            self.assertEqual(manifest["summary"]["skipped_count"], 1)
            self.assertEqual(
                manifest["summary"]["skip_reasons"],
                {"is_template": 1},
            )

    def test_manifest_is_template_takes_precedence_over_priority(self) -> None:
        """is_template 應在 priority 之前被檢查（即使 priority=normal 也要擋下）。"""
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp)
            self._write_json(
                input_dir / "sample.json",
                {"segments": [self._segment("ネクロマンサーです。", priority="normal", is_template=True)]},
            )

            manifest = build_input_manifest(input_dir)

            self.assertEqual(manifest["summary"]["skipped_count"], 1)
            self.assertEqual(manifest["summary"]["skip_reasons"], {"is_template": 1})

    def test_manifest_filters_segments_and_counts_skip_reasons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp)
            self._write_json(
                input_dir / "sample.json",
                {
                    "segments": [
                        self._segment("ネクロマンサーです。", priority="normal"),
                        self._segment("", priority="normal"),
                        self._segment("low priority", priority="low"),
                        self._segment("skip me", priority="skip"),
                        self._segment("outlier", status="outlier", priority="normal"),
                        self._segment("failed", priority="normal", punctuation_failed=True),
                        self._segment(
                            "downstream skip",
                            priority="high",
                            skip_for_downstream=True,
                        ),
                    ]
                },
            )

            manifest = build_input_manifest(input_dir)

            self.assertEqual(manifest["artifact_type"], "input_manifest")
            self.assertEqual(manifest["summary"]["segment_count"], 7)
            self.assertEqual(manifest["summary"]["selected_count"], 1)
            self.assertEqual(manifest["summary"]["skipped_count"], 6)
            self.assertEqual(
                manifest["summary"]["skip_reasons"],
                {
                    "empty": 1,
                    "outlier": 1,
                    "punctuation_failed": 1,
                    "skip_for_downstream": 1,
                    "translation_priority_low": 1,
                    "translation_priority_skip": 1,
                },
            )

            selected = manifest["files"][0]["selected_segments"]
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["segment_index"], 0)
            self.assertTrue(selected[0]["segment_uid"].endswith("-s0000"))
            self.assertEqual(selected[0]["text"], "ネクロマンサーです。")
            self.assertEqual(selected[0]["raw_text"], "raw ネクロマンサーです。")
            self.assertEqual(selected[0]["glossary_hits"], [])

    def test_manifest_runtime_guard_skips_glossary_dump_without_source_schema_change(self) -> None:
        glossary_dump = (
            "潤羽るしあ（うるは るしあ）こんるしおつるしあふぁんでっど"
            "ネクロマンサーネクロマンサーの姫初号機台パン（台をパンチする）"
            "キレ芸病嬌ざまぁるーしー緑粽子壁砧板ぺこらまふまふみけねこ"
            "ホロライブ3期生Yasuyuki（やすゆき）fumiぽんぷ長うまぴょい伝説"
            "ASMRMinecraftSplatoon生化危機PUBG影之詩宝鐘マリン不知火フレア白銀ノエル"
        )
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp)
            self._write_json(
                input_dir / "sample.json",
                {
                    "segments": [
                        self._segment(
                            glossary_dump,
                            priority="high",
                            applied_rules=[f"R{i:03d}" for i in range(1, 9)],
                        )
                    ]
                },
            )

            manifest = build_input_manifest(input_dir)

            self.assertEqual(manifest["summary"]["selected_count"], 0)
            self.assertEqual(manifest["summary"]["skip_reasons"], {"memory_guard_glossary_dump": 1})

    def test_manifest_runtime_guard_marks_low_value_memory_segments(self) -> None:
        gratitude_dense = "、".join(f"リスナー{index}ちゃんありがとう" for index in range(18))
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp)
            self._write_json(
                input_dir / "sample.json",
                {
                    "segments": [
                        self._segment(gratitude_dense, priority="normal"),
                        self._segment("今日はゲームの感想を話します。", priority="normal"),
                    ]
                },
            )

            manifest = build_input_manifest(input_dir)

            self.assertEqual(manifest["summary"]["selected_count"], 2)
            guarded = manifest["files"][0]["selected_segments"][0]
            self.assertEqual(guarded["memory_guard"]["markers"], ["gratitude_dense", "low_memory_value"])
            self.assertTrue(guarded["memory_guard"]["skip_for_memory"])
            self.assertEqual(
                guarded["source_cleaning"]["memory_guard"]["reason"],
                "gratitude_dense",
            )
            normal = manifest["files"][0]["selected_segments"][1]
            self.assertEqual(normal["memory_guard"]["markers"], [])

    def test_manifest_runtime_guard_marks_fan_name_rollcall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp)
            self._write_json(
                input_dir / "sample.json",
                {
                    "segments": [
                        self._segment(
                            "リスナーちゃんありがとう、みんなありがとう。",
                            priority="normal",
                            is_fan_name_segment=True,
                        )
                    ]
                },
            )

            manifest = build_input_manifest(input_dir)

            self.assertEqual(manifest["summary"]["selected_count"], 1)
            segment = manifest["files"][0]["selected_segments"][0]
            self.assertEqual(segment["memory_guard"]["markers"], ["fan_name_rollcall", "low_memory_value"])
            self.assertTrue(segment["memory_guard"]["skip_for_memory"])
            self.assertFalse(segment["memory_guard"]["skip_translation"])

    def test_manifest_limit_segments_is_global(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp)
            self._write_json(
                input_dir / "a.json",
                {"segments": [self._segment("a1"), self._segment("a2")]},
            )
            self._write_json(
                input_dir / "b.json",
                {"segments": [self._segment("b1"), self._segment("b2")]},
            )

            manifest = build_input_manifest(input_dir, limit_segments=2)

            self.assertEqual(manifest["summary"]["selected_count"], 2)
            self.assertEqual(manifest["summary"]["skip_reasons"], {"limit_segments": 2})
            self.assertEqual(manifest["files"][0]["selected_count"], 2)
            self.assertEqual(manifest["files"][1]["selected_count"], 0)

    def test_manifest_limit_segments_per_file_samples_each_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp)
            self._write_json(
                input_dir / "a.json",
                {"segments": [self._segment("a1"), self._segment("a2")]},
            )
            self._write_json(
                input_dir / "b.json",
                {"segments": [self._segment("b1"), self._segment("b2")]},
            )

            manifest = build_input_manifest(input_dir, limit_segments_per_file=1)

            self.assertEqual(manifest["summary"]["selected_count"], 2)
            self.assertEqual(manifest["summary"]["skip_reasons"], {"limit_segments_per_file": 2})
            self.assertEqual(manifest["files"][0]["selected_count"], 1)
            self.assertEqual(manifest["files"][1]["selected_count"], 1)
            self.assertEqual(manifest["files"][0]["selected_segments"][0]["text"], "a1")
            self.assertEqual(manifest["files"][1]["selected_segments"][0]["text"], "b1")

    def test_manifest_can_scan_data_cleaned_root_by_category(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_root = root / "data_cleaned"
            category_dir = input_root / "雜談"
            category_dir.mkdir(parents=True)
            self._write_json(category_dir / "sample.json", {"segments": [self._segment("root scan")]})

            manifest = build_input_manifest(input_root, category="雜談", limit_files=1)

            self.assertEqual(manifest["summary"]["file_count"], 1)
            self.assertEqual(manifest["files"][0]["source_relative_path"], "雜談/sample.json")
            self.assertEqual(manifest["files"][0]["source_relative_dir"], "雜談")

    def test_dry_run_preserves_category_output_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_root = root / "data_cleaned"
            category_dir = input_root / "雜談"
            category_dir.mkdir(parents=True)
            self._write_json(category_dir / "sample.json", {"segments": [self._segment("full workflow")]})

            report = run_translation_memory_sample(
                input_dir=input_root,
                translated_dir=root / "data_translated",
                memory_dir=root / "data_memory",
                index_dir=root / "data_memory" / "index",
                report_path=root / "reports" / "translation_memory_sample_report.json",
                manifest_path=root / "reports" / "translation_memory_plan" / "input_manifest.json",
                review_highlights_json_path=root / "reports" / "review_highlights.json",
                review_highlights_md_path=root / "reports" / "review_highlights.md",
                category="雜談",
                limit_files=1,
                dry_run=True,
            )

            output = report["outputs"][0]
            self.assertEqual(report["summary"]["file_count"], 1)
            self.assertEqual(
                Path(output["bilingual_path"]).relative_to(root).as_posix(),
                "data_translated/雜談/sample.bilingual.json",
            )
            self.assertEqual(
                Path(output["stream_summary_path"]).relative_to(root).as_posix(),
                "data_memory/雜談/sample.stream_summary.json",
            )
            self.assertEqual(
                Path(output["memory_path"]).relative_to(root).as_posix(),
                "data_memory/雜談/sample.memory.json",
            )
            self.assertTrue((root / "data_memory" / "index" / "memory_index.json").exists())

    def test_find_glossary_hits_matches_ja_substrings(self) -> None:
        glossary = [
            {"ja": "ネクロマンサー", "zh": "死靈法師"},
            {"ja": "るーしー", "zh": "露西婭"},
            {"ja": "未出現", "zh": "unused"},
        ]

        hits = find_glossary_hits(
            "るーしーはネクロマンサーの姫です。ネクロマンサーです。",
            glossary,
        )

        self.assertEqual(
            hits,
            [
                {"ja": "ネクロマンサー", "zh": "死靈法師"},
                {"ja": "るーしー", "zh": "露西婭"},
            ],
        )

    def test_wiki_context_pack_keeps_compact_sources_and_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wiki_dir = Path(tmp)
            self._write_json(
                wiki_dir / "rushia_ja_zh_vocab.json",
                [
                    {"ja": "ネクロマンサー", "zh": "死靈法師"},
                    {"ja": "壁", "zh": "壁（身高/胸部梗）emotional=mad,sad"},
                    {"ja": "窓まき", "zh": "まどマギ（魔法少女まどか☆マギカ）ASR誤辨"},
                ],
            )
            self._write_json(
                wiki_dir / "rushia_wiki_zh.json",
                {
                    "wikipedia_infobox": {
                        "職業": "虛擬YouTuber",
                        "長文": "x" * 200,
                    },
                    "moegirl_sections": {
                        "簡介": ["不應塞完整段落"],
                        "人際互動": ["與寶鐘瑪琳同台互動。"],
                    },
                },
            )

            pack = build_wiki_context_pack(wiki_dir)

            self.assertEqual(pack["artifact_type"], "wiki_context_pack")
            self.assertEqual(pack["context_pack_version"], "wiki-pack-v1")
            glossary_by_ja = {item["ja"]: item for item in pack["glossary"]}
            self.assertEqual(glossary_by_ja["ネクロマンサー"], {"ja": "ネクロマンサー", "zh": "死靈法師"})
            self.assertEqual(glossary_by_ja["壁"]["zh"], "壁（身高/胸部梗）")
            self.assertEqual(glossary_by_ja["壁"]["metadata"]["emotional_tags"], ["mad", "sad"])
            self.assertEqual(glossary_by_ja["窓まき"]["zh"], "まどマギ（魔法少女まどか☆マギカ）")
            self.assertTrue(glossary_by_ja["窓まき"]["metadata"]["asr_correction"])
            self.assertEqual(pack["asr_corrections"], [glossary_by_ja["窓まき"]])
            self.assertEqual(pack["alias_map"]["潤羽るしあ"], "uruha_rushia")
            self.assertEqual(pack["alias_map"]["るーしー"], "uruha_rushia")
            self.assertEqual(pack["alias_map"]["寶鐘瑪琳"], "houshou_marine")
            self.assertEqual(pack["alias_map"]["大空スバル"], "oozora_subaru")
            self.assertEqual(pack["alias_map"]["subaru"], "oozora_subaru")
            self.assertGreaterEqual(len(pack["canonical_entities"]), 6)
            canonical_by_id = {item["entity_id"]: item for item in pack["canonical_entities"]}
            self.assertEqual(canonical_by_id["oozora_subaru"]["display_name_zh"], "大空昴")
            self.assertEqual(canonical_by_id["oozora_subaru"]["display_name_ja"], "大空スバル")
            self.assertIn("display_name_zh", pack["canonical_entities"][1])
            self.assertEqual(pack["known_events"], [])
            self.assertTrue(any(item.get("source_section") == "人際互動" for item in pack["known_relationship_texts"]))
            self.assertTrue(
                all(
                    item.get("subject_entity_id") and item.get("object_entity_id") and item.get("relationship_type")
                    for item in pack["known_relationships"]
                )
            )
            self.assertTrue(any(item.get("source_type") == "curated_static" for item in pack["known_relationships"]))
            self.assertNotIn("moegirl_sections", pack)
            self.assertNotIn("長文", pack["canonical_entities"][0].get("wiki_profile", {}))

    def test_wiki_context_pack_adds_structured_event_and_trait_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wiki_dir = Path(tmp)
            self._write_json(wiki_dir / "rushia_ja_zh_vocab.json", [])
            self._write_json(
                wiki_dir / "rushia_wiki_zh.json",
                {
                    "moegirl_sections": {
                        "2019": ["7月18日，在YouTube平台進行初直播。"],
                        "個人相關": ["眼瞳的下方有著白色蝴蝶的圖案。"],
                    },
                },
            )

            pack = build_wiki_context_pack(wiki_dir)

            self.assertEqual(pack["known_event_nodes"][0]["event_id"], "wiki-event-2019-0001")
            self.assertEqual(pack["known_event_nodes"][0]["participant_entity_ids"], ["uruha_rushia"])
            self.assertEqual(pack["known_trait_triples"][0]["subject_entity_id"], "uruha_rushia")
            self.assertEqual(pack["known_trait_triples"][0]["predicate"], "has_trait")
            self.assertEqual(pack["known_trait_triples"][0]["source_type"], "wiki")

    def test_memory_payload_requires_evidence_and_atomic_links(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing subject"):
            normalize_memory_payload(
                {
                    "atomic_notes": [
                        {
                            "predicate": "提到",
                            "object": "死靈法師",
                            "claim_zh_tw": "露西亞提到自己是死靈法師。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "evidence_refs": [{"segment_index": 0, "field": "text"}],
                        }
                    ],
                    "memory_items": [],
                },
                "sample",
            )

        with self.assertRaisesRegex(ValueError, "missing evidence_refs"):
            normalize_memory_payload(
                {
                    "atomic_notes": [
                        {
                            "subject": "uruha_rushia",
                            "predicate": "提到",
                            "object": "死靈法師",
                            "claim_zh_tw": "露西亞提到自己是死靈法師。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                        }
                    ],
                    "memory_items": [],
                },
                "sample",
            )

        with self.assertRaisesRegex(ValueError, "missing atomic_note_ids"):
            normalize_memory_payload(
                {
                    "atomic_notes": [
                        {
                            "subject": "uruha_rushia",
                            "predicate": "提到",
                            "object": "死靈法師",
                            "claim_zh_tw": "露西亞提到自己是死靈法師。",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                            "evidence_refs": [{"segment_index": 0, "field": "text"}],
                        }
                    ],
                    "memory_items": [
                        {
                            "title": "死靈法師設定",
                            "support_level": "explicit",
                            "confidence_score": 0.9,
                        }
                    ],
                },
                "sample",
            )

    def _segment(
        self,
        text: str,
        *,
        priority: str = "normal",
        status: str = "normalized",
        punctuation_failed: bool = False,
        skip_for_downstream: bool = False,
        is_template: bool = False,
        is_fan_name_segment: bool = False,
        applied_rules: list[str] | None = None,
    ) -> dict:
        return {
            "timestamp": {"start": "00:00:01.000", "end": "00:00:02.000"},
            "text": text,
            "raw_text": f"raw {text}",
            "punctuation_failed": punctuation_failed,
            "cleaning": {
                "status": status,
                "translation_priority": priority,
                "skip_for_downstream": skip_for_downstream,
                "is_template": is_template,
                "is_fan_name_segment": is_fan_name_segment,
                "applied_rules": applied_rules or [],
            },
        }

    def _write_json(self, path: Path, data: dict | list) -> None:
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
