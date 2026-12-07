"""PP-OCRv6 客户端：在独立进程/独立 venv 中常驻 GPU 模型。

主程序只通过 JSONL 协议与 worker 通信，不直接 import paddle，避免依赖冲突，
也避免 GUI 线程被模型加载阻塞。
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .base import OcrError, OcrEngine, OcrLine, OcrPageResult

WORKER = Path(__file__).with_name("worker_paddle.py")


class PaddleV6Engine(OcrEngine):
    name = "paddle_v6"

    def __init__(self, python: str | Path, *, det_model: str = "PP-OCRv6_medium_det",
                 rec_model: str = "PP-OCRv6_medium_rec", device: str = "gpu:0",
                 mock: bool = False, init_timeout: float = 300.0,
                 request_timeout: float = 300.0) -> None:
        self.python = str(python)
        self.det_model = det_model
        self.rec_model = rec_model
        self.device = device
        self.request_timeout = request_timeout
        self._id = 0
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue()
        command = [self.python, str(WORKER)]
        if mock:
            command.append("--mock")
        self._proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            errors="replace", bufsize=1,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        reply = self._request({"op": "init", "det_model": det_model,
                               "rec_model": rec_model, "device": device},
                              timeout=init_timeout)
        if not reply.get("ok"):
            self.close()
            raise OcrError(f"OCR 初始化失败: {reply.get('error')}")
        self.init_sec = float(reply.get("init_sec", 0) or 0)

    # ------------------------------------------------------------------ io
    def _read_loop(self) -> None:
        assert self._proc.stdout is not None
        for line in self._proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._queue.put(json.loads(line))
            except json.JSONDecodeError:
                continue

    def _request(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        self._id += 1
        request_id = f"r{self._id}"
        payload["id"] = request_id
        if self._proc.poll() is not None:
            raise OcrError("OCR 进程已退出")
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OcrError(f"OCR 请求超时（{timeout:.0f}s）")
            try:
                reply = self._queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise OcrError(f"OCR 请求超时（{timeout:.0f}s）") from exc
            if reply.get("id") != request_id:
                continue
            return reply

    # ------------------------------------------------------------- public
    def recognize(self, image_path: str, page_index: int = 0) -> OcrPageResult:
        reply = self._request({"op": "recognize", "image": str(image_path)},
                              timeout=self.request_timeout)
        if not reply.get("ok"):
            raise OcrError(f"OCR 识别失败: {reply.get('error')}")
        lines = [
            OcrLine(text=str(item.get("text", "")),
                    bbox=[float(v) for v in item.get("bbox", [0, 0, 0, 0])],
                    score=float(item.get("score", 0.0)))
            for item in reply.get("lines", [])
        ]
        width = int(reply.get("width", 0))
        height = int(reply.get("height", 0))
        if not width or not height:
            from PIL import Image

            with Image.open(image_path) as img:
                width, height = img.size
        return OcrPageResult(
            page_index=page_index, lines=lines,
            width=width, height=height,
            model=str(reply.get("model", self.rec_model)),
            device=str(reply.get("device", self.device)),
            elapsed_sec=float(reply.get("elapsed_sec", 0) or 0),
        )

    def close(self) -> None:
        if self._proc.poll() is None:
            try:
                self._request({"op": "shutdown"}, timeout=5)
            except OcrError:
                pass
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._proc.kill()

    def __enter__(self) -> "PaddleV6Engine":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def default_engine(python: str | Path, *, device: str = "gpu:0",
                   model: str = "PP-OCRv6_medium") -> PaddleV6Engine:
    size = model.rsplit("_", 1)[-1] if "_" in model else "medium"
    return PaddleV6Engine(python, det_model=f"PP-OCRv6_{size}_det",
                          rec_model=f"PP-OCRv6_{size}_rec", device=device)
