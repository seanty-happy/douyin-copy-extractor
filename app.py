#!/usr/bin/env python3
"""抖音文案提取本地界面。"""

from __future__ import annotations

import json
import os
import threading
import webbrowser
from dataclasses import asdict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import extract

ROOT = Path(__file__).resolve().parent
UI_FILE = ROOT / "ui.html"
ENV_FILE = ROOT / ".env"
OUTPUT_DIR = ROOT / "output"
HOST = "127.0.0.1"
PORT = 8765
EXTRACT_LOCK = threading.Lock()


def duration_text(ms: int) -> str:
    if not ms:
        return "未知"
    seconds = ms / 1000
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def save_api_key(api_key: str) -> None:
    lines: list[str] = []
    if ENV_FILE.is_file():
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    replaced = False
    next_lines: list[str] = []
    for line in lines:
        if line.startswith("DASHSCOPE_API_KEY="):
            next_lines.append(f"DASHSCOPE_API_KEY={api_key}")
            replaced = True
        else:
            next_lines.append(line)
    if not replaced:
        if next_lines and next_lines[-1].strip():
            next_lines.append("")
        next_lines.append(f"DASHSCOPE_API_KEY={api_key}")
    ENV_FILE.write_text("\n".join(next_lines) + "\n", encoding="utf-8")
    os.environ["DASHSCOPE_API_KEY"] = api_key


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, raw, "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in {"/", "/index.html"}:
            self._send(200, UI_FILE.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/api/status":
            extract.load_dotenv(ENV_FILE)
            self._json(200, {"ok": True, "has_api_key": bool(os.getenv("DASHSCOPE_API_KEY", "").strip())})
            return
        self._json(404, {"ok": False, "message": "未找到页面"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            payload = self._read_json()
        except json.JSONDecodeError:
            self._json(400, {"ok": False, "message": "请求格式不正确"})
            return

        if path == "/api/key":
            api_key = str(payload.get("api_key") or "").strip()
            if not api_key.startswith("sk-"):
                self._json(400, {"ok": False, "message": "API Key 格式不对，一般以 sk- 开头。"})
                return
            save_api_key(api_key)
            self._json(200, {"ok": True, "message": "API Key 已写入本地 .env。"})
            return

        if path == "/api/save":
            markdown = str(payload.get("markdown") or "").strip()
            if not markdown:
                self._json(400, {"ok": False, "message": "没有可保存的结果。"})
                return
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            name = datetime.now().strftime("文案_%Y%m%d_%H%M%S.md")
            dest = OUTPUT_DIR / name
            dest.write_text(markdown, encoding="utf-8")
            self._json(200, {"ok": True, "message": f"已保存到 {dest}"})
            return

        if path == "/api/extract":
            text = str(payload.get("text") or "").strip()
            if not text:
                self._json(400, {"ok": False, "message": "请粘贴抖音分享文案或短链。"})
                return
            api_key = str(payload.get("api_key") or "").strip()
            if api_key:
                os.environ["DASHSCOPE_API_KEY"] = api_key
            extract.load_dotenv(ENV_FILE)
            if not EXTRACT_LOCK.acquire(blocking=False):
                self._json(429, {"ok": False, "message": "正在提取上一条，请稍后再试。"})
                return
            try:
                result = extract.extract_copy(
                    text,
                    transcribe_audio=bool(payload.get("transcribe", True)),
                    polish=bool(payload.get("polish", True)),
                    keep_media=bool(payload.get("keep_media", False)),
                )
            except Exception as exc:
                self._json(500, {"ok": False, "message": str(exc)})
                return
            finally:
                EXTRACT_LOCK.release()
            self._json(
                200,
                {
                    "ok": True,
                    "markdown": extract.render_markdown(result),
                    "video": asdict(result.video),
                    "caption": result.caption,
                    "transcript": result.transcript,
                    "polished": result.polished,
                    "duration": duration_text(result.video.duration_ms),
                },
            )
            return

        self._json(404, {"ok": False, "message": "未找到接口"})


def main() -> None:
    extract.load_dotenv(ENV_FILE)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}/"
    print(f"界面已启动：{url}", flush=True)
    print("关闭这个窗口就会停止服务。", flush=True)
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
