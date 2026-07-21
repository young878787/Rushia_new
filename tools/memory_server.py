#!/usr/bin/env python3
"""Memory Reviewer — Local HTTP Server

啟動方式: python tools/memory_server.py [--port PORT]
預設 port: 8765
"""

import http.server
import json
import shutil
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
INDEX_DIR = PROJECT_ROOT / "data" / "memory" / "index"
TRANSLATED_DIR = PROJECT_ROOT / "data" / "translated"


class MemoryReviewerHandler(http.server.SimpleHTTPRequestHandler):
    """Serve static files + JSON API for the Memory Reviewer frontend."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(TOOLS_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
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
                "source_index.json",
                "memory_index.json",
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


def main():
    port = 8765
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        if arg == "--port" and i + 1 < len(args):
            port = int(args[i + 1])

    print(f"╔════════════════════════════════════════════╗")
    print(f"║  Memory Reviewer Server                    ║")
    print(f"║  http://localhost:{port:<5}                    ║")
    print(f"║  Project: {PROJECT_ROOT.name:<31} ║")
    print(f"╚════════════════════════════════════════════╝")

    server = http.server.HTTPServer(("localhost", port), MemoryReviewerHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
        server.server_close()


if __name__ == "__main__":
    main()
