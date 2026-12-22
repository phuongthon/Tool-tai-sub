"""Desktop shell for the local web UI, similar to iMuse."""
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import webview

ROOT = Path(__file__).resolve().parent
PORT = 8765


def wait_for_server(url):
    for _ in range(60):
        try:
            with urllib.request.urlopen(url, timeout=1):
                return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError("Không khởi động được server giao diện.")


server = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "--port", str(PORT)], cwd=ROOT)
try:
    wait_for_server(f"http://127.0.0.1:{PORT}/")
    webview.create_window("Công cụ YouTube", f"http://127.0.0.1:{PORT}/", width=1400, height=900, min_size=(980, 680))
    webview.start()
finally:
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
