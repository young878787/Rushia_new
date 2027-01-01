import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from rushia_rag_eval.normalization import JSONAnswerParseError, parse_unique_json_object
from rushia_rag_eval.progress import emit_progress
from rushia_rag_eval.scoring.reporting import load_and_rescore, read_jsonl, write_run_reports
from rushia_rag_eval.scoring import GoldValidationError, rescore_jsonl, score_raw_record, score_records


class RushiaRagEvalScoringTests(unittest.TestCase):
    def _pair_spec(self, answer_type, accepted_values, *, match_rule=None):
        slot = {
            "slot_id": "slot-1",
            "required": True,
            "accepted_values": accepted_values,
            "evidence_ids": ["ev-1"],
        }
        if match_rule is not None:
            slot["match_rule"] = match_rule
        return {"intent": "synthetic closed answer", "answer_type": answer_type, "slots": [slot]}

    def _payload(self, values, *, answer_text="diagnostic only"):
        return {
            "answer_text": answer_text,
            "answers": [{"slot_id": "slot-1", "values": values, "reference_ids": ["ev-1"]}],
        }

    def _record(
        self,
        pair_spec,
        values,
        *,
        case_id="case-1",
        pair_id="pair-1",
        suite="source_local",
        mode="naive",
        crosswalk_status="passed",
        raw_response=None,
        errors=None,
    ):
        payload = self._payload(values)
        if raw_response is None:
            raw_response = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
        return {
            "record_type": "raw_qa",
            "case_id": case_id,
            "question_pair_id": pair_id,
            "track": "source_original",
            "suite": suite,
            "mode": mode,
            "pair_spec": pair_spec,
            "gold_evidence": [{"evidence_id": "ev-1"}],
            "crosswalk": {"status": crosswalk_status},
            "run_status": "success" if not errors else "failed",
            "errors": errors or [],
            "retrieval": {"references": [{"reference_id": "ev-1"}]},
            "answer": {
                "raw_response": raw_response,
                "references": [{"reference_id": "ev-1"}],
            },
        }

    def test_strict_json_parser_rejects_prose_multiple_objects_and_duplicate_keys(self):
        self.assertEqual(parse_unique_json_object('{"ok": true}'), {"ok": True})
        self.assertEqual(
            parse_unique_json_object("```json\n{\"ok\": true}\n```"), {"ok": True}
        )
        for value in (
            'prefix {"ok": true}',
            '{"ok": true}{"again": true}',
            '```\n{"ok": true}\n```',
            '{"ok": 1, "ok": 2}',
            '{"ok": NaN}',
        ):
            with self.subTest(value=value):
                with self.assertRaises(JSONAnswerParseError):
                    parse_unique_json_object(value)

    def test_closed_slot_types_and_rules_score_without_free_text_guessing(self):
        cases = (
            ("scalar", ["Ａ　Ｂ"], ["a b"], "normalized_exact"),
            ("scalar", ["Case Sensitive"], ["case sensitive"], "exact"),
            ("set", ["Ａ", "B"], [" b ", "a"], None),
            ("numeric", [2], [2.0], None),
            ("boolean", [True], [True], None),
            ("ordered_list", ["Ａ", "B"], ["a", "b"], "normalized_exact"),
        )
        expected = (1.0, 0.0, 1.0, 1.0, 1.0, 1.0)
        for (answer_type, gold, predicted, rule), expected_f1 in zip(cases, expected):
            with self.subTest(answer_type=answer_type, rule=rule):
                result = score_raw_record(self._record(self._pair_spec(answer_type, gold, match_rule=rule), predicted))
                self.assertEqual(result["scoreability"]["status"], "scorable")
                self.assertEqual(result["effective_metrics"]["f1"], expected_f1)

    def test_empty_prediction_is_zero_but_empty_gold_rejects(self):
        pair_spec = self._pair_spec("scalar", ["allowed"])
        record = self._record(pair_spec, [])
        result = score_raw_record(record)
        self.assertEqual(result["scoreability"]["status"], "scorable")
        self.assertEqual(result["slot_scores"][0]["status"], "empty_prediction")
        self.assertEqual(result["counts"], {"tp": 0, "fp": 0, "fn": 1})

        with self.assertRaises(GoldValidationError):
            score_raw_record(self._record(self._pair_spec("scalar", []), ["anything"]))

    def test_parse_failure_is_excluded_from_conditional_and_zero_for_effective(self):
        pair_spec = self._pair_spec("scalar", ["allowed"])
        correct = self._record(pair_spec, ["allowed"], case_id="case-ok", pair_id="pair-ok")
        invalid = self._record(
            pair_spec,
            ["allowed"],
            case_id="case-bad",
            pair_id="pair-bad",
            raw_response='extra text {"answers": []}',
        )
        summary = score_records([correct, invalid])
        failed = summary["score_results"][1]
        self.assertEqual(failed["error"]["type"], "parse_error")
        self.assertEqual(summary["answer"]["conditional"]["micro"]["f1"], 1.0)
        self.assertAlmostEqual(summary["answer"]["effective"]["micro"]["f1"], 2 / 3)
        self.assertEqual(summary["error_taxonomy"]["counts"], {"parse_error": 1})

    def test_mode_lift_and_crosswalk_gate(self):
        pair_spec = self._pair_spec("scalar", ["allowed"])
        naive = self._record(pair_spec, ["wrong"], case_id="case-1", mode="naive")
        mixed = self._record(pair_spec, ["allowed"], case_id="case-1", mode="mix")
        summary = score_records([naive, mixed])
        lift = summary["mode_lift"][0]
        self.assertEqual(lift["status"], "scorable")
        self.assertEqual(lift["mode_lift"], 1.0)
        self.assertEqual(summary["evidence"]["status"], "scorable")

        blocked = self._record(pair_spec, ["allowed"], crosswalk_status="not_scorable")
        blocked_summary = score_records([blocked])
        self.assertEqual(blocked_summary["evidence"]["status"], "not_scorable")
        self.assertEqual(blocked_summary["evidence"]["groups"][0]["reason"], "crosswalk_not_passed")

        live_handle = "data://memory/memory-1"
        handle_record = self._record(pair_spec, ["allowed"])
        handle_record["crosswalk"] = {
            "status": "passed",
            "records": [{"status": "matched", "matched_handles": [live_handle]}],
        }
        handle_record["retrieval"]["references"] = [{"reference_id": live_handle}]
        handle_record["answer"]["references"] = [{"reference_id": live_handle}]
        handle_summary = score_records([handle_record])
        self.assertEqual(handle_summary["evidence"]["overall"]["evidence_f1"], 1.0)

        direct_answer_record = self._record(pair_spec, ["allowed"])
        direct_answer_record["answer"]["raw_response"] = {
            **self._payload(["allowed"]),
            "references": [{"reference_id": "ev-1"}],
        }
        self.assertEqual(score_raw_record(direct_answer_record)["effective_metrics"]["f1"], 1.0)

    def test_systemic_answer_contract_failure_blocks_mode_lift(self):
        pair_spec = self._pair_spec("scalar", ["allowed"])
        naive = self._record(
            pair_spec,
            ["allowed"],
            mode="naive",
            raw_response="plain answer instead of JSON",
        )
        mixed = self._record(
            pair_spec,
            ["allowed"],
            mode="mix",
            raw_response="another plain answer instead of JSON",
        )
        summary = score_records([naive, mixed])
        self.assertEqual(summary["answer_contract"]["status"], "failed")
        self.assertEqual(summary["answer_contract"]["parse_success"], 0)
        lift = summary["mode_lift"][0]
        self.assertEqual(lift["status"], "not_scorable")
        self.assertEqual(lift["reason"], "answer_contract_failure")
        self.assertIsNone(lift["mode_lift"])

    def test_readiness_requires_exactly_sixty_pairs_and_all_components(self):
        pair_spec = self._pair_spec("scalar", ["allowed"])
        records = []
        for index in range(60):
            suite = "source_local" if index < 30 else "global_cross_source"
            mode = "mix" if suite == "source_local" else "global"
            records.append(
                self._record(
                    pair_spec,
                    ["allowed"],
                    case_id=f"case-{index}",
                    pair_id=f"pair-{index}",
                    suite=suite,
                    mode=mode,
                )
            )
        summary = score_records(records)
        self.assertEqual(summary["readiness"]["status"], "scorable")
        self.assertEqual(summary["readiness"]["pair_count"], 60)
        self.assertEqual(summary["readiness"]["index"], 1.0)

    def test_reporting_round_trips_losslessly_and_progress_redacts_secrets(self):
        pair_spec = self._pair_spec("scalar", ["允許值"])
        record = self._record(
            pair_spec,
            ["允許值"],
            raw_response="```json\n"
            + json.dumps(self._payload(["允許值"], answer_text="原始換行\n資料不可截斷"), ensure_ascii=False)
            + "\n```",
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            report_dir = Path(temporary_directory) / "report"
            summary = write_run_reports(report_dir, raw_records=[record])
            self.assertTrue((report_dir / "summary.json").is_file())
            self.assertTrue((report_dir / "summary.md").is_file())
            self.assertEqual(read_jsonl(report_dir / "raw_qa.jsonl"), [record])
            rescored = load_and_rescore(report_dir)
            self.assertEqual(
                rescored["answer"]["effective"]["micro"]["f1"],
                summary["answer"]["effective"]["micro"]["f1"],
            )
            cli_rescored = rescore_jsonl(report_dir / "raw_qa.jsonl", report_dir / "rescored.jsonl")
            self.assertTrue((report_dir / "rescored.jsonl").is_file())
            self.assertEqual(
                cli_rescored["answer"]["effective"]["micro"]["f1"],
                summary["answer"]["effective"]["micro"]["f1"],
            )

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            emit_progress("started", api_key="do-not-print", completed=1)
        self.assertIn("started", stderr.getvalue())
        self.assertNotIn("do-not-print", stderr.getvalue())
        muted = io.StringIO()
        with contextlib.redirect_stderr(muted):
            emit_progress("muted", enabled=False)
        self.assertEqual(muted.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
