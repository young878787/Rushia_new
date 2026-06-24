import unittest

from rushia_transcribe.asr import clean_asr_text, clean_asr_text_with_reason


class CleanAsrTextTests(unittest.TestCase):
    def test_strips_vllm_asr_wrapper_prefix(self) -> None:
        text = "language Japanese<asr_text>ね、こんな時間に来てくれてありがとう。"

        self.assertEqual(
            clean_asr_text(text),
            "ね、こんな時間に来てくれてありがとう。",
        )

    def test_strips_vllm_asr_wrapper_prefix_for_any_language(self) -> None:
        self.assertEqual(
            clean_asr_text("language English<asr_text>Hello there."),
            "Hello there.",
        )

    def test_strips_asr_text_tags(self) -> None:
        self.assertEqual(
            clean_asr_text("<asr_text>こんにちは。</asr_text>"),
            "こんにちは。",
        )

    def test_strips_language_prefix_without_tag(self) -> None:
        self.assertEqual(
            clean_asr_text("language Japanese こんばんは。"),
            "こんばんは。",
        )

    def test_rejects_prompt_leak(self) -> None:
        self.assertIsNone(
            clean_asr_text("常見專有名詞與用語，聽到相近發音時請優先使用以下日文表記")
        )

    def test_reports_detail_for_prompt_leak(self) -> None:
        cleaned, reason, detail = clean_asr_text_with_reason(
            "language English<asr_text>常見専有名詞与用語"
        )

        self.assertIsNone(cleaned)
        self.assertEqual(reason, "prompt_leak_detected")
        self.assertIsNotNone(detail)
        self.assertIn("raw_excerpt='language English<asr_text>常見専有名詞与用語'", detail)
        self.assertIn("cleaned_excerpt='常見専有名詞与用語'", detail)

    def test_reports_detail_for_empty_after_cleanup(self) -> None:
        cleaned, reason, detail = clean_asr_text_with_reason(
            "language Japanese<asr_text>"
        )

        self.assertIsNone(cleaned)
        self.assertEqual(reason, "empty_after_cleanup")
        self.assertIsNotNone(detail)
        self.assertIn("cleaned_len=0", detail)

    def test_rejects_empty_text(self) -> None:
        self.assertIsNone(clean_asr_text("   "))


if __name__ == "__main__":
    unittest.main()
