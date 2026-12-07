"""OCR 抽象层：所有引擎输出统一为 OcrPageResult。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class OcrLine:
    text: str
    bbox: list[float]              # image pixels: [x0, y0, x1, y1]
    score: float
    poly: list[list[float]] | None = None

    def to_dict(self) -> dict:
        return {"text": self.text, "bbox": [round(v, 2) for v in self.bbox],
                "score": round(self.score, 4), "poly": self.poly}


@dataclass
class OcrPageResult:
    page_index: int
    lines: list[OcrLine]
    width: int
    height: int
    model: str = ""
    device: str = ""
    elapsed_sec: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def avg_score(self) -> float:
        return sum(line.score for line in self.lines) / max(1, len(self.lines))

    def to_dict(self) -> dict:
        return {
            "page_index": self.page_index,
            "width": self.width, "height": self.height,
            "model": self.model, "device": self.device,
            "elapsed_sec": round(self.elapsed_sec, 3),
            "avg_score": round(self.avg_score, 4),
            "lines": [line.to_dict() for line in self.lines],
        }


@runtime_checkable
class OcrEngine(Protocol):
    name: str

    def recognize(self, image_path: str, page_index: int = 0) -> OcrPageResult: ...

    def close(self) -> None: ...


class OcrError(RuntimeError):
    pass
