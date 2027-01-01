from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rushia_memory.memory_tagger.artifacts import build_stream_memory_artifact
from rushia_memory.memory_tagger.opencode import organize_stream_memory, normalize_memory_payload, plan_memory_windows
from rushia_memory.translation.artifacts import build_bilingual_artifact
from rushia_memory.translation.opencode import create_client_from_env, create_memory_client_from_env


class _CapturingClient:
    def __init__(self, response: dict) -> None:
        self.responses = response if isinstance(response, list) else [response]
        self.max_tokens = 4096
        self.messages: list[dict[str, str]] = []
        self.requests: list[list[dict[str, str]]] = []
        self.max_token_requests: list[int] = []

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 2048) -> dict:
        self.messages = messages
        self.requests.append(messages)
        self.max_token_requests.append(max_tokens)
        return self.responses.pop(0)


class RushiaMemoryLlmContractTests(unittest.TestCase):
    def test_translation_uses_sliding_context_but_returns_one_target_per_segment(self) -> None:
        client = _CapturingClient(
            [
                {"zh_tw_text": f"譯文 {index}", "translation_status": "ok"}
                for index in range(5)
            ]
        )
        selected_segments = [
            {
                "segment_index": index,
                "segment_uid": f"segment-{index}",
                "timestamp": {"start": index, "end": index + 1},
                "text": f"日文 {index}",
                "raw_text": f"原始日文 {index}",
            }
            for index in range(5)
        ]

        artifact = build_bilingual_artifact(
            {
                "source_path": "data/cleaned/sample.json",
                "input_fingerprint": "sha256:context-window",
                "selected_segments": selected_segments,
            },
            {"glossary": []},
            client=client,  # type: ignore[arg-type]
        )

        payloads = [json.loads(request[1]["content"]) for request in client.requests]
        self.assertEqual([payload["target_segment"]["segment_index"] for payload in payloads], list(range(5)))
        self.assertEqual(
            [[segment["segment_index"] for segment in payload["context_segments"]] for payload in payloads],
            [[0, 1, 2], [0, 1, 2, 3], [0, 1, 2, 3, 4], [1, 2, 3, 4], [2, 3, 4]],
        )
        self.assertTrue(all(set(payload) == {"required_schema", "glossary_hits", "target_segment", "context_segments"} for payload in payloads))
        self.assertEqual([segment["zh_tw_text"] for segment in artifact["segments"]], [f"譯文 {index}" for index in range(5)])
        self.assertIn("只翻譯 target_segment", client.requests[2][0]["content"])

    def test_memory_client_uses_memory_controls_and_falls_back_to_translation_controls(self) -> None:
        fallback_env = {
            "OPENCODE_GO_API_KEY": "test-key",
            "TRANSLATION_MODEL": "translation-model",
            "TRANSLATION_THINKING": "disabled",
            "TRANSLATION_TIMEOUT": "321",
            "TRANSLATION_MAX_TOKENS": "6543",
        }
        with patch("rushia_memory.translation.opencode.load_dotenv"), patch.dict(os.environ, fallback_env, clear=True):
            translation_client = create_client_from_env()
            memory_client = create_memory_client_from_env()

        self.assertEqual(translation_client.model, "translation-model")
        self.assertEqual(memory_client.model, "translation-model")
        self.assertEqual(memory_client.timeout, 321.0)
        self.assertEqual(memory_client.max_tokens, 6543)
        self.assertEqual(translation_client.temperature, 0.0)
        self.assertEqual(memory_client.temperature, 0.0)

        memory_env = {
            **fallback_env,
            "MEMORY_MODEL": "memory-model",
            "MEMORY_THINKING": "enabled",
            "MEMORY_TIMEOUT": "456",
            "MEMORY_MAX_TOKENS": "7654",
            "MEMORY_TEMPERATURE": "0.25",
        }
        with patch("rushia_memory.translation.opencode.load_dotenv"), patch.dict(os.environ, memory_env, clear=True):
            memory_client = create_memory_client_from_env()

        self.assertEqual(memory_client.model, "memory-model")
        self.assertEqual(memory_client.thinking, "enabled")
        self.assertEqual(memory_client.timeout, 456.0)
        self.assertEqual(memory_client.max_tokens, 7654)
        self.assertEqual(memory_client.temperature, 0.25)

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
                "input_text_policy",
                "relationship_policy",
                "deterministic_defaults",
                "segments",
            },
        )
        self.assertEqual([segment["segment_index"] for segment in user_payload["segments"]], [12])
        self.assertIn("ja_raw_text", user_payload["segments"][0])
        self.assertNotIn("known_traits", client.messages[1]["content"])
        self.assertIn("不可因為只擷取重點而遺失", client.messages[0]["content"])
        self.assertIn("不可捏造人物關係", client.messages[0]["content"])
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
                "ja_raw_text": "原" * (601 if index == 0 else 1),
                "zh_tw_text": "中" * (501 if index == 0 else 1),
                "translation_status": "ok",
            }
            for index in range(32)
        ]
        def response(indexes):
            return {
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
        self.assertEqual(client.max_token_requests, [4096, 4096, 4096])
        self.assertEqual(
            [[segment["segment_index"] for segment in json.loads(request[1]["content"])["segments"]] for request in client.requests],
            [list(range(15)), list(range(10, 25)), list(range(20, 32))],
        )
        first_prompt_segments = json.loads(client.requests[0][1]["content"])["segments"]
        self.assertEqual(len(first_prompt_segments[0]["ja_text"]), 501)
        self.assertEqual(len(first_prompt_segments[0]["ja_raw_text"]), 601)
        self.assertEqual(len(first_prompt_segments[0]["zh_tw_text"]), 501)
        self.assertNotIn("max_items", client.requests[0][1]["content"])
        self.assertEqual(payload["selected_segment_count"], 32)
        self.assertEqual(payload["unprocessed_segment_count"], 0)
        self.assertEqual(len(payload["items"]), 42)
        self.assertEqual(len({item["memory_id"] for item in payload["items"]}), 42)
        self.assertEqual(resumed_client.requests, [])
        self.assertEqual(resumed["items"], payload["items"])
        self.assertEqual(len(work_artifacts), 3)
        self.assertEqual(first_work["truncated_segment_count"], 0)
        self.assertEqual(first_work["truncation"][0]["ja_text_sent_chars"], 501)
        self.assertEqual(first_work["truncation"][0]["ja_raw_text_sent_chars"], 601)
        self.assertFalse(first_work["truncation"][0]["ja_text_truncated"])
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

    def test_relationship_claim_requires_explicit_source_evidence(self) -> None:
        payload = normalize_memory_payload(
            {
                "stream_summary_zh_tw": "窗口摘要",
                "items": [
                    {
                        "summary_zh_tw": "主播與某人是親密朋友。",
                        "content_type": "social_relation",
                        "memory_level": "L2",
                        "subject_role": "primary",
                        "speech_mode": "direct_statement",
                        "temporal_scope": "this_stream",
                        "evidence_segment_indexes": [1],
                    }
                ],
            },
            source_key="sample",
            memory_artifact_path="data/memory/sample.memory.json",
            selected_segments=[
                {
                    "segment_index": 1,
                    "ja_text": "今日は水を飲んだ。",
                    "ja_raw_text": "今日は水を飲んだ。",
                    "zh_tw_text": "今天喝了水。",
                }
            ],
            reject_invalid_items=True,
        )

        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["rejected_items"], [{"ordinal": 0, "reason_code": "relationship_evidence_missing"}])

    def test_memory_id_ignores_generated_summary_drift(self) -> None:
        base_item = {
            "content_type": "autobiographical_episode",
            "memory_level": "L3",
            "subject_role": "primary",
            "speech_mode": "direct_self_report",
            "temporal_scope": "past",
            "evidence_segment_indexes": [1],
        }
        selected_segments = [
            {
                "segment_index": 1,
                "ja_text": "子供の頃犬を飼っていた。",
                "ja_raw_text": "子供の頃犬を飼っていた。",
                "zh_tw_text": "小時候養過狗。",
            }
        ]
        first = normalize_memory_payload(
            {"stream_summary_zh_tw": "摘要", "items": [{**base_item, "summary_zh_tw": "主播小時候養過狗。"}]},
            source_key="sample",
            memory_artifact_path="data/memory/sample.memory.json",
            selected_segments=selected_segments,
        )
        second = normalize_memory_payload(
            {"stream_summary_zh_tw": "摘要", "items": [{**base_item, "summary_zh_tw": "主播童年曾經飼養過狗。"}]},
            source_key="sample",
            memory_artifact_path="data/memory/sample.memory.json",
            selected_segments=selected_segments,
        )

        self.assertEqual(first["items"][0]["memory_id"], second["items"][0]["memory_id"])

    def test_temporal_fields_without_source_year_are_not_persisted(self) -> None:
        payload = normalize_memory_payload(
            {
                "stream_summary_zh_tw": "摘要",
                "items": [
                    {
                        "summary_zh_tw": "主播分享童年經驗。",
                        "content_type": "autobiographical_episode",
                        "memory_level": "L2",
                        "subject_role": "primary",
                        "speech_mode": "direct_self_report",
                        "temporal_scope": "past",
                        "valid_from": "2025-04-05",
                        "evidence_segment_indexes": [1],
                    }
                ],
            },
            source_key="sample",
            memory_artifact_path="data/memory/sample.memory.json",
            selected_segments=[
                {
                    "segment_index": 1,
                    "ja_text": "子供の頃の話です。",
                    "ja_raw_text": "子供の頃の話です。",
                    "zh_tw_text": "這是童年時的故事。",
                }
            ],
        )

        self.assertNotIn("valid_from", payload["items"][0])
        self.assertTrue(payload["items"][0]["needs_review"])


if __name__ == "__main__":
    unittest.main()
