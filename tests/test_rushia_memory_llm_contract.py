import os
import unittest
from unittest.mock import patch

from rushia_memory.memory_tagger.opencode import normalize_memory_payload
from rushia_memory.translation.opencode import create_client_from_env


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
        with patch("rushia_memory.translation.opencode.load_dotenv", lambda: None), patch.dict(os.environ, {}, clear=True):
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


if __name__ == "__main__":
    unittest.main()
