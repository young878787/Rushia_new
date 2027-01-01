from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rushia_memory.indexing import refresh_memory_index_v2
from rushia_memory.io import now_taipei_iso, read_json, write_json
from rushia_memory.validation import validate_translation_memory_outputs


class RushiaMemoryValidationTests(unittest.TestCase):
    def _build_valid_workspace(self, root: Path) -> dict[str, Path]:
        translated = root / "data" / "translated" / "雜談" / "sample.bilingual.json"
        memory = root / "data" / "memory" / "雜談" / "sample.memory.json"
        index_dir = root / "data" / "memory" / "index"
        report = root / "logs" / "translation_memory" / "pipeline_report.json"
        write_json(
            translated,
            {
                "schema_version": 1,
                "artifact_type": "bilingual_transcript",
                "source_path": "data/cleaned/雜談/sample.json",
                "input_fingerprint": "sha256:test",
                "prompt_version": "translation-v3",
                "context_pack_version": "wiki-pack-v1",
                "segments": [{"segment_index": 0, "segment_uid": "s0", "timestamp": {"start": 0, "end": 1}, "ja_text": "るしあです", "ja_raw_text": "るしあです", "zh_tw_text": "露西亞來了", "translation_status": "ok"}],
            },
        )
        write_json(
            memory,
            {
                "schema_version": 2,
                "artifact_type": "stream_memory",
                "generated_at": now_taipei_iso(),
                "source_path": "data/cleaned/雜談/sample.json",
                "bilingual_path": "data/translated/雜談/sample.bilingual.json",
                "input_fingerprint": "sha256:test",
                "stream_summary_zh_tw": "直播自我介紹。",
                "counts": {"eligible_segment_count": 1, "selected_segment_count": 1, "unprocessed_segment_count": 0, "item_count": 1, "l0_count": 0, "l1_count": 1, "l2_count": 0, "l3_count": 0, "confirmed_memory_count": 0},
                "items": [{"memory_id": "mem-sample", "summary_zh_tw": "主播在本次直播自我介紹。", "content_type": "interaction_episode", "memory_level": "L1", "subject_role": "primary", "subject_id": "uruha_rushia", "speech_mode": "direct_statement", "temporal_scope": "this_stream", "evidence_refs": [{"segment_index": 0, "field": "text"}], "needs_review": False}],
            },
        )
        artifacts = refresh_memory_index_v2(memory_dir=root / "data" / "memory", index_dir=index_dir, repo_root=root)
        write_json(
            report,
            {
                "schema_version": 2,
                "artifact_type": "translation_memory_pipeline_report",
                "generated_at": now_taipei_iso(),
                "status": "completed",
                "counts": {"input_file_count": 1, "processed_file_count": 1, "failed_file_count": 0, "eligible_segment_count": 1, "selected_segment_count": 1, "translated_ok_segment_count": 1, "memory_source_item_count": 1, "l0_count": 0, "l1_count": 1, "l2_count": 0, "l3_count": 0, "confirmed_memory_count": 0, "retrieval_memory_count": 1, "classification_issue_count": 0, "unexplained_loss_count": 0},
                "artifacts": artifacts["written_paths"],
            },
        )
        return {"translated": translated.parent.parent, "memory": memory.parent.parent, "index": index_dir, "report": report}

    def test_validator_accepts_complete_v2_lineage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = self._build_valid_workspace(Path(tmp))
            result = validate_translation_memory_outputs(report_path=paths["report"], translated_dir=paths["translated"], memory_dir=paths["memory"], index_dir=paths["index"])
            self.assertEqual(result, {"ok": True, "issue_count": 0, "issues": []})

    def test_validator_rejects_forbidden_model_index_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = self._build_valid_workspace(Path(tmp))
            index_path = paths["index"] / "memory_index.json"
            index = read_json(index_path)
            index["items"][0]["confidence_score"] = 0.99
            write_json(index_path, index)
            result = validate_translation_memory_outputs(report_path=paths["report"], translated_dir=paths["translated"], memory_dir=paths["memory"], index_dir=paths["index"])
            self.assertFalse(result["ok"])
            self.assertTrue(any("forbidden fields" in issue["message"] for issue in result["issues"]))


if __name__ == "__main__":
    unittest.main()
