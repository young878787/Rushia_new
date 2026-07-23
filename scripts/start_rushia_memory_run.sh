#!/usr/bin/env bash
# 薄殼啟動器：直接呼叫 run_rushia_memory_bg.sh start。
# 額外參數會原樣轉交給 python -m rushia_memory run。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${SCRIPT_DIR}/run_rushia_memory_bg.sh" start "$@"
