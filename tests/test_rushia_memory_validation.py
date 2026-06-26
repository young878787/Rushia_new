import tempfile
import unittest
from pathlib import Path

from rushia_memory.io import write_json
from rushia_memory.validation import validate_translation_memory_outputs


class RushiaMemoryValidationTests(unittest.TestCase):
    def test_validator_accepts_minimal_dry_run_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            translated_dir = root / "data_translated" / "雜談"
            memory_dir = root / "data_memory" / "雜談"
            index_dir = root / "data_memory" / "index"
            reports_dir = root / "reports"
            translated_dir.mkdir(parents=True)
            memory_dir.mkdir(parents=True)
            index_dir.mkdir(parents=True)
            reports_dir.mkdir()

            write_json(reports_dir / "translation_memory_sample_report.json", {
                "schema_version": 1,
                "artifact_type": "translation_memory_sample_report",
                "overall_status": "ready",
            })
            write_json(translated_dir / "sample.bilingual.json", {
                "schema_version": 1,
                "artifact_type": "bilingual_transcript",
                "source_path": "sample.json",
                "input_fingerprint": "sha256:test",
                "prompt_version": "translation-v1",
                "context_pack_version": "wiki-pack-v1",
                "segments": [{
                    "segment_index": 0,
                    "segment_uid": "sample-s0000",
                    "timestamp": {"start": "0", "end": "1"},
                    "ja_text": "るしあ",
                    "ja_raw_text": "るしあ",
                    "translation_status": "skipped",
                }],
            })
            write_json(memory_dir / "sample.stream_summary.json", {
                "schema_version": 1,
                "artifact_type": "stream_summary",
                "source_path": "sample.json",
                "bilingual_path": "sample.bilingual.json",
                "input_fingerprint": "sha256:test",
                "summary_id": "sample-summary",
                "prompt_version": "stream-summary-v1",
            })
            write_json(memory_dir / "sample.memory.json", {
                "schema_version": 1,
                "artifact_type": "stream_memory",
                "source_path": "sample.json",
                "bilingual_path": "sample.bilingual.json",
                "stream_summary_path": "sample.stream_summary.json",
                "input_fingerprint": "sha256:test",
                "prompt_version": "memory-tagger-v1",
                "provenance_refs": [{"source_type": "transcript", "path": "sample.json"}],
                "atomic_notes": [],
                "memory_items": [],
            })
            for artifact_type, filename, key in [
                ("entity_index", "entity_index.json", "entities"),
                ("event_index", "event_index.json", "event_index"),
                ("global_memory_index", "memory_index.json", "memory_index"),
                ("kg_triples_preview", "kg_triples_preview.json", "items"),
                ("merge_decisions", "merge_decisions.json", "decisions"),
                ("conflict_queue", "conflict_queue.json", "items"),
                ("review_queue", "review_queue.json", "items"),
                ("human_review_log", "human_review_log.json", "items"),
                ("wiki_context_pack", "wiki_context_pack.json", "glossary"),
            ]:
                write_json(index_dir / filename, {"schema_version": 1, "artifact_type": artifact_type, key: []})
            write_json(reports_dir / "review_highlights.json", {
                "schema_version": 1,
                "artifact_type": "review_highlights",
                "items": [],
            })

            result = validate_translation_memory_outputs(
                report_path=reports_dir / "translation_memory_sample_report.json",
                translated_dir=translated_dir,
                memory_dir=memory_dir,
                index_dir=index_dir,
                review_highlights_path=reports_dir / "review_highlights.json",
            )

        self.assertEqual(result, {"ok": True, "issue_count": 0, "issues": []})

    def test_validator_rejects_memory_without_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            memory_dir = root / "memory"
            memory_dir.mkdir()
            write_json(memory_dir / "bad.memory.json", {
                "schema_version": 1,
                "artifact_type": "stream_memory",
                "source_path": "sample.json",
                "bilingual_path": "sample.bilingual.json",
                "stream_summary_path": "sample.stream_summary.json",
                "input_fingerprint": "sha256:test",
                "prompt_version": "memory-tagger-v1",
                "provenance_refs": [{"source_type": "transcript"}],
                "atomic_notes": [{"note_id": "n1", "support_level": "explicit"}],
                "memory_items": [],
            })

            result = validate_translation_memory_outputs(
                report_path=root / "missing-report.json",
                translated_dir=root / "translated",
                memory_dir=memory_dir,
                index_dir=root / "index",
                review_highlights_path=root / "missing-highlights.json",
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("missing evidence_refs" in issue["message"] for issue in result["issues"]))


if __name__ == "__main__":
    unittest.main()
