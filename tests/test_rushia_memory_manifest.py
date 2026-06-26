import json
import tempfile
import unittest
from pathlib import Path

from rushia_memory.manifest import build_input_manifest
from rushia_memory.memory_tagger.opencode import normalize_memory_payload
from rushia_memory.wiki_context.builder import (
    build_wiki_context_pack,
    find_glossary_hits,
)


class RushiaMemoryManifestTests(unittest.TestCase):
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
                [{"ja": "ネクロマンサー", "zh": "死靈法師"}],
            )
            self._write_json(
                wiki_dir / "rushia_wiki_zh.json",
                {
                    "wikipedia_infobox": {
                        "職業": "虛擬YouTuber",
                        "長文": "x" * 200,
                    },
                    "moegirl_sections": {"簡介": ["不應塞完整段落"]},
                },
            )

            pack = build_wiki_context_pack(wiki_dir)

            self.assertEqual(pack["artifact_type"], "wiki_context_pack")
            self.assertEqual(pack["context_pack_version"], "wiki-pack-v1")
            self.assertEqual(pack["glossary"], [{"ja": "ネクロマンサー", "zh": "死靈法師"}])
            self.assertEqual(pack["alias_map"]["潤羽るしあ"], "uruha_rushia")
            self.assertEqual(pack["alias_map"]["るーしー"], "uruha_rushia")
            self.assertEqual(pack["known_events"], [])
            self.assertNotIn("moegirl_sections", pack)
            self.assertNotIn("長文", pack["canonical_entities"][0].get("wiki_profile", {}))

    def test_memory_payload_requires_evidence_and_atomic_links(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing evidence_refs"):
            normalize_memory_payload(
                {
                    "atomic_notes": [
                        {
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
            },
        }

    def _write_json(self, path: Path, data: dict | list) -> None:
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
