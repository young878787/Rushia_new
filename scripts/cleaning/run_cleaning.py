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
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.cleaning.cleaning_report import build_lineage, build_validation, render_report
from scripts.cleaning.cleaning_rules import DATA_ROOT, detect_status_and_clean, load_all_rules

CLEANED_ROOT = Path("data/cleaned")
REVIEW_DIR = Path("data_review")
REPORTS_DIR = Path("reports")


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
    print("\n=== 完成 (v3) ===")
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
    print("  - reports/data_cleaning_report.md")
    print("  - reports/rules.json / lineage.json / validation.json / cleaning_summary.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
