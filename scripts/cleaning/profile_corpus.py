"""對 data/ 下 45 個音檔轉錄 JSON 做 corpus-level profile。

讀 raw 檔,統計 segments/text 結構、格式分佈、詞彙對照表覆蓋率、ASR 誤辨命中,
只輸出 profile JSON 至 stdout,絕不寫入 data/。
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path
from statistics import mean, median
from typing import Any


VOCAB_PATH = Path("rushia_wiki/rushia_ja_zh_vocab.json")
DATA_ROOT = Path("data")

# ASR 誤辨規則:錯誤 ja → 正確 ja (從 vocab 表抽取)
# zh 欄含 "ASR誤辨" 的條目,其 ja 即為錯誤形態
ASR_ERROR_RULES: list[dict[str, str]] = []

# 粉絲名段偵測
NAME_THANKS_RE = re.compile(
    r"[\u3040-\u30ff\u4e00-\u9fff]{1,8}(ちゃん|君|さん)\s*(?:[、,\s]*ありがとう|ありがと|有難う)"
)
TRAILING_THANKS_RE = re.compile(r"(ありがとう|ありがと|有難う)")
SUPERCHAT_RE = re.compile(r"(赤|青|虹|白|ピンク)?\s*(スパ|スパチャ|super\s?chat)")
PLACEHOLDER_RE = re.compile(r"^(\s*|none|null|無|無效|未提供|unknown)$", re.IGNORECASE)


def load_vocab() -> list[dict[str, str]]:
    return json.loads(VOCAB_PATH.read_text(encoding="utf-8"))


def build_asr_error_map(vocab: list[dict[str, str]]) -> dict[str, str]:
    """zh 欄含 'ASR誤辨' 的條目 → 該 ja 是錯誤形態,目標是同義的另一條 vocab ja。"""
    by_zh_keyword: dict[str, str] = {}
    for v in vocab:
        zh = v.get("zh", "")
        ja = v.get("ja", "").split("（")[0].split("(")[0].strip()
        if not ja:
            continue
        # 把 zh 中 "ASR誤辨" 之前的詞彙關鍵字抽出,作為對應線索
        if "ASR誤辨" in zh:
            # 例: zh="SAO / ソードアート・オンライン（刀劍神域）ASR誤辨"
            # 先看 vocab 裡有沒有 zh 含 "SAO" 或 "ソードアート" 的「正確」條目
            for ref in vocab:
                if ref is v:
                    continue
                ref_zh = ref.get("zh", "")
                ref_ja = ref.get("ja", "").split("（")[0].split("(")[0].strip()
                if not ref_ja or ref_ja == ja:
                    continue
                # 啟發式:正確條目的 zh 開頭幾個字/英文簡稱 會在錯誤條目 zh 裡出現
                head = re.split(r"[ /／(（]", zh)[0].strip()
                ref_head = re.split(r"[ /／(（]", ref_zh)[0].strip()
                if head and ref_head and (head in ref_zh or ref_head in zh):
                    by_zh_keyword[ja] = ref_ja
                    break
    return by_zh_keyword


def is_empty_value(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return bool(PLACEHOLDER_RE.match(v.strip()))
    if isinstance(v, (list, dict)):
        return len(v) == 0
    return False


def profile_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"path": str(path), "load_error": str(exc)}
    segs = data.get("segments", [])
    file_profile: dict[str, Any] = {
        "path": str(path),
        "rel_path": str(path.relative_to(DATA_ROOT.parent)) if DATA_ROOT in path.parents else str(path),
        "file_name": path.name,
        "segment_count": len(segs),
        "empty_segments": 0,
        "punctuation_failed": 0,
        "total_text_chars": 0,
        "text_length_min": 0,
        "text_length_max": 0,
        "text_length_mean": 0.0,
        "text_length_median": 0,
        "fan_name_segments": 0,
    }
    lengths: list[int] = []
    for s in segs:
        t = s.get("text", "")
        if is_empty_value(t):
            file_profile["empty_segments"] += 1
            continue
        if s.get("punctuation_failed"):
            file_profile["punctuation_failed"] += 1
        file_profile["total_text_chars"] += len(t)
        lengths.append(len(t))
        # fan-name 判定: >=3 個 name+ありがとう 模式
        if len(NAME_THANKS_RE.findall(t)) >= 3:
            file_profile["fan_name_segments"] += 1
    if lengths:
        file_profile["text_length_min"] = min(lengths)
        file_profile["text_length_max"] = max(lengths)
        file_profile["text_length_mean"] = round(mean(lengths), 1)
        file_profile["text_length_median"] = int(median(lengths))
    return file_profile


def main() -> int:
    vocab = load_vocab()
    asr_map = build_asr_error_map(vocab)
    ASR_ERROR_RULES.extend(
        {"wrong": k, "right": v, "zh": z}
        for k, v, z in [
            (k, v, next((x["zh"] for x in vocab if x["ja"].split("（")[0].split("(")[0].strip() == v), ""))
            for k, v in asr_map.items()
        ]
    )

    files = sorted(DATA_ROOT.rglob("*.json"))
    if not files:
        print("ERROR: data/ 下找不到 .json", file=sys.stderr)
        return 1

    file_profiles = [profile_file(f) for f in files]
    total_segs = sum(p.get("segment_count", 0) for p in file_profiles)
    total_empty = sum(p.get("empty_segments", 0) for p in file_profiles)
    total_punct_fail = sum(p.get("punctuation_failed", 0) for p in file_profiles)
    total_chars = sum(p.get("total_text_chars", 0) for p in file_profiles)
    total_fan_name = sum(p.get("fan_name_segments", 0) for p in file_profiles)

    # 詞彙對照表覆蓋率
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

    vocab_hits = []
    for v in vocab:
        ja = v.get("ja", "").split("（")[0].split("(")[0].strip()
        if not ja:
            continue
        vocab_hits.append(
            {
                "ja": v["ja"],
                "zh": v.get("zh", ""),
                "count": all_text.count(ja),
                "is_asr_error": "ASR誤辨" in v.get("zh", ""),
            }
        )
    vocab_hits.sort(key=lambda x: -x["count"])

    report = {
        "scope": {
            "data_root": str(DATA_ROOT),
            "file_count": len(files),
            "vocab_size": len(vocab),
            "asr_error_rules": asr_map,
        },
        "totals": {
            "segments": total_segs,
            "empty_segments": total_empty,
            "punctuation_failed": total_punct_fail,
            "total_text_chars": total_chars,
            "mean_text_length": round(total_chars / max(1, total_segs), 1),
            "fan_name_segments": total_fan_name,
            "fan_name_ratio": round(total_fan_name / max(1, total_segs), 4),
        },
        "files": file_profiles,
        "vocab_hits": vocab_hits,
    }
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
