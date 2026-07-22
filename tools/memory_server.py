#!/usr/bin/env python3
"""Memory Reviewer — Local HTTP Server (with hot-reload)

啟動方式: python tools/memory_server.py [--port PORT]
預設 port: 8765

功能:
- 靜態檔案服務 (HTML/CSS/JS)
- JSON API for Memory Reviewer 前端
- watchdog 監控 tools/ 目錄，檔案變更時自動重啟 server
- /api/heartbeat 供前端偵測 server 重啟
"""

import http.server
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
INDEX_DIR = PROJECT_ROOT / "data" / "memory" / "index"
TRANSLATED_DIR = PROJECT_ROOT / "data" / "translated"

# 每次 server 啟動時產生唯一 ID，供前端偵測重啟
_SERVER_START_ID = str(int(time.time() * 1000))


class MemoryReviewerHandler(http.server.SimpleHTTPRequestHandler):
    """Serve static files + JSON API for the Memory Reviewer frontend."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(TOOLS_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        decoded = urllib.parse.unquote(parsed.path)

        if decoded == "/" or decoded == "/index.html":
            self.path = "/memory_reviewer.html"
            super().do_GET()
        elif decoded == "/api/heartbeat":
            self._respond_json({"server_id": _SERVER_START_ID})
        elif decoded.startswith("/api/index/"):
            filename = decoded[len("/api/index/"):]
            self._serve_json_file(INDEX_DIR / filename)
        elif decoded.startswith("/api/bilingual/"):
            rel = decoded[len("/api/bilingual/"):]
            self._serve_json_file(TRANSLATED_DIR / rel)
        else:
            super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        decoded = urllib.parse.unquote(parsed.path)

        if decoded == "/api/save":
            self._handle_save()
        else:
            self.send_error(404)

    # ── helpers ──────────────────────────────────────────────

    def _serve_json_file(self, filepath: Path):
        filepath = filepath.resolve()
        # 安全檢查: 限制存取範圍
        allowed = (str(INDEX_DIR.resolve()), str(TRANSLATED_DIR.resolve()))
        if not any(str(filepath).startswith(d) for d in allowed):
            self.send_error(403, "Access denied")
            return
        if not filepath.exists():
            self.send_error(404, f"Not found: {filepath.name}")
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        with open(filepath, "rb") as f:
            self.wfile.write(f.read())

    def _handle_save(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            payload = json.loads(body)

            allowed_files = {
                "reviewed_index.json",
                "review_log.json",
            }
            saved = []
            for filename, content in payload.get("files", {}).items():
                if filename not in allowed_files:
                    continue
                filepath = INDEX_DIR / filename
                # 自動備份
                if filepath.exists():
                    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                    backup = INDEX_DIR / f"{filepath.stem}.{ts}.bak.json"
                    shutil.copy2(filepath, backup)
                with open(filepath, "w", encoding="utf-8") as f:
                    json.dump(content, f, ensure_ascii=False, indent=2)
                    f.write("\n")
                saved.append(filename)

            self._respond_json({"status": "ok", "saved": saved})
        except Exception as e:
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            err = json.dumps({"status": "error", "message": str(e)})
            self.wfile.write(err.encode("utf-8"))

    def _respond_json(self, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)


def run_server(port: int):
    """啟動 HTTP server（內層 process 使用）。"""
    print(f"╔════════════════════════════════════════════╗")
    print(f"║  Memory Reviewer Server                    ║")
    print(f"║  http://localhost:{port:<5}                    ║")
    print(f"║  Project: {PROJECT_ROOT.name:<31} ║")
    print(f"║  Hot-reload: enabled (watchdog)            ║")
    print(f"╚════════════════════════════════════════════╝")

    server = http.server.HTTPServer(("localhost", port), MemoryReviewerHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
        server.server_close()


def run_with_hot_reload(port: int):
    """外層 wrapper：用 watchdog 監控檔案變更，自動重啟 server subprocess。"""
    try:
        from watchdog.observers import Observer
        from watchdog.events import FileSystemEventHandler
    except ImportError:
        print("⚠️  watchdog 未安裝，使用 pip install watchdog 安裝後即可啟用熱啟動")
        print("   目前以一般模式啟動...\n")
        run_server(port)
        return

    class ReloadHandler(FileSystemEventHandler):
        def __init__(self):
            self.process = None
            self.last_reload = 0

        def start_server(self):
            env = os.environ.copy()
            env["_MEMORY_SERVER_CHILD"] = "1"
            self.process = subprocess.Popen(
                [sys.executable, __file__, "--port", str(port)],
                env=env,
            )

        def stop_server(self):
            if self.process and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()

        def restart_server(self):
            now = time.time()
            # 防止短時間內多次重啟（debounce 1 秒）
            if now - self.last_reload < 1.0:
                return
            self.last_reload = now
            print("\n🔄 檔案變更偵測到，重新啟動 server...\n")
            self.stop_server()
            time.sleep(0.3)
            self.start_server()

        def on_modified(self, event):
            if event.is_directory:
                return
            path = event.src_path
            if any(path.endswith(ext) for ext in (".py", ".html", ".css", ".js")):
                self.restart_server()

        def on_created(self, event):
            self.on_modified(event)

    handler = ReloadHandler()
    observer = Observer()
    observer.schedule(handler, str(TOOLS_DIR), recursive=True)
    observer.start()

    print("👀 Hot-reload 監控已啟動，監控目錄:", TOOLS_DIR)
    print("   修改 .py / .html / .css / .js 檔案將自動重啟 server\n")

    handler.start_server()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n停止 hot-reload watcher...")
        handler.stop_server()
        observer.stop()
    observer.join()


def main():
    port = 8765
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        if arg == "--port" and i + 1 < len(args):
            port = int(args[i + 1])

    # 子 process 模式：直接跑 server
    if os.environ.get("_MEMORY_SERVER_CHILD") == "1":
        run_server(port)
        return

    # 主 process：帶 hot-reload wrapper
    run_with_hot_reload(port)


if __name__ == "__main__":
    main()
