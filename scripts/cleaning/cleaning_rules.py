"""清洗規則：載入規則、日文標準化與單段狀態判定。"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

DATA_ROOT = Path("data/raw")
VOCAB_PATH = Path("rushia_wiki/rushia_ja_zh_vocab.json")
EXTENDED_VOCAB_PATH = Path("rushia_wiki/rushia_ja_zh_vocab_extended.json")

NAME_THANKS_RE = re.compile(
    r"[\u3040-\u30ff\u4e00-\u9fffA-Za-z0-9]{1,12}(ちゃん|君|さん)\s*[、,\s]*(?:ありがと[うぅ]?|有難う)"
)
SUPERCHAT_RE = re.compile(r"(赤|青|虹|白|ピンク|橙|黄|緑)?\s*(?:スパ|スパチャ|super\s?chat|にじスパ|虹スパ)")
PLACEHOLDER_RE = re.compile(r"^\s*(none|null|未提供|unknown)?\s*$", re.IGNORECASE)

# 日文標準化 regex
MULTI_WS_RE = re.compile(r"[ \u3000\t]{2,}")
LEADING_TRAILING_WS_RE = re.compile(r"^[\s\u3000]+|[\s\u3000]+$")
REPEATED_PUNCT_RE = re.compile(r"([。！？!?])\1{2,}")
FULLWIDTH_DIGIT_RE = re.compile(r"[\uFF10-\uFF19]+")
FULLWIDTH_UPPER_RE = re.compile(r"[\uFF21-\uFF3A]+")
FULLWIDTH_LOWER_RE = re.compile(r"[\uFF41-\uFF5A]+")


def normalize_japanese_text(text: str) -> tuple[str, dict[str, int]]:
    """日文標準化 (safe operations only):
      - 合併多個空白
      - 移除頭尾空白
      - 全形數字 → 半形 (e.g. 80万 stays, １００万 → 100万)
      - 全形英文字母 → 半形
      - 連續 3 個以上句末標點 → 2 個
    回傳 (normalized_text, stats)。
    """
    stats = {"whitespace_collapsed": 0, "fw_digits": 0, "fw_letters": 0, "punct_compressed": 0}
    if not text:
        return text, stats
    s = text
    # whitespace
    s, n = MULTI_WS_RE.subn(" ", s)
    stats["whitespace_collapsed"] = n
    s, n = LEADING_TRAILING_WS_RE.subn("", s)
    if n:
        stats["whitespace_collapsed"] += n
    # 全形數字
    s, n = FULLWIDTH_DIGIT_RE.subn(
        lambda m: str(
            int(
                m.group(0).translate(
                    str.maketrans("\uff10\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18\uff19", "0123456789")
                )
            )
        ),
        s,
    )
    stats["fw_digits"] = n
    # 全形大寫英文
    s, n = FULLWIDTH_UPPER_RE.subn(
        lambda m: m.group(0).translate(
            str.maketrans(
                "\uff21\uff22\uff23\uff24\uff25\uff26\uff27\uff28\uff29\uff2a\uff2b\uff2c\uff2d\uff2e\uff2f\uff30\uff31\uff32\uff33\uff34\uff35\uff36\uff37\uff38\uff39\uff3a",
                "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
            )
        ),
        s,
    )
    stats["fw_letters"] += n
    # 全形小寫英文
    s, n = FULLWIDTH_LOWER_RE.subn(
        lambda m: m.group(0).translate(
            str.maketrans(
                "\uff41\uff42\uff43\uff44\uff45\uff46\uff47\uff48\uff49\uff4a\uff4b\uff4c\uff4d\uff4e\uff4f\uff50\uff51\uff52\uff53\uff54\uff55\uff56\uff57\uff58\uff59\uff5a",
                "abcdefghijklmnopqrstuvwxyz",
            )
        ),
        s,
    )
    stats["fw_letters"] += n
    # 連續句末標點
    s, n = REPEATED_PUNCT_RE.subn(lambda m: m.group(1) * 2, s)
    stats["punct_compressed"] = n
    return s, stats


def load_all_rules() -> list[dict[str, Any]]:
    """載入原始 vocab 的 8 條 ASR 規則 + 擴展 vocab 的 9 條規則,共 17 條 (含 R015-R018 新增 4 條)。

    套用 extended vocab 的 overrides:
      - R008: 覆寫 right_ja 為 殭屍さん
      - R009: 改用 regex 加 8 種後綴 exclusion
    """
    rules: list[dict[str, Any]] = []
    # 1. 原始 8 條
    vocab = json.loads(VOCAB_PATH.read_text(encoding="utf-8"))
    for v in vocab:
        zh = v.get("zh", "")
        if "ASR誤辨" not in zh:
            continue
        wrong_ja = v.get("ja", "").split("（")[0].split("(")[0].strip()
        right_ja = re.split(r"[（(]", zh.split("ASR誤辨")[0].strip(), maxsplit=1)[0].strip()
        right_ja = re.sub(r"[（(][^）)]*[）)]\s*$", "", right_ja).strip()
        if not wrong_ja or not right_ja or wrong_ja == right_ja:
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
                "reason": "詞彙表明確登錄為 ASR 誤辨模式;以正確日文形態替換。",
            }
        )
    # 2. 擴展規則 (使用 JSON 中的 rule_id 直接命名)
    ext = json.loads(EXTENDED_VOCAB_PATH.read_text(encoding="utf-8"))
    for r in ext["rules"]:
        if not r.get("auto_apply", False):
            continue
        # 直接使用 JSON 中的 rule_id,但確保不與已存在的 ID 衝突
        requested_id = r.get("rule_id", f"R{len(rules) + 1:03d}")
        existing_ids = {x["rule_id"] for x in rules}
        rule_id = requested_id if requested_id not in existing_ids else f"R{len(rules) + 1:03d}"
        rules.append(
            {
                "rule_id": rule_id,
                "type": r["type"],
                "wrong_ja": r.get("wrong_ja", "") or "",
                "right_ja": r.get("right_ja", "") or "",
                "regex_pattern": r.get("regex_pattern"),
                "replacement": r.get("replacement"),
                "use_regex": r.get("use_regex", False),
                "detection": r.get("detection"),
                "condition": r.get("condition"),
                "action": r.get("action"),
                "zh_explanation": r["zh_explanation"],
                "risk_level": r["risk_level"],
                "auto_apply": True,
                "reason": r["reason"],
            }
        )
    # 3. 套用 overrides (依 rule_id)
    overrides = {o["rule_id"]: o for o in ext.get("overrides", [])}
    for r in rules:
        if r["rule_id"] in overrides:
            ov = overrides[r["rule_id"]]
            if "right_ja" in ov:
                r["right_ja"] = ov["right_ja"]
                r["_override_note"] = ov.get("reason", "")
                r["reason"] = r["reason"] + " [覆寫: " + ov.get("reason", "") + "]"
            if "regex_pattern" in ov:
                r["regex_pattern"] = ov["regex_pattern"]
                r["replacement"] = ov["replacement"]
                r["use_regex"] = True
                r["reason"] = r["reason"] + " [覆寫: " + ov.get("reason", "") + "]"
    # 4. 命中統計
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
    for r in rules:
        # 計算 hit_count: regex 規則用 regex 計算,字串規則用 count
        if r.get("use_regex"):
            pattern = r.get("regex_pattern") or r.get("wrong_ja")
            if pattern:
                try:
                    pat = re.compile(pattern)
                    r["hit_count"] = len(pat.findall(all_text))
                except re.error:
                    r["hit_count"] = 0
            else:
                r["hit_count"] = 0
        elif r.get("detection"):
            # 結構性偵測規則不適用 hit_count (留為 0)
            r["hit_count"] = 0
        else:
            wrong = r.get("wrong_ja") or ""
            r["hit_count"] = all_text.count(wrong) if wrong else 0
        # 範例與動作描述
        r["example_before"] = f"「{r.get('wrong_ja') or r.get('regex_pattern', '')}」"
        r["example_after"] = f"「{r.get('right_ja') or r.get('replacement', '')}」"
        r["status_after"] = "normalized"
        if r.get("use_regex"):
            pattern = r.get("regex_pattern") or r.get("wrong_ja") or ""
            r["validation_after"] = f"text 不再含 regex 模式 {pattern}"
            r["condition"] = f"text matches regex '{pattern[:80]}'"
            r["action"] = f"re.sub(r'{pattern[:80]}', '{r.get('right_ja') or r.get('replacement')}', text)"
        elif r.get("detection"):
            r["validation_after"] = f"text 已套用 {r.get('detection')} 偵測"
            r["condition"] = r.get("condition", "")
            r["action"] = r.get("action", "")
        else:
            wrong = r.get("wrong_ja") or ""
            right = r.get("right_ja") or ""
            r["validation_after"] = f"text 不再含「{wrong}」"
            r["condition"] = f"text contains '{wrong}'"
            r["action"] = f"str.replace('{wrong}', '{right}')"
    return rules


def detect_status_and_clean(
    text: str,
    rules: list[dict[str, Any]],
    punct_failed: bool,
    start_seconds: float = 0.0,
    end_seconds: float = 0.0,
) -> dict[str, Any]:
    raw = text or ""
    if not raw.strip():
        return {
            "raw_text": raw,
            "cleaned_text": raw,
            "status": "missing",
            "applied_rules": [],
            "issues": ["empty_or_whitespace"],
            "is_fan_name_segment": False,
            "name_thanks_count": 0,
            "superchat_count": 0,
            "skip_for_downstream": False,
            "translation_priority": "low",
            "timestamp_overlap_with_prev": False,
            "is_template": False,
        }

    name_thanks_count = len(NAME_THANKS_RE.findall(raw))
    superchat_count = len(SUPERCHAT_RE.findall(raw))
    is_fan_name = name_thanks_count >= 3

    applied_rules: list[str] = []
    issues: list[str] = []
    cleaned = raw

    # 1. 套用所有 content 替換類規則 (含 R009 regex + R015 變體 + R018)
    for r in rules:
        if r.get("detection") in ("tag_list_dump", "repetition"):
            # R016/R017 為結構偵測規則,不在這裡套用
            continue
        if r.get("use_regex"):
            # R009/R015 等: regex pattern 可能在 regex_pattern 或 wrong_ja
            pattern = r.get("regex_pattern") or r.get("wrong_ja") or ""
            replacement = r.get("right_ja") or r.get("replacement") or ""
            if not pattern or not replacement:
                continue
            try:
                new_cleaned = re.sub(pattern, replacement, cleaned)
            except re.error:
                continue
        elif r.get("regex_pattern"):
            # 舊版相容
            pattern = r["regex_pattern"]
            replacement = r.get("replacement") or r.get("right_ja", "")
            try:
                new_cleaned = re.sub(pattern, replacement, cleaned)
            except re.error:
                continue
        else:
            wrong = r.get("wrong_ja", "")
            right = r.get("right_ja", "")
            if not wrong or wrong not in cleaned:
                continue
            new_cleaned = cleaned.replace(wrong, right)
        if new_cleaned != cleaned:
            applied_rules.append(r["rule_id"])
            cleaned = new_cleaned

    # 2. 日文標準化
    cleaned, norm_stats = normalize_japanese_text(cleaned)
    if any(v > 0 for v in norm_stats.values()):
        issues.append(f"japanese_normalized:{norm_stats}")

    # 3. 結構性偵測規則 (R016 tag-list / R017 ASR 重複)
    is_template = False
    r00x_rule_ids = {f"R{i:03d}" for i in range(1, 9)}  # R001-R008
    r00x_hits = sum(1 for rid in applied_rules if rid in r00x_rule_ids)
    tag_sep_count = max(
        cleaned.count("、"),
        cleaned.count("，"),
        cleaned.count(","),
    )
    is_tag_list = r00x_hits >= 3 and tag_sep_count >= 5 and len(cleaned) >= 100

    text_len = len(cleaned)
    char_counter: Counter[str] = Counter(cleaned)
    max_char_count = max(char_counter.values()) if char_counter else 0
    duration = end_seconds - start_seconds
    is_repetition = text_len > 1500 and max_char_count >= 50 and 0 < duration < 120

    # 4. 判定 status + skip 標記
    skip_for_downstream = False
    translation_priority = "normal"
    status = "ok"

    if is_repetition:
        # R017: ASR 純重複噪音 → outlier + skip + 截斷
        status = "outlier"
        applied_rules.append("R017")
        issues.append("asr_repetition_artifact")
        skip_for_downstream = True
        translation_priority = "low"
        # 截斷到 200 字保留診斷資訊
        if len(cleaned) > 200:
            cleaned = cleaned[:200] + "…[truncated]"
    elif is_fan_name:
        status = "outlier"  # 由 ambiguous 改為 outlier (結構極端,低語意密度)
        issues.append("fan_name_reading_segment")
        if applied_rules:
            issues.append("asr_rule_also_applied")
        elif name_thanks_count >= 10:
            issues.append("dense_fan_name_listing")
        skip_for_downstream = True
        translation_priority = "skip"  # 下游翻譯任務直接跳過
    elif is_tag_list:
        # R016: tag-list 段 → 保持 normalized,只設 skip + template
        status = "normalized"
        applied_rules.append("R016")
        is_template = True
        issues.append("tag_list_dump")
        skip_for_downstream = True
        translation_priority = "normal"  # 用戶確認:保持 normal(報告誤稱 high 已修正)
    elif applied_rules:
        status = "normalized"
        skip_for_downstream = False
        translation_priority = (
            "high" if any(r["type"] == "asr_error" for r in rules if r["rule_id"] in applied_rules) else "normal"
        )
    elif punct_failed:
        status = "need_review"
        issues.append("punctuation_retry_needed")
        skip_for_downstream = False
        translation_priority = "normal"
    else:
        status = "ok"
        skip_for_downstream = False
        translation_priority = "normal"

    return {
        "raw_text": raw,
        "cleaned_text": cleaned,
        "status": status,
        "applied_rules": applied_rules,
        "issues": issues,
        "is_fan_name_segment": is_fan_name,
        "name_thanks_count": name_thanks_count,
        "superchat_count": superchat_count,
        "skip_for_downstream": skip_for_downstream,
        "translation_priority": translation_priority,
        "timestamp_overlap_with_prev": False,  # 將在 process_file 中依序偵測
        "is_template": is_template,
    }
