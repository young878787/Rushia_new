import unittest

from rushia_transcribe.segmentation.chunking import filter_short_segments, merge_segments_to_chunks


class ChunkingTests(unittest.TestCase):
    def test_filter_short_segments_drops_boundary_fragments(self) -> None:
        segments = [
            {"start": 10.0, "end": 10.35},
            {"start": 20.0, "end": 21.6},
        ]

        self.assertEqual(
            filter_short_segments(segments, min_duration=1.5),
            [{"start": 20.0, "end": 21.6}],
        )

    def test_merge_segments_does_not_emit_tiny_hard_max_tail(self) -> None:
        chunks = merge_segments_to_chunks(
            [{"start": 0.0, "end": 150.35}],
            target_min=60.0,
            target_max=120.0,
            hard_max=150.0,
            min_effective_duration=1.5,
        )

        self.assertEqual(chunks, [{"start": 0.0, "end": 150.0}])

    def test_merge_segments_keeps_real_short_chunk_above_threshold(self) -> None:
        chunks = merge_segments_to_chunks(
            [{"start": 0.0, "end": 12.0}],
            target_min=60.0,
            target_max=120.0,
            hard_max=150.0,
            min_effective_duration=1.5,
        )

        self.assertEqual(chunks, [{"start": 0.0, "end": 12.0}])


if __name__ == "__main__":
    unittest.main()
