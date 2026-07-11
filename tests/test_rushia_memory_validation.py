import tempfile
import unittest
from pathlib import Path

from rushia_memory.io import write_json
from rushia_memory.memory_tagger.artifacts import build_stream_memory_artifact, build_stream_summary_artifact
from rushia_memory.validation import validate_translation_memory_outputs


class RushiaMemoryValidationTests(unittest.TestCase):
    def test_stream_summary_artifact_defaults_review_status_pending(self) -> None:
        artifact = build_stream_summary_artifact(
            {
                "source_path": "data_cleaned/雜談/sample.json",
                "input_fingerprint": "sha256:test",
                "segments": [],
                "provider": "dry_run",
                "model": "test-model",
                "reasoning_mode": "disabled",
            },
            output_path="data_translated/雜談/sample.bilingual.json",
            dry_run=True,
            summary_payload={"title": "sample"},
        )

        self.assertEqual(artifact["review_status"], "pending")
        self.assertEqual(artifact["selected_segment_count"], 0)
        self.assertEqual(artifact["translated_ok_segment_count"], 0)
        self.assertEqual(artifact["translated_segment_count"], 0)

    def test_stream_summary_artifact_exposes_selected_and_ok_segment_counts(self) -> None:
        artifact = build_stream_summary_artifact(
            {
                "source_path": "data_cleaned/雜談/sample.json",
                "input_fingerprint": "sha256:test",
                "provider": "opencode",
                "model": "test-model",
                "reasoning_mode": "disabled",
                "segments": [
                    {"translation_status": "ok"},
                    {"translation_status": "needs_review"},
                    {"translation_status": "ok"},
                ],
            },
            output_path="data_translated/雜談/sample.bilingual.json",
            summary_payload={"title": "sample"},
        )

        self.assertEqual(artifact["selected_segment_count"], 3)
        self.assertEqual(artifact["translated_ok_segment_count"], 2)
        self.assertEqual(artifact["translated_segment_count"], 2)

    def test_stream_memory_artifact_records_content_and_persona_review_scope(self) -> None:
        artifact = build_stream_memory_artifact(
            {
                "source_path": "data_cleaned/雜談/sample.json",
                "bilingual_path": "data_translated/雜談/sample.bilingual.json",
                "input_fingerprint": "sha256:test",
                "provider": "opencode",
                "model": "test-model",
                "reasoning_mode": "disabled",
            },
            "data_memory/雜談/sample.stream_summary.json",
            memory_payload={
                "atomic_notes": [],
                "event_items": [],
                "memory_items": [
                    {
                        "memory_id": "m1",
                        "title": "健康記憶",
                        "needs_review": True,
                        "support_level": "explicit",
                        "review_flags": ["health"],
                    }
                ],
            },
        )

        self.assertTrue(artifact["needs_review"])
        self.assertEqual(artifact["review_scope"], ["persona"])
        self.assertEqual(artifact["review_flags"], ["health"])
        self.assertEqual(artifact["content_review_reasons"], [])
        self.assertEqual(artifact["persona_review_reasons"], ["health"])

    def test_stream_memory_artifact_infers_persona_review_scope_without_item_flags(self) -> None:
        artifact = build_stream_memory_artifact(
            {
                "source_path": "data_cleaned/雜談/sample.json",
                "input_fingerprint": "sha256:test",
                "context_pack_version": "wiki-pack-v1",
            },
            "data_memory/雜談/sample.stream_summary.json",
            memory_payload={
                "atomic_notes": [],
                "event_items": [],
                "memory_items": [
                    {
                        "memory_id": "m1",
                        "category": "relationship",
                        "title": "對粉絲的強烈獨佔慾",
                        "summary_zh_tw": "潤羽露西亞表達對粉絲的強烈獨佔慾。",
                        "needs_review": True,
                        "support_level": "explicit",
                    }
                ],
            },
        )

        self.assertEqual(artifact["review_scope"], ["persona"])
        self.assertIn("relationship", artifact["review_flags"])
        self.assertIn("possessiveness", artifact["persona_review_reasons"])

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

            write_json(
                reports_dir / "translation_memory_sample_report.json",
                {
                    "schema_version": 1,
                    "artifact_type": "translation_memory_sample_report",
                    "overall_status": "dry_run_ready",
                    "dry_run": True,
                    "preflight_ready": True,
                    "ready_for_downstream": False,
                    "retry_recommended": False,
                    "retry_candidates_path": str(reports_dir / "retry_candidates.json"),
                },
            )
            write_json(
                reports_dir / "retry_candidates.json",
                {
                    "schema_version": 1,
                    "artifact_type": "translation_memory_retry_candidates",
                    "retry_candidate_count": 0,
                    "items": [],
                },
            )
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
            write_json(
                reports_dir / "review_highlights.json",
                {
                    "schema_version": 1,
                    "artifact_type": "review_highlights",
                    "items": [],
                },
            )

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
            write_json(
                memory_dir / "bad.memory.json",
                {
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
                },
            )

            result = validate_translation_memory_outputs(
                report_path=root / "missing-report.json",
                translated_dir=root / "translated",
                memory_dir=memory_dir,
                index_dir=root / "index",
                review_highlights_path=root / "missing-highlights.json",
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("missing evidence_refs" in issue["message"] for issue in result["issues"]))

    def test_validator_rejects_atomic_note_missing_kg_required_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                memory_overrides={
                    "atomic_notes": [
                        {
                            "note_id": "n1",
                            "subject": "uruha_rushia",
                            "predicate": "role",
                            "claim_zh_tw": "潤羽露西亞自稱是死靈法師。",
                            "support_level": "explicit",
                            "evidence_refs": [{"segment_index": 0}],
                        }
                    ],
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any(issue["message"] == "missing object" for issue in result["issues"]))

    def test_validator_rejects_summary_without_review_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                summary_overrides={"review_status": None},
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any(issue["message"] == "missing review_status" for issue in result["issues"]))

    def test_validator_rejects_summary_with_misaligned_segment_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                summary_overrides={
                    "translated_segment_count": 3,
                    "translated_ok_segment_count": 2,
                    "selected_segment_count": 2,
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                issue["message"] == "translated_ok_segment_count must match translated_segment_count"
                for issue in result["issues"]
            )
        )
        self.assertTrue(
            any(
                issue["message"] == "selected_segment_count cannot be smaller than translated_segment_count"
                for issue in result["issues"]
            )
        )

    def test_validator_rejects_event_candidate_ids_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                summary_overrides={"event_candidate_ids": ["summary-e0001"]},
                memory_overrides={"event_items": [{"event_id": "memory-e0001", "title": "事件"}]},
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("event_candidate_ids mismatch" in issue["message"] for issue in result["issues"]))

    def test_validator_rejects_generated_non_canonical_name_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                summary_overrides={
                    "summary_zh_tw": "露西婭今天心情很好。",
                    "display_name_zh": "潤羽露西亞",
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("non-canonical primary entity name" in issue["message"] for issue in result["issues"]))

    def test_validator_rejects_memory_tagger_failed_stage_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                memory_overrides={"stage_errors": ["memory_tagger_failed: JSONDecodeError: broken payload"]},
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("memory_tagger_failed" in issue["message"] for issue in result["issues"]))

    def test_validator_rejects_entity_index_entries_without_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                entity_index_entities=[
                    {
                        "entity_id": "uruha_rushia",
                        "source_paths": ["sample.json"],
                        "atomic_note_ids": [],
                        "event_ids": [],
                        "memory_ids": [],
                    }
                ],
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any("entity has no linked note/event/memory ids" in issue["message"] for issue in result["issues"])
        )

    def test_validator_rejects_kg_preview_without_skipped_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                kg_triples_preview={
                    "schema_version": 1,
                    "artifact_type": "kg_triples_preview",
                    "items": [],
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any(issue["message"] == "missing skipped_atomic_notes" for issue in result["issues"]))

    def test_validator_rejects_inconsistent_object_entity_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                kg_triples_preview={
                    "schema_version": 1,
                    "artifact_type": "kg_triples_preview",
                    "items": [
                        {
                            "object": "寶鐘瑪琳",
                            "object_text": "寶鐘瑪琳",
                            "object_kind": "text",
                            "object_entity_id": "houshou_marine",
                        }
                    ],
                    "skipped_atomic_notes": {
                        "count": 0,
                        "reason_counts": {},
                        "missing_field_counts": {},
                        "items": [],
                    },
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(issue["message"] == "object_entity_id requires object_kind=entity" for issue in result["issues"])
        )

    def test_validator_rejects_graph_publishable_item_count_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                index_overrides={
                    "graph_memory_publishable": {
                        "schema_version": 1,
                        "artifact_type": "graph_memory_publishable",
                        "source_artifact_type": "global_memory_index",
                        "item_count": 1,
                        "items": [],
                    }
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any(issue["message"] == "item_count mismatch" for issue in result["issues"]))

    def test_validator_rejects_single_source_event_scoped_graph_publishable_item(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                index_overrides={
                    "graph_memory_publishable": {
                        "schema_version": 1,
                        "artifact_type": "graph_memory_publishable",
                        "source_artifact_type": "global_memory_index",
                        "item_count": 1,
                        "items": [
                            {
                                "canonical_memory_id": "memory-event",
                                "graph_ready": True,
                                "graph_publishable": True,
                                "needs_review": False,
                                "source_count": 1,
                                "stability_levels": ["event_scoped"],
                                "related_event_ids": ["event-1"],
                            }
                        ],
                    }
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                issue["message"] == "graph publishable item cannot be single-source event-scoped"
                for issue in result["issues"]
            )
        )

    def test_validator_rejects_graph_publishable_items_with_batch_quality_blockers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                index_overrides={
                    "graph_memory_publishable": {
                        "schema_version": 1,
                        "artifact_type": "graph_memory_publishable",
                        "source_artifact_type": "global_memory_index",
                        "item_count": 1,
                        "graph_quality_blockers": ["high_related_to_ratio"],
                        "items": [
                            {
                                "canonical_memory_id": "memory-ready",
                                "graph_ready": True,
                                "graph_publishable": True,
                                "needs_review": False,
                                "source_count": 2,
                                "stability_levels": ["stable"],
                                "related_event_ids": [],
                            }
                        ],
                    }
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                issue["message"] == "graph publishable view cannot contain items while graph quality blockers exist"
                for issue in result["issues"]
            )
        )

    def test_validator_rejects_graph_publishable_items_when_kg_triples_are_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                index_overrides={
                    "graph_memory_publishable": {
                        "schema_version": 1,
                        "artifact_type": "graph_memory_publishable",
                        "source_artifact_type": "global_memory_index",
                        "item_count": 1,
                        "items": [
                            {
                                "canonical_memory_id": "memory-ready",
                                "graph_ready": True,
                                "graph_publishable": True,
                                "needs_review": False,
                                "source_count": 2,
                                "stability_levels": ["stable"],
                                "related_event_ids": [],
                            }
                        ],
                    }
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                issue["message"] == "graph publishable view cannot contain items while kg triples are empty"
                for issue in result["issues"]
            )
        )

    def test_validator_rejects_memory_view_item_missing_from_memory_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                index_overrides={
                    "graph_memory_publishable": {
                        "schema_version": 1,
                        "artifact_type": "graph_memory_publishable",
                        "source_artifact_type": "global_memory_index",
                        "item_count": 1,
                        "items": [
                            {
                                "canonical_memory_id": "memory-missing",
                                "graph_ready": True,
                                "graph_publishable": True,
                                "needs_review": False,
                                "source_count": 2,
                                "stability_levels": ["stable"],
                                "related_event_ids": [],
                            }
                        ],
                    }
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(issue["message"] == "memory view item must exist in memory_index" for issue in result["issues"])
        )

    def test_validator_rejects_graph_publishable_item_that_disagrees_with_memory_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                index_overrides={
                    "global_memory_index": {
                        "schema_version": 1,
                        "artifact_type": "global_memory_index",
                        "memory_index": [
                            {
                                "canonical_memory_id": "memory-ready",
                                "graph_publishable": False,
                                "persona_ready": False,
                            }
                        ],
                    },
                    "graph_memory_publishable": {
                        "schema_version": 1,
                        "artifact_type": "graph_memory_publishable",
                        "source_artifact_type": "global_memory_index",
                        "item_count": 1,
                        "items": [
                            {
                                "canonical_memory_id": "memory-ready",
                                "graph_ready": True,
                                "graph_publishable": True,
                                "needs_review": False,
                                "source_count": 2,
                                "stability_levels": ["stable"],
                                "related_event_ids": [],
                            }
                        ],
                    },
                    "kg_triples_preview": {
                        "schema_version": 1,
                        "artifact_type": "kg_triples_preview",
                        "items": [
                            {
                                "object_kind": "entity",
                                "object_text": "赤井心",
                                "object_entity_id": "akai_haato",
                            }
                        ],
                        "skipped_atomic_notes": {
                            "count": 0,
                            "reason_counts": {},
                            "missing_field_counts": {},
                            "items": [],
                        },
                    },
                    "entity_index": {
                        "schema_version": 1,
                        "artifact_type": "entity_index",
                        "entities": [
                            {
                                "entity_id": "akai_haato",
                                "source_paths": ["data_cleaned/雜談/source-a.json"],
                                "atomic_note_ids": ["n1"],
                            }
                        ],
                    },
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                issue["message"] == "graph publishable item must match memory_index graph_publishable=true"
                for issue in result["issues"]
            )
        )

    def test_validator_rejects_translation_coverage_summary_without_graph_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                index_overrides={
                    "graph_memory_publishable": {
                        "schema_version": 1,
                        "artifact_type": "graph_memory_publishable",
                        "source_artifact_type": "global_memory_index",
                        "item_count": 0,
                        "graph_quality_blockers": [],
                        "translation_coverage_summary": {
                            "non_ok_segment_count": 1,
                            "memory_coverage_loss_reasons": {"needs_review": 1},
                            "source_files_with_translation_gaps": ["data_cleaned/雜談/source-a.json"],
                        },
                        "items": [],
                    }
                },
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                issue["message"] == "translation coverage loss must be a graph quality blocker"
                for issue in result["issues"]
            )
        )

    def test_validator_rejects_report_without_readiness_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                report_overrides={"ready_for_downstream": None},
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any(issue["message"] == "missing ready_for_downstream" for issue in result["issues"]))

    def test_validator_rejects_retry_recommended_without_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                report_overrides={
                    "overall_status": "partial",
                    "ready_for_downstream": False,
                    "retry_recommended": True,
                    "retry_candidates_path": str(root / "reports" / "retry_candidates.json"),
                },
                retry_candidates_items=[],
            )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any("retry_recommended report requires retry candidates" in issue["message"] for issue in result["issues"])
        )

    def test_validator_rejects_incomplete_retry_candidate_items(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self._run_minimal_validation(
                root,
                report_overrides={
                    "overall_status": "partial",
                    "dry_run": False,
                    "preflight_ready": False,
                    "ready_for_downstream": False,
                    "retry_recommended": True,
                    "retry_candidates_path": str(root / "reports" / "retry_candidates.json"),
                },
                retry_candidates_items=[{"source_path": "sample.json"}],
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("missing failed_stages" in issue["message"] for issue in result["issues"]))

    def _run_minimal_validation(
        self,
        root: Path,
        *,
        report_overrides: dict | None = None,
        retry_candidates_items: list[dict] | None = None,
        summary_overrides: dict | None = None,
        memory_overrides: dict | None = None,
        entity_index_entities: list[dict] | None = None,
        kg_triples_preview: dict | None = None,
        index_overrides: dict[str, dict] | None = None,
    ) -> dict:
        translated_dir = root / "data_translated" / "雜談"
        memory_dir = root / "data_memory" / "雜談"
        index_dir = root / "data_memory" / "index"
        reports_dir = root / "reports"
        translated_dir.mkdir(parents=True)
        memory_dir.mkdir(parents=True)
        index_dir.mkdir(parents=True)
        reports_dir.mkdir()

        report_payload = {
            "schema_version": 1,
            "artifact_type": "translation_memory_sample_report",
            "overall_status": "dry_run_ready",
            "dry_run": True,
            "preflight_ready": True,
            "ready_for_downstream": False,
            "retry_recommended": False,
            "retry_candidates_path": str(reports_dir / "retry_candidates.json"),
        }
        if report_overrides:
            report_payload.update(report_overrides)
            for key, value in report_overrides.items():
                if value is None and key in report_payload:
                    report_payload.pop(key)
        write_json(reports_dir / "translation_memory_sample_report.json", report_payload)
        write_json(
            reports_dir / "retry_candidates.json",
            {
                "schema_version": 1,
                "artifact_type": "translation_memory_retry_candidates",
                "retry_candidate_count": len(retry_candidates_items or []),
                "items": retry_candidates_items or [],
            },
        )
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

        summary_payload = {
            "schema_version": 1,
            "artifact_type": "stream_summary",
            "source_path": "sample.json",
            "bilingual_path": "sample.bilingual.json",
            "input_fingerprint": "sha256:test",
            "summary_id": "sample-summary",
            "prompt_version": "stream-summary-v1",
            "review_status": "pending",
            "display_name_zh": "潤羽露西亞",
            "event_candidate_ids": [],
            "summary_zh_tw": "潤羽露西亞今天開台。",
            "title": "sample",
        }
        if summary_overrides:
            summary_payload.update(summary_overrides)
            if summary_overrides.get("review_status") is None and "review_status" in summary_payload:
                summary_payload.pop("review_status")
        write_json(memory_dir / "sample.stream_summary.json", summary_payload)

        memory_payload = {
            "schema_version": 1,
            "artifact_type": "stream_memory",
            "source_path": "sample.json",
            "bilingual_path": "sample.bilingual.json",
            "stream_summary_path": "sample.stream_summary.json",
            "input_fingerprint": "sha256:test",
            "prompt_version": "memory-tagger-v1",
            "provenance_refs": [{"source_type": "transcript", "path": "sample.json"}],
            "display_name_zh": "潤羽露西亞",
            "atomic_notes": [],
            "event_items": [],
            "memory_items": [],
        }
        if memory_overrides:
            memory_payload.update(memory_overrides)
        write_json(memory_dir / "sample.memory.json", memory_payload)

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
            if artifact_type in {"graph_memory_publishable", "persona_memory_candidates", "persona_memory_publishable"}:
                payload["source_artifact_type"] = "global_memory_index"
                payload["item_count"] = 0
            if artifact_type == "entity_index" and entity_index_entities is not None:
                payload[key] = entity_index_entities
            if artifact_type == "kg_triples_preview":
                payload["skipped_atomic_notes"] = {
                    "count": 0,
                    "reason_counts": {},
                    "missing_field_counts": {},
                    "items": [],
                }
                if kg_triples_preview is not None:
                    payload = kg_triples_preview
            if index_overrides and artifact_type in index_overrides:
                payload = index_overrides[artifact_type]
            write_json(index_dir / filename, payload)

        write_json(
            reports_dir / "review_highlights.json",
            {
                "schema_version": 1,
                "artifact_type": "review_highlights",
                "items": [],
            },
        )

        return validate_translation_memory_outputs(
            report_path=reports_dir / "translation_memory_sample_report.json",
            translated_dir=translated_dir,
            memory_dir=memory_dir,
            index_dir=index_dir,
            review_highlights_path=reports_dir / "review_highlights.json",
        )


if __name__ == "__main__":
    unittest.main()
