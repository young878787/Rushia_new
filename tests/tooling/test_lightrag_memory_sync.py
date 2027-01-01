from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[2] / "lightrag_memory_sync.py"
SPEC = importlib.util.spec_from_file_location("lightrag_memory_sync", MODULE_PATH)
assert SPEC and SPEC.loader
sync = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sync
SPEC.loader.exec_module(sync)


class LightRagMemorySyncTests(unittest.TestCase):
    def _write_artifacts(self, root: Path) -> None:
        (root / "memory_index.json").write_text(
            json.dumps(
                {
                    "items": [
                        {
                            "memory_id": "mem-v2-ready",
                            "summary_zh_tw": "露西亞在本次直播提到喜歡沉穩的曲子。",
                            "content_type": "preference",
                            "memory_level": "L2",
                            "subject_id": "uruha_rushia",
                            "temporal_scope": "long_term",
                            "source_id": "src-v2-ready",
                        }
                    ],
                    "memory_index": [
                        {
                            "canonical_memory_id": "memory-ready",
                            "title": "露西亞的音樂偏好",
                            "summary_zh_tw": "露西亞喜歡沉穩的曲子。",
                            "graph_ready": True,
                            "graph_publishable": False,
                            "needs_review": False,
                            "atomic_note_ids": ["note-1"],
                            "aliases": ["露西亞", "潤羽るしあ"],
                            "source_paths": ["data_cleaned/直播.json"],
                            "graph_publish_gate": "blocked_quality",
                        },
                        {
                            "canonical_memory_id": "memory-review",
                            "title": "待審核",
                            "summary_zh_tw": "不應進入 PoC。",
                            "graph_ready": True,
                            "graph_publishable": False,
                            "needs_review": True,
                            "atomic_note_ids": ["note-2"],
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (root / "graph_memory_publishable.json").write_text(
            json.dumps(
                {
                    "artifact_type": "graph_memory_publishable",
                    "item_count": 1,
                    "items": [
                        {
                            "canonical_memory_id": "memory-publishable",
                            "title": "可發布記憶",
                            "summary_zh_tw": "潤羽露西亞喜歡唱歌。",
                            "graph_publishable": True,
                            "source_paths": ["data_cleaned/秘密.json"],
                            "memory_ids": ["internal-1"],
                            "aliases": ["露西亞", "潤羽るしあ"],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (root / "kg_triples_preview.json").write_text(
            json.dumps(
                {
                    "items": [
                        {
                            "triple_id": "triple-safe",
                            "claim_zh_tw": "潤羽露西亞喜歡唱歌。",
                            "needs_review": False,
                            "source_path": "data_cleaned/直播.json",
                            "note_id": "note-internal",
                        },
                        {
                            "triple_id": "triple-review",
                            "claim_zh_tw": "這筆需要審核。",
                            "needs_review": True,
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (root / "entity_index.json").write_text(
            json.dumps(
                {
                    "entities": [
                        {
                            "entity_id": "uruha_rushia",
                            "display_name_zh": "潤羽露西亞",
                            "display_name_ja": "潤羽るしあ",
                            "aliases": ["露西亞", "潤羽るしあ"],
                            "source_paths": ["data_cleaned/直播.json"],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (root / "event_index.json").write_text(
            json.dumps(
                {
                    "event_index": [
                        {
                            "event_id": "event-safe",
                            "title": "生日直播",
                            "summary_zh_tw": "露西亞舉辦生日直播。",
                            "needs_review": False,
                            "source_path": "data_cleaned/生日.json",
                        },
                        {
                            "event_id": "event-review",
                            "title": "待審活動",
                            "summary_zh_tw": "這筆需要審核。",
                            "needs_review": True,
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def test_publish_projection_uses_publishable_view_and_hides_metadata(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_artifacts(root)

            projection = sync.build_projection(root, mode="publish", poc_limit=None)

        self.assertEqual(projection.summary["selected"], 4)
        self.assertEqual(
            projection.summary["selected_by_type"],
            {"memory": 1, "triple": 1, "entity": 1, "event": 1},
        )
        self.assertEqual(projection.payload["file_sources"][0], "data://memory/memory-publishable")
        text = "\n".join(projection.payload["texts"])
        self.assertIn("可發布記憶", text)
        self.assertIn("潤羽露西亞喜歡唱歌。", text)
        for leaked in (".json", "source_paths", "aliases", "internal-1", "graph_publishable"):
            self.assertNotIn(leaked, text)

    def test_publish_projection_fails_closed_when_view_is_empty(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_artifacts(root)
            (root / "graph_memory_publishable.json").write_text(
                json.dumps({"item_count": 0, "items": [], "graph_quality_blockers": ["quality"]}),
                encoding="utf-8",
            )

            with self.assertRaises(sync.ProjectionBlocked) as raised:
                sync.build_projection(root, mode="publish", poc_limit=None)

            self.assertIn("--projection-mode poc", str(raised.exception))

    def test_poc_projection_is_explicit_limited_and_evidence_backed(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_artifacts(root)

            projection = sync.build_projection(root, mode="poc", poc_limit=1)

        self.assertEqual(projection.summary["selected"], 1)
        self.assertEqual(projection.payload["file_sources"], ["data://memory/memory-ready"])
        self.assertEqual(
            projection.payload["texts"][0],
            "潤羽露西亞的音樂偏好\n潤羽露西亞喜歡沉穩的曲子。",
        )
        self.assertNotIn("直播.json", projection.payload["texts"][0])

    def test_default_memory_projection_uses_only_v2_items_and_no_graph_documents(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_artifacts(root)

            projection = sync.build_projection(root, mode="memory", poc_limit=None)

        self.assertEqual(projection.summary["selected"], 1)
        self.assertEqual(
            projection.summary["selected_by_type"],
            {"memory": 1, "triple": 0, "entity": 0, "event": 0},
        )
        self.assertEqual(projection.payload["file_sources"], ["data://memory/mem-v2-ready"])
        self.assertEqual(projection.payload["texts"], ["潤羽露西亞在本次直播提到喜歡沉穩的曲子。"])

    def test_parser_defaults_to_v2_memory_projection(self) -> None:
        args = sync.build_parser().parse_args(["export"])

        self.assertEqual(args.projection_mode, "memory")

    def test_projection_canonicalizes_rushia_display_aliases_only(self) -> None:
        text = "露西亞、潤羽露西婭、潤羽るしあ、るしあ與寶鐘瑪琳"

        normalized = sync._canonicalize_projection_text(text)

        self.assertEqual(
            normalized,
            "潤羽露西亞、潤羽露西亞、潤羽露西亞、潤羽露西亞與寶鐘瑪琳",
        )

    def test_poc_projection_without_limit_selects_all_eligible_memories(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_artifacts(root)

            projection = sync.build_projection(root, mode="poc", poc_limit=None)

        self.assertEqual(projection.summary["selected"], 4)
        self.assertEqual(projection.summary["eligible"], 4)
        self.assertEqual(projection.summary["limit"], None)
        self.assertEqual(
            projection.summary["selected_by_type"],
            {"memory": 1, "triple": 1, "entity": 1, "event": 1},
        )

    def test_refresh_checks_projection_before_reset(self) -> None:
        args = argparse.Namespace(
            index_dir="unused",
            projection_mode="publish",
            poc_limit=None,
            skip_validate=True,
            dry_run=False,
        )
        with patch.object(sync, "build_projection_from_args", side_effect=sync.ProjectionBlocked("blocked")), patch.object(
            sync, "command_reset"
        ) as reset:
            with self.assertRaises(sync.ProjectionBlocked):
                sync.command_refresh(args)

        reset.assert_not_called()


if __name__ == "__main__":
    unittest.main()
