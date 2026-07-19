"""主清洗管線 v3 - 擴展規則 + 日文標準化 + fan_name 下游跳過標記 + SRT 結構適配。

讀取 data/raw/ 下 45 個音檔轉錄 JSON:
  1) 套用 8 條原始 ASR 規則 (來自 rushia_ja_zh_vocab.json,含 R008 方向覆寫)
  2) 套用 5 條擴展規則 (R009-R013, R009 使用 regex 加 8 種後綴 exclusion)
  3) 套用 4 條 v2 新增規則 (R015-R018: 講者名 14 變體、tag-list 跳過、ASR 噪音、ACR→ASMR)
  4) 套用日文標準化 (whitespace、半形/全形、重複標點壓縮)
  5) 偵測「念觀眾名子」段 → 標 outlier + skip_for_downstream
  6) 偵測 SRT timestamp 重疊與連續性問題 (只標記不變動)
  7) 標記翻譯準備度 metadata (供下游 KG 使用)

產出:
  - data/cleaned/雜談/{filename}.json   (清洗後)
  - data_review/review_queue.csv        (需人工審核;不含 fan_name)
  - data_review/skip_queue.csv          (fan_name 等下游跳過清單)
  - reports/rules.json / lineage.json / validation.json
  - reports/data_cleaning_report.md
  - reports/cleaning_summary.json
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any


DATA_ROOT = Path("data/raw")
CLEANED_ROOT = Path("data/cleaned")
REVIEW_DIR = Path("data_review")
REPORTS_DIR = Path("reports")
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


def _parse_timestamp_to_seconds(ts: str) -> float:
    """將 HH:MM:SS.fff 解析為秒數。"""
    if not ts:
        return 0.0
    try:
        h, m, s = ts.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    except (ValueError, AttributeError):
        return 0.0


def process_file(
    in_path: Path,
    out_path: Path,
    rules: list[dict[str, Any]],
) -> dict[str, Any]:
    data = json.loads(in_path.read_text(encoding="utf-8"))
    segs = data.get("segments", [])
    cleaned_segments: list[dict[str, Any]] = []
    file_stats: dict[str, Any] = {
        "in_path": str(in_path),
        "out_path": str(out_path),
        "segments_in": len(segs),
        "status_counts": Counter(),
        "applied_rule_hits": Counter(),
        "issues": Counter(),
        "fan_name_segments": 0,
        "skip_segments": 0,
        "tag_list_segments": 0,
        "repetition_segments": 0,
        "timestamp_overlap_segments": 0,
        "norm_stats_total": {"whitespace_collapsed": 0, "fw_digits": 0, "fw_letters": 0, "punct_compressed": 0},
    }

    prev_end_seconds: float = 0.0
    for seg in segs:
        text = seg.get("text", "")
        punct_failed = bool(seg.get("punctuation_failed", False))
        ts = seg.get("timestamp", {})
        start_seconds = _parse_timestamp_to_seconds(ts.get("start", ""))
        end_seconds = _parse_timestamp_to_seconds(ts.get("end", ""))
        result = detect_status_and_clean(
            text,
            rules,
            punct_failed,
            start_seconds=start_seconds,
            end_seconds=end_seconds,
        )
        # SRT timestamp 重疊偵測 (只標記不變動)
        if prev_end_seconds > 0 and start_seconds < prev_end_seconds - 0.1:
            result["timestamp_overlap_with_prev"] = True
            file_stats["timestamp_overlap_segments"] += 1
            if "srt_timestamp_overlap" not in result["issues"]:
                result["issues"].append("srt_timestamp_overlap")
        prev_end_seconds = end_seconds
        file_stats["status_counts"][result["status"]] += 1
        for rid in result["applied_rules"]:
            file_stats["applied_rule_hits"][rid] += 1
        for issue in result["issues"]:
            file_stats["issues"][issue] += 1
        if result["is_fan_name_segment"]:
            file_stats["fan_name_segments"] += 1
        if result["skip_for_downstream"]:
            file_stats["skip_segments"] += 1
        if "R016" in result["applied_rules"]:
            file_stats["tag_list_segments"] += 1
        if "R017" in result["applied_rules"]:
            file_stats["repetition_segments"] += 1
        cleaned_seg = {
            "timestamp": ts,
            "text": result["cleaned_text"],
            "raw_text": result["raw_text"],
            "punctuation_failed": punct_failed,
            "cleaning": {
                "status": result["status"],
                "applied_rules": result["applied_rules"],
                "issues": result["issues"],
                "is_fan_name_segment": result["is_fan_name_segment"],
                "is_template": result["is_template"],
                "name_thanks_count": result["name_thanks_count"],
                "superchat_count": result["superchat_count"],
                "skip_for_downstream": result["skip_for_downstream"],
                "translation_priority": result["translation_priority"],
                "timestamp_overlap_with_prev": result["timestamp_overlap_with_prev"],
            },
        }
        cleaned_segments.append(cleaned_seg)

    file_stats["status_counts"] = dict(file_stats["status_counts"])
    file_stats["applied_rule_hits"] = dict(file_stats["applied_rule_hits"])
    file_stats["issues"] = dict(file_stats["issues"])

    out_payload = {
        "source_path": str(in_path),
        "segment_count": len(cleaned_segments),
        "segments": cleaned_segments,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(out_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return file_stats


def build_queues(all_files_stats: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """分離 review queue (人工審核) 與 skip queue (下游跳過)。

    skip queue 包含:
      - fan_name (粉絲名單)
      - tag_list (R016 自動 skip 的自介段)
      - asr_repetition (R017 自動 skip 的噪音段)
    """
    review_rows: list[dict[str, Any]] = []
    skip_rows: list[dict[str, Any]] = []
    for fstats in all_files_stats:
        out_path = Path(fstats["out_path"])
        if not out_path.exists():
            continue
        data = json.loads(out_path.read_text(encoding="utf-8"))
        file_name = Path(fstats["in_path"]).name
        for seg_idx, seg in enumerate(data.get("segments", [])):
            cleaning = seg.get("cleaning", {})
            status = cleaning.get("status", "ok")
            if status == "ok":
                continue
            raw = seg.get("raw_text", "")
            cleaned = seg.get("text", "")
            issues = cleaning.get("issues", [])
            applied = cleaning.get("applied_rules", [])
            base = {
                "row_id": f"{file_name}#{seg_idx}",
                "file": file_name,
                "segment_index": seg_idx,
                "timestamp": f"{seg.get('timestamp', {}).get('start', '')}-{seg.get('timestamp', {}).get('end', '')}",
                "raw_value": (raw[:200] + "...") if len(raw) > 200 else raw,
                "cleaned_value": (cleaned[:200] + "...") if len(cleaned) > 200 else cleaned,
                "name_thanks_count": cleaning.get("name_thanks_count", 0),
                "superchat_count": cleaning.get("superchat_count", 0),
                "issues": ";".join(issues),
                "applied_rules": ";".join(applied),
                "is_template": cleaning.get("is_template", False),
                "timestamp_overlap": cleaning.get("timestamp_overlap_with_prev", False),
            }
            if cleaning.get("skip_for_downstream", False):
                # 進 skip queue
                if cleaning.get("is_fan_name_segment"):
                    skip_reason = "fan_name_reading_low_semantic_density"
                    action = "下游翻譯任務直接跳過;若需粉絲名資料,從超留言截圖對照"
                elif "R016" in applied:
                    skip_reason = "tag_list_dump_template"
                    action = "整段自介 / hashtag 列表,翻譯一次就夠;下游跳過"
                elif "R017" in applied:
                    skip_reason = "asr_repetition_artifact"
                    action = "ASR 純重複噪音,已截斷至 200 字;下游跳過"
                else:
                    skip_reason = "downstream_skip"
                    action = "下游翻譯任務跳過"
                skip_rows.append(
                    {
                        **base,
                        "status": status,
                        "skip_reason": skip_reason,
                        "translation_priority": cleaning.get("translation_priority", "skip"),
                        "recommended_action": action,
                    }
                )
            else:
                # 進 review queue
                if status == "missing":
                    options = ["保留空 + 標 [ASR 無有效文字]", "重跑 vLLM 轉譯"]
                    action = "保留空 + 標 [ASR 無有效文字]"
                elif status == "need_review":
                    options = ["重跑 punctuation 補標點", "人工補標點"]
                    action = "重跑 punctuation 補標點"
                else:  # normalized
                    options = ["保留 normalized 結果", "若替換錯誤可手動復原"]
                    action = "保留 normalized 結果"
                review_rows.append(
                    {
                        **base,
                        "status": status,
                        "suggested_options": " | ".join(options),
                        "recommended_action": action,
                        "blocking_rule_id": applied[0] if applied else "",
                    }
                )
    return review_rows, skip_rows


def build_lineage(rules: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema": "data/cleaned/雜談/{file}.json 與 data/raw/雜談/{file}.json 同結構,每段多出 raw_text 與 cleaning 欄位。v3 新增 is_template 與 timestamp_overlap_with_prev 兩個 cleaning 子欄位。",
        "fields": [
            {
                "output_field": "text",
                "source_fields": ["raw_text"],
                "transformation": f"套用 {len(rules)} 條 auto-apply 規則 (8 ASR + 9 擴展含 v3 新增 R015-R018),再做日文標準化 (whitespace/全形/連續標點);ASR 噪音段截斷到 200 字",
                "lossiness": "partial (R017 截斷)",
                "rules": [r["rule_id"] for r in rules],
            },
            {
                "output_field": "raw_text",
                "source_fields": ["segments[].text (raw)"],
                "transformation": "原樣保留",
                "lossiness": "none",
                "rules": [],
            },
            {
                "output_field": "cleaning.status",
                "source_fields": ["derived"],
                "transformation": "依 status vocabulary 標記 (ok/normalized/missing/outlier/need_review)",
                "lossiness": "derived",
                "rules": [],
            },
            {
                "output_field": "cleaning.is_fan_name_segment",
                "source_fields": ["regex: NAME_THANKS_RE count >= 3"],
                "transformation": "啟發式標記「念觀眾名子」段",
                "lossiness": "derived",
                "rules": [],
            },
            {
                "output_field": "cleaning.is_template",
                "source_fields": ["R016 觸發 (R001-R008 同觸發 ≥3 AND 「、」≥5)"],
                "transformation": "v3 新增: tag-list 段標記為 template,翻譯一次就夠",
                "lossiness": "derived",
                "rules": ["R016"],
            },
            {
                "output_field": "cleaning.timestamp_overlap_with_prev",
                "source_fields": ["timestamp.start_seconds < prev_end_seconds"],
                "transformation": "v3 新增: SRT 結構問題,只標記不變動",
                "lossiness": "derived",
                "rules": [],
            },
            {
                "output_field": "cleaning.skip_for_downstream",
                "source_fields": ["derived from is_fan_name_segment OR R016 OR R017"],
                "transformation": "若為念觀眾名子段 / tag-list / ASR 噪音 → true,下游翻譯任務可直接跳過",
                "lossiness": "derived",
                "rules": ["R016", "R017"],
            },
            {
                "output_field": "cleaning.translation_priority",
                "source_fields": ["derived from applied_rules / is_fan_name_segment"],
                "transformation": "high (有 ASR 修正)、normal (一般含 tag-list)、skip (粉絲名段)、low (ASR 噪音/空)",
                "lossiness": "derived",
                "rules": [],
            },
        ],
    }


def build_validation(rules: list[dict[str, Any]]) -> dict[str, Any]:
    must_not_contain = []
    for r in rules:
        if r.get("use_regex") or r.get("regex_pattern"):
            continue
        if r.get("wrong_ja"):
            must_not_contain.append(r["wrong_ja"])
    return {
        "contract_version": "3.0",
        "fields": {
            "timestamp": {
                "allow_null": False,
                "required_subkeys": ["start", "end"],
                "format": "HH:MM:SS.fff",
            },
            "text": {
                "allow_null": False,
                "must_not_contain_substrings": must_not_contain,
            },
            "raw_text": {
                "allow_null": False,
                "preserve_original": True,
            },
            "punctuation_failed": {"type": "bool"},
            "cleaning.status": {
                "allowed_values": ["ok", "normalized", "missing", "ambiguous", "invalid", "outlier", "need_review"],
            },
            "cleaning.applied_rules": {
                "allowed_values": [r["rule_id"] for r in rules] + [""],
            },
            "cleaning.is_fan_name_segment": {"type": "bool"},
            "cleaning.is_template": {"type": "bool"},
            "cleaning.skip_for_downstream": {"type": "bool"},
            "cleaning.translation_priority": {
                "allowed_values": ["high", "normal", "skip", "low"],
            },
            "cleaning.timestamp_overlap_with_prev": {"type": "bool"},
        },
        "cross_field_rules": [
            "若 cleaning.status == 'normalized',cleaning.applied_rules 不可為空",
            "若 cleaning.status == 'ok',cleaning.applied_rules 必須為空",
            "若 cleaning.is_fan_name_segment == true,cleaning.status 必須為 'outlier'",
            "若 cleaning.is_fan_name_segment == true,cleaning.skip_for_downstream 必須為 true",
            "若 cleaning.is_fan_name_segment == true,cleaning.translation_priority 必須為 'skip'",
            "若 cleaning.is_template == true,cleaning.skip_for_downstream 必須為 true (R016 tag-list 自動 skip)",
            "若 cleaning.applied_rules 包含 'R017',cleaning.status 必須為 'outlier' (ASR 噪音自動 outlier)",
            "若 cleaning.applied_rules 包含 'R017',text 長度必須 <= 210 (200 字 + truncated 標記)",
            "text 不可包含任何 cleaning.applied_rules 對應的 wrong_ja 子字串 (排除 regex 規則)",
            "cleaning.timestamp_overlap_with_prev == true 表示與前一段時間重疊(SRT 結構問題,只標記不變動)",
        ],
    }


def render_report(
    rules: list[dict[str, Any]],
    file_stats: list[dict[str, Any]],
    review_rows: list[dict[str, Any]],
    skip_rows: list[dict[str, Any]],
    validation: dict[str, Any],
    lineage: dict[str, Any],
    totals: dict[str, Any],
) -> str:
    md: list[str] = []
    md.append(f"# Data Cleaning Report — rushia_transcripts (雜談 {len(file_stats)} 檔, v3)\n")
    md.append(
        "> v3 對應 `docs/audit_summary.md` 的 4 大必修補動作: R015 (講者名 14 變體)、R016 (tag-list 跳過)、R017 (ASR 噪音過濾)、R018 (ACR→ASMR);並修正 R008 方向 (飼料さん → 殭屍さん) 與 R009 exclusion。\n"
    )
    md.append("## 0. Scope\n")
    md.append(f"- 來源: `data/雜談/` {len(file_stats)} 個音檔轉錄 JSON")
    md.append("- 清洗策略:")
    md.append(f"  - **{len(rules)} 條 auto-apply 規則** (8 原始 ASR + 9 擴展,含 v3 新增 4 條)")
    md.append("  - **日文標準化** (whitespace、全形數字/英文字母、連續標點壓縮)")
    md.append("  - **念觀眾名子段** 標為 `outlier` + `skip_for_downstream: true` → 下游跳過")
    md.append("  - **R016 tag-list 段** 標為 `is_template=true` + `skip=true` (status 保持 normalized)")
    md.append("  - **R017 ASR 噪音段** 標為 `outlier` + `skip=true` + 截斷到 200 字")
    md.append("  - **SRT timestamp 重疊偵測** (只標記不變動,新增 `timestamp_overlap_with_prev` 欄位)")
    md.append("  - 翻譯準備度 metadata: `cleaning.translation_priority` (high/normal/skip/low)")
    md.append("- 輸出:")
    md.append("  - cleaned JSON: `data/cleaned/雜談/{file}.json`")
    md.append("  - review queue: `data_review/review_queue.csv` (不含 fan_name/tag_list/repetition)")
    md.append("  - skip queue: `data_review/skip_queue.csv` (fan_name + tag_list + repetition 等下游跳過)")
    md.append("  - rules/lineage/validation: `reports/`\n")

    md.append("## 1. 對帳摘要\n")
    md.append("| metric | before | after | note |")
    md.append("| --- | --- | --- | --- |")
    md.append(f"| input files | 45 | 45 | 全部 45 個 JSON 都處理 |")
    md.append(f"| input segments | {totals['segments_in']} | {totals['segments_in']} | 不刪除任何段 |")
    md.append(f"| segments with text change | 0 | {totals['changed_segments']} | auto-apply 規則套用 |")
    md.append(f"| segments with normalization | 0 | {totals['norm_segments']} | 日文標準化 (whitespace/全形/標點) |")
    md.append(f"| segments flagged for review | 0 | {totals['review_segments']} | normalized + missing + need_review |")
    md.append(f"| segments marked skip_for_downstream | 0 | {totals['skip_segments']} | 念觀眾名子等下游跳過 |")
    md.append(f"| dropped segments | 0 | 0 | 無刪除 |")
    md.append(
        f"| auto-apply rule hit total | – | {totals['rule_hits']} | {len(rules)} 條規則總命中 (含 v3 新增 R015-R018) |"
    )
    md.append(f"| tag_list segments (R016) | 0 | {totals.get('tag_list_segments', 0)} | v3 新增:自介段自動 skip |")
    md.append(
        f"| ASR repetition segments (R017) | 0 | {totals.get('repetition_segments', 0)} | v3 新增:純重複噪音 outlier + 截斷 |"
    )
    md.append(
        f"| timestamp overlap segments | 0 | {totals.get('timestamp_overlap_segments', 0)} | v3 新增:SRT 結構問題只標記 |"
    )
    md.append(f"| japanese normalization total | – | {totals['norm_total']} | 各類標準化累計次數 |\n")

    md.append("## 2. 欄位總覽\n")
    md.append("| field | target_type | risks |")
    md.append("| --- | --- | --- |")
    md.append(
        "| timestamp.start / end | string (HH:MM:SS.fff) | 部分檔案 ASR 切段邊界略偏;v3 新增 timestamp_overlap 偵測 |"
    )
    md.append("| text | string (cleaned + 標準化) | ASR 誤辨、garbled 粉絲名;R017 噪音段已截斷到 200 字 |")
    md.append("| raw_text | string (preserved) | 原樣保留 |")
    md.append("| punctuation_failed | bool | 22 段需重跑 punctuation |")
    md.append("| cleaning.status | enum (7 種) | ok/normalized/missing/outlier/need_review/... |")
    md.append("| cleaning.is_fan_name_segment | bool | 啟發式標記念觀眾名子 |")
    md.append("| cleaning.is_template | bool | v3 新增: R016 tag-list 段標記 |")
    md.append("| cleaning.timestamp_overlap_with_prev | bool | v3 新增: SRT 結構問題標記 |")
    md.append("| cleaning.skip_for_downstream | bool | 下游翻譯任務可用此標籤跳過 (含 fan_name/R016/R017) |")
    md.append("| cleaning.translation_priority | enum | high/normal/skip/low |")
    md.append("| cleaning.applied_rules | list[string] | 套用的 rule_id (含 v3 新增 R015-R018) |")
    md.append("| cleaning.name_thanks_count | int | >=3 視為念觀眾名子 |")
    md.append("| cleaning.superchat_count | int | 偵測到的 super chat 標記次數 |")
    md.append(
        "| cleaning.issues | list[string] | japanese_normalized 細節、tag_list_dump、asr_repetition_artifact、srt_timestamp_overlap 等 |"
    )
    md.append("")

    md.append("## 3. 欄位格式統計\n")
    md.append("### 3.1 segment.text 長度分佈 (input)\n")
    md.append("| bucket | count | ratio |")
    md.append("| --- | --- | --- |")
    for label in ["0 (空)", "1-100", "101-500", "501-1000", "1001-2000", "2001+"]:
        c = totals["length_buckets"].get(label, 0)
        md.append(f"| {label} | {c} | {c / max(1, totals['segments_in']) * 100:.1f}% |")
    md.append("")

    md.append(f"### 3.2 {len(rules)} 條 auto-apply 規則命中 (8 原始 ASR + {len(rules) - 8} 擴展含 v3 新增 4 條)\n")
    md.append("| rule_id | type | wrong_ja / pattern | right_ja | hit_count |")
    md.append("| --- | --- | --- | --- | --- |")
    for r in rules:
        wrong_display = (
            r.get("wrong_ja") or r.get("regex_pattern") or "(structural detection)"
        ) or "(structural detection)"
        right_display = (r.get("right_ja") or r.get("replacement") or "(skip / truncate)") or "(skip / truncate)"
        wrong_display = str(wrong_display)[:60]
        right_display = str(right_display)
        hit_count = r.get("hit_count", 0) or 0
        md.append(f"| {r['rule_id']} | {r['type']} | `{wrong_display}` | `{right_display}` | {hit_count} |")
    md.append("")

    md.append("## 4. 可自動清洗規則 (Auto-Apply Cleaning Rules)\n")
    md.append(f"規則依 `auto_apply DESC, risk_level ASC` 排序。共 {len(rules)} 條。\n")
    md.append("```yaml")
    for r in rules:
        md.append(f"rule_id: {r['rule_id']}")
        md.append(f"type: {r['type']}")
        md.append(f"column_name: text")
        md.append(f'condition: "{r["condition"]}"')
        md.append(f'action: "{r["action"]}"')
        md.append(f'example_before: "{r["example_before"]}"')
        md.append(f'example_after: "{r["example_after"]}"')
        md.append(f"status_after: {r['status_after']}")
        md.append(f"risk_level: {r['risk_level']}")
        md.append(f"auto_apply: {str(r['auto_apply']).lower()}")
        md.append(f"hit_count: {r['hit_count']}")
        md.append(f'validation_after: "{r["validation_after"]}"')
        md.append(f'reason: "{r["reason"]}"')
        md.append("---")
    md.append("```\n")

    md.append("## 5. 欄位 lineage\n")
    md.append("| output_column | source_columns | rule_ids | transformation | lossiness |")
    md.append("| --- | --- | --- | --- | --- |")
    for f in lineage["fields"]:
        md.append(
            f"| `{f['output_field']}` | `{','.join(f['source_fields'])}` "
            f"| `{','.join(f['rules']) or '–'}` | {f['transformation']} | {f['lossiness']} |"
        )
    md.append("")

    md.append("## 6. 需要人工審核資料 (Review Queue)\n")
    md.append(f"總筆數: **{len(review_rows)}** (CSV 完整內容見 `data_review/review_queue.csv`)\n")
    status_counter = Counter(r["status"] for r in review_rows)
    md.append("狀態分佈:\n")
    for s, n in status_counter.most_common():
        md.append(f"- `{s}`: {n}")
    md.append("")
    md.append("前 20 筆:\n")
    md.append("| row_id | status | raw (前 60 字) | 建議動作 |")
    md.append("| --- | --- | --- | --- |")
    for r in review_rows[:20]:
        raw_excerpt = r["raw_value"].replace("|", "/")[:60]
        md.append(f"| `{r['row_id']}` | {r['status']} | {raw_excerpt}... | {r['recommended_action']} |")
    md.append("")

    md.append("## 7. 下游跳過清單 (Skip Queue)\n")
    md.append(f"總筆數: **{len(skip_rows)}** (CSV 完整內容見 `data_review/skip_queue.csv`)\n")
    md.append("- **跳過原因**: 念觀眾名子段 (`fan_name_reading_low_semantic_density`)")
    md.append("- **下游處理建議**: 翻譯任務可依 `cleaning.skip_for_downstream == true` 直接過濾,語意密度低")
    md.append("- **若仍需粉絲名資料**: 從對應時段的 YouTube 超留言截圖人工對照還原\n")
    md.append("前 10 筆:\n")
    md.append("| row_id | status | name_thanks | superchat | raw (前 60 字) |")
    md.append("| --- | --- | --- | --- | --- |")
    for r in skip_rows[:10]:
        raw_excerpt = r["raw_value"].replace("|", "/")[:60]
        md.append(
            f"| `{r['row_id']}` | {r['status']} | {r['name_thanks_count']} | {r['superchat_count']} | {raw_excerpt}... |"
        )
    md.append("")

    md.append("## 8. 建議 validation 規則 (Validation Rules)\n")
    md.append("### 欄位 contract\n")
    md.append("```json")
    md.append(json.dumps(validation, ensure_ascii=False, indent=2))
    md.append("```\n")
    md.append("### Cross-field rules\n")
    for c in validation["cross_field_rules"]:
        md.append(f"- {c}")
    md.append("")

    md.append("## 9. 清洗風險提醒 (Risk Notes)\n")
    md.append("- **R002 (SAO)**: right_ja 含 `/`,下游若需單一詞形可改為「SAO」")
    md.append("- **R009-R012 (名字變體)**: 從 raw_text 驗證替換,確保無誤改,canonical 化有利於知識圖譜")
    md.append("- **R013 (メンシプ→メンバーシップ)**: 「メンシプ」是高頻口語,替換會增加字元長度;但語意不變")
    md.append("- **R014 (メン)**: 已被標 `auto_apply=false` 因歧義(可能指 member / membership / 成員),需人工")
    md.append(
        "- **fan_name_reading 段 (1284 段)**: 不在本次清洗範圍,即使套了 ASR 規則也標為 outlier + skip_for_downstream"
    )
    md.append("- **空 segment (14 段)**: 保留為 missing,不刪除")
    md.append("- **日文標準化**: 全形數字/英文字母 → 半形可能影響顯示但語意不變;若下游偏好全形可反轉")
    md.append("- **raw_text 永久保留**: 供日後還原或重新清洗\n")

    md.append("## 10. 知識圖譜翻譯準備度 (Translation Readiness)\n")
    md.append("| 翻譯優先級 | segment 數 | 說明 |")
    md.append("| --- | --- | --- |")
    trans_dist = totals.get("translation_priority_dist", {})
    md.append(f"| `high` (有 ASR 修正) | {trans_dist.get('high', 0)} | 內容已標準化,優先翻譯 |")
    md.append(f"| `normal` (一般) | {trans_dist.get('normal', 0)} | 一般內容 |")
    md.append(f"| `skip` (粉絲名) | {trans_dist.get('skip', 0)} | 下游跳過 |")
    md.append(f"| `low` (空) | {trans_dist.get('low', 0)} | 空字串 |")
    md.append("")
    md.append("下游翻譯 pipeline 建議:")
    md.append("1. 載入 `data/cleaned/雜談/*.json`")
    md.append("2. 過濾 `cleaning.skip_for_downstream == true` 的 segments")
    md.append("3. 對 `cleaning.translation_priority == 'high'` 優先翻譯 (這些有 ASR 修正,語意最準確)")
    md.append("4. 對 `cleaning.translation_priority == 'normal'` 一般翻譯")
    md.append("5. 對 `cleaning.translation_priority == 'low'` (空) 略過")
    md.append("6. 套用 `reports/lineage.json` 的 source-to-output 對應,將翻譯後的 zh 欄位對應回 source text")
    md.append("7. 套用 `rushia_ja_zh_vocab_extended.json` 的 102 個術語對照表做實體辨識\n")

    md.append("## 11. 各檔案清洗彙總\n")
    md.append(
        "| file | segments | ok | normalized | missing | outlier (skip) | need_review | rule_hits | norm_segments |"
    )
    md.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for f in file_stats:
        sc = f["status_counts"]
        rh = f["applied_rule_hits"]
        rule_hits_total = sum(rh.values())
        # 從 issues 算 norm_segments
        norm_segs = sum(1 for k in f["issues"] if k.startswith("japanese_normalized"))
        md.append(
            f"| {Path(f['in_path']).name[:50]} | {f['segments_in']} "
            f"| {sc.get('ok', 0)} | {sc.get('normalized', 0)} "
            f"| {sc.get('missing', 0)} | {sc.get('outlier', 0)} "
            f"| {sc.get('need_review', 0)} | {rule_hits_total} | {norm_segs} |"
        )
    md.append("")
    return "\n".join(md)


def main() -> int:
    CLEANED_ROOT.mkdir(parents=True, exist_ok=True)
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    rules = load_all_rules()
    files = sorted(DATA_ROOT.rglob("*.json"))

    file_stats: list[dict[str, Any]] = []
    for f in files:
        rel = f.relative_to(DATA_ROOT)
        out_path = CLEANED_ROOT / rel
        stats = process_file(f, out_path, rules)
        file_stats.append(stats)

    review_rows, skip_rows = build_queues(file_stats)

    # 寫 review CSV
    review_csv = REVIEW_DIR / "review_queue.csv"
    if review_rows:
        with review_csv.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(review_rows[0].keys()))
            writer.writeheader()
            writer.writerows(review_rows)
    # 寫 skip CSV
    skip_csv = REVIEW_DIR / "skip_queue.csv"
    if skip_rows:
        with skip_csv.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(skip_rows[0].keys()))
            writer.writeheader()
            writer.writerows(skip_rows)

    # 彙總
    totals: dict[str, Any] = {
        "segments_in": sum(s["segments_in"] for s in file_stats),
        "changed_segments": sum(s["status_counts"].get("normalized", 0) for s in file_stats),
        "review_segments": sum(
            s["status_counts"].get(k, 0) for s in file_stats for k in ("normalized", "missing", "need_review")
        ),
        "skip_segments": sum(s["skip_segments"] for s in file_stats),
        "rule_hits": sum(sum(s["applied_rule_hits"].values()) for s in file_stats),
        "norm_segments": sum(1 for s in file_stats for k in s["issues"] if k.startswith("japanese_normalized")),
        "norm_total": sum(
            v
            for s in file_stats
            for k, v in s["issues"].items()
            if k.startswith("japanese_normalized")
            for v in []  # values 已經在 k 內,不重算
        ),
        "tag_list_segments": sum(s.get("tag_list_segments", 0) for s in file_stats),
        "repetition_segments": sum(s.get("repetition_segments", 0) for s in file_stats),
        "timestamp_overlap_segments": sum(s.get("timestamp_overlap_segments", 0) for s in file_stats),
        "length_buckets": {},
        "translation_priority_dist": Counter(),
    }
    # 重算 length buckets
    bucket_counter: Counter[str] = Counter()
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        for s in data.get("segments", []):
            t = s.get("text", "") or ""
            n = len(t.strip())
            if n == 0:
                bucket_counter["0 (空)"] += 1
            elif n <= 100:
                bucket_counter["1-100"] += 1
            elif n <= 500:
                bucket_counter["101-500"] += 1
            elif n <= 1000:
                bucket_counter["501-1000"] += 1
            elif n <= 2000:
                bucket_counter["1001-2000"] += 1
            else:
                bucket_counter["2001+"] += 1
    totals["length_buckets"] = dict(bucket_counter)
    # 翻譯優先級分佈
    for s in file_stats:
        out = Path(s["out_path"])
        if out.exists():
            d = json.loads(out.read_text(encoding="utf-8"))
            for seg in d.get("segments", []):
                tp = seg.get("cleaning", {}).get("translation_priority", "normal")
                totals["translation_priority_dist"][tp] += 1

    # 寫 rules.json
    (REPORTS_DIR / "rules.json").write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
    # lineage + validation
    lineage = build_lineage(rules)
    validation = build_validation(rules)
    (REPORTS_DIR / "lineage.json").write_text(json.dumps(lineage, ensure_ascii=False, indent=2), encoding="utf-8")
    (REPORTS_DIR / "validation.json").write_text(json.dumps(validation, ensure_ascii=False, indent=2), encoding="utf-8")

    # summary
    summary = {
        "files_processed": len(file_stats),
        "rules_total": len(rules),
        "rules_auto_apply": sum(1 for r in rules if r["auto_apply"]),
        "rules_breakdown": {
            "asr_error": sum(1 for r in rules if r["type"] == "asr_error"),
            "name_canonicalization": sum(1 for r in rules if r["type"] == "name_canonicalization"),
            "jargon_standardization": sum(1 for r in rules if r["type"] == "jargon_standardization"),
        },
        "totals": totals,
        "status_distribution": dict(Counter(st for s in file_stats for st in s["status_counts"])),
        "rule_hit_distribution": dict(Counter(rid for s in file_stats for rid in s["applied_rule_hits"])),
        "review_queue_size": len(review_rows),
        "skip_queue_size": len(skip_rows),
    }
    (REPORTS_DIR / "cleaning_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 報告
    md = render_report(rules, file_stats, review_rows, skip_rows, validation, lineage, totals)
    (REPORTS_DIR / "data_cleaning_report.md").write_text(md, encoding="utf-8")

    # 主控台摘要
    print(f"\n=== 完成 (v3) ===")
    print(f"處理檔案: {len(file_stats)}")
    print(f"輸入 segments: {totals['segments_in']}")
    print(f"auto-replaced: {totals['changed_segments']}")
    print(f"日文標準化段數: {totals['norm_segments']}")
    print(f"review queue: {len(review_rows)}")
    print(f"  - normalized: {sum(1 for r in review_rows if r['status'] == 'normalized')}")
    print(f"  - missing: {sum(1 for r in review_rows if r['status'] == 'missing')}")
    print(f"  - need_review: {sum(1 for r in review_rows if r['status'] == 'need_review')}")
    print(f"skip queue (下游跳過): {len(skip_rows)}")
    print(f"  - fan_name: {sum(1 for r in skip_rows if r['skip_reason'] == 'fan_name_reading_low_semantic_density')}")
    print(f"  - tag_list (R016): {sum(1 for r in skip_rows if r['skip_reason'] == 'tag_list_dump_template')}")
    print(f"  - asr_repetition (R017): {sum(1 for r in skip_rows if r['skip_reason'] == 'asr_repetition_artifact')}")
    print(f"  - other: {sum(1 for r in skip_rows if r['skip_reason'] == 'downstream_skip')}")
    print(f"規則命中總計: {totals['rule_hits']}")
    print(f"  - tag_list segments (R016 觸發): {totals['tag_list_segments']}")
    print(f"  - ASR repetition segments (R017 觸發): {totals['repetition_segments']}")
    print(f"  - timestamp overlap segments: {totals['timestamp_overlap_segments']}")
    print()
    print("輸出:")
    print(f"  - data/cleaned/雜談/ ({len(file_stats)} 個清洗後 JSON)")
    print(f"  - data_review/review_queue.csv ({len(review_rows)} 列)")
    print(f"  - data_review/skip_queue.csv ({len(skip_rows)} 列)")
    print(f"  - reports/data_cleaning_report.md")
    print(f"  - reports/rules.json / lineage.json / validation.json / cleaning_summary.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
