from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

from rushia_memory.translation.llm import TranslationMemoryClient, TranslationMemoryResponseError
from rushia_model import ModelSettings, load_model_settings, post_chat, strip_thinking
from rushia_rag_eval.dataset.llm_client import QuestionClient, QuestionResponseError
from rushia_transcribe.punctuation import add_punctuation

URL = "http://gpu-host:8000/v1/chat/completions"


def _response(**message: str) -> MagicMock:
    response = MagicMock()
    response.json.return_value = {"choices": [{"message": message, "finish_reason": "stop"}]}
    return response


class ModelSettingsTests(unittest.TestCase):
    def _load(self, env: dict[str, str]) -> ModelSettings:
        with patch("rushia_model.load_dotenv"), patch.dict(os.environ, env, clear=True):
            return load_model_settings()

    def test_base_url_works_with_or_without_v1_and_key_is_optional(self) -> None:
        for base_url in ("http://gpu-host:8000", "http://gpu-host:8000/v1", "http://gpu-host:8000/v1/"):
            settings = self._load({"MODEL_BASE_URL": base_url, "MODEL_NAME": "m"})
            self.assertEqual((settings.url, settings.api_key, settings.model), (URL, "", "m"))

    def test_missing_settings_are_named_and_old_keys_are_ignored(self) -> None:
        with self.assertRaisesRegex(ValueError, "MODEL_BASE_URL, MODEL_NAME"):
            self._load({"OPENCODE_GO_API_KEY": "old", "TRANSLATION_MODEL": "old", "LLM_MODEL": "lightrag"})


class ThinkingFilterTests(unittest.TestCase):
    def test_strip_thinking(self) -> None:
        for raw, expected in (
            ("本文", "本文"),
            ("<think>考え\n中</think>\n本文", "本文"),
            ("考え中</think>本文", "本文"),
            ("<think>a</think>本文<think>b</think>", "本文"),
            ("<think>途中で切れた", ""),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(strip_thinking(raw), expected)

    def test_request_disables_thinking_and_omits_empty_key(self) -> None:
        args = {"url": URL, "model": "m", "messages": [], "temperature": 0.0, "max_tokens": 8, "timeout": 5.0}
        with patch("rushia_model.requests.post", return_value=_response(content="ok")) as post:
            post_chat(api_key="", **args)
            self.assertNotIn("Authorization", post.call_args.kwargs["headers"])
            post_chat(api_key="k", **args)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer k")
        self.assertEqual(post.call_args.kwargs["json"]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(post.call_args.kwargs["timeout"], 5.0)

    def test_every_client_drops_thinking_from_the_answer(self) -> None:
        memory = TranslationMemoryClient(api_key="", url=URL, model="m")
        question = QuestionClient(api_key="", url=URL, model="m")
        reply = _response(content='<think>{"a": 0}</think>{"a": 1}')
        with patch("rushia_model.requests.post", return_value=reply):
            self.assertEqual(memory.chat_json([]), {"a": 1})
            self.assertEqual(question.chat_json([], max_tokens=8), {"a": 1})
        with patch("rushia_model.requests.post", return_value=_response(content="<think>考え</think>今日は、晴れ。")):
            punctuated = add_punctuation("今日は晴れです", ModelSettings(URL, "", "m"), max_retries=0)
        self.assertEqual(punctuated, "今日は、晴れ。")

    def test_reasoning_field_is_never_used_as_the_answer(self) -> None:
        reply = _response(content="", reasoning_content='{"a": 1}', reasoning='{"a": 1}')
        with patch("rushia_model.requests.post", return_value=reply):
            with self.assertRaises(TranslationMemoryResponseError) as caught:
                TranslationMemoryClient(api_key="", url=URL, model="m").chat_json([])
            with self.assertRaises(QuestionResponseError):
                QuestionClient(api_key="", url=URL, model="m").chat_json([], max_tokens=8)
        self.assertEqual(caught.exception.diagnostics["failure_kind"], "empty_content")


if __name__ == "__main__":
    unittest.main()
