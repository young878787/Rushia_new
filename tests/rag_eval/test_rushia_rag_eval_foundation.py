from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rushia_rag_eval.path_config import EvaluationPaths, PathSafetyError
from rushia_rag_eval.schemas import (
    SchemaValidationError,
    ensure_no_gold_leakage,
    validate_answer_payload,
    validate_pair_spec,
    validate_question_pair,
    validate_review_decision,
)
from rushia_rag_eval.dataset.source_sampler import create_source_snapshot
from rushia_rag_eval.dataset.workspace_manager import (
    WorkspaceError,
    archive_current,
    create_staging,
    load_current,
    promote_generation,
)


def _manifest(*, text: str = "安全的文字", fingerprint: str = "a" * 64, reverse: bool = False) -> dict:
    files = [
        {
            "source_path": "C:/machine-a/data_cleaned/雜談/one.json",
            "source_relative_path": "雜談/one.json",
            "input_fingerprint": fingerprint,
            "selected_segments": [{"segment_uid": "one-s0000", "text": text}],
        },
        {
            "source_path": "C:/machine-a/data_cleaned/雜談/two.json",
            "source_relative_path": "雜談/two.json",
            "input_fingerprint": "b" * 64,
            "selected_segments": [{"segment_uid": "two-s0000", "text": "第二段"}],
        },
    ]
    if reverse:
        files.reverse()
    return {
        "schema_version": "rushia_memory.input_manifest.v1",
        "generated_at": "2026-07-17T01:00:00+08:00",
        "input_dir": "C:/machine-a/data_cleaned",
        "category": "雜談",
        # The real legacy manifest does not retain both of these limits.
        "limit_segments_per_file": 10,
        "files": files,
    }


def _pair_spec() -> dict:
    return {
        "intent": "詢問偏好",
        "answer_type": "set",
        "slots": [
            {
                "slot_id": "slot-01",
                "required": True,
                "accepted_values": ["沉穩的曲子"],
                "evidence_ids": ["ev-001"],
                "evidence_excerpt": "她說喜歡沉穩的曲子。",
            }
        ],
    }


class SourceSamplerTests(unittest.TestCase):
    def test_real_manifest_sampling_is_read_only_and_preserves_category_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "data_cleaned" / "雜談"
            source.mkdir(parents=True)
            (source / "one.json").write_text(
                json.dumps({"segments": [{"text": "來源片段", "cleaning": {}}]}, ensure_ascii=False),
                encoding="utf-8",
            )
            snapshot = create_source_snapshot(
                root / "data_cleaned", "雜談", limit_files=1,
                limit_segments_per_file=1, limit_segments=1,
            )
            self.assertEqual(
                snapshot["input_manifest"]["files"][0]["source_relative_path"],
                "雜談/one.json",
            )
            self.assertFalse((root / "data_memory").exists())
            self.assertFalse((root / "data_translated").exists())

    def test_snapshot_calls_manifest_once_and_hash_ignores_volatile_fields(self) -> None:
        first = _manifest()
        second = copy.deepcopy(first)
        second["generated_at"] = "2026-07-18T01:00:00+08:00"
        second["input_dir"] = "D:/different-machine/data_cleaned"
        second["files"][0]["source_path"] = "D:/different-machine/data_cleaned/雜談/one.json"

        with mock.patch("rushia_rag_eval.dataset.source_sampler.build_input_manifest", return_value=first) as build:
            snapshot = create_source_snapshot(
                "C:/machine-a/data_cleaned", "雜談", limit_files=10,
                limit_segments_per_file=10, limit_segments=100,
            )
        self.assertEqual(build.call_count, 1)
        self.assertEqual(snapshot["input_manifest"]["files"][0]["source_relative_path"], "雜談/one.json")
        self.assertEqual(snapshot["source_semantic_material"]["limits"], {
            "limit_files": 10,
            "limit_segments_per_file": 10,
            "limit_segments": 100,
        })

        with mock.patch("rushia_rag_eval.dataset.source_sampler.build_input_manifest", return_value=second):
            same = create_source_snapshot(
                "D:/different-machine/data_cleaned", "雜談", limit_files=10,
                limit_segments_per_file=10, limit_segments=100,
            )
        self.assertEqual(snapshot["source_semantic_hash"], same["source_semantic_hash"])

    def test_semantic_hash_changes_for_source_order_limit_and_segment_changes(self) -> None:
        base = _manifest()

        def snapshot_for(manifest: dict, **kwargs: object) -> str:
            limits: dict[str, object] = {
                "limit_files": 10,
                "limit_segments_per_file": 10,
                "limit_segments": 100,
            }
            limits.update(kwargs)
            with mock.patch("rushia_rag_eval.dataset.source_sampler.build_input_manifest", return_value=manifest):
                return create_source_snapshot(
                    "data_cleaned", "雜談", **limits,
                )["source_semantic_hash"]

        baseline = snapshot_for(base)
        self.assertNotEqual(baseline, snapshot_for(_manifest(text="改過的文字")))
        self.assertNotEqual(baseline, snapshot_for(_manifest(fingerprint="c" * 64)))
        self.assertNotEqual(baseline, snapshot_for(_manifest(reverse=True)))
        self.assertNotEqual(baseline, snapshot_for(base, limit_files=9))
        self.assertNotEqual(baseline, snapshot_for(base, limit_segments_per_file=9))
        self.assertNotEqual(baseline, snapshot_for(base, limit_segments=99))


