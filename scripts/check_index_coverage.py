#!/usr/bin/env python3
"""列出 ASMR 影片的所有 segments，以及 source_index 對應到的 evidence_refs，判斷是否有遺漏。"""
import json
from pathlib import Path

ROOT = Path(r"d:\Rushia_new")
CLEANED = ROOT / "data/cleaned/雜談/ASMRでぺっこぱん、ありがとう枠【潤羽るしあ⧸ホロライブ】 (2)_(Vocals).json"
TRANSLATED = ROOT / "data/translated/雜談/ASMRでぺっこぱん、ありがとう枠【潤羽るしあ⧸ホロライブ】 (2)_(Vocals).bilingual.json"
SOURCE_INDEX = ROOT / "data/memory/index/source_index.json"


def main() -> None:
    cleaned = json.loads(CLEANED.read_text(encoding="utf-8"))
    translated = json.loads(TRANSLATED.read_text(encoding="utf-8"))
    si = json.loads(SOURCE_INDEX.read_text(encoding="utf-8"))

    target_artifact = "data/memory/雜談/ASMRでぺっこぱん、ありがとう枠【潤羽るしあ⧸ホロライブ】 (2)_(Vocals).memory.json"

    cleaned_segs = set(range(len(cleaned.get("segments", []))))
    translated_segs = {seg["segment_index"] for seg in translated.get("segments", [])}
    asmr_items = [it for it in si["items"] if it["memory_artifact_path"] == target_artifact]
    covered_segs: set[int] = set()
    for it in asmr_items:
        for ref in it.get("evidence_refs", []) or []:
            covered_segs.add(ref["segment_index"])

    print("== Cleaned segments (total={}) ==".format(len(cleaned_segs)))
    print("== Translated segments (total={}) ==".format(len(translated_segs)))
    print("== source_index items for ASMR file: {} ==".format(len(asmr_items)))
    print("== covered evidence_refs: total={} ==".format(len(covered_segs)))

    only_cleaned = sorted(cleaned_segs - translated_segs)
    only_translated = sorted(translated_segs - cleaned_segs)
    uncovered = sorted(cleaned_segs - covered_segs)
    print("\n[Cleaned only] count={} -> {}".format(len(only_cleaned), only_cleaned))
    print("[Translated only] count={} -> {}".format(len(only_translated), only_translated))
    print("[Uncovered in source_index] count={} -> {}".format(len(uncovered), uncovered))

    print("\n== source_index items (per content_type) ==")
    by_ct: dict[str, list] = {}
    for it in asmr_items:
        by_ct.setdefault(it["content_type"], []).append(it)
    for ct, items in by_ct.items():
        print(f"  {ct}: {len(items)}")
        for it in items:
            segs = [r["segment_index"] for r in it.get("evidence_refs", [])]
            print(f"    - {it['source_id']} L={it['memory_level']} segs={segs}")
            print(f"      -> {it['summary_zh_tw']}")
            print(f"      reason: {it.get('classification_reason','')}")
            print(f"      excl: {it.get('exclusion_reason','')}")

    print("\n== Uncovered cleaned segment previews ==")
    for idx, seg in enumerate(cleaned["segments"]):
        if idx in uncovered:
            txt = seg["text"][:200].replace("\n", " ")
            print(f"  [idx={idx}] {seg['timestamp']['start']}-{seg['timestamp']['end']}: {txt}")


if __name__ == "__main__":
    main()
