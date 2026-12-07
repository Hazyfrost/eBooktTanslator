"""PDF 读取与类型检测（阶段 M1）。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import pymupdf as fitz


@dataclass
class PdfInfo:
    path: Path
    sha256: str
    size_bytes: int
    page_count: int
    encrypted: bool
    kind: str                 # text | scanned | mixed | unknown
    text_ratio: float
    sampled_pages: list[int] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)
    estimated_dpi: int | None = None
    warnings: list[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "path": str(self.path), "sha256": self.sha256,
            "size_bytes": self.size_bytes, "page_count": self.page_count,
            "encrypted": self.encrypted, "kind": self.kind,
            "text_ratio": round(self.text_ratio, 4),
            "sampled_pages": self.sampled_pages,
            "metadata": self.metadata, "estimated_dpi": self.estimated_dpi,
            "warnings": self.warnings, "error": self.error,
        }


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def sample_indexes(page_count: int, limit: int = 8) -> list[int]:
    """Evenly spaced page indexes, always including the first and last page."""
    if page_count <= 0:
        return []
    if page_count <= limit:
        return list(range(page_count))
    step = (page_count - 1) / (limit - 1)
    return sorted({round(i * step) for i in range(limit)})


def inspect_pdf(path: str | Path) -> PdfInfo:
    source = Path(path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"PDF 不存在: {source}")
    info = PdfInfo(
        path=source, sha256=sha256_file(source), size_bytes=source.stat().st_size,
        page_count=0, encrypted=False, kind="unknown", text_ratio=0.0,
    )
    try:
        doc = fitz.open(source)
    except Exception as exc:  # noqa: BLE001 - report, don't crash the pipeline
        info.error = f"{type(exc).__name__}: {exc}"
        info.warnings.append("PDF 无法打开，需要结构修复")
        return info

    with doc:
        info.page_count = len(doc)
        info.encrypted = bool(doc.needs_pass)
        info.metadata = {k: v for k, v in (doc.metadata or {}).items() if v}
        if info.encrypted:
            info.warnings.append("PDF 已加密，需要密码或先解密")
            info.kind = "unknown"
            return info
        if info.page_count == 0:
            info.warnings.append("PDF 没有页面")
            return info

        indexes = sample_indexes(info.page_count)
        info.sampled_pages = indexes
        text_pages = 0
        for index in indexes:
            page = doc[index]
            text = (page.get_text("text") or "").strip()
            has_images = bool(page.get_images(full=True))
            if len(text) >= 20:
                text_pages += 1
            elif not has_images:
                info.warnings.append(f"第 {index + 1} 页无文本层也无图像")
        info.text_ratio = text_pages / max(1, len(indexes))
        if info.text_ratio >= 0.8:
            info.kind = "text"
        elif info.text_ratio <= 0.2:
            info.kind = "scanned"
        else:
            info.kind = "mixed"

        info.estimated_dpi = _estimate_dpi(doc)
    return info


def _estimate_dpi(doc: fitz.Document) -> int | None:
    """Estimate scan resolution from the first page with a full-page image."""
    for index in sample_indexes(len(doc), 3):
        page = doc[index]
        rect = page.rect
        if rect.width <= 0 or rect.height <= 0:
            continue
        for image in page.get_images(full=True):
            xref = image[0]
            try:
                width = doc.extract_image(xref).get("width") or 0
            except Exception:  # noqa: BLE001 - broken image object
                continue
            if width and width / (rect.width / 72.0) >= 72:
                return round(width / (rect.width / 72.0))
    return None


def open_pdf(path: str | Path) -> fitz.Document:
    """Open a PDF and fail with a readable message instead of a traceback."""
    try:
        doc = fitz.open(path)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"无法打开 PDF: {type(exc).__name__}: {exc}") from exc
    if doc.needs_pass:
        doc.close()
        raise RuntimeError("PDF 已加密，请先解密后再处理")
    return doc


def page_text_lengths(doc: fitz.Document, indexes: Iterable[int]) -> dict[int, int]:
    return {index: len((doc[index].get_text("text") or "").strip()) for index in indexes}