class PathAndWorkspaceTests(unittest.TestCase):
    def test_paths_reject_traversal_and_canonical_write_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            paths = EvaluationPaths.from_roots(
                root / "data_memory" / "evaluation", root / "workspace", root / "reports"
            )
            self.assertEqual(paths.dataset_for("rag-eval-v1"), (root / "data_memory" / "evaluation" / "rag-eval-v1").resolve())
            with self.assertRaises(PathSafetyError):
                paths.dataset_for("../escape")
            with self.assertRaises(PathSafetyError):
                EvaluationPaths.from_roots(root / "data_memory" / "index", root / "workspace")
            with self.assertRaises(PathSafetyError):
                EvaluationPaths.from_roots(root / "data_cleaned", root / "workspace")
            with self.assertRaises(PathSafetyError):
                paths.run_for("rag-eval-v1", "../run")

    def test_workspace_promotion_is_atomic_and_never_overwrites_current(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace" / "rag-eval-v1"
            staging = create_staging(root, "gen-001")
            (staging / "draft.json").write_text("{}", encoding="utf-8")
            current = promote_generation(root, "gen-001")
            self.assertEqual(load_current(root), current)
            self.assertTrue((current / "draft.json").is_file())
            with self.assertRaises(WorkspaceError):
                create_staging(root, "gen-001")

            next_staging = create_staging(root, "gen-002")
            with self.assertRaises(WorkspaceError):
                promote_generation(root, "gen-002")
            self.assertTrue(next_staging.is_dir())
            self.assertTrue((current / "draft.json").is_file())

            history = archive_current(root)
            self.assertTrue(history.is_dir())
            self.assertIsNone(load_current(root))
            self.assertEqual(promote_generation(root, "gen-002"), root.resolve() / "current")


class SchemaTests(unittest.TestCase):
    def test_closed_gold_schema_and_leakage_are_fail_closed(self) -> None:
        spec = validate_pair_spec(_pair_spec())
        self.assertEqual(spec["slots"][0]["match_rule"], "set_exact")
        with self.assertRaises(SchemaValidationError):
            validate_pair_spec({
                "intent": "空 gold",
                "answer_type": "scalar",
                "slots": [{"slot_id": "x", "required": True, "accepted_values": [], "evidence_ids": ["ev"]}],
            })
        with self.assertRaises(SchemaValidationError):
            ensure_no_gold_leakage("她喜歡沉穩的曲子嗎？", spec)
        with self.assertRaises(SchemaValidationError):
            ensure_no_gold_leakage("她喜歡什麼？", spec, request={"prompt": "她說喜歡沉穩的曲子。"})

    def test_pair_answer_and_review_validators(self) -> None:
        spec = _pair_spec()
        pair = {
            "question_pair_id": "pair-local-001",
            "suite": "source_local",
            "pair_spec": spec,
            "questions": {
                "source_original": {
                    "case_id": "case-source-001",
                    "question": "她偏好哪一類曲子？",
                },
                "translated_zh_tw": {
                    "case_id": "case-zh-001",
                    "question": "她偏好什麼類型的歌曲？",
                },
            },
        }
        self.assertEqual(validate_question_pair(pair), [])
        answer = validate_answer_payload({
            "answer_text": "她喜歡沉穩的曲子。",
            "answers": [{"slot_id": "slot-01", "values": ["沉穩的曲子"], "reference_ids": ["1"]}],
        }, spec)
        self.assertEqual(answer["answers"][0]["slot_id"], "slot-01")
        self.assertEqual(validate_answer_payload({"answer_text": "", "answers": []}, spec)["answers"], [])
        with self.assertRaises(SchemaValidationError):
            validate_answer_payload({"answer_text": "", "answers": [{"slot_id": "unknown", "values": []}]}, spec)
        with self.assertRaises(SchemaValidationError):
            validate_review_decision({"target_id": "pair-local-001", "decision": "edit"})
        self.assertEqual(
            validate_review_decision({
                "target_id": "pair-local-001", "decision": "edit", "edited_payload": {"intent": "x"},
            })["decision"],
            "edit",
        )


if __name__ == "__main__":
    unittest.main()
