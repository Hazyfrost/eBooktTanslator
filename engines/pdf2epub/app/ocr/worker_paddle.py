"""PP-OCRv6 worker process (runs inside the dedicated OCR venv).

Protocol: newline-delimited JSON on stdin/stdout.

    {"op":"init","det_model":"PP-OCRv6_medium_det","rec_model":"PP-OCRv6_medium_rec","device":"gpu:0"}
    {"op":"recognize","id":"p1","image":"C:/.../page.png"}
    {"op":"shutdown"}

Every request gets exactly one response line:
    {"id":"p1","ok":true,"lines":[{"text":...,"bbox":[x0,y0,x1,y1],"score":...}],...}

Paddle/PaddleX log to stderr; stdout is reserved for protocol messages.
This file intentionally imports no ``app`` modules so it can run with any
interpreter that has paddleocr installed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from typing import Any

_real_stdout = sys.stdout
# The parent reads UTF-8. Windows pipes default to the ANSI code page (cp936),
# which silently turned Chinese OCR text into U+FFFD.
for _stream in (sys.stdin, sys.stdout):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


class _Quiet:
    """Redirect library chatter away from the protocol stream."""

    def __enter__(self):
        sys.stdout = sys.stderr

    def __exit__(self, *exc):
        sys.stdout = _real_stdout


def emit(payload: dict[str, Any]) -> None:
    _real_stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    _real_stdout.flush()


def _bbox_from_poly(poly: Any, width: int, height: int) -> list[float]:
    xs = [float(point[0]) for point in poly]
    ys = [float(point[1]) for point in poly]
    return [max(0.0, min(xs)), max(0.0, min(ys)),
            min(float(width), max(xs)), min(float(height), max(ys))]


class MockEngine:
    def __init__(self) -> None:
        self.calls = 0

    def predict(self, image: str) -> list[dict]:
        from PIL import Image

        with Image.open(image) as img:
            width, height = img.size
        self.calls += 1
        lines = []
        for index in range(3):
            y = height * (0.1 + index * 0.1)
            lines.append({
                "text": f"测试行 {index + 1}",
                "bbox": [width * 0.1, y, width * 0.9, y + height * 0.05],
                "score": 0.99 - index * 0.02,
            })
        return [{"lines": lines, "width": width, "height": height}]


class PaddleEngine:
    def __init__(self, det_model: str, rec_model: str, device: str) -> None:
        from paddleocr import PaddleOCR

        with _Quiet():
            self.engine = PaddleOCR(
                text_detection_model_name=det_model,
                text_recognition_model_name=rec_model,
                device=device,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
            )
        self.det_model = det_model
        self.rec_model = rec_model
        self.device = device

    def predict(self, image: str) -> list[dict]:
        with _Quiet():
            results = self.engine.predict(image)
        output: list[dict] = []
        for result in results:
            texts = list(result["rec_texts"])
            scores = [float(score) for score in result["rec_scores"]]
            polys = result["rec_polys"]
            from PIL import Image

            with Image.open(image) as img:
                width, height = img.size
            lines = []
            for text, score, poly in zip(texts, scores, polys):
                lines.append({
                    "text": text,
                    "bbox": _bbox_from_poly(poly, width, height),
                    "score": score,
                })
            output.append({"lines": lines, "width": width, "height": height})
        return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args()

    engine: Any = None
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except json.JSONDecodeError as exc:
            emit({"ok": False, "error": f"bad json: {exc}"})
            continue
        op = request.get("op")
        request_id = request.get("id")
        if op == "shutdown":
            emit({"id": request_id, "ok": True})
            return 0
        if op == "init":
            try:
                started = time.time()
                if args.mock:
                    engine = MockEngine()
                else:
                    engine = PaddleEngine(
                        request.get("det_model", "PP-OCRv6_medium_det"),
                        request.get("rec_model", "PP-OCRv6_medium_rec"),
                        request.get("device", "gpu:0"),
                    )
                emit({"id": request_id, "ok": True,
                      "init_sec": round(time.time() - started, 2)})
            except Exception as exc:  # noqa: BLE001
                emit({"id": request_id, "ok": False,
                      "error": f"{type(exc).__name__}: {exc}",
                      "trace": traceback.format_exc()[-2000:]})
            continue
        if op == "recognize":
            if engine is None:
                emit({"id": request_id, "ok": False, "error": "not initialized"})
                continue
            try:
                started = time.time()
                results = engine.predict(request["image"])
                payload = results[0] if results else {"lines": []}
                payload.update({
                    "id": request_id, "ok": True,
                    "elapsed_sec": round(time.time() - started, 3),
                    "model": getattr(engine, "rec_model", "mock"),
                    "device": getattr(engine, "device", "mock"),
                })
                emit(payload)
            except Exception as exc:  # noqa: BLE001
                emit({"id": request_id, "ok": False,
                      "error": f"{type(exc).__name__}: {exc}",
                      "trace": traceback.format_exc()[-2000:]})
            continue
        emit({"id": request_id, "ok": False, "error": f"unknown op: {op}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
