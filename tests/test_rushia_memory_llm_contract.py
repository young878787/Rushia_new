import os
import json
import unittest
from unittest.mock import patch

from rushia_memory.memory_tagger.opencode import (
    MAX_MEMORY_ATOMIC_NOTES,
    MAX_MEMORY_CLAIM_CHARS,
    MAX_MEMORY_EVENTS,
    MAX_MEMORY_ITEMS,
    MAX_MEMORY_PROMPT_TEXT_CHARS,
    tag_stream_memory,
    normalize_memory_payload,
)
from rushia_memory.translation.opencode import (
    TranslationMemoryClient,
    TranslationMemoryResponseError,
    create_client_from_env,
    translate_segment,
)


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _CapturingMemoryClient:
    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []
        self.max_tokens = 0

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 2048) -> dict:
        self.messages = messages
        self.max_tokens = max_tokens
        return {
            "atomic_notes": [
                {
                    "note_id": "model-note-0",
                    "subject": "uruha_rushia",
                    "predicate": "mentions",
                    "object": "stream topic",
                    "claim_zh_tw": "潤羽露西亞提到直播主題。",
                    "support_level": "explicit",
                    "confidence_score": 0.9,
                    "evidence_refs": [{"segment_index": 0}],
                }
            ],
            "event_items": [],
            "memory_items": [
                {
                    "title": "直播主題",
                    "summary_zh_tw": "潤羽露西亞提到直播主題。",
                    "atomic_note_ids": ["model-note-0"],
                }
            ],
        }


