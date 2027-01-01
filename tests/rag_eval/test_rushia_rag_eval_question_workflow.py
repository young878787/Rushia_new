from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from rushia_rag_eval.benchmark_cli import load_frozen_cases
from rushia_rag_eval.dataset.dataset_builder import (
    build_review_decision_template,
    validate_draft_pairs,
    validate_evidence_provenance,
)
from rushia_rag_eval.dataset.opencode_client import OpenCodeQuestionResponseError, parse_single_json_object
from rushia_rag_eval.question_cli import (
    _balanced_source_pairs,
    _evidence_candidates,
    _round_robin_local_evidence,
    main as question_main,
)
from rushia_rag_eval.progress import TerminalProgressBar
from rushia_rag_eval.dataset.translation_builder import (
    apply_translation_drafts,
    generate_question_candidate,
    generate_translation_draft,
)


class _FakeQuestionClient:
    model = "deepseek-v4-pro"

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 4096) -> dict[str, object]:
        return {"translated_question": "她喜歡什麼？"}


class _CandidateQuestionClient:
    model = "deepseek-v4-pro"

    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 4096) -> dict[str, object]:
        self.messages = messages
        return {
            "pair_spec": {
                "intent": "single fact",
                "answer_type": "scalar",
                "slots": [
                    {
                        "slot_id": "slot-01",
                        "required": True,
                        "accepted_values": ["答案甲"],
                        "evidence_ids": ["ev-001"],
                    }
                ],
            },
            "source_original_question": "原文問題？",
            "translated_zh_tw_question": "繁中問題？",
        }


