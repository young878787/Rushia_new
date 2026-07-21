import json
import sys
from pathlib import Path

ROOT = Path(r"d:\Rushia_new")
path = ROOT / "data/memory/雜談/ASMRでぺっこぱん、ありがとう枠【潤羽るしあ⧸ホロライブ】 (2)_(Vocals).memory.json"
d = json.loads(path.read_text(encoding="utf-8"))
for it in d["items"]:
    refs = [r["segment_index"] for r in it.get("evidence_refs", [])]
    print(f"L={it['memory_level']} segs={refs} ct={it['content_type']} | {it['summary_zh_tw']}")
print("counts:", d.get("counts"))
print("stream_summary:", d.get("stream_summary_zh_tw"))
