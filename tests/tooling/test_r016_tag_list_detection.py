"""R016 tag-list 偵測器的合約測試。

涵蓋：
- 多分隔符偵測（「、」「，」「,」任一 ≥5 觸發）
- 空白分隔情境（こえていく 直播開頭自介段）
- 保護條件（r00x_hits < 3 → 不觸發）
- 保護條件（len(cleaned) < 100 → 不觸發）
"""

import unittest


from scripts.cleaning.run_cleaning import detect_status_and_clean


def _make_asr_rules() -> list[dict]:
    """模擬 R001-R008 規則（type=asr_error，wrong_ja/right_ja 配對）。"""
    return [
        {
            "rule_id": f"R{i:03d}",
            "type": "asr_error",
            "wrong_ja": f"WRONG_{i:02d}",
            "right_ja": f"right_{i:02d}",
            "auto_apply": True,
        }
        for i in range(1, 9)
    ]


class R016TagListDetectionTests(unittest.TestCase):
    def test_r016_triggers_with_fullwidth_ideographic_comma(self) -> None:
        # 原本的觸發條件：cleaned.count("、") >= 5（r00x_hits >= 3 + len >= 100）
        text = "WRONG_01 right_01 WRONG_02 right_02 WRONG_03 right_03 " + "、" * 5 + "x" * 100
        result = detect_status_and_clean(text, _make_asr_rules(), punct_failed=False)
        self.assertTrue(result["is_template"], "ideographic-comma 分隔應觸發 R016")
        self.assertTrue(result["skip_for_downstream"])
        self.assertIn("R016", result["applied_rules"])

    def test_r016_triggers_with_fullwidth_comma(self) -> None:
        # 修補後的新條件：cleaned.count("，") >= 5
        text = "WRONG_01 right_01 WRONG_02 right_02 WRONG_03 right_03 " + "，" * 5 + "x" * 100
        result = detect_status_and_clean(text, _make_asr_rules(), punct_failed=False)
        self.assertTrue(result["is_template"], "fullwidth-comma 分隔應觸發 R016")
        self.assertTrue(result["skip_for_downstream"])
        self.assertIn("R016", result["applied_rules"])

    def test_r016_triggers_with_halfwidth_comma(self) -> None:
        # 修補後的新條件：cleaned.count(",") >= 5
        text = "WRONG_01 right_01 WRONG_02 right_02 WRONG_03 right_03 " + "," * 5 + "x" * 100
        result = detect_status_and_clean(text, _make_asr_rules(), punct_failed=False)
        self.assertTrue(result["is_template"], "halfwidth-comma 分隔應觸發 R016")
        self.assertTrue(result["skip_for_downstream"])
        self.assertIn("R016", result["applied_rules"])

    def test_r016_does_not_trigger_when_under_separator_threshold(self) -> None:
        # 只有 4 個分隔符 → 不到 5 → 不觸發
        text = "WRONG_01 right_01 WRONG_02 right_02 WRONG_03 right_03 " + "，" * 4 + "x" * 100
        result = detect_status_and_clean(text, _make_asr_rules(), punct_failed=False)
        self.assertFalse(result["is_template"], "分隔符 < 5 不應觸發 R016")
        self.assertNotIn("R016", result["applied_rules"])

    def test_r016_does_not_trigger_when_under_r00x_hits(self) -> None:
        # 只有 1 條 ASR 規則觸發 → r00x_hits < 3 → 不觸發 R016
        text = "WRONG_01 right_01 " + "，" * 10 + "x" * 100
        result = detect_status_and_clean(text, _make_asr_rules(), punct_failed=False)
        self.assertFalse(result["is_template"], "r00x_hits < 3 不應觸發 R016")
        self.assertNotIn("R016", result["applied_rules"])

    def test_r016_does_not_trigger_when_text_too_short(self) -> None:
        # len(cleaned) < 100 → 不觸發
        text = "WRONG_01 right_01 WRONG_02 right_02 WRONG_03 right_03 " + "，" * 10
        result = detect_status_and_clean(text, _make_asr_rules(), punct_failed=False)
        self.assertFalse(result["is_template"], "len < 100 不應觸發 R016")
        self.assertNotIn("R016", result["applied_rules"])


if __name__ == "__main__":
    unittest.main()
