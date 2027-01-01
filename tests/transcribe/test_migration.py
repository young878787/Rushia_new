import json
import tempfile
import unittest
from pathlib import Path

from rushia_transcribe.artifacts.migration import migrate_legacy_outputs


class MigrationTests(unittest.TestCase):
    def test_migrate_legacy_outputs_moves_srt_files_and_updates_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wav_dir = root / "wav"
            srt_dir = root / "srt"
            data_dir = root / "data"
            logs_root = root / "logs" / "transcribe_runs"
            run_dir = logs_root / "2026-06-19_120000"

            wav_path = wav_dir / "a.wav"
            legacy_output_path = srt_dir / "a.json"
            legacy_partial_path = srt_dir / "a.partial.jsonl"
            report_path = run_dir / "batch_report.json"

            wav_dir.mkdir(parents=True, exist_ok=True)
            srt_dir.mkdir(parents=True, exist_ok=True)
            run_dir.mkdir(parents=True, exist_ok=True)
            wav_path.write_bytes(b"")
            legacy_output_path.write_text('{"segments": []}', encoding="utf-8")
            legacy_partial_path.write_text(
                json.dumps(
                    {
                        "chunk_index": 0,
                        "start_seconds": 0.0,
                        "end_seconds": 1.0,
                        "text": "hello",
                        "failed": False,
                        "punctuation_failed": False,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            report_path.write_text(
                json.dumps(
                    {
                        "audio_files": [
                            {
                                "audio_path": str(wav_path),
                                "output_path": str(legacy_output_path),
                                "partial_path": str(legacy_partial_path),
                                "errors": {"asr_failed_chunks": []},
                            }
                        ]
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            summary = migrate_legacy_outputs(
                wav_dir=wav_dir,
                legacy_output_dir=srt_dir,
                data_dir=data_dir,
                logs_root=logs_root,
            )

            self.assertEqual(summary["output_files_moved"], 1)
            self.assertEqual(summary["chunk_logs_moved"], 1)
            self.assertTrue((data_dir / "a.json").exists())
            self.assertFalse(legacy_output_path.exists())
            self.assertFalse(legacy_partial_path.exists())

            chunk_log_path = run_dir / "a" / "chunk_results.jsonl"
            self.assertTrue(chunk_log_path.exists())

            report = json.loads(report_path.read_text(encoding="utf-8"))
            audio_record = report["audio_files"][0]
            self.assertEqual(audio_record["output_path"], str(data_dir / "a.json"))
            self.assertEqual(audio_record["final_output_path"], str(data_dir / "a.json"))
            self.assertEqual(audio_record["chunk_log_path"], str(chunk_log_path))
            self.assertEqual(audio_record["retry_source"], "chunk_log_path")
            self.assertEqual(audio_record["relative_stem"], "a")
            self.assertNotIn("partial_path", audio_record)

    def test_migrate_legacy_outputs_synthesizes_chunk_log_when_partial_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wav_dir = root / "wav"
            data_dir = root / "data"
            logs_root = root / "logs" / "transcribe_runs"
            run_dir = logs_root / "2026-06-19_130000"

            wav_path = wav_dir / "a.wav"
            output_path = data_dir / "a.json"
            report_path = run_dir / "batch_report.json"

            wav_dir.mkdir(parents=True, exist_ok=True)
            data_dir.mkdir(parents=True, exist_ok=True)
            run_dir.mkdir(parents=True, exist_ok=True)
            wav_path.write_bytes(b"")
            output_path.write_text(
                json.dumps(
                    {
                        "segments": [
                            {
                                "timestamp": {"start": "00:00:00.000", "end": "00:00:01.000"},
                                "text": "",
                                "punctuation_failed": False,
                            },
                            {
                                "timestamp": {"start": "00:00:01.000", "end": "00:00:02.000"},
                                "text": "ok",
                                "punctuation_failed": True,
                            },
                        ]
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            report_path.write_text(
                json.dumps(
                    {
                        "audio_files": [
                            {
                                "audio_path": str(wav_path),
                                "output_path": str(output_path),
                                "errors": {
                                    "asr_failed_chunks": [{"chunk_index": 0, "time": "00:00:00.000-00:00:01.000"}]
                                },
                            }
                        ]
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            summary = migrate_legacy_outputs(
                wav_dir=wav_dir,
                legacy_output_dir=root / "srt",
                data_dir=data_dir,
                logs_root=logs_root,
            )

            self.assertEqual(summary["chunk_logs_synthesized"], 1)
            chunk_log_path = run_dir / "a" / "chunk_results.jsonl"
            rows = [json.loads(line) for line in chunk_log_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0]["chunk_index"], 0)
            self.assertTrue(rows[0]["failed"])
            self.assertEqual(rows[1]["text"], "ok")
            self.assertTrue(rows[1]["punctuation_failed"])


if __name__ == "__main__":
    unittest.main()
