"""讀取 rushia_wiki/rushia_ja_zh_vocab.json,輸出 8 條 auto-apply ASR 修正規則。

每條規則包含:錯誤 ja → 正確 ja、zh 說明、example_before/after。
同時記錄詞彙表中所有 ja 在語料中的命中次數。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any


VOCAB_PATH = Path("rushia_wiki/rushia_ja_zh_vocab.json")
DATA_ROOT = Path("data")


def strip_paren(s: str) -> str:
    """移除 () 或 （） 內的說明文字。"""
    return re.split(r"[（(]", s, maxsplit=1)[0].strip()


def extract_correct_ja(asr_zh: str) -> str:
    """從 ASR 誤辨條目的 zh 抽取出「正確的 ja」。

    例:
      "まどマギ（魔法少女まどか☆マギカ）ASR誤辨" → "まどマギ"
      "SAO / ソードアート・オンライン（刀劍神域）ASR誤辨" → "SAO"
      "APEX（Apex Legends）ASR誤辨" → "APEX"
      "鬼滅の刃 ASR誤辨" → "鬼滅の刃"
      "タグを決めます ASR誤辨" → "タグを決めます"
      "ネクロマンサー（死霊法師）ASR誤辨" → "ネクロマンサー"
      "アンデットさん（undead）ASR誤辨" → "アンデットさん"
      "資料さん（ゾンビ=屍體材料）ASR誤辨" → "資料さん"
    """
    s = asr_zh.split("ASR誤辨")[0].strip()
    # 移除尾巴的括弧說明
    s = re.sub(r"[（(][^）)]*[）)]\s*$", "", s).strip()
    return s


def build_asr_rules(vocab: list[dict[str, str]]) -> list[dict[str, Any]]:
    rules = []
    for v in vocab:
        zh = v.get("zh", "")
        if "ASR誤辨" not in zh:
            continue
        wrong_ja = strip_paren(v.get("ja", ""))
        right_ja = extract_correct_ja(zh)
        if not wrong_ja or not right_ja or wrong_ja == right_ja:
            continue
        # 為了保守,只在錯誤 ja 長度 >= 2 時啟用
        if len(wrong_ja) < 2:
            continue
        rules.append(
            {
                "rule_id": f"R{len(rules) + 1:03d}",
                "type": "asr_error",
                "wrong_ja": wrong_ja,
                "right_ja": right_ja,
                "zh_explanation": zh,
                "risk_level": "low",
                "auto_apply": True,
                "reason": "詞彙表明確登錄為 ASR 誤辨模式;以正確日文形態替換,語意不變。",
            }
        )
    return rules


def main() -> int:
    vocab = json.loads(VOCAB_PATH.read_text(encoding="utf-8"))
    rules = build_asr_rules(vocab)

    files = sorted(DATA_ROOT.rglob("*.json"))
    all_text = ""
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        for s in data.get("segments", []):
            t = s.get("text", "")
            if t:
                all_text += t + " "

    print(f"## 詞彙表 ASR 誤辨規則 (auto_apply=true):\n")
    for r in rules:
        r["hit_count"] = all_text.count(r["wrong_ja"])
        r["example_before"] = f"...{r['wrong_ja']}..."
        r["example_after"] = f"...{r['right_ja']}..."
        r["validation_after"] = f"text 中不再含 {r['wrong_ja']} (可重新 grep 驗證)"
    for r in rules:
        print(
            f"  {r['rule_id']}  {r['wrong_ja']:12s} → {r['right_ja']:20s}  命中 {r['hit_count']}x  ({r['zh_explanation']})"
        )
    print(f"\n總規則數: {len(rules)}")
    print(f"ASR 規則總命中次數: {sum(r['hit_count'] for r in rules)}")

    # 寫出
    out = Path("reports/asr_rules.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已寫入: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
