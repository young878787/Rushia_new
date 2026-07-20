from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rushia_memory.memory_tagger.artifacts import build_stream_memory_artifact
from rushia_memory.memory_tagger.opencode import organize_stream_memory, normalize_memory_payload, plan_memory_windows


class _CapturingClient:
    def __init__(self, response: dict) -> None:
        self.responses = response if isinstance(response, list) else [response]
        self.messages: list[dict[str, str]] = []
        self.requests: list[list[dict[str, str]]] = []

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 2048) -> dict:
        self.messages = messages
        self.requests.append(messages)
        return self.responses.pop(0)


class RushiaMemoryLlmContractTests(unittest.TestCase):
    def test_organize_uses_one_minimal_request_and_deterministic_artifact(self) -> None:
        client = _CapturingClient(
            {
                "stream_summary_zh_tw": "本場直播談到過去養狗的經驗。",
                "items": [
                    {
                        "summary_zh_tw": "主播表示小時候曾養過狗。",
                        "content_type": "autobiographical_episode",
                        "memory_level": "L3",
                        "subject_role": "primary",
                        "speech_mode": "direct_self_report",
                        "temporal_scope": "past",
                        "evidence_segment_indexes": [12],
                    }
                ],
            }
        )
        bilingual = {
            "source_path": "data/cleaned/雜談/sample.json",
            "bilingual_path": "data/translated/雜談/sample.bilingual.json",
            "input_fingerprint": "sha256:test",
            "segments": [
                {
                    "segment_index": 12,
                    "timestamp": {"start": 1.0, "end": 2.0},
                    "ja_text": "子供の頃犬を飼ってた。",
                    "zh_tw_text": "小時候曾養過狗。",
                    "translation_status": "ok",
                },
                {
                    "segment_index": 13,
                    "timestamp": {"start": 3.0, "end": 4.0},
                    "ja_text": "ありがとう",
                    "zh_tw_text": "謝謝。",
                    "translation_status": "ok",
                    "memory_guard": {"skip_for_memory": True},
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            payload = organize_stream_memory(
                client,  # type: ignore[arg-type]
                bilingual,
                {"known_traits": ["must not be sent"]},
                memory_artifact_path="data/memory/雜談/sample.memory.json",
                work_dir=Path(tmp) / "work",
            )

        self.assertEqual(len(client.messages), 2)
        user_payload = json.loads(client.messages[1]["content"])
        self.assertEqual(
            set(user_payload),
            {
                "primary_entity",
                "allowed_content_types",
                "allowed_memory_levels",
                "allowed_subject_roles",
                "allowed_speech_modes",
                "allowed_temporal_scopes",
                "output_limits",
                "deterministic_defaults",
                "segments",
            },
        )
        self.assertEqual([segment["segment_index"] for segment in user_payload["segments"]], [12])
        self.assertNotIn("known_traits", client.messages[1]["content"])
        self.assertEqual(payload["selected_segment_count"], 1)
        self.assertEqual(payload["unprocessed_segment_count"], 0)
        self.assertEqual(payload["items"][0]["subject_id"], "uruha_rushia")
        self.assertEqual(payload["items"][0]["evidence_refs"], [{"segment_index": 12, "field": "text"}])

        artifact = build_stream_memory_artifact(bilingual, memory_payload=payload)
        self.assertEqual(artifact["schema_version"], 2)
        self.assertEqual(artifact["counts"]["item_count"], 1)
        self.assertEqual(artifact["counts"]["confirmed_memory_count"], 1)
        self.assertEqual(artifact["items"], payload["items"])

    def test_rolling_windows_cover_32_segments_without_item_cap_and_preserve_work_metadata(self) -> None:
        segments = [
            {
                "segment_index": index,
                "timestamp": {"start": index, "end": index + 1},
                "ja_text": "日" * (501 if index == 0 else 1),
                "zh_tw_text": "中" * (501 if index == 0 else 1),
                "translation_status": "ok",
            }
            for index in range(32)
        ]
        response = lambda indexes: {
            "stream_summary_zh_tw": "窗口摘要",
            "items": [
                {
                    "summary_zh_tw": f"重點 {index}",
                    "content_type": "persona_fact",
                    "memory_level": "L2",
                    "subject_role": "primary",
                    "speech_mode": "direct_self_report",
                    "temporal_scope": "this_stream",
                    "evidence_segment_indexes": [index],
                }
                for index in indexes
            ],
        }
        client = _CapturingClient([response(range(15)), response(range(10, 25)), response(range(20, 32))])
        bilingual = {
            "source_path": "data/cleaned/sample.json",
            "bilingual_path": "data/translated/sample.bilingual.json",
            "input_fingerprint": "sha256:rolling",
            "segments": segments,
        }
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "work"
            payload = organize_stream_memory(
                client,  # type: ignore[arg-type]
                bilingual,
                memory_artifact_path="data/memory/sample.memory.json",
                work_dir=work_dir,
            )
            resumed_client = _CapturingClient([])
            resumed = organize_stream_memory(
                resumed_client,  # type: ignore[arg-type]
                bilingual,
                memory_artifact_path="data/memory/sample.memory.json",
                work_dir=work_dir,
            )
            work_artifacts = list(work_dir.rglob("*.json"))
            first_work = json.loads(work_artifacts[0].read_text(encoding="utf-8"))

        self.assertEqual(len(client.requests), 3)
        self.assertEqual(
            [[segment["segment_index"] for segment in json.loads(request[1]["content"])["segments"]] for request in client.requests],
            [list(range(15)), list(range(10, 25)), list(range(20, 32))],
        )
        self.assertNotIn("max_items", client.requests[0][1]["content"])
        self.assertEqual(payload["selected_segment_count"], 32)
        self.assertEqual(payload["unprocessed_segment_count"], 0)
        self.assertEqual(len(payload["items"]), 42)
        self.assertEqual(len({item["memory_id"] for item in payload["items"]}), 42)
        self.assertEqual(resumed_client.requests, [])
        self.assertEqual(resumed["items"], payload["items"])
        self.assertEqual(len(work_artifacts), 3)
        self.assertEqual(first_work["truncated_segment_count"], 1)
        self.assertEqual(first_work["raw_candidate_count"], first_work["accepted_item_count"] + first_work["rejected_item_count"])

    def test_window_planner_keeps_tail_without_redundant_window(self) -> None:
        eligible = [{"segment_index": index} for index in range(32)]
        windows = plan_memory_windows(eligible)
        self.assertEqual([window["segment_indexes"] for window in windows], [list(range(15)), list(range(10, 25)), list(range(20, 32))])

    def test_normalize_rejects_unknown_fields_and_unselected_evidence(self) -> None:
        base_item = {
            "summary_zh_tw": "主播提到一件事。",
            "content_type": "persona_fact",
            "memory_level": "L2",
            "subject_role": "primary",
            "speech_mode": "direct_self_report",
            "temporal_scope": "this_stream",
            "evidence_segment_indexes": [1],
        }
        with self.assertRaisesRegex(ValueError, "unknown fields"):
            normalize_memory_payload(
                {"stream_summary_zh_tw": "摘要", "items": [{**base_item, "confidence_score": 0.9}]},
                source_key="sample",
                memory_artifact_path="data/memory/sample.memory.json",
                selected_segments=[{"segment_index": 1}],
            )
        with self.assertRaisesRegex(ValueError, "was not selected"):
            normalize_memory_payload(
                {"stream_summary_zh_tw": "摘要", "items": [{**base_item, "evidence_segment_indexes": [2]}]},
                source_key="sample",
                memory_artifact_path="data/memory/sample.memory.json",
                selected_segments=[{"segment_index": 1}],
            )

    def test_level_gates_force_external_l0_and_unsafe_l3_to_l2(self) -> None:
        payload = normalize_memory_payload(
            {
                "stream_summary_zh_tw": "摘要",
                "items": [
                    {
                        "summary_zh_tw": "觀眾說自己養過狗。",
                        "content_type": "external_content",
                        "memory_level": "L3",
                        "subject_role": "external",
                        "speech_mode": "quoted_external_statement",
                        "temporal_scope": "past",
                        "evidence_segment_indexes": [1],
                    },
                    {
                        "summary_zh_tw": "主播表示喜歡某食物。",
                        "content_type": "preference",
                        "memory_level": "L3",
                        "subject_role": "primary",
                        "speech_mode": "direct_self_report",
                        "temporal_scope": "current_period",
                        "evidence_segment_indexes": [2],
                    },
                    {
                        "summary_zh_tw": "主播轉述曾養過狗。",
                        "content_type": "autobiographical_episode",
                        "memory_level": "L3",
                        "subject_role": "primary",
                        "speech_mode": "paraphrase",
                        "temporal_scope": "past",
                        "evidence_segment_indexes": [3],
                    },
                ],
            },
            source_key="sample",
            memory_artifact_path="data/memory/sample.memory.json",
            selected_segments=[{"segment_index": 1}, {"segment_index": 2}, {"segment_index": 3}],
        )

        self.assertEqual(payload["items"][0]["memory_level"], "L0")
        self.assertNotIn("subject_id", payload["items"][0])
        self.assertEqual(payload["items"][1]["memory_level"], "L2")
        self.assertFalse(payload["items"][1]["needs_review"])
        self.assertEqual(payload["items"][2]["memory_level"], "L2")
        self.assertTrue(payload["items"][2]["needs_review"])

    def test_normalize_canonicalizes_unambiguous_model_subject_role_aliases(self) -> None:
        payload = normalize_memory_payload(
            {
                "stream_summary_zh_tw": "主播分享小時候養狗的經驗。",
                "items": [
                    {
                        "summary_zh_tw": "主播表示小時候曾養過狗。",
                        "content_type": "autobiographical_episode",
                        "memory_level": "L3",
                        "subject_role": "self",
                        "speech_mode": "direct_self_report",
                        "temporal_scope": "past",
                        "evidence_segment_indexes": [1],
                    },
                    {
                        "summary_zh_tw": "觀眾提到自己養過狗。",
                        "content_type": "external_content",
                        "memory_level": "L1",
                        "subject_role": "audience",
                        "speech_mode": "quoted_external_statement",
                        "temporal_scope": "past",
                        "evidence_segment_indexes": [2],
                    },
                ],
            },
            source_key="sample",
            memory_artifact_path="data/memory/sample.memory.json",
            selected_segments=[{"segment_index": 1}, {"segment_index": 2}],
        )

        self.assertEqual(payload["items"][0]["subject_role"], "primary")
        self.assertEqual(payload["items"][0]["subject_id"], "uruha_rushia")
        self.assertEqual(payload["items"][1]["subject_role"], "external")
        self.assertEqual(payload["items"][1]["memory_level"], "L0")


if __name__ == "__main__":
    unittest.main()
