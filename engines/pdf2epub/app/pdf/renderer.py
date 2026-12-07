"""页面渲染与原始页图存档（阶段 M1）。

每页渲染结果写入独立目录，按 sha256 记录，原始 PDF 与原始页图永不被覆盖。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import pymupdf as fitz

Progress = Callable[[int, int, str], None]


@dataclass
class RenderedPage:
    pdf_index: int              # 0-based physical page
    path: Path
    width_px: int
    height_px: int
    dpi: int
    sha256: str
    size_pt: tuple[float, float]

    def to_dict(self) -> dict:
        return {
            "pdf_index": self.pdf_index + 1, "path": str(self.path),
            "width_px": self.width_px, "height_px": self.height_px,
            "dpi": self.dpi, "sha256": self.sha256,
            "size_pt": [round(self.size_pt[0], 2), round(self.size_pt[1], 2)],
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def page_dir(root: str | Path, pdf_index: int) -> Path:
    """1-based directory name so it sorts and reads like a page number."""
    return Path(root) / f"page_{pdf_index + 1:04d}"


def render_page(document: fitz.Document, pdf_index: int, out_dir: str | Path,
                dpi: int = 400) -> RenderedPage:
    page = document[pdf_index]
    target = page_dir(out_dir, pdf_index) / "original.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    pix.save(target)
    return RenderedPage(
        pdf_index=pdf_index, path=target, width_px=pix.width, height_px=pix.height,
        dpi=dpi, sha256=_sha256(target),
        size_pt=(float(page.rect.width), float(page.rect.height)),
    )


def render_thumbnail(document: fitz.Document, pdf_index: int, out_dir: str | Path,
                     max_width: int = 240) -> Path:
    page = document[pdf_index]
    scale = max_width / max(1.0, page.rect.width)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    target = page_dir(out_dir, pdf_index) / "thumb.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    pix.save(target)
    return target


def render_document(document: fitz.Document, out_dir: str | Path, dpi: int = 400,
                    indexes: Iterable[int] | None = None,
                    progress: Progress | None = None,
                    thumbnails: bool = True) -> list[RenderedPage]:
    """Render pages one at a time; memory stays bounded by a single page image."""
    selected = list(indexes) if indexes is not None else list(range(len(document)))
    rendered: list[RenderedPage] = []
    total = len(selected)
    for done, index in enumerate(selected, 1):
        if progress:
            progress(done - 1, total, f"渲染第 {index + 1} 页")
        page = render_page(document, index, out_dir, dpi)
        if thumbnails:
            render_thumbnail(document, index, out_dir)
        rendered.append(page)
        if progress:
            progress(done, total, f"渲染第 {index + 1} 页")
    return rendered
