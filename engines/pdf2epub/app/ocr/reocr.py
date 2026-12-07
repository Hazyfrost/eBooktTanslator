"""低置信行与局部区域的二次识别（M3）。

做法：裁切行/区域 → 放大 2 倍 → 交给同一个 PP-OCRv6 引擎重识别 → 把坐标映射回
原页 → 仅在「置信度提升且文本相近」时替换，否则保留原结果并记录。
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from PIL import Image

from .base import OcrEngine, OcrLine, OcrPageResult

_MIN_SIMILARITY = 0.5
_MIN_GAIN = 0.02


@dataclass
class ReocrOutcome:
    page: OcrPageResult
    attempted: int = 0
    replaced: int = 0
    details: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"attempted": self.attempted, "replaced": self.replaced,
                "details": self.details}


def _similarity(left: str, right: str) -> float:
    from ..document.fusion import text_similarity

    return text_similarity(left, right)


def _map_bbox(bbox: list[float], offset: tuple[int, int], scale: float) -> list[float]:
    return [offset[0] + bbox[0] / scale, offset[1] + bbox[1] / scale,
            offset[0] + bbox[2] / scale, offset[1] + bbox[3] / scale]


def _recognize_crop(engine: OcrEngine, image: Image.Image, bbox: list[float],
                    workdir: Path, scale: float) -> tuple[OcrPageResult, tuple[int, int]]:
    width, height = image.size
    left = max(0, int(bbox[0]) - 4)
    top = max(0, int(bbox[1]) - 4)
    right = min(width, int(bbox[2]) + 4)
    bottom = min(height, int(bbox[3]) + 4)
    crop = image.crop((left, top, right, bottom))
    crop = crop.resize((max(1, int(crop.width * scale)),
                        max(1, int(crop.height * scale))), Image.LANCZOS)
    path = workdir / f"crop_{left}_{top}_{right}_{bottom}.png"
    crop.save(path)
    return engine.recognize(str(path), page_index=0), (left, top)


def reocr_low_confidence(image_path: str | Path, ocr: OcrPageResult,
                         engine: OcrEngine, *, threshold: float = 0.85,
                         max_lines: int = 25, scale: float = 2.0) -> ReocrOutcome:
    """对低置信行做局部重识别；返回新的 OcrPageResult（不修改入参）。"""
    image = Image.open(image_path).convert("RGB")
    lines = [replace(line) for line in ocr.lines]
    low = sorted((index for index, line in enumerate(lines) if line.score < threshold),
                 key=lambda index: lines[index].score)[:max_lines]
    outcome = ReocrOutcome(page=OcrPageResult(
        page_index=ocr.page_index, lines=lines, width=ocr.width, height=ocr.height,
        model=ocr.model, device=ocr.device, elapsed_sec=ocr.elapsed_sec))
    if not low:
        return outcome

    with tempfile.TemporaryDirectory(prefix="ip2e-reocr-") as temp:
        workdir = Path(temp)
        for index in low:
            line = lines[index]
            outcome.attempted += 1
            try:
                result, offset = _recognize_crop(engine, image, line.bbox, workdir, scale)
            except Exception as exc:  # noqa: BLE001 - keep the original line
                outcome.details.append({"line": line.text, "error": str(exc)})
                continue
            candidates = [
                candidate for candidate in result.lines
                if _similarity(candidate.text, line.text) >= _MIN_SIMILARITY
            ]
            if not candidates:
                outcome.details.append({"line": line.text, "kept": "no similar candidate"})
                continue
            best = max(candidates, key=lambda candidate: candidate.score)
            if best.score <= line.score + _MIN_GAIN:
                outcome.details.append({"line": line.text, "kept": "no gain"})
                continue
            previous = line.text
            line.text = best.text
            line.score = best.score
            line.bbox = _map_bbox(best.bbox, offset, scale)
            outcome.replaced += 1
            outcome.details.append({"before": previous, "after": best.text,
                                    "score": round(best.score, 3)})
    return outcome


def reocr_region(image_path: str | Path, bbox: list[float], engine: OcrEngine,
                 *, scale: float = 2.0) -> OcrPageResult:
    """识别页面上的局部区域，坐标映射回整页。"""
    image = Image.open(image_path).convert("RGB")
    with tempfile.TemporaryDirectory(prefix="ip2e-region-") as temp:
        result, offset = _recognize_crop(engine, image, bbox, Path(temp), scale)
    result.lines = [
        replace(line, bbox=_map_bbox(line.bbox, offset, scale))
        for line in result.lines
    ]
    return result
