"""Offline Android entry point: run the existing FastAPI workbench on localhost."""
from __future__ import annotations

import os
import socket
import threading
import time

PORT = 18765
_server = None
_lock = threading.Lock()


def _pydantic_v1_shim() -> None:
    """The Android build uses pydantic 1.x (pydantic-core has no Android wheel)."""
    try:
        from pydantic import BaseModel
    except Exception:
        return
    if not hasattr(BaseModel, "model_dump"):
        BaseModel.model_dump = lambda self, *args, **kwargs: self.dict(*args, **kwargs)
    if not hasattr(BaseModel, "model_copy"):
        BaseModel.model_copy = lambda self, *args, **kwargs: self.copy(*args, **kwargs)


def start(data_dir: str) -> str:
    global _server
    with _lock:
        if _server is not None:
            return "http://127.0.0.1:%d/" % PORT
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=0.4):
                return "http://127.0.0.1:%d/" % PORT
        except OSError:
            pass
        os.environ["ET_DATA_DIR"] = str(data_dir)
        os.environ["ET_NO_BROWSER"] = "1"
        os.environ["ET_MOBILE"] = "1"
        _pydantic_v1_shim()
        from app.main import app  # noqa: E402  (data dir must be set first)
        import uvicorn  # noqa: E402

        config = uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                log_level="warning", access_log=False)
        server = uvicorn.Server(config)
        _server = server
        threading.Thread(target=server.run, daemon=True, name="offline-uvicorn").start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
                return "http://127.0.0.1:%d/" % PORT
        except OSError:
            time.sleep(0.2)
    raise RuntimeError("本地翻译服务未能启动")


def _start_translation_service(action: str, book_id: str = "") -> None:
    """Best-effort bridge to the Java foreground service; never raises."""
    try:
        from java import jclass

        activity_thread = jclass("android.app.ActivityThread")
        app = activity_thread.currentApplication()
        if app is None:
            return
        intent_cls = jclass("android.content.Intent")
        service_cls = jclass("com.ebooktranslator.offline.TranslationService")
        intent = intent_cls(app, service_cls)
        intent.setAction(action)
        if book_id:
            intent.putExtra("book_id", str(book_id))
        intent.putExtra("server_url", "http://127.0.0.1:%d/" % PORT)
        app.startForegroundService(intent)
    except Exception:
        pass


def notify_translation_start(book_id: str) -> None:
    _start_translation_service(
        "com.ebooktranslator.offline.START_TRANSLATION", book_id)


def notify_translation_stop() -> None:
    _start_translation_service(
        "com.ebooktranslator.offline.STOP_TRANSLATION")


def pdf_page_count(pdf_path: str) -> int:
    from java import jclass
    cls = jclass("com.ebooktranslator.offline.PdfVisionRenderer")
    return int(cls.pageCount(str(pdf_path)))


def render_pdf_page(pdf_path: str, page_index: int, max_side: int = 1280) -> bytes | None:
    from java import jclass
    cls = jclass("com.ebooktranslator.offline.PdfVisionRenderer")
    data = cls.renderOptimizedPage(str(pdf_path), int(page_index), int(max_side))
    return bytes(data) if data is not None else None


def stitch_pdf_pages(img1: bytes, img2: bytes) -> bytes:
    from java import jclass
    cls = jclass("com.ebooktranslator.offline.PdfVisionRenderer")
    return bytes(cls.stitchTwoPages(img1, img2))