class RushiaMemoryLlmContractTests(unittest.TestCase):
    def test_memory_ids_are_deterministic_and_do_not_trust_model_ids(self) -> None:
        payload = {
            "atomic_notes": [
                {
                    "note_id": "model-note",
                    "subject": "uruha_rushia",
                    "predicate": "has_role",
                    "object": "necromancer",
                    "claim_zh_tw": "露西亞是死靈法師。",
                    "support_level": "explicit",
                    "confidence_score": 0.9,
                    "evidence_refs": [{"segment_index": 0}],
                }
            ],
            "event_items": [
                {
                    "event_id": "model-event",
                    "title": "自我介紹",
                    "summary_zh_tw": "提到角色設定。",
                    "related_note_ids": ["model-note"],
                }
            ],
            "memory_items": [
                {
                    "memory_id": "model-memory",
                    "category": "stable_profile",
                    "title": "死靈法師設定",
                    "summary_zh_tw": "露西亞以死靈法師設定介紹自己。",
                    "atomic_note_ids": ["model-note"],
                    "related_event_ids": ["model-event"],
                }
            ],
        }

        normalized_a = normalize_memory_payload(payload, "sample")
        normalized_b = normalize_memory_payload(payload, "sample")

        self.assertEqual(normalized_a, normalized_b)
        self.assertNotEqual(normalized_a["atomic_notes"][0]["note_id"], "model-note")
        self.assertNotEqual(normalized_a["event_items"][0]["event_id"], "model-event")
        self.assertNotEqual(normalized_a["memory_items"][0]["memory_id"], "model-memory")
        self.assertEqual(
            normalized_a["event_items"][0]["related_note_ids"],
            [normalized_a["atomic_notes"][0]["note_id"]],
        )
        self.assertEqual(
            normalized_a["memory_items"][0]["atomic_note_ids"],
            [normalized_a["atomic_notes"][0]["note_id"]],
        )
        self.assertEqual(
            normalized_a["memory_items"][0]["related_event_ids"],
            [normalized_a["event_items"][0]["event_id"]],
        )

    def test_translation_client_requires_shared_opencode_key(self) -> None:
        with (
            patch("rushia_memory.translation.opencode.load_dotenv", lambda: None),
            patch.dict(os.environ, {}, clear=True),
        ):
            with self.assertRaisesRegex(ValueError, "OPENCODE_GO_API_KEY"):
                create_client_from_env()

    def test_translation_client_uses_shared_url_and_translation_model(self) -> None:
        with (
            patch("rushia_memory.translation.opencode.load_dotenv", lambda: None),
            patch.dict(
                os.environ,
                {
                    "OPENCODE_GO_API_KEY": "shared-key",
                    "OPENCODE_GO_CHAT_COMPLETIONS_URL": "https://example.test/v1/chat/completions",
                    "TRANSLATION_MODEL": "translation-model",
                    "TRANSLATION_THINKING": "disabled",
                    "TRANSLATION_TIMEOUT": "123",
                    "TRANSLATION_MAX_TOKENS": "2345",
                },
                clear=True,
            ),
        ):
            client = create_client_from_env()

        self.assertEqual(client.api_key, "shared-key")
        self.assertEqual(client.url, "https://example.test/v1/chat/completions")
        self.assertEqual(client.model, "translation-model")
        self.assertEqual(client.timeout, 123.0)
        self.assertEqual(client.max_tokens, 2345)

    def test_translate_segment_captures_reasoning_when_content_is_empty(self) -> None:
        client = TranslationMemoryClient(
            api_key="test-key",
            url="https://example.test/v1/chat/completions",
            model="deepseek-v4-pro",
            thinking="enabled",
        )
        payload = {
            "id": "resp-empty",
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": '{"zh_tw_text":"這段其實在 reasoning","translation_status":"ok"}',
                    },
                }
            ],
        }

        with patch("rushia_memory.translation.opencode.requests.post", return_value=_FakeResponse(payload)):
            result = translate_segment(
                client,
                {
                    "segment_index": 7,
                    "segment_uid": "sample-s0007",
                    "text": "るしあです。",
                    "raw_text": "るしあです。",
                },
                glossary_hits=[],
            )

        self.assertEqual(result["zh_tw_text"], "這段其實在 reasoning")
        self.assertEqual(result["translation_status"], "ok")
        drained = client.drain_response_failures()
        self.assertEqual(drained, [])

    def test_chat_json_parse_failure_exposes_finish_reason_and_raw_content(self) -> None:
        client = TranslationMemoryClient(
            api_key="test-key",
            url="https://example.test/v1/chat/completions",
            model="deepseek-v4-flash",
            thinking="disabled",
        )
        payload = {
            "id": "resp-bad-json",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": '{"zh_tw_text":"露西亞"',
                    },
                }
            ],
        }

        with patch("rushia_memory.translation.opencode.requests.post", return_value=_FakeResponse(payload)):
            with self.assertRaises(TranslationMemoryResponseError) as ctx:
                client.chat_json([{"role": "user", "content": "translate this"}])

        exc = ctx.exception
        self.assertIn("finish_reason=stop", str(exc))
        self.assertEqual(exc.diagnostics["failure_kind"], "json_decode_error")
        self.assertEqual(exc.diagnostics["finish_reason"], "stop")
        self.assertEqual(exc.diagnostics["content_before_parse"], '{"zh_tw_text":"露西亞"')
        self.assertEqual(exc.diagnostics["parse_candidate"], '{"zh_tw_text":"露西亞"')
        self.assertEqual(exc.diagnostics["raw_message"]["content"], '{"zh_tw_text":"露西亞"')

    def test_normalize_memory_payload_rewrites_non_canonical_primary_name(self) -> None:
        payload = {
            "atomic_notes": [
                {
                    "note_id": "model-note",
                    "subject": "uruha_rushia",
                    "predicate": "has_role",
                    "object": "necromancer",
                    "claim_zh_tw": "露西婭是死靈法師。",
                    "support_level": "explicit",
                    "confidence_score": 0.9,
                    "evidence_refs": [{"segment_index": 0}],
                }
            ],
            "event_items": [
                {
                    "event_id": "model-event",
                    "title": "露西婭自我介紹",
                    "summary_zh_tw": "露西婭提到角色設定。",
                    "related_note_ids": ["model-note"],
                }
            ],
            "memory_items": [
                {
                    "category": "stable_profile",
                    "title": "露西婭的死靈法師設定",
                    "summary_zh_tw": "露西婭以死靈法師設定介紹自己。",
                    "atomic_note_ids": ["model-note"],
                    "related_event_ids": ["model-event"],
                }
            ],
        }

        normalized = normalize_memory_payload(payload, "sample")

        self.assertIn("潤羽露西亞", normalized["atomic_notes"][0]["claim_zh_tw"])
        self.assertNotIn("露西婭", normalized["atomic_notes"][0]["claim_zh_tw"])
        self.assertIn("潤羽露西亞", normalized["event_items"][0]["title"])
        self.assertIn("潤羽露西亞", normalized["memory_items"][0]["summary_zh_tw"])

    def test_tag_stream_memory_prompt_declares_limits_and_bounds_segments(self) -> None:
        client = _CapturingMemoryClient()
        long_text = "るしあ" * 300
        bilingual = {
            "source_path": "sample.json",
            "input_fingerprint": "sha256:test",
            "segments": [
                {
                    "segment_index": 0,
                    "timestamp": {"start": "0", "end": "1"},
                    "ja_text": long_text,
                    "ja_raw_text": long_text,
                    "zh_tw_text": "潤羽露西亞" * 300,
                    "translation_status": "ok",
                },
                {
                    "segment_index": 1,
                    "timestamp": {"start": "1", "end": "2"},
                    "ja_text": "ありがとう" * 40,
                    "zh_tw_text": "謝謝" * 40,
                    "translation_status": "ok",
                    "source_cleaning": {
                        "memory_guard": {
                            "markers": ["gratitude_dense", "low_memory_value"],
                            "skip_for_memory": True,
                        }
                    },
                },
            ],
        }

        tag_stream_memory(
            client,  # type: ignore[arg-type]
            bilingual,
            {"summary_zh_tw": "sample", "key_topics": [], "event_candidate_ids": []},
            {
                "glossary": [],
                "known_events": [],
                "known_traits": [],
                "known_relationships": [{"subject_entity_id": "uruha_rushia", "object_entity_id": "houshou_marine"}],
                "canonical_entities": [],
                "alias_map": {},
            },
        )

        system_prompt = client.messages[0]["content"]
        user_payload = json.loads(client.messages[1]["content"])
        self.assertIn(f"atomic_notes 最多 {MAX_MEMORY_ATOMIC_NOTES} 筆", system_prompt)
        self.assertIn("object_entity_id machine ID", system_prompt)
        self.assertEqual(user_payload["output_limits"]["atomic_notes"], MAX_MEMORY_ATOMIC_NOTES)
        self.assertEqual(user_payload["output_limits"]["event_items"], MAX_MEMORY_EVENTS)
        self.assertEqual(user_payload["output_limits"]["memory_items"], MAX_MEMORY_ITEMS)
        self.assertEqual([item["segment_index"] for item in user_payload["segments"]], [0])
        self.assertNotIn("ja_raw_text", user_payload["segments"][0])
        self.assertLessEqual(len(user_payload["segments"][0]["ja_text"]), MAX_MEMORY_PROMPT_TEXT_CHARS)
        self.assertLessEqual(len(user_payload["segments"][0]["zh_tw_text"]), MAX_MEMORY_PROMPT_TEXT_CHARS)
        self.assertEqual(
            user_payload["context_pack_excerpt"]["known_relationships"],
            [{"subject_entity_id": "uruha_rushia", "object_entity_id": "houshou_marine"}],
        )
        self.assertIn("object_entity_id", user_payload["required_schema"]["atomic_notes"][0])
        self.assertEqual(user_payload["required_schema"]["memory_items"][0]["category"], "stable_profile")

    def test_normalize_memory_payload_clamps_counts_and_text_lengths(self) -> None:
        payload = {
            "atomic_notes": [
                {
                    "note_id": f"model-note-{index}",
                    "subject": "uruha_rushia",
                    "predicate": "mentions",
                    "object": f"topic-{index}",
                    "claim_zh_tw": "露西婭" + ("很長" * 100),
                    "support_level": "explicit",
                    "confidence_score": 0.9,
                    "evidence_refs": [{"segment_index": index}],
                }
                for index in range(MAX_MEMORY_ATOMIC_NOTES + 3)
            ],
            "event_items": [
                {
                    "event_id": f"model-event-{index}",
                    "title": f"事件 {index}",
                    "summary_zh_tw": "摘要" * 100,
                    "related_note_ids": [f"model-note-{index}"],
                }
                for index in range(MAX_MEMORY_EVENTS + 3)
            ],
            "memory_items": [
                {
                    "title": f"記憶 {index}",
                    "summary_zh_tw": "摘要" * 100,
                    "atomic_note_ids": [f"model-note-{index}"],
                    "related_event_ids": [f"model-event-{index}"],
                }
                for index in range(MAX_MEMORY_ITEMS + 3)
            ],
        }

        normalized = normalize_memory_payload(payload, "sample")

        self.assertEqual(len(normalized["atomic_notes"]), MAX_MEMORY_ATOMIC_NOTES)
        self.assertEqual(len(normalized["event_items"]), MAX_MEMORY_EVENTS)
        self.assertEqual(len(normalized["memory_items"]), MAX_MEMORY_ITEMS)
        self.assertLessEqual(len(normalized["atomic_notes"][0]["claim_zh_tw"]), MAX_MEMORY_CLAIM_CHARS)
        self.assertNotIn("露西婭", normalized["atomic_notes"][0]["claim_zh_tw"])
        note_ids = {item["note_id"] for item in normalized["atomic_notes"]}
        for memory in normalized["memory_items"]:
            for note_id in memory["atomic_note_ids"]:
                self.assertIn(note_id, note_ids)

    def test_normalize_memory_payload_normalizes_unknown_category_to_uncertain(self) -> None:
        payload = {
            "atomic_notes": [
                {
                    "note_id": "model-note",
                    "subject": "uruha_rushia",
                    "predicate": "mentions",
                    "object": "stream topic",
                    "claim_zh_tw": "潤羽露西亞提到直播主題。",
                    "support_level": "explicit",
                    "confidence_score": 0.9,
                    "evidence_refs": [{"segment_index": 0}],
                }
            ],
            "memory_items": [
                {
                    "category": "self_intro",
                    "title": "直播主題",
                    "summary_zh_tw": "潤羽露西亞提到直播主題。",
                    "atomic_note_ids": ["model-note"],
                }
            ],
        }

        normalized = normalize_memory_payload(payload, "sample")

        self.assertEqual(normalized["memory_items"][0]["category"], "uncertain")
        self.assertTrue(normalized["memory_items"][0]["needs_review"])

    def test_normalize_memory_payload_canonicalizes_related_entity_ids(self) -> None:
        payload = {
            "atomic_notes": [
                {
                    "note_id": "model-note",
                    "subject": "潤羽露西亞",
                    "predicate": "提到",
                    "object": "寶鐘瑪琳",
                    "claim_zh_tw": "潤羽露西亞提到寶鐘瑪琳。",
                    "support_level": "explicit",
                    "confidence_score": 0.9,
                    "evidence_refs": [{"segment_index": 0}],
                    "related_entities": ["寶鐘瑪琳"],
                }
            ],
            "event_items": [
                {
                    "event_id": "model-event",
                    "title": "談論寶鐘瑪琳",
                    "summary_zh_tw": "潤羽露西亞談到寶鐘瑪琳。",
                    "related_note_ids": ["model-note"],
                    "related_entities": ["寶鐘瑪琳"],
                }
            ],
            "memory_items": [
                {
                    "category": "relationship",
                    "title": "與寶鐘瑪琳的互動",
                    "summary_zh_tw": "潤羽露西亞提到寶鐘瑪琳。",
                    "support_level": "explicit",
                    "confidence_score": 0.9,
                    "atomic_note_ids": ["model-note"],
                    "related_event_ids": ["model-event"],
                    "related_entities": ["寶鐘瑪琳"],
                }
            ],
        }

        normalized = normalize_memory_payload(payload, "sample")

        self.assertEqual(normalized["atomic_notes"][0]["subject"], "uruha_rushia")
        self.assertEqual(normalized["atomic_notes"][0]["related_entities"], ["houshou_marine"])
        self.assertEqual(normalized["event_items"][0]["participant_entity_ids"], ["houshou_marine", "uruha_rushia"])
        self.assertEqual(normalized["memory_items"][0]["related_entities"], ["houshou_marine"])
        self.assertTrue(normalized["memory_items"][0]["needs_review"])
        self.assertFalse(normalized["memory_items"][0]["graph_ready"])


if __name__ == "__main__":
    unittest.main()
