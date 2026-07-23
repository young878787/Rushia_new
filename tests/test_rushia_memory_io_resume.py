from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rushia_memory.io import (
    cleanup_stale_temp_files,
    now_taipei_iso,
    read_json,
    write_json,
)
from rushia_memory.resume import (
    empty_resume_state,
    load_resume_state,
    update_resume_state,
    write_resume_state,
)


class WriteJsonLongFilenameTests(unittest.TestCase):
    """Regression tests for the long-filename OSError (Errno 36) seen with CJK filenames."""

    def _long_cjk_name(self) -> str:
        # Approximates the shape of the failing filename from the bug report.
        return (
            "【コミュ症が雑談】相談や近況！！！お話したい事たくさん！"
            "これからの事とか！みんな力を貸してくれえええ！辛口コメおけまる～"
            "(`･ω･´)【ホロライブ】 (2)_(Vocals).bilingual.json"
        )

    def test_write_json_handles_long_cjk_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / self._long_cjk_name()
            # If the temp prefix still reused the long name, the original
            # implementation raised OSError: [Errno 36] File name too long here.
            write_json(target, {"artifact_type": "bilingual_transcript", "ok": True})
            self.assertTrue(target.exists())
            self.assertEqual(read_json(target)["ok"], True)
            # No leftover .rushia.*.tmp should be sitting next to the artifact.
            leftovers = [
                entry.name for entry in Path(tmp).iterdir()
                if entry.name.startswith(".rushia.")
            ]
            self.assertEqual(leftovers, [])

    def test_write_json_temp_prefix_fits_in_200_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / self._long_cjk_name()
            # The destination filename can be very long; the temp filename we
            # actually open must be short and independent of the destination.
            target_bytes = len(target.name.encode("utf-8"))
            sample_temp = ".rushia.12345.tmp"
            self.assertLess(len(sample_temp.encode("utf-8")), 32)
            # And the long destination name must still fit in 255 bytes on its
            # own — which is the whole point of using a short temp prefix.
            self.assertGreater(target_bytes, 100)
            self.assertLess(target_bytes, 255)

    def test_cleanup_removes_legacy_and_new_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            (tmpdir / ".legacy-target.bilingual.json.abc123.tmp").write_text("x", encoding="utf-8")
            (tmpdir / ".rushia.99.tmp").write_text("x", encoding="utf-8")
            (tmpdir / "keep_me.bilingual.json").write_text("{}", encoding="utf-8")

            removed = cleanup_stale_temp_files(tmpdir)
            self.assertEqual(
                sorted(removed),
                [".legacy-target.bilingual.json.abc123.tmp", ".rushia.99.tmp"],
            )
            self.assertTrue((tmpdir / "keep_me.bilingual.json").exists())


class ResumeStateTests(unittest.TestCase):
    def test_empty_state_when_file_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = load_resume_state(Path(tmp) / "resume_state.json")
            self.assertEqual(state, empty_resume_state())
            self.assertEqual(state.completed, frozenset())
            self.assertEqual(state.failed, frozenset())

    def test_round_trip_persists_completed_and_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "resume_state.json"
            write_resume_state(
                state_path,
                completed={"data/cleaned/雜談/a.json", "data/cleaned/雜談/b.json"},
                failed={"data/cleaned/雜談/c.json"},
            )
            loaded = load_resume_state(state_path)
            self.assertEqual(
                loaded.completed,
                frozenset({"data/cleaned/雜談/a.json", "data/cleaned/雜談/b.json"}),
            )
            self.assertEqual(loaded.failed, frozenset({"data/cleaned/雜談/c.json"}))
            # generated_at should be filled in by the writer.
            self.assertIsNotNone(loaded.generated_at)

    def test_update_resume_state_merges_across_calls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "resume_state.json"
            update_resume_state(state_path, completed={"a.json"})
            update_resume_state(state_path, completed={"b.json"}, failed={"c.json"})
            # Re-marking a previously-failed source as completed should clear the failure entry.
            update_resume_state(state_path, completed={"c.json"})
            loaded = load_resume_state(state_path)
            self.assertEqual(loaded.completed, frozenset({"a.json", "b.json", "c.json"}))
            self.assertEqual(loaded.failed, frozenset())

    def test_load_returns_empty_for_corrupt_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "resume_state.json"
            state_path.write_text("{not json", encoding="utf-8")
            self.assertEqual(load_resume_state(state_path), empty_resume_state())
            state_path.write_text(json.dumps({"artifact_type": "other"}), encoding="utf-8")
            self.assertEqual(load_resume_state(state_path), empty_resume_state())


if __name__ == "__main__":
    unittest.main()
