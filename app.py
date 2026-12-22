"""Local HTTP entry point. Run with Python 3.10 or newer."""

import argparse
import json
import logging
import re
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from services import (AppError, MAX_FILE, VIDEO_ID, api_key, clean_subtitle,
                      fetch_direct_subtitle, fetch_subtitle, filter_videos,
                      sanitize_filename, render_highlights, render_highlight_input)


STATIC = Path(__file__).resolve().parent / "static"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
SUBTITLE_LOCK = Lock()
next_subtitle_at = 0.0


class LocalServer(ThreadingHTTPServer):
    # Winsock's SO_REUSEADDR can let two processes bind the same port.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def validate_video(body):
    video_id, title = body.get("video_id"), body.get("title")
    if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id):
        raise AppError("ID video không hợp lệ.")
    if not isinstance(title, str) or not title.strip() or len(title) > 500:
        raise AppError("Tiêu đề video bị thiếu hoặc không hợp lệ.")
    return video_id, sanitize_filename(title, video_id)


def download_queued(body, video_id):
    global next_subtitle_at
    raw_key = body.get("downsub_key")
    if raw_key is not None and not isinstance(raw_key, str):
        raise AppError("Khóa API DownSub không hợp lệ.")
    key = api_key(raw_key, "DownSub") if isinstance(raw_key, str) and raw_key.strip() else ""
    language = body.get("language", "")
    if language not in ("", "vi", "en"):
        raise AppError("Hãy chọn Tự động, Tiếng Việt hoặc Tiếng Anh.")
    if not SUBTITLE_LOCK.acquire(blocking=False):
        raise AppError("Hệ thống đang xử lý một video ở cửa sổ khác. Hãy thử lại sau.", 409)
    try:
        time.sleep(max(0.0, next_subtitle_at - time.monotonic()))
        if key:
            return fetch_subtitle(key, video_id, language)
        return fetch_direct_subtitle(video_id, language)
    finally:
        next_subtitle_at = time.monotonic() + 2
        SUBTITLE_LOCK.release()


def convert_upload(body):
    name, content = body.get("name"), body.get("content")
    if not isinstance(name, str) or not re.search(r"\.(txt|vtt|srt)$", name, re.I):
        raise AppError("Chỉ hỗ trợ file phụ đề .txt, .vtt hoặc .srt.")
    if not isinstance(content, str):
        raise AppError("Thiếu nội dung file phụ đề.")
    try:
        raw = content.encode("utf-8")
    except UnicodeError:
        raise AppError("Nội dung phụ đề không phải văn bản UTF-8 hợp lệ.") from None
    if len(raw) > MAX_FILE:
        raise AppError("File phụ đề vượt quá 2 MB.", 413)
    return clean_subtitle(raw, name.rsplit(".", 1)[1].lower())


class LocalHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def send_data(self, status, data, content_type, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if filename:
            fallback = re.sub(r"[^A-Za-z0-9_.-]", "_", filename) or "download.bin"
            self.send_header("Content-Disposition", f"attachment; filename={fallback}; filename*=UTF-8''{quote(filename, safe='')}")
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            logging.info("Trình duyệt đã ngắt kết nối khi nhận phản hồi.")

    def send_json(self, status, payload):
        self.send_data(status, json.dumps(payload, ensure_ascii=True).encode("utf-8"), "application/json")

    def is_local_request(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        return host in {f"127.0.0.1:{port}", f"localhost:{port}"} and origin in {None, f"http://{host}"}

    def do_GET(self):
        if not self.is_local_request():
            self.send_json(403, {"error": "Chỉ chấp nhận truy cập từ địa chỉ cục bộ."})
            return
        asset = ASSETS.get(self.path)
        if not asset:
            self.send_json(404, {"error": "Không tìm thấy trang."})
            return
        name, content_type = asset
        try:
            data = (STATIC / name).read_bytes()
        except OSError:
            logging.exception("Không đọc được tệp giao diện %s", name)
            self.send_json(500, {"error": "Không đọc được tệp giao diện. Hãy kiểm tra thư mục static và quyền đọc."})
            return
        self.send_data(200, data, content_type)

    def read_body(self):
        if self.headers.get_content_type() != "application/json":
            raise AppError("Yêu cầu phải có định dạng JSON.", 415)
        length = self.headers.get("Content-Length", "")
        limit = 8 * 1024 * 1024 if self.path == "/api/convert" else 512 * 1024
        if not re.fullmatch(r"[0-9]{1,9}", length):
            raise AppError("Kích thước yêu cầu không hợp lệ.")
        if not 0 < int(length) <= limit:
            raise AppError("Dữ liệu gửi lên vượt quá kích thước cho phép hoặc bị rỗng.", 413)
        try:
            body = json.loads(self.rfile.read(int(length)))
        except (ValueError, UnicodeError, RecursionError):
            raise AppError("Dữ liệu JSON không hợp lệ.") from None
        except TimeoutError:
            raise AppError("Hết thời gian nhận dữ liệu.", 408) from None
        if not isinstance(body, dict):
            raise AppError("Yêu cầu phải chứa một đối tượng JSON.")
        return body

    def do_POST(self):
        try:
            if not self.is_local_request():
                raise AppError("Chỉ chấp nhận yêu cầu cùng nguồn trên máy này.", 403)
            if self.path not in {"/api/videos", "/api/subtitle", "/api/convert", "/api/highlights", "/api/preview"}:
                raise AppError("Không tìm thấy chức năng.", 404)
            body = self.read_body()
            if self.path == "/api/videos":
                self.send_json(200, filter_videos(body))
                return
            if self.path == "/api/highlights":
                if body.get("input_text") is not None:
                    self.send_json(200, render_highlight_input(body))
                else:
                    self.send_data(200, render_highlights(body), "application/zip", "highlights.zip")
                return
            if self.path == "/api/preview":
                from services import render_preview
                self.send_json(200, render_preview(body))
                return
            video_id, filename = validate_video(body)
            content = download_queued(body, video_id) if self.path == "/api/subtitle" else convert_upload(body)
            self.send_data(200, content.encode("utf-8"), "text/plain", filename)
        except AppError as exc:
            self.send_json(exc.status, {"error": str(exc)})
        except Exception as exc:
            logging.error("Lỗi %s khi xử lý yêu cầu.", type(exc).__name__)
            self.send_json(500, {"error": "Ứng dụng gặp lỗi nội bộ. Hãy thử lại."})

    def log_request(self, code="-", size="-"):
        logging.info("%s %s %s", self.command, self.path.split("?")[0], code)


def main():
    # Windows may choose an ANSI code page for redirected output.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Công cụ lọc video YouTube và tải phụ đề tại máy.")
    parser.add_argument("--port", type=int, default=8765, help="Cổng cục bộ, mặc định 8765.")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Cổng phải nằm trong khoảng 1024–65535.")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        server = LocalServer(("127.0.0.1", args.port), LocalHandler)
    except OSError as exc:
        parser.exit(1, f"Không thể mở cổng {args.port}. Hãy thử cổng khác. ({exc})\n")
    with server:
        print(f"Mở http://127.0.0.1:{args.port} trên trình duyệt. Nhấn Ctrl+C để dừng.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nĐã dừng công cụ.")


if __name__ == "__main__":
    main()
