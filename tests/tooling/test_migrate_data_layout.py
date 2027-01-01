from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from scripts.migrate_data_layout import migrate


class DataLayoutMigrationTests(unittest.TestCase):
    def _write_json(self, path: Path, value: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def test_apply_moves_data_and_rewrites_structured_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw_path = root / "data" / "雜談" / "raw.json"
            self._write_json(raw_path, {"segments": []})
            cleaned_path = root / "data_cleaned" / "雜談" / "source.json"
            self._write_json(cleaned_path, {"segments": []})
            self._write_json(
                root / "data_translated" / "雜談" / "source.bilingual.json",
                {"source_path": "data_cleaned/雜談/source.json"},
            )
            self._write_json(
                root / "data_memory" / "index" / "memory_index.json",
                {
                    "source_paths": ["data_cleaned/雜談/source.json"],
                    "translated_dir": "data_translated",
                    "memory_dir": "data_memory",
                },
            )
            self._write_json(
                root / "data_memory" / "evaluation" / "spike" / "benchmark_manifest.json",
                {"dataset_root": "data_memory/evaluation"},
            )
            self._write_json(
                root / "rushia_rag_eval" / "workspace" / "spike" / "metadata.json",
                {"input_dir": str(root / "data_cleaned")},
            )
            (root / "wav" / "雜談").mkdir(parents=True)
            (root / "temp_wav" / "雜談").mkdir(parents=True)

            dry_run = migrate(root, apply=False)
            self.assertFalse(dry_run["apply"])
            self.assertFalse((root / "data" / "cleaned").exists())
            self.assertGreater(dry_run["artifact_files_with_path_updates"], 0)

            report = migrate(root, apply=True)
            self.assertTrue(report["apply"])
            self.assertTrue((root / "data" / "raw" / "雜談" / "raw.json").is_file())
            self.assertTrue((root / "data" / "cleaned" / "雜談" / "source.json").is_file())
            self.assertTrue((root / "data" / "translated" / "雜談" / "source.bilingual.json").is_file())
            self.assertTrue((root / "data" / "memory" / "index" / "memory_index.json").is_file())
            self.assertTrue((root / "data" / "rag_eval" / "datasets" / "spike").is_dir())
            self.assertTrue((root / "data" / "rag_eval" / "workspace" / "spike").is_dir())
            self.assertTrue((root / "data" / "audio" / "wav" / "雜談").is_dir())
            self.assertTrue((root / "data" / "audio" / "temp_wav" / "雜談").is_dir())
            self.assertFalse((root / "data_cleaned").exists())
            self.assertFalse((root / "data_memory").exists())
            self.assertFalse((root / "rushia_rag_eval" / "workspace").exists())

            memory_index = json.loads(
                (root / "data" / "memory" / "index" / "memory_index.json").read_text(encoding="utf-8")
            )
            self.assertEqual(memory_index["source_paths"], ["data/cleaned/雜談/source.json"])
            self.assertEqual(memory_index["translated_dir"], "data/translated")
            self.assertEqual(memory_index["memory_dir"], "data/memory")

            second_run = migrate(root, apply=False)
            self.assertTrue(all(item["status"] == "complete" for item in second_run["moves"]))
            self.assertEqual(second_run["artifact_files_with_path_updates"], 0)


if __name__ == "__main__":
    unittest.main()
