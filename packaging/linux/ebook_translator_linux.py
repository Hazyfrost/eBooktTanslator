"""Linux desktop entrypoint (AppImage / PyInstaller).

Starts the FastAPI workbench on a free loopback port and opens either an
embedded WebView (if pywebview is installed and display is available) or
the system default browser as a zero-dependency fallback.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn


def _free_port(preferred: int = 8765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])


def _wait_ready(url: str, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.monotonic() < deadline:
        try:
            with opener.open(url + "/api/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def main() -> int:
    # Persist user data under XDG_DATA_HOME when running from read-only AppImage
    if not os.environ.get("ET_DATA_DIR"):
        xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        os.environ["ET_DATA_DIR"] = str(xdg_data / "ebook-translator")

    # Avoid Chromium/QtWebEngine sandbox crashes inside AppImage / Wayland
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox")

    host = os.environ.get("ET_HOST", "127.0.0.1")
    port = int(os.environ.get("ET_PORT") or _free_port(8765))
    url = f"http://{host}:{port}"

    server = uvicorn.Server(
        uvicorn.Config("app.main:app", host=host, port=port, reload=False, log_level="warning")
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()

    _wait_ready(url)

    use_web = "--web" in sys.argv or os.environ.get("ET_LINUX_WEB") == "1"
    if not use_web:
        try:
            import webview  # type: ignore[import-not-found]
            webview.create_window("电子书翻译台", url, width=1360, height=860, min_size=(960, 640))
            webview.start()
            server.should_exit = True
            return 0
        except Exception:
            pass

    if os.environ.get("ET_NO_BROWSER", "0") != "1":
        try:
            webbrowser.open(url)
        except Exception:
            pass

    try:
        while t.is_alive():
            t.join(timeout=0.5)
    except KeyboardInterrupt:
        server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
