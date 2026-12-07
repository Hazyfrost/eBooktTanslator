"""统一文档模型的 M2 子集：页 → 块 → 行，坐标同时保留 PDF 点与图像像素。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class LayoutLine:
    text: str
    bbox_pt: list[float]       # PDF points
    bbox_px: list[float]       # image pixels
    score: float
    order: int = 0

    def to_dict(self) -> dict:
        return {"text": self.text,
                "bbox_pt": [round(v, 2) for v in self.bbox_pt],
                "bbox_px": [round(v, 1) for v in self.bbox_px],
                "score": round(self.score, 4), "order": self.order}


@dataclass
class LayoutBlock:
    id: str
    type: str
    bbox_pt: list[float]
    bbox_px: list[float]
    order: int
    lines: list[LayoutLine] = field(default_factory=list)
    mineru_text: str = ""
    source_type: str = ""
    orphan: bool = False
    mineru_similarity: float = -1.0
    conflict: bool = False
    reocr: bool = False
    classification_reason: str = ""
    classification_method: str = ""

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines).strip()

    @property
    def confidence(self) -> float:
        if not self.lines:
            return 0.0
        chars = sum(max(1, len(line.text)) for line in self.lines)
        return sum(line.score * max(1, len(line.text)) for line in self.lines) / chars

    def to_dict(self) -> dict:
        return {"id": self.id, "type": self.type,
                "bbox_pt": [round(v, 2) for v in self.bbox_pt],
                "bbox_px": [round(v, 1) for v in self.bbox_px],
                "order": self.order, "orphan": self.orphan,
                "source_type": self.source_type,
                "confidence": round(self.confidence, 4),
                "mineru_similarity": (round(self.mineru_similarity, 3)
                                      if self.mineru_similarity >= 0 else None),
                "conflict": self.conflict, "reocr": self.reocr,
                "classification_reason": self.classification_reason,
                "classification_method": self.classification_method,
                "text": self.text, "mineru_text": self.mineru_text,
                "lines": [line.to_dict() for line in self.lines]}


@dataclass
class PageLayout:
    pdf_index: int
    width_pt: float
    height_pt: float
    width_px: int
    height_px: int
    blocks: list[LayoutBlock]
    ocr_elapsed_sec: float = 0.0
    ocr_model: str = ""
    reocr_attempted: int = 0
    reocr_replaced: int = 0
    source_pdf_page: int = 0
    logical_id: str = ""
    source_sha256: str = ""
    cache_key: str = ""

    @property
    def lines(self) -> list[LayoutLine]:
        return [line for block in self.blocks for line in block.lines]

    def stats(self) -> dict[str, Any]:
        lines = self.lines
        return {
            "blocks": len(self.blocks), "lines": len(lines),
            "orphan_lines": sum(1 for block in self.blocks if block.orphan
                                for _ in block.lines),
            "orphan_blocks": sum(1 for block in self.blocks if block.orphan),
            "avg_score": round(sum(line.score for line in lines) / max(1, len(lines)), 4),
            "ocr_elapsed_sec": round(self.ocr_elapsed_sec, 3),
            "reocr_attempted": self.reocr_attempted,
            "reocr_replaced": self.reocr_replaced,
        }

    def to_dict(self) -> dict:
        return {"pdf_index": self.pdf_index,
                "source_pdf_page": self.source_pdf_page,
                "logical_id": self.logical_id,
                "source_sha256": self.source_sha256,
                "cache_key": self.cache_key,
                "width_pt": round(self.width_pt, 2), "height_pt": round(self.height_pt, 2),
                "width_px": self.width_px, "height_px": self.height_px,
                "ocr_model": self.ocr_model,
                "ocr_elapsed_sec": round(self.ocr_elapsed_sec, 3),
                "reocr_attempted": self.reocr_attempted,
                "reocr_replaced": self.reocr_replaced,
                "stats": self.stats(),
                "blocks": [block.to_dict() for block in self.blocks]}


@dataclass
class BookLayout:
    pages: list[PageLayout]
    mineru_version: str = ""
    ocr_model: str = ""
    elapsed_sec: float = 0.0

    def stats(self) -> dict[str, Any]:
        lines = [line for page in self.pages for line in page.lines]
        return {
            "pages": len(self.pages),
            "blocks": sum(len(page.blocks) for page in self.pages),
            "lines": len(lines),
            "avg_score": round(sum(line.score for line in lines) / max(1, len(lines)), 4),
            "orphan_lines": sum(page.stats()["orphan_lines"] for page in self.pages),
            "orphan_blocks": sum(page.stats()["orphan_blocks"] for page in self.pages),
            "conflicts": sum(1 for page in self.pages for block in page.blocks
                             if block.conflict),
            "reocr_attempted": sum(page.reocr_attempted for page in self.pages),
            "reocr_replaced": sum(page.reocr_replaced for page in self.pages),
            "mineru_version": self.mineru_version,
            "ocr_model": self.ocr_model,
            "elapsed_sec": round(self.elapsed_sec, 2),
        }

    def to_dict(self) -> dict:
        return {"stats": self.stats(),
                "pages": [page.to_dict() for page in self.pages]}
