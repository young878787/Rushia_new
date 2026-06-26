from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rushia_memory.validation import validate_translation_memory_outputs


if __name__ == "__main__":
    result = validate_translation_memory_outputs()
    print(json.dumps({"ok": result["ok"], "issue_count": result["issue_count"]}, ensure_ascii=False))
    if not result["ok"]:
        print(json.dumps(result["issues"], ensure_ascii=False, indent=2))
        raise SystemExit(1)
