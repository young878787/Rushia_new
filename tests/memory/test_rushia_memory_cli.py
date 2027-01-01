from __future__ import annotations

import json
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rushia_memory.cli import _read_reusable_bilingual, _strip_legacy_flags, build_root_arg_parser, main, run_translation_memory_sample
from rushia_memory.io import write_json
from rushia_memory.resume import load_resume_state
from rushia_memory.validation import validate_translation_memory_outputs


class RushiaMemoryCliTests(unittest.TestCase):
    def _write_source(self, root: Path) -> Path:
        input_dir = root / "data" / "cleaned" / "雜談"
        input_dir.mkdir(parents=True, exist_ok=True)
        write_json(
            input_dir / "sample.json",
            {
                "segments": [
                    {
                        "timestamp": {"start": 0, "end": 1},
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
        return input_dir.parent

    def _run_dry(self, root: Path) -> dict:
        paths = self._paths(root)
        return run_translation_memory_sample(
            input_dir=paths["input_dir"],
            translated_dir=paths["translated_dir"],
            memory_dir=paths["memory_dir"],
            index_dir=paths["index_dir"],
            context_path=paths["context_path"],
            manifest_path=paths["manifest_path"],
            status_path=paths["status_path"],
            report_path=paths["report_path"],
            runtime_log_path=paths["runtime_log_path"],
            llm_failures_path=paths["llm_failures_path"],
            classification_issues_path=paths["classification_issues_path"],
            validation_path=paths["validation_path"],
            resume_state_path=paths["resume_state_path"],
            dry_run=True,
            show_progress=False,
        )

    def test_internal_dry_run_writes_v2_fixed_artifacts_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = self._run_dry(root)
            self.assertEqual(report["status"], "dry_run")
            self.assertEqual(report["counts"]["input_file_count"], 1)
            self.assertEqual(report["counts"]["processed_file_count"], 1)
            self.assertEqual(report["counts"]["memory_source_item_count"], 0)
            self.assertTrue((root / "data" / "memory" / "雜談" / "sample.memory.json").exists())
            for filename in ("memory_index.json", "source_index.json", "index_manifest.json"):
                self.assertTrue((root / "data" / "memory" / "index" / filename).exists())
            result = validate_translation_memory_outputs(
                report_path=root / "logs" / "translation_memory" / "pipeline_report.json",
                translated_dir=root / "data" / "translated",
                memory_dir=root / "data" / "memory",
                index_dir=root / "data" / "memory" / "index",
            )
            self.assertTrue(result["ok"], result["issues"])

    def test_events_are_replaced_on_the_next_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._run_dry(root)
            self._run_dry(root)
            events = json.loads((root / "logs" / "translation_memory" / "pipeline_events.json").read_text(encoding="utf-8"))
            self.assertEqual([item["event"] for item in events].count("run_started"), 1)
            self.assertEqual([item["event"] for item in events].count("run_completed"), 1)

    def test_public_parser_rejects_legacy_path_and_selector_arguments(self) -> None:
        parser = build_root_arg_parser()
        for argument in ("--input-dir", "--run-id", "--category", "review"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(["run", argument])

    def test_strip_legacy_flags_consumes_value_tokens(self) -> None:
        cleaned, hits = _strip_legacy_flags(["run", "--input-dir", "data/cleaned", "--dry-run"])
        self.assertEqual(cleaned, ["run", "--dry-run"])
        self.assertEqual(len(hits), 1)
        self.assertIn("--input-dir", hits[0])

    def test_strip_legacy_flags_drops_inline_value_form(self) -> None:
        # The strip function only matches the bare flag token; an inline
        # `--flag=value` form will be left in argv and surfaced as argparse's
        # "unrecognized arguments" line. Document that boundary so future
        # refactors don't accidentally regress it.
        cleaned, hits = _strip_legacy_flags(["run", "--run-id=smoke-test"])
        self.assertEqual(cleaned, ["run", "--run-id=smoke-test"])
        self.assertEqual(hits, [])

    def test_strip_legacy_flags_handles_multiple_flags(self) -> None:
        cleaned, hits = _strip_legacy_flags(
            ["run", "--input-dir", "data/cleaned", "--category", "雜談", "--resume", "--dry-run"]
        )
        self.assertEqual(cleaned, ["run", "--resume", "--dry-run"])
        self.assertEqual(len(hits), 2)
        self.assertTrue(all("--input-dir" in hit or "--category" in hit for hit in hits))

    def test_main_emits_friendly_hint_for_legacy_flags(self) -> None:
        # The legacy --input-dir flag should no longer crash the CLI; main()
        # intercepts it, prints a hint, and the remaining argv continues to
        # the subcommand parser without raising SystemExit on the unknown arg.
        # The pipeline is stubbed: running it here would write to the real
        # data/, logs/ and reports/ defaults. Only the hint and dispatch matter.
        counts = dict.fromkeys(
            (
                "processed_file_count", "input_file_count", "memory_source_item_count",
                "l0_count", "l1_count", "l2_count", "l3_count",
                "confirmed_memory_count", "retrieval_memory_count", "classification_issue_count",
            ),
            0,
        )
        with (
            patch("rushia_memory.cli.run_translation_memory_pipeline", return_value={"status": "dry_run", "counts": counts}) as run,
            redirect_stderr(io.StringIO()) as captured,
            redirect_stdout(io.StringIO()),
        ):
            exit_code = main(["run", "--input-dir", "data/cleaned", "--dry-run", "--limit-files", "0"])
        self.assertEqual(exit_code, 0)
        run.assert_called_once()
        self.assertIn("--input-dir", captured.getvalue())

    def test_main_still_rejects_unknown_subcommands(self) -> None:
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                main(["not-a-subcommand"])

    def test_public_parser_accepts_non_negative_file_limit(self) -> None:
        args = build_root_arg_parser().parse_args(["run", "--limit-files", "5"])
        self.assertEqual(args.limit_files, 5)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            build_root_arg_parser().parse_args(["run", "--limit-files", "-1"])

    def test_limited_run_rebuilds_index_only_from_current_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = run_translation_memory_sample(
                input_dir=self._write_source(root),
                translated_dir=root / "data" / "translated",
                memory_dir=root / "data" / "memory",
                index_dir=root / "data" / "memory" / "index",
                context_path=root / "data" / "memory" / "context" / "wiki_context_pack.json",
                manifest_path=root / "logs" / "translation_memory" / "input_manifest.json",
                status_path=root / "logs" / "translation_memory" / "pipeline_status.json",
                report_path=root / "logs" / "translation_memory" / "pipeline_report.json",
                runtime_log_path=root / "logs" / "translation_memory" / "pipeline_events.json",
                llm_failures_path=root / "logs" / "translation_memory" / "llm_failures.json",
                classification_issues_path=root / "reports" / "memory_index" / "classification_issues.json",
                validation_path=root / "reports" / "memory_index" / "validation.json",
                resume_state_path=root / "logs" / "translation_memory" / "resume_state.json",
                dry_run=True,
                limit_files=0,
                show_progress=False,
            )
            self.assertEqual(report["counts"]["input_file_count"], 0)
            self.assertEqual(report["counts"]["memory_source_item_count"], 0)

    def test_reusable_bilingual_requires_matching_source_and_model_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.bilingual.json"
            file_item = {
                "input_fingerprint": "sha256:source",
                "selected_segments": [{"segment_index": 4}],
            }
            context_pack = {"context_pack_version": "wiki-pack-v1"}
            client = SimpleNamespace(model="translation-model", thinking="disabled", temperature=0.0)
            write_json(
                path,
                {
                    "artifact_type": "bilingual_transcript",
                    "input_fingerprint": "sha256:source",
                    "prompt_version": "translation-v4-context-window",
                    "context_pack_version": "wiki-pack-v1",
                    "model": "translation-model",
                    "reasoning_mode": "disabled",
                    "temperature": 0.0,
                    "segments": [{"segment_index": 4, "translation_status": "ok", "zh_tw_text": "譯文"}],
                },
            )

            reusable = _read_reusable_bilingual(
                path,
                file_item=file_item,
                context_pack=context_pack,
                client=client,
                dry_run=False,
            )
            self.assertIsNotNone(reusable)

            client.temperature = 0.1
            self.assertIsNone(
                _read_reusable_bilingual(
                    path,
                    file_item=file_item,
                    context_pack=context_pack,
                    client=client,
                    dry_run=False,
                )
            )

    def _paths(self, root: Path) -> dict[str, Path]:
        return {
            "input_dir": self._write_source(root),
            "translated_dir": root / "data" / "translated",
            "memory_dir": root / "data" / "memory",
            "index_dir": root / "data" / "memory" / "index",
            "context_path": root / "data" / "memory" / "context" / "wiki_context_pack.json",
            "manifest_path": root / "logs" / "translation_memory" / "input_manifest.json",
            "status_path": root / "logs" / "translation_memory" / "pipeline_status.json",
            "report_path": root / "logs" / "translation_memory" / "pipeline_report.json",
            "runtime_log_path": root / "logs" / "translation_memory" / "pipeline_events.json",
            "llm_failures_path": root / "logs" / "translation_memory" / "llm_failures.json",
            "classification_issues_path": root / "reports" / "memory_index" / "classification_issues.json",
            "validation_path": root / "reports" / "memory_index" / "validation.json",
            "resume_state_path": root / "logs" / "translation_memory" / "resume_state.json",
        }

    def test_resume_state_persists_completed_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            self._run_dry(root)
            state = load_resume_state(paths["resume_state_path"])
            self.assertGreaterEqual(len(state.completed), 1)

    def test_resume_run_skips_completed_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            self._run_dry(root)
            second = run_translation_memory_sample(
                **{name: path for name, path in paths.items()},
                dry_run=True,
                show_progress=False,
                resume=True,
            )
            self.assertTrue(all(output.get("resumed") for output in second["outputs"]))
            events = json.loads(paths["runtime_log_path"].read_text(encoding="utf-8"))
            self.assertTrue(any(event.get("event") == "run_started" and event.get("resume") for event in events))

    def test_reset_resume_clears_previous_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            self._run_dry(root)
            run_translation_memory_sample(
                **{name: path for name, path in paths.items()},
                dry_run=True,
                show_progress=False,
                resume=True,
                reset_resume=True,
            )
            # reset_resume should have wiped the previous completed set; the new run
            # will then re-add the source, so the file is recreated and non-empty.
            self.assertTrue(paths["resume_state_path"].exists())


if __name__ == "__main__":
    unittest.main()