class QuestionWorkflowTests(unittest.TestCase):
    def test_terminal_progress_bar_renders_global_count_and_phase(self) -> None:
        stream = io.StringIO()
        progress = TerminalProgressBar(total=4, label="產生候選題", stream=stream, interactive=True)
        progress.update(0, phase="local 0/2")
        progress.update(2, phase="local 2/2")
        progress.update(4, phase="global 2/2")
        progress.close()
        rendered = stream.getvalue()
        self.assertIn("產生候選題", rendered)
        self.assertIn("4/4 (100%) global 2/2", rendered)
        self.assertTrue(rendered.endswith("\n"))

    def test_new_build_validate_freeze_four_pair_contract_spike(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_dir = root / "data_cleaned"
            translated_input_dir = root / "data_translated"
            self._write_source(input_dir / "雜談" / "a.json", ["原文一", "原文二"])
            self._write_source(input_dir / "雜談" / "b.json", ["原文三", "原文四"])
            self._write_bilingual(
                translated_input_dir / "雜談" / "a.bilingual.json", input_dir / "雜談" / "a.json", ["原文一", "原文二"]
            )
            self._write_bilingual(
                translated_input_dir / "雜談" / "b.bilingual.json", input_dir / "雜談" / "b.json", ["原文三", "原文四"]
            )
            workspace_root = root / "workspace"
            dataset_root = root / "evaluation"

            code = question_main(
                [
                    "new",
                    "--dataset-id",
                    "spike",
                    "--generation-id",
                    "gen-001",
                    "--question-pairs",
                    "4",
                    "--workspace-root",
                    str(workspace_root),
                    "--log-root",
                    str(root / "logs"),
                    "--input-dir",
                    str(input_dir),
                    "--translated-input-dir",
                    str(translated_input_dir),
                    "--category",
                    "雜談",
                    "--limit-files",
                    "2",
                    "--limit-segments-per-file",
                    "2",
                ]
            )
            self.assertEqual(code, 0)
            current = workspace_root / "spike" / "current"
            self.assertTrue((current / "source_snapshot" / "input_manifest.json").is_file())
            snapshot = json.loads((current / "source_snapshot" / "source_snapshot.json").read_text(encoding="utf-8"))
            self.assertEqual(snapshot["translation_snapshot"]["eligible_segment_count"], 4)
            self.assertEqual(len(_evidence_candidates(snapshot)), 4)

            pair_file = root / "pairs.jsonl"
            pairs = self._hydrate_evidence(self._four_pairs(), current)
            pair_file.write_text("".join(json.dumps(pair, ensure_ascii=False) + "\n" for pair in pairs), encoding="utf-8")
            self.assertEqual(
                question_main(
                    [
                        "build",
                        "--dataset-id",
                        "spike",
                        "--workspace-root",
                        str(workspace_root),
                        "--log-root",
                        str(root / "logs"),
                        "--pair-drafts",
                        str(pair_file),
                    ]
                ),
                0,
            )
            self.assertEqual(len((current / "translations.draft.jsonl").read_text(encoding="utf-8").splitlines()), 4)
            self.assertEqual(
                question_main(["validate", "--dataset-id", "spike", "--workspace-root", str(workspace_root), "--log-root", str(root / "logs")]),
                0,
            )
            validation = json.loads((current / "validation_report.json").read_text(encoding="utf-8"))
            self.assertTrue(validation["ok"])
            self.assertEqual(validation["feasibility"]["status"], "passed")

            decisions = build_review_decision_template(pairs)
            for decision in decisions["decisions"]:
                decision["decision"] = "approve"
                decision["reviewer"] = "test-reviewer"
                decision["reviewed_at"] = "2026-07-17T00:00:00+00:00"
            (current / "question_review_decisions.json").write_text(
                json.dumps(decisions, ensure_ascii=False), encoding="utf-8"
            )
            self.assertEqual(
                question_main(
                    [
                        "freeze",
                        "--dataset-id",
                        "spike",
                        "--workspace-root",
                        str(workspace_root),
                        "--log-root",
                        str(root / "logs"),
                        "--dataset-root",
                        str(dataset_root),
                    ]
                ),
                0,
            )
            frozen = dataset_root / "spike"
            cases, manifest = load_frozen_cases(frozen)
            self.assertEqual(len(cases), 8)
            self.assertEqual(manifest["status"], "frozen")
            self.assertTrue((frozen / "question_pairs.approved.jsonl").is_file())
            question_log = root / "logs" / "question_generation" / "spike" / "gen-001"
            events = [json.loads(line) for line in (question_log / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([event["sequence"] for event in events], list(range(1, len(events) + 1)))
            self.assertEqual(events[-1]["command"], "freeze")
            self.assertEqual(events[-1]["state"], "succeeded")
            self.assertTrue((question_log / "status.json").is_file())

    def test_freeze_allows_global_pair_without_optional_link(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_dir = root / "data_cleaned"
            translated_input_dir = root / "data_translated"
            self._write_source(input_dir / "雜談" / "a.json", ["原文一"])
            self._write_source(input_dir / "雜談" / "b.json", ["原文二"])
            self._write_bilingual(
                translated_input_dir / "雜談" / "a.bilingual.json", input_dir / "雜談" / "a.json", ["原文一"]
            )
            self._write_bilingual(
                translated_input_dir / "雜談" / "b.bilingual.json", input_dir / "雜談" / "b.json", ["原文二"]
            )
            workspace_root = root / "workspace"
            dataset_root = root / "evaluation"
            self.assertEqual(
                question_main(
                    [
                        "new",
                        "--dataset-id",
                        "spike",
                        "--generation-id",
                        "gen-001",
                        "--question-pairs",
                        "2",
                        "--workspace-root",
                        str(workspace_root),
                        "--log-root",
                        str(root / "logs"),
                        "--input-dir",
                        str(input_dir),
                        "--translated-input-dir",
                        str(translated_input_dir),
                        "--category",
                        "雜談",
                    ]
                ),
                0,
            )
            current = workspace_root / "spike" / "current"
            pairs = self._four_pairs()[:2]
            pairs[1]["suite"] = "global_cross_source"
            pairs[1]["evidence"] = [self._evidence("ev-002", "雜談/a.json"), self._evidence("ev-003", "雜談/b.json")]
            pairs[1].pop("cross_source_link", None)
            pairs = self._hydrate_evidence(pairs, current)
            pair_file = root / "pairs.jsonl"
            pair_file.write_text("".join(json.dumps(pair, ensure_ascii=False) + "\n" for pair in pairs), encoding="utf-8")
            self.assertEqual(
                question_main(
                    [
                        "build",
                        "--dataset-id",
                        "spike",
                        "--workspace-root",
                        str(workspace_root),
                        "--log-root",
                        str(root / "logs"),
                        "--pair-drafts",
                        str(pair_file),
                    ]
                ),
                0,
            )
            self.assertEqual(
                question_main(
                    [
                        "freeze",
                        "--dataset-id",
                        "spike",
                        "--workspace-root",
                        str(workspace_root),
                        "--log-root",
                        str(root / "logs"),
                        "--dataset-root",
                        str(dataset_root),
                    ]
                ),
                0,
            )
            frozen = dataset_root / "spike"
            self.assertTrue(frozen.exists())
            self.assertTrue((frozen / "question_pairs.approved.jsonl").is_file())
            frozen_decisions = json.loads(
                (frozen / "question_review_decisions.json").read_text(encoding="utf-8")
            )
            self.assertEqual(frozen_decisions["review_status"], "skipped")
            self.assertEqual(frozen_decisions["decisions"], [])

    def test_strict_json_and_translation_draft_contract(self) -> None:
        self.assertEqual(parse_single_json_object('{"ok":true}'), {"ok": True})
        with self.assertRaises(OpenCodeQuestionResponseError):
            parse_single_json_object('{"first":1}{"second":2}')
        draft = generate_translation_draft(
            _FakeQuestionClient(),
            question_pair_id="pair-001",
            source_question="何が好きですか？",
            pair_spec={"intent": "single fact", "slots": [{"slot_id": "slot-01"}]},
            translated_evidence=[
                {"evidence_id": "ev-001", "zh_tw_text": "她喜歡的東西", "zh_tw_text_sha256": "a" * 64}
            ],
        )
        pairs = [{"question_pair_id": "pair-001", "questions": {"source_original": "何が好きですか？"}}]
        updated = apply_translation_drafts(pairs, [draft])
        self.assertEqual(updated[0]["questions"]["translated_zh_tw"], "她喜歡什麼？")

    def test_candidate_prompt_asks_for_filled_output_not_schema_echo(self) -> None:
        client = _CandidateQuestionClient()
        candidate = generate_question_candidate(
            client,
            question_pair_id="pair-001",
            suite="source_local",
            evidence=[
                {
                    "evidence_id": "ev-001",
                    "source_relative_path": "雜談/a.json",
                    "input_fingerprint": "f" * 64,
                    "segment_uid": "segment-001",
                    "text_sha256": "a" * 64,
                }
            ],
        )
        self.assertEqual(candidate["questions"]["translated_zh_tw"], "__pending_translation_from_bilingual_source__")
        system_prompt = client.messages[0]["content"]
        user_payload = json.loads(client.messages[1]["content"])
        self.assertIn("不要回傳任務輸入", system_prompt)
        self.assertNotIn("required_schema", user_payload)
        self.assertEqual(user_payload["allowed_evidence_ids"], ["ev-001"])
        self.assertIn("非空 accepted_values", user_payload["task"])
        self.assertNotIn("translated_zh_tw_question", system_prompt)
        self.assertEqual(validate_draft_pairs([candidate]), [])

    def test_full_baseline_candidate_selection_is_balanced_across_ten_sources(self) -> None:
        by_path = {
            f"雜談/source-{index:02d}.json": [{"evidence_id": f"ev-{index:02d}-{offset:02d}"} for offset in range(10)]
            for index in range(10)
        }
        local = _round_robin_local_evidence(by_path, count=30)
        self.assertEqual(len(local), 30)
        self.assertEqual(
            {item["evidence_id"].rsplit("-", 1)[0] for item in local},
            {f"ev-{index:02d}" for index in range(10)},
        )
        self.assertTrue(all(sum(item["evidence_id"].startswith(f"ev-{index:02d}-") for item in local) == 3 for index in range(10)))

        source_pairs = _balanced_source_pairs(sorted(by_path), count=30)
        self.assertEqual(len(source_pairs), 30)
        self.assertEqual(len(set(source_pairs)), 30)
        self.assertTrue(all(sum(path in pair for pair in source_pairs) == 6 for path in by_path))

    def test_evidence_provenance_requires_exact_frozen_segment_identity(self) -> None:
        source_text = "source text"
        snapshot = {
            "input_manifest": {
                "files": [
                    {
                        "source_relative_path": "雜談/a.json",
                        "input_fingerprint": "f" * 64,
                        "selected_segments": [{"segment_uid": "segment-001", "text": source_text}],
                    }
                ]
            }
        }
        evidence = {
            "evidence_id": "ev-001",
            "source_relative_path": "雜談/a.json",
            "input_fingerprint": "f" * 64,
            "segment_uid": "segment-001",
            "text_sha256": hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
        }
        self.assertEqual(validate_evidence_provenance([{"question_pair_id": "pair-001", "evidence": [evidence]}], snapshot), [])
        evidence["text_sha256"] = "0" * 64
        errors = validate_evidence_provenance([{"question_pair_id": "pair-001", "evidence": [evidence]}], snapshot)
        self.assertIn("text_sha256 does not match frozen source segment", errors[0])

    def test_question_equal_to_frozen_evidence_is_a_validation_blocker(self) -> None:
        source_text = "這是一段原始證據"
        translated_text = "這是一段繁中證據"
        source_path = "雜談/a.json"
        fingerprint = "f" * 64
        snapshot = {
            "input_manifest": {
                "files": [
                    {
                        "source_relative_path": source_path,
                        "input_fingerprint": fingerprint,
                        "selected_segments": [{"segment_uid": "segment-001", "text": source_text}],
                    }
                ]
            },
            "translation_snapshot": {
                "files": [
                    {
                        "source_relative_path": source_path,
                        "selected_segments": [{"segment_uid": "segment-001", "zh_tw_text": translated_text}],
                    }
                ]
            },
        }
        evidence = {
            "evidence_id": "ev-001",
            "source_relative_path": source_path,
            "input_fingerprint": fingerprint,
            "segment_uid": "segment-001",
            "text_sha256": hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
        }
        errors = validate_evidence_provenance(
            [
                {
                    "question_pair_id": "pair-001",
                    "evidence": [evidence],
                    "questions": {
                        "source_original": source_text,
                        "translated_zh_tw": translated_text,
                    },
                }
            ],
            snapshot,
        )
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("exactly equals frozen" in error for error in errors))

    @staticmethod
    def _write_source(path: Path, texts: list[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "segments": [
                        {
                            "text": text,
                            "raw_text": text,
                            "cleaning": {"translation_priority": "normal"},
                        }
                        for text in texts
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    @staticmethod
    def _write_bilingual(path: Path, source_path: Path, texts: list[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fingerprint = "sha256:" + hashlib.sha256(source_path.read_bytes()).hexdigest()
        path.write_text(
            json.dumps(
                {
                    "input_fingerprint": fingerprint,
                    "segments": [
                        {
                            "segment_uid": (
                                hashlib.sha256(f"{source_path.stem}\x1f{fingerprint}\x1f{index}".encode("utf-8"))
                                .hexdigest()[:16]
                                + f"-s{index:04d}"
                            ),
                            "ja_text": text,
                            "zh_tw_text": f"繁中{text}",
                            "translation_status": "ok",
                        }
                        for index, text in enumerate(texts)
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    @staticmethod
    def _evidence(evidence_id: str, source_relative_path: str) -> dict[str, object]:
        return {
            "evidence_id": evidence_id,
            "source_relative_path": source_relative_path,
            "input_fingerprint": "f" * 64,
            "segment_index": 0,
            "segment_uid": f"segment-{evidence_id}",
            "text_sha256": "0" * 64,
        }

    def _four_pairs(self) -> list[dict[str, object]]:
        local_one = {
            "question_pair_id": "pair-local-001",
            "suite": "source_local",
            "pair_spec": {
                "intent": "single fact",
                "answer_type": "scalar",
                "slots": [{"slot_id": "slot-01", "required": True, "accepted_values": ["答案甲"], "evidence_ids": ["ev-001"]}],
            },
            "evidence": [self._evidence("ev-001", "雜談/a.json")],
            "questions": {"source_original": "何を選びましたか？", "translated_zh_tw": "她選了什麼？"},
        }
        local_two = {
            "question_pair_id": "pair-local-002",
            "suite": "source_local",
            "pair_spec": {
                "intent": "single fact",
                "answer_type": "scalar",
                "slots": [{"slot_id": "slot-01", "required": True, "accepted_values": ["答案乙"], "evidence_ids": ["ev-002"]}],
            },
            "evidence": [self._evidence("ev-002", "雜談/b.json")],
            "questions": {"source_original": "何を話しましたか？", "translated_zh_tw": "她談了什麼？"},
        }
        global_one = {
            "question_pair_id": "pair-global-001",
            "suite": "global_cross_source",
            "pair_spec": {
                "intent": "cross source fact",
                "answer_type": "scalar",
                "slots": [{"slot_id": "slot-01", "required": True, "accepted_values": ["答案丙"], "evidence_ids": ["ev-003", "ev-004"]}],
            },
            "evidence": [self._evidence("ev-003", "雜談/a.json"), self._evidence("ev-004", "雜談/b.json")],
            "cross_source_link": {
                "link_id": "topic-001",
                "kind": "topic",
                "evidence_ids": ["ev-003", "ev-004"],
                "human_verified": True,
                "reviewer": "test-reviewer",
            },
            "questions": {"source_original": "両方に共通する話題は？", "translated_zh_tw": "兩段共同的主題是什麼？"},
        }
        global_two = {
            "question_pair_id": "pair-global-002",
            "suite": "global_cross_source",
            "pair_spec": {
                "intent": "cross source fact",
                "answer_type": "scalar",
                "slots": [{"slot_id": "slot-01", "required": True, "accepted_values": ["答案丁"], "evidence_ids": ["ev-005", "ev-006"]}],
            },
            "evidence": [self._evidence("ev-005", "雜談/a.json"), self._evidence("ev-006", "雜談/b.json")],
            "cross_source_link": {
                "link_id": "event-001",
                "kind": "event",
                "evidence_ids": ["ev-005", "ev-006"],
                "human_verified": True,
                "reviewer": "test-reviewer",
            },
            "questions": {"source_original": "二つの記録の共通点は？", "translated_zh_tw": "兩筆記錄的共同點是什麼？"},
        }
        return [local_one, local_two, global_one, global_two]

    @staticmethod
    def _hydrate_evidence(pairs: list[dict[str, object]], current: Path) -> list[dict[str, object]]:
        snapshot = json.loads((current / "source_snapshot" / "source_snapshot.json").read_text(encoding="utf-8"))
        source_segments: dict[str, dict[str, object]] = {}
        for file_item in snapshot["input_manifest"]["files"]:
            segments = file_item.get("selected_segments") or []
            if segments:
                source_segments[file_item["source_relative_path"]] = {
                    "input_fingerprint": file_item["input_fingerprint"],
                    "segment_uid": segments[0]["segment_uid"],
                    "segment_index": segments[0]["segment_index"],
                    "text_sha256": hashlib.sha256(segments[0]["text"].encode("utf-8")).hexdigest(),
                }
        hydrated = json.loads(json.dumps(pairs, ensure_ascii=False))
        for pair in hydrated:
            for evidence in pair["evidence"]:
                evidence.update(source_segments[evidence["source_relative_path"]])
        return hydrated


if __name__ == "__main__":
    unittest.main()
