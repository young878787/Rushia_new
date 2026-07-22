import unittest
from pathlib import Path

from reports.data_memory_audit.audit_memory_files import (
    audit_index_canonicalization,
    audit_relation_quality,
    check_top_level,
    infer_object_entity_id,
    pair_fingerprint_check,
)


class DataMemoryAuditTests(unittest.TestCase):
    def test_needs_review_with_persona_reason_is_not_stage_error_issue(self) -> None:
        issues = check_top_level(
            {
                "schema_version": 1,
                "artifact_type": "stream_memory",
                "source_path": "",
                "bilingual_path": "",
                "input_fingerprint": "sha256:" + "a" * 64,
                "primary_entity": "uruha_rushia",
                "generated_at": "2026-07-05T00:00:00+08:00",
                "provider": "opencode",
                "model": "test-model",
                "prompt_version": "memory-tagger-v1",
                "context_pack_version": "wiki-pack-v1",
                "needs_review": True,
                "review_status": "pending",
                "review_scope": ["persona"],
                "persona_review_reasons": ["health"],
            },
            Path("sample.memory.json"),
            "stream_memory",
        )

        self.assertFalse(any(issue["type"] == "needs_review_missing_review_reason" for issue in issues))

    def test_needs_review_without_stage_or_reason_is_medium_issue(self) -> None:
        issues = check_top_level(
            {
                "schema_version": 1,
                "artifact_type": "stream_memory",
                "source_path": "",
                "bilingual_path": "",
                "input_fingerprint": "sha256:" + "a" * 64,
                "primary_entity": "uruha_rushia",
                "generated_at": "2026-07-05T00:00:00+08:00",
                "provider": "opencode",
                "model": "test-model",
                "prompt_version": "memory-tagger-v1",
                "context_pack_version": "wiki-pack-v1",
                "needs_review": True,
                "review_status": "pending",
            },
            Path("sample.memory.json"),
            "stream_memory",
        )

        self.assertTrue(any(issue["type"] == "needs_review_missing_review_reason" for issue in issues))

    def test_pair_needs_review_mismatch_is_ok_when_memory_has_review_reason(self) -> None:
        issues = pair_fingerprint_check(
            {
                "json_ok": True,
                "path": "sample.memory.json",
                "input_fingerprint": "sha256:test",
                "needs_review": True,
                "review_scope": ["persona"],
                "persona_review_reasons": ["speculation"],
                "id_sets": {"event_ids": []},
            },
            {
                "json_ok": True,
                "path": "sample.stream_summary.json",
                "input_fingerprint": "sha256:test",
                "needs_review": False,
            },
        )

        self.assertFalse(any(issue["type"] == "pair_needs_review_mismatch" for issue in issues))

    def test_relation_quality_warns_when_related_to_ratio_is_high(self) -> None:
        quality, issues = audit_relation_quality(
            {
                "items": [
                    {
                        "predicate_raw": f"raw-{index}",
                        "relation_type": "related_to" if index < 4 else "mentions",
                    }
                    for index in range(10)
                ],
                "skipped_atomic_notes": {"count": 0, "items": []},
            },
            Path("kg_triples_preview.json"),
        )

        self.assertEqual(quality["kg_triples_count"], 10)
        self.assertEqual(quality["related_to_count"], 4)
        self.assertEqual(quality["related_to_ratio"], 0.4)
        self.assertTrue(any(issue["type"] == "related_to_ratio_warning" for issue in issues))

    def test_relation_quality_flags_high_related_to_ratio_and_many_unknown_predicates(self) -> None:
        quality, issues = audit_relation_quality(
            {
                "items": [
                    {
                        "predicate_raw": f"raw-{index}",
                        "relation_type": "related_to" if index < 11 else "mentions",
                    }
                    for index in range(12)
                ],
                "skipped_atomic_notes": {"count": 0, "items": []},
            },
            Path("kg_triples_preview.json"),
        )

        self.assertEqual(quality["unknown_predicate_count"], 11)
        self.assertTrue(any(issue["type"] == "related_to_ratio_high" for issue in issues))
        self.assertTrue(any(issue["type"] == "unknown_predicate_count_warning" for issue in issues))

    def test_relation_quality_flags_skipped_atomic_notes(self) -> None:
        quality, issues = audit_relation_quality(
            {
                "items": [],
                "skipped_atomic_notes": {
                    "count": 1,
                    "items": [{"note_id": "n1", "reason": "missing_required_kg_field"}],
                },
            },
            Path("kg_triples_preview.json"),
        )

        self.assertEqual(quality["skipped_atomic_notes_count"], 1)
        self.assertTrue(any(issue["type"] == "kg_skipped_atomic_notes_present" for issue in issues))

    def test_relation_quality_flags_missing_object_entity_id(self) -> None:
        quality, issues = audit_relation_quality(
            {
                "items": [
                    {
                        "subject": "uruha_rushia",
                        "predicate_raw": "提到",
                        "relation_type": "mentions",
                        "object": "寶鐘瑪琳因蟲子引發逆流性食道炎",
                    }
                ],
                "skipped_atomic_notes": {"count": 0, "items": []},
            },
            Path("kg_triples_preview.json"),
        )

        self.assertEqual(quality["object_entity_candidate_count"], 1)
        self.assertEqual(quality["missing_object_entity_id_count"], 1)
        self.assertTrue(any(issue["type"] == "kg_object_entity_id_missing" for issue in issues))

    def test_infer_object_entity_id_supports_haachama_alias(self) -> None:
        self.assertEqual(infer_object_entity_id("はあちゃま", subject="uruha_rushia"), "akai_haato")

    def test_index_canonicalization_flags_haz_senpai_drift(self) -> None:
        issues = audit_index_canonicalization(
            {
                "entities": [
                    {
                        "entity_id": "haz_senpai",
                        "display_name_zh": "哈茲學姊",
                        "display_name_ja": "はあちゃま",
                    }
                ]
            },
            Path("entity_index.json"),
        )

        self.assertTrue(any(issue["type"] == "canonical_entity_id_drift" for issue in issues))
        self.assertTrue(any(issue["type"] == "canonical_display_name_drift" for issue in issues))


if __name__ == "__main__":
    unittest.main()
