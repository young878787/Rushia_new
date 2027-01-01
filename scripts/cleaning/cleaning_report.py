"""清洗的 lineage、驗證規則與 Markdown 報告。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any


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
    md.append("| input files | 45 | 45 | 全部 45 個 JSON 都處理 |")
    md.append(f"| input segments | {totals['segments_in']} | {totals['segments_in']} | 不刪除任何段 |")
    md.append(f"| segments with text change | 0 | {totals['changed_segments']} | auto-apply 規則套用 |")
    md.append(f"| segments with normalization | 0 | {totals['norm_segments']} | 日文標準化 (whitespace/全形/標點) |")
    md.append(f"| segments flagged for review | 0 | {totals['review_segments']} | normalized + missing + need_review |")
    md.append(f"| segments marked skip_for_downstream | 0 | {totals['skip_segments']} | 念觀眾名子等下游跳過 |")
    md.append("| dropped segments | 0 | 0 | 無刪除 |")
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
        md.append("column_name: text")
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
