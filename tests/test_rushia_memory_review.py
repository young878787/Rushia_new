import json
import tempfile
import unittest
from pathlib import Path

from rushia_memory.cli import main
from rushia_memory.io import write_json
from rushia_memory.review import build_review_dashboard, write_review_dashboard_markdown


def _artifact(artifact_type, items, *, key="items"):
    return {
        "schema_version": 1,
        "artifact_type": artifact_type,
        "generated_at": "2026-07-11T00:00:00+08:00",
        key: items,
    }


class RushiaMemoryReviewDashboardTests(unittest.TestCase):
    def _inputs(self):
        memory = {
            "canonical_memory_id": "memory-1",
            "title": "關係記憶",
            "summary_zh_tw": "一段繁體中文摘要。",
            "category": "relationship",
            "support_levels": ["explicit"],
            "stability_levels": ["stable"],
            "confidence_score": 0.9,
            "source_count": 1,
            "source_paths": ["data_cleaned/sample.json"],
            "atomic_note_ids": ["note-1"],
            "related_event_ids": [],
            "needs_review": True,
            "graph_ready": False,
            "graph_publishable": False,
            "graph_publish_gate": "blocked_not_graph_ready",
            "graph_publish_reasons": ["not_graph_ready", "needs_review"],
            "persona_ready": False,
            "persona_gate": "blocked_needs_review",
            "persona_ready_reasons": ["needs_review"],
        }
        conflict = {
            "conflict_id": "conflict-1",
            "subject": "rushia",
            "predicate": "preference",
            "candidates": ["A", "B"],
            "preserved_claims": [{"claim": "A", "note_id": "note-1"}],
            "evidence_note_ids": ["note-1"],
        }
        reviews = [
            {
                "review_id": "review-memory",
                "review_type": "persona_sensitive_memory",
                "target_type": "memory",
                "target_id": "memory-1",
                "priority": "high",
                "reason": "needs review",
                "review_flags": ["relationship"],
                "suggested_actions": ["reject_persona"],
            },
            {
                "review_id": "review-conflict",
                "review_type": "preference_conflict",
                "target_type": "conflict",
                "target_id": "conflict-1",
                "priority": "high",
                "reason": "conflicting claims",
                "review_flags": ["conflicting_claims"],
                "suggested_actions": ["approve_candidate"],
            },
        ]
        return {
            "review_queue": _artifact("review_queue", reviews),
            "conflict_queue": _artifact("conflict_queue", [conflict]),
            "human_review_log": _artifact("human_review_log", []),
            "memory_index": _artifact("global_memory_index", [memory], key="memory_index"),
            "graph_memory_publishable": _artifact("graph_memory_publishable", []),
            "persona_memory_candidates": _artifact("persona_memory_candidates", [memory]),
            "persona_memory_publishable": _artifact("persona_memory_publishable", []),
        }

    def test_builder_joins_all_target_types_and_gates(self):
        dashboard = build_review_dashboard(**self._inputs())

        self.assertEqual(dashboard["summary"]["total"], 2)
        self.assertEqual(dashboard["summary"]["pending"], 2)
        self.assertEqual(dashboard["summary"]["by_target_type"], {"conflict": 1, "memory": 1})
        items = {item["review_id"]: item for item in dashboard["items"]}
        self.assertEqual(items["review-memory"]["target"]["title"], "關係記憶")
        self.assertTrue(items["review-memory"]["gates"]["persona_candidate"])
        self.assertEqual(items["review-conflict"]["target"]["candidates"], ["A", "B"])
        self.assertTrue(items["review-memory"]["target_fingerprint"].startswith("sha256:"))

    def test_missing_target_is_orphaned_and_sorted_first(self):
        inputs = self._inputs()
        inputs["review_queue"]["items"].append(
            {
                "review_id": "review-orphan",
                "review_type": "granularity_conflict",
                "target_type": "memory",
                "target_id": "missing",
                "priority": "medium",
                "suggested_actions": [],
            }
        )

        dashboard = build_review_dashboard(**inputs)

        self.assertEqual(dashboard["items"][0]["review_id"], "review-orphan")
        self.assertEqual(dashboard["items"][0]["status"], "orphaned")
        self.assertEqual(dashboard["summary"]["orphaned"], 1)

    def test_changed_target_marks_existing_decision_stale(self):
        inputs = self._inputs()
        first = build_review_dashboard(**inputs)
        fingerprint = next(item for item in first["items"] if item["review_id"] == "review-memory")["target_fingerprint"]
        inputs["human_review_log"]["items"] = [
            {"review_id": "review-memory", "action": "reject_persona", "target_fingerprint": fingerprint}
        ]
        inputs["memory_index"]["memory_index"][0]["summary_zh_tw"] = "內容已改變。"

        dashboard = build_review_dashboard(**inputs)
        item = next(item for item in dashboard["items"] if item["review_id"] == "review-memory")

        self.assertEqual(item["status"], "stale")
        self.assertIn("target_fingerprint_mismatch", item["warnings"])

    def test_markdown_uses_dashboard_as_only_input_and_filters_cards(self):
        dashboard = build_review_dashboard(**self._inputs())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dashboard.md"
            write_review_dashboard_markdown(path, dashboard, target_type="conflict")
            rendered = path.read_text(encoding="utf-8")

        self.assertIn("Review Items (1)", rendered)
        self.assertIn("review-conflict", rendered)
        self.assertNotIn("[HIGH][PENDING] review-memory", rendered)
        self.assertIn("total: 2", rendered)

    def test_review_export_and_status_cli(self):
        inputs = self._inputs()
        with tempfile.TemporaryDirectory() as tmp:
            index_dir = Path(tmp) / "index"
            output_dir = Path(tmp) / "output"
            index_dir.mkdir()
            filenames = {
                "review_queue": "review_queue.json",
                "conflict_queue": "conflict_queue.json",
                "human_review_log": "human_review_log.json",
                "memory_index": "memory_index.json",
                "graph_memory_publishable": "graph_memory_publishable.json",
                "persona_memory_candidates": "persona_memory_candidates.json",
                "persona_memory_publishable": "persona_memory_publishable.json",
            }
            for key, filename in filenames.items():
                write_json(index_dir / filename, inputs[key])

            self.assertEqual(main(["review", "status", "--index-dir", str(index_dir)]), 0)
            self.assertEqual(
                main(["review", "export", "--index-dir", str(index_dir), "--output-dir", str(output_dir)]),
                0,
            )
            dashboard = json.loads((output_dir / "review_queue_dashboard.json").read_text(encoding="utf-8"))
            template = json.loads((output_dir / "review_decisions.template.json").read_text(encoding="utf-8"))

        self.assertEqual(dashboard["summary"]["total"], 2)
        self.assertEqual(len(template["items"]), 2)


if __name__ == "__main__":
    unittest.main()
