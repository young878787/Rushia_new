import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from rushia_memory.cli import main, run_translation_memory_sample
from rushia_memory.io import write_json
from rushia_memory.translation.opencode import TranslationMemoryClient


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class RushiaMemoryCliTests(unittest.TestCase):
    def test_run_subcommand_defaults_reports_to_log_run_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_root = root / "data_cleaned" / "雜談"
            input_root.mkdir(parents=True)
            write_json(
                input_root / "sample.json",
                {
                    "segments": [
                        {
                            "timestamp": {"start": "00:00:01.000", "end": "00:00:02.000"},
                            "text": "るしあです。",
                            "raw_text": "るしあです。",
                            "cleaning": {
                                "status": "normalized",
                                "translation_priority": "normal",
                                "skip_for_downstream": False,
                            },
                        }
                    ]
                },
            )

            log_root = root / "logs" / "translation_memory"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "run",
                        "--input-dir",
                        str(root / "data_cleaned"),
                        "--translated-dir",
                        str(root / "data_translated"),
                        "--memory-dir",
                        str(root / "data_memory"),
                        "--index-dir",
                        str(root / "data_memory" / "index"),
                        "--log-root",
                        str(log_root),
                        "--run-id",
                        "test-run",
                        "--category",
                        "雜談",
                        "--dry-run",
                        "--no-progress",
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertIn("log_dir=", stdout.getvalue())
            run_dir = log_root / "test-run"
            self.assertTrue((run_dir / "translation_memory_sample_report.json").exists())
            self.assertTrue((run_dir / "input_manifest.json").exists())
            self.assertTrue((run_dir / "review_highlights.json").exists())
            self.assertTrue((run_dir / "review_highlights.md").exists())
            self.assertTrue((run_dir / "pipeline_log.jsonl").exists())
            self.assertTrue((run_dir / "retry_candidates.json").exists())
            report = json.loads((run_dir / "translation_memory_sample_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["overall_status"], "dry_run_ready")
            self.assertTrue(report["preflight_ready"])
            self.assertFalse(report["ready_for_downstream"])
            self.assertFalse(report["retry_recommended"])
            self.assertEqual(report["index_summary"]["graph_publishable_count"], 0)
            self.assertEqual(report["index_summary"]["persona_candidate_count"], 0)
            self.assertEqual(report["index_summary"]["persona_publishable_count"], 0)
            self.assertEqual(report["index_summary"]["translation_status_counts"], {"skipped": 1})
            self.assertEqual(report["index_summary"]["non_ok_segment_count"], 1)
            self.assertEqual(report["index_summary"]["memory_coverage_loss_reasons"], {"skipped": 1})
            self.assertEqual(report["index_summary"]["related_to_ratio"], 0.0)
            self.assertEqual(report["index_summary"]["object_entity_link_ratio"], 0.0)
            self.assertIn("graph_memory_publishable", report["index_artifact_paths"])
            self.assertIn("persona_memory_candidates", report["index_artifact_paths"])
            self.assertIn("persona_memory_publishable", report["index_artifact_paths"])
            self.assertFalse(report["semantic_readiness"]["graph_rag_ready"])
            self.assertIn("dry_run", report["semantic_readiness"]["graph_rag_blockers"])
            self.assertIn("translation_coverage_loss", report["semantic_readiness"]["graph_rag_blockers"])
            graph_view = json.loads(
                Path(report["index_artifact_paths"]["graph_memory_publishable"]).read_text(encoding="utf-8")
            )
            self.assertEqual(graph_view["graph_quality_blockers"], ["translation_coverage_loss", "empty_kg_triples"])
            self.assertEqual(graph_view["translation_coverage_summary"]["non_ok_segment_count"], 1)

    def test_run_subcommand_executes_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_root = root / "data_cleaned" / "雜談"
            input_root.mkdir(parents=True)
            write_json(
                input_root / "sample.json",
                {
                    "segments": [
                        {
                            "timestamp": {"start": "00:00:01.000", "end": "00:00:02.000"},
                            "text": "るしあです。",
                            "raw_text": "るしあです。",
                            "cleaning": {
                                "status": "normalized",
                                "translation_priority": "normal",
                                "skip_for_downstream": False,
                            },
                        }
                    ]
                },
            )

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "run",
                        "--input-dir",
                        str(root / "data_cleaned"),
                        "--translated-dir",
                        str(root / "data_translated"),
                        "--memory-dir",
                        str(root / "data_memory"),
                        "--index-dir",
                        str(root / "data_memory" / "index"),
                        "--report-path",
                        str(root / "reports" / "translation_memory_sample_report.json"),
                        "--manifest-path",
                        str(root / "reports" / "translation_memory_plan" / "input_manifest.json"),
                        "--review-highlights-json-path",
                        str(root / "reports" / "review_highlights.json"),
                        "--review-highlights-md-path",
                        str(root / "reports" / "review_highlights.md"),
                        "--category",
                        "雜談",
                        "--dry-run",
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertIn("完成 translation memory pipeline", stdout.getvalue())
            index_dir = root / "data_memory" / "index"
            self.assertTrue((index_dir / "memory_index.json").exists())
            self.assertTrue((index_dir / "human_review_log.json").exists())
            self.assertTrue((index_dir / "review_queue_dashboard.json").exists())
            self.assertTrue((index_dir / "review_queue_dashboard.md").exists())
            self.assertTrue((index_dir / "review_decisions.template.json").exists())

    def test_validate_subcommand_reports_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            translated_dir = root / "data_translated" / "雜談"
            memory_dir = root / "data_memory" / "雜談"
            index_dir = root / "data_memory" / "index"
            translated_dir.mkdir(parents=True)
            memory_dir.mkdir(parents=True)
            index_dir.mkdir(parents=True)
            write_json(
                translated_dir / "sample.bilingual.json",
                {
                    "schema_version": 1,
                    "artifact_type": "bilingual_transcript",
                    "source_path": "sample.json",
                    "input_fingerprint": "sha256:test",
                    "prompt_version": "translation-v1",
                    "context_pack_version": "wiki-pack-v1",
                    "segments": [
                        {
                            "segment_index": 0,
                            "segment_uid": "sample-s0000",
                            "timestamp": {"start": "0", "end": "1"},
                            "ja_text": "るしあ",
                            "ja_raw_text": "るしあ",
                            "translation_status": "skipped",
                        }
                    ],
                },
            )
            write_json(
                memory_dir / "sample.stream_summary.json",
                {
                    "schema_version": 1,
                    "artifact_type": "stream_summary",
                    "source_path": "sample.json",
                    "bilingual_path": "sample.bilingual.json",
                    "input_fingerprint": "sha256:test",
                    "summary_id": "sample-summary",
                    "prompt_version": "stream-summary-v1",
                    "review_status": "pending",
                },
            )
            write_json(
                memory_dir / "sample.memory.json",
                {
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
                },
            )
            for artifact_type, filename, key in [
                ("entity_index", "entity_index.json", "entities"),
                ("event_index", "event_index.json", "event_index"),
                ("global_memory_index", "memory_index.json", "memory_index"),
                ("graph_memory_publishable", "graph_memory_publishable.json", "items"),
                ("persona_memory_candidates", "persona_memory_candidates.json", "items"),
                ("persona_memory_publishable", "persona_memory_publishable.json", "items"),
                ("kg_triples_preview", "kg_triples_preview.json", "items"),
                ("merge_decisions", "merge_decisions.json", "decisions"),
                ("conflict_queue", "conflict_queue.json", "items"),
                ("review_queue", "review_queue.json", "items"),
                ("human_review_log", "human_review_log.json", "items"),
                ("wiki_context_pack", "wiki_context_pack.json", "glossary"),
            ]:
                payload = {"schema_version": 1, "artifact_type": artifact_type, key: []}
                if artifact_type in {
                    "graph_memory_publishable",
                    "persona_memory_candidates",
                    "persona_memory_publishable",
                }:
                    payload["source_artifact_type"] = "global_memory_index"
                    payload["item_count"] = 0
                if artifact_type == "kg_triples_preview":
                    payload["skipped_atomic_notes"] = {
                        "count": 0,
                        "reason_counts": {},
                        "missing_field_counts": {},
                        "items": [],
                    }
                write_json(index_dir / filename, payload)

            log_run_dir = root / "logs" / "translation_memory" / "test-run"
            log_run_dir.mkdir(parents=True)
            write_json(
                log_run_dir / "translation_memory_sample_report.json",
                {
                    "schema_version": 1,
                    "artifact_type": "translation_memory_sample_report",
                    "overall_status": "dry_run_ready",
                    "dry_run": True,
                    "preflight_ready": True,
                    "ready_for_downstream": False,
                    "retry_recommended": False,
                    "retry_candidates_path": str(log_run_dir / "retry_candidates.json"),
                },
            )
            write_json(
                log_run_dir / "retry_candidates.json",
                {
                    "schema_version": 1,
                    "artifact_type": "translation_memory_retry_candidates",
                    "retry_candidate_count": 0,
                    "items": [],
                },
            )
            write_json(
                log_run_dir / "review_highlights.json",
                {
                    "schema_version": 1,
                    "artifact_type": "review_highlights",
                    "items": [],
                },
            )

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "validate",
                        "--translated-dir",
                        str(translated_dir),
                        "--memory-dir",
                        str(memory_dir),
                        "--index-dir",
                        str(index_dir),
                        "--log-root",
                        str(root / "logs" / "translation_memory"),
                        "--run-id",
                        "test-run",
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertIn('"ok": true', stdout.getvalue())

    def test_run_subcommand_writes_llm_failure_artifact_for_translation_parse_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_root = root / "data_cleaned" / "雜談"
            input_root.mkdir(parents=True)
            write_json(
                input_root / "sample.json",
                {
                    "segments": [
                        {
                            "segment_index": 0,
                            "segment_uid": "sample-s0000",
                            "timestamp": {"start": "00:00:01.000", "end": "00:00:02.000"},
                            "text": "るしあです。",
                            "raw_text": "るしあです。",
                            "cleaning": {
                                "status": "normalized",
                                "translation_priority": "normal",
                                "skip_for_downstream": False,
                            },
                        }
                    ]
                },
            )
            client = TranslationMemoryClient(
                api_key="test-key",
                url="https://example.test/v1/chat/completions",
                model="deepseek-v4-pro",
                thinking="enabled",
            )
            payload = {
                "id": "resp-empty",
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning_content": '{"zh_tw_text":"放在 reasoning 的內容"',
                        },
                    }
                ],
            }

            stdout = io.StringIO()
            with (
                patch("rushia_memory.cli.create_client_from_env", return_value=client),
                patch("rushia_memory.translation.opencode.requests.post", return_value=_FakeResponse(payload)),
                redirect_stdout(stdout),
            ):
                exit_code = main(
                    [
                        "run",
                        "--input-dir",
                        str(root / "data_cleaned"),
                        "--translated-dir",
                        str(root / "data_translated"),
                        "--memory-dir",
                        str(root / "data_memory"),
                        "--index-dir",
                        str(root / "data_memory" / "index"),
                        "--log-root",
                        str(root / "logs" / "translation_memory"),
                        "--run-id",
                        "failing-run",
                        "--category",
                        "雜談",
                        "--no-progress",
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertIn("status=partial", stdout.getvalue())

            run_dir = root / "logs" / "translation_memory" / "failing-run"
            llm_failure_log_path = run_dir / "llm_response_failures.jsonl"
            self.assertTrue(llm_failure_log_path.exists())

            records = [
                json.loads(line)
                for line in llm_failure_log_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["event"], "llm_response_failure")
            self.assertEqual(records[0]["stage"], "translation")
            self.assertEqual(records[0]["finish_reason"], "length")
            self.assertEqual(records[0]["content_before_parse"], '{"zh_tw_text":"放在 reasoning 的內容"')
            self.assertEqual(records[0]["reasoning_content"], '{"zh_tw_text":"放在 reasoning 的內容"')
            self.assertEqual(records[0]["segment_index"], 0)
            self.assertTrue(records[0]["segment_uid"].endswith("-s0000"))
            self.assertEqual(records[0]["selected_text_source"], "reasoning_content")

            report = json.loads((run_dir / "translation_memory_sample_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["index_summary"]["llm_diagnostic_count"], 1)
            self.assertEqual(report["index_summary"]["translation_status_counts"], {"failed": 1})
            self.assertEqual(report["index_summary"]["non_ok_segment_count"], 1)
            self.assertEqual(report["index_summary"]["memory_coverage_loss_reasons"], {"failed": 1})
            self.assertFalse(report["ready_for_downstream"])
            self.assertTrue(report["retry_recommended"])
            self.assertFalse(report["semantic_readiness"]["graph_rag_ready"])
            self.assertIn("retry_recommended", report["semantic_readiness"]["graph_rag_blockers"])
            self.assertIn("empty_memory_index", report["semantic_readiness"]["graph_rag_blockers"])
            self.assertIn("translation_coverage_loss", report["semantic_readiness"]["graph_rag_blockers"])
            self.assertEqual(report["outputs"][0]["llm_diagnostic_count"], 1)
            self.assertFalse(report["outputs"][0]["ready_for_downstream"])
            self.assertTrue(report["outputs"][0]["retry_recommended"])
            self.assertEqual(report["llm_failure_log_path"], str(llm_failure_log_path))
            retry_candidates = json.loads((run_dir / "retry_candidates.json").read_text(encoding="utf-8"))
            self.assertEqual(retry_candidates["artifact_type"], "translation_memory_retry_candidates")
            self.assertEqual(retry_candidates["retry_candidate_count"], 1)
            self.assertEqual(retry_candidates["items"][0]["failed_stages"], ["translation"])

    def test_run_pipeline_backfills_summary_event_candidate_ids_from_memory_event_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_root = root / "data_cleaned" / "雜談"
            input_root.mkdir(parents=True)
            write_json(
                input_root / "sample.json",
                {
                    "segments": [
                        {
                            "timestamp": {"start": "00:00:01.000", "end": "00:00:02.000"},
                            "text": "るしあです。",
                            "raw_text": "るしあです。",
                            "cleaning": {
                                "status": "normalized",
                                "translation_priority": "normal",
                                "skip_for_downstream": False,
                            },
                        }
                    ]
                },
            )

            with (
                patch(
                    "rushia_memory.cli.build_bilingual_artifact",
                    return_value={
                        "schema_version": 1,
                        "artifact_type": "bilingual_transcript",
                        "source_path": "data_cleaned/雜談/sample.json",
                        "input_fingerprint": "sha256:test",
                        "provider": "opencode",
                        "model": "test-model",
                        "reasoning_mode": "disabled",
                        "context_pack_version": "wiki-pack-v1",
                        "segments": [
                            {
                                "segment_index": 0,
                                "segment_uid": "sample-s0000",
                                "timestamp": {"start": "0", "end": "1"},
                                "ja_text": "るしあです。",
                                "ja_raw_text": "るしあです。",
                                "zh_tw_text": "潤羽露西亞來了。",
                                "translation_status": "ok",
                            }
                        ],
                    },
                ),
                patch("rushia_memory.cli.create_client_from_env", return_value=object()),
                patch(
                    "rushia_memory.cli.summarize_stream",
                    return_value={
                        "title": "sample",
                        "summary_zh_tw": "潤羽露西亞今天開台。",
                        "key_topics": ["自我介紹"],
                        "event_candidates": [{"title": "summary candidate", "summary_zh_tw": "候選事件"}],
                        "needs_review": False,
                    },
                ),
                patch(
                    "rushia_memory.cli.tag_stream_memory",
                    return_value={
                        "atomic_notes": [],
                        "event_items": [{"event_id": "memory-e0001", "title": "正式事件"}],
                        "memory_items": [],
                    },
                ),
            ):
                report = run_translation_memory_sample(
                    input_dir=root / "data_cleaned",
                    translated_dir=root / "data_translated",
                    memory_dir=root / "data_memory",
                    index_dir=root / "data_memory" / "index",
                    log_root=root / "logs" / "translation_memory",
                    run_id="event-backfill",
                    category="雜談",
                    show_progress=False,
                )

            summary_path = Path(report["outputs"][0]["stream_summary_path"])
            summary_payload = json.loads(summary_path.read_text(encoding="utf-8"))
            self.assertEqual(summary_payload["event_candidate_ids"], ["memory-e0001"])


if __name__ == "__main__":
    unittest.main()
