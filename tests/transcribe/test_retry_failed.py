import json
import os
import tempfile
import unittest
from pathlib import Path

from rushia_transcribe.retry_failed import (
    collect_retry_targets,
    patch_chunk_log_record,
    rebuild_final_json_from_chunk_log,
    resolve_retry_report_path,
)
from rushia_transcribe.artifacts.output import build_final_output_data


class RetryFailedTests(unittest.TestCase):
    def test_resolve_retry_report_path_empty_uses_latest_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_run = root / "2026-06-18_081200"
            new_run = root / "2026-06-18_155941"
            old_run.mkdir()
            new_run.mkdir()
            (old_run / "batch_report.json").write_text("{}", encoding="utf-8")
            (new_run / "batch_report.json").write_text("{}", encoding="utf-8")
            os.utime(old_run, (1_000_000_000, 1_000_000_000))
            os.utime(new_run, (1_000_000_100, 1_000_000_100))

            self.assertEqual(
                resolve_retry_report_path("", root),
                new_run / "batch_report.json",
            )

    def test_collect_retry_targets_uses_preserved_chunk_files(self) -> None:
        report = {
            "audio_files": [
                {
                    "audio_path": "wav/a.wav",
                    "chunk_log_path": "logs/transcribe_runs/run-1/a/chunk_results.jsonl",
                    "output_path": "data/a.json",
                    "errors": {
                        "asr_failed_chunks": [
                            {
                                "chunk_index": 2,
                                "time": "00:00:10.000-00:00:20.000",
                                "preserved_chunk_file": "logs/run/a/chunk_002.wav",
                            }
                        ]
                    },
                }
            ]
        }

        targets = collect_retry_targets(report)

        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["status"], "pending")
        self.assertEqual(targets[0]["chunk_file"], "logs/run/a/chunk_002.wav")
        self.assertEqual(
            Path(targets[0]["chunk_log_path"]),
            Path("logs/transcribe_runs/run-1/a/chunk_results.jsonl"),
        )

    def test_patch_chunk_log_record_requires_matching_chunk_and_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chunk_log_path = Path(tmp) / "chunk_results.jsonl"
            chunk_log_path.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "chunk_index": 1,
                                "start_seconds": 0.0,
                                "end_seconds": 1.0,
                                "text": "old",
                                "failed": True,
                                "punctuation_failed": False,
                            }
                        ),
                        json.dumps(
                            {
                                "chunk_index": 2,
                                "start_seconds": 1.0,
                                "end_seconds": 2.0,
                                "text": "",
                                "failed": True,
                                "punctuation_failed": False,
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            result = patch_chunk_log_record(
                chunk_log_path,
                {
                    "chunk_index": 2,
                    "time": "00:00:01.000-00:00:02.000",
                },
                "patched",
                punctuation_failed=True,
            )

            self.assertEqual(result["status"], "patched")
            rows = [json.loads(line) for line in chunk_log_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[1]["text"], "patched")
            self.assertFalse(rows[1]["failed"])
            self.assertTrue(rows[1]["punctuation_failed"])

    def test_rebuild_final_json_from_chunk_log_sorts_by_start_seconds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chunk_log_path = Path(tmp) / "chunk_results.jsonl"
            output_path = Path(tmp) / "sample.json"
            chunk_log_path.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "chunk_index": 2,
                                "start_seconds": 10.0,
                                "end_seconds": 12.0,
                                "text": "second",
                                "failed": False,
                                "punctuation_failed": False,
                            }
                        ),
                        json.dumps(
                            {
                                "chunk_index": 1,
                                "start_seconds": 0.0,
                                "end_seconds": 1.0,
                                "text": "first",
                                "failed": False,
                                "punctuation_failed": False,
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            rebuild_final_json_from_chunk_log(chunk_log_path, output_path)

            data = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(
                [segment["text"] for segment in data["segments"]],
                ["first", "second"],
            )
            self.assertEqual(data["segments"][0]["timestamp"]["start"], "00:00:00.000")

    def test_rebuild_final_json_reuses_final_output_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chunk_log_path = Path(tmp) / "chunk_results.jsonl"
            output_path = Path(tmp) / "sample.json"
            chunk_log_path.write_text(
                json.dumps(
                    {
                        "chunk_index": 1,
                        "start_seconds": 0.0,
                        "end_seconds": 1.5,
                        "text": "same schema",
                        "failed": False,
                        "punctuation_failed": True,
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            rebuild_final_json_from_chunk_log(chunk_log_path, output_path)

            self.assertEqual(
                json.loads(output_path.read_text(encoding="utf-8")),
                build_final_output_data(
                    [
                        {
                            "start_seconds": 0.0,
                            "end_seconds": 1.5,
                            "text": "same schema",
                            "punctuation_failed": True,
                        }
                    ]
                ),
            )


if __name__ == "__main__":
    unittest.main()
