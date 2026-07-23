#!/usr/bin/env bash
# 單次掛機腳本：在專案根目錄背景執行 `python -m rushia_memory run`。
# ---- DOCSTART ----
# 用法：
#   ./scripts/run_rushia_memory_bg.sh [start]       # 背景執行（預設 + 自動 --resume）
#   ./scripts/run_rushia_memory_bg.sh start --fg   # 前台執行（會跟著輸出）
#   ./scripts/run_rushia_memory_bg.sh --fg         # 同上
#   ./scripts/run_rushia_memory_bg.sh --stop       # 停止目前背景實例
#   ./scripts/run_rushia_memory_bg.sh --status     # 查詢背景實例狀態
#
# Resume 行為：
#   背景實例預設會帶上 --resume（接續 logs/translation_memory/resume_state.json）。
#   想要完全重頭跑：用 --reset-resume 拋棄進度再 resume。
#   想要忽略既有進度（從頭處理所有 source）：用 --no-resume。
#
# 額外參數會原樣轉交給 `python -m rushia_memory run`，例如：
#   ./scripts/run_rushia_memory_bg.sh --limit-files 5
#   ./scripts/run_rushia_memory_bg.sh --reset-resume --limit-files 5
#
# 環境：
#   - 直接使用 repo 內 .venv（uv 管理的虛擬環境）
#   - 所有輸出會寫到 logs/translation_memory/rushia_memory_run.{log,pid,exit}
# ---- DOCEND ----
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LOG_DIR="${REPO_ROOT}/logs/translation_memory"
LOG_FILE="${LOG_DIR}/rushia_memory_run.log"
PID_FILE="${LOG_DIR}/rushia_memory_run.pid"
EXIT_FILE="${LOG_DIR}/rushia_memory_run.exit"
mkdir -p "${LOG_DIR}"

# 預設動作
ACTION="start"
FOREGROUND="false"
# 背景實例的預設行為是「接續上次進度」：CLI 已實作 --resume / --reset-resume。
# 預設啟用 resume，必要時可用 --no-resume 關閉，--reset-resume 清空進度。
RESUME_MODE="auto"   # auto | on | off | reset
EXTRA_ARGS=()
print_usage() { awk '/# ---- DOCSTART ----/{flag=1; next} flag && !/# ---- DOCEND ----/{print} /# ---- DOCEND ----/{exit}' "${BASH_SOURCE[0]}"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    start|--start)            ACTION="start"; shift ;;
    stop|--stop)              ACTION="stop"; shift ;;
    status|--status)          ACTION="status"; shift ;;
    --fg)                     FOREGROUND="true"; shift ;;
    --no-resume)              RESUME_MODE="off"; shift ;;
    --reset-resume)           RESUME_MODE="reset"; shift ;;
    --help|-h)                print_usage; exit 0 ;;
    --)                       shift; while [[ $# -gt 0 ]]; do EXTRA_ARGS+=("$1"); shift; done; break ;;
    # 不在 bg-script 內顯式列出的旗標（例如 --limit-files、--dry-run）一律
    # 視為要透傳到 `python -m rushia_memory run` 的引數；真正的語法驗證交給
    # Python 端的 argparse。`*)` 必須放在所有 -X 開頭的具名 case 之後，否則
    # bash case 的 first-match 規則會把任何 -flag 都攔進 -*) 並誤判。
    *)                        EXTRA_ARGS+=("$1"); shift ;;
  esac
done

VENV_PY="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "${VENV_PY}" ]]; then
  echo "error: 找不到 ${VENV_PY}，請先在專案根目錄用 uv 建立虛擬環境 (uv venv)。" >&2
  exit 127
fi

is_running() {
  [[ -f "${PID_FILE}" ]] || return 1
  local pid
  pid="$(cat "${PID_FILE}" 2>/dev/null || true)"
  [[ -n "${pid}" ]] || return 1
  kill -0 "${pid}" 2>/dev/null
}

stop_instance() {
  if ! is_running; then
    echo "no running rushia_memory run instance (pid file: ${PID_FILE})"
    rm -f "${PID_FILE}" "${EXIT_FILE}"
    return 0
  fi
  local pid
  pid="$(cat "${PID_FILE}")"
  echo "stopping rushia_memory run (pid=${pid})..."
  kill -TERM "${pid}" 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
    kill -0 "${pid}" 2>/dev/null || break
    sleep 1
  done
  if kill -0 "${pid}" 2>/dev/null; then
    echo "still alive, sending SIGKILL"
    kill -KILL "${pid}" 2>/dev/null || true
  fi
  rm -f "${PID_FILE}"
  echo "stopped."
}

show_status() {
  if is_running; then
    local pid
    pid="$(cat "${PID_FILE}")"
    echo "running (pid=${pid}); log=${LOG_FILE}"
    if [[ -f "${EXIT_FILE}" ]]; then
      echo "previous exit: $(cat "${EXIT_FILE}")"
    fi
    return 0
  fi
  echo "not running"
  if [[ -f "${EXIT_FILE}" ]]; then
    echo "last exit: $(cat "${EXIT_FILE}")"
  fi
  return 1
}

start_instance() {
  cd "${REPO_ROOT}"
  if is_running; then
    echo "rushia_memory run 已在背景執行中 (pid=$(cat "${PID_FILE}"))" >&2
    echo "請先執行 --stop，或刪除 ${PID_FILE}。" >&2
    exit 1
  fi
  rm -f "${EXIT_FILE}"
  # 依 RESUME_MODE 解析最終要傳給 python 的 argv。先把 EXTRA_ARGS 內的
  # 衝突旗標清掉（讓 RESUME_MODE 的設定可以強制覆蓋使用者的手動選擇），
  # 再依設定 prepend 對應的旗標。
  local effective_args=()
  local arg
  for arg in "${EXTRA_ARGS[@]}"; do
    case "${arg}" in
      --resume|--no-resume|--reset-resume) ;;
      *) effective_args+=("${arg}") ;;
    esac
  done
  case "${RESUME_MODE}" in
    auto)
      # 背景實例預設 --resume：跳過 resume_state.json 中已完成的 source。
      # 但如果使用者明確禁用或重置（在前面的 while 已被吃掉），這裡的
      # RESUME_MODE 不會是 auto。
      effective_args=(--resume "${effective_args[@]}")
      ;;
    on)
      effective_args=(--resume "${effective_args[@]}")
      ;;
    off)
      # 不加任何 resume 相關旗標，等同 `python -m rushia_memory run ...`。
      ;;
    reset)
      effective_args=(--resume --reset-resume "${effective_args[@]}")
      ;;
  esac
  local cmd=("${VENV_PY}" -m rushia_memory run "${effective_args[@]}")
  echo "command: ${cmd[*]}"
  if [[ "${FOREGROUND}" == "true" ]]; then
    "${cmd[@]}"
  else
    # nohup + setsid：終端/SSH 中斷後仍可繼續
    nohup setsid "${cmd[@]}" \
      >"${LOG_FILE}" 2>&1 </dev/null &
    local pid=$!
    echo "${pid}" > "${PID_FILE}"
    disown "${pid}" 2>/dev/null || true
    echo "started rushia_memory run in background"
    echo "  pid : ${pid}"
    echo "  log : ${LOG_FILE}"
    echo "  pid : ${PID_FILE}"
  fi
}

case "${ACTION}" in
  start)  start_instance ;;
  stop)   stop_instance ;;
  status) show_status ;;
  *) echo "unknown action: ${ACTION}" >&2; exit 2 ;;
esac
