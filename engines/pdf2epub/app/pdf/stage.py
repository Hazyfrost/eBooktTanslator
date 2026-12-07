"""M1 编排：导入 → 修复 → 渲染 → 质量分析 → 预处理 → 报告。"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..image_processing.enhancement import preprocess, save_image
from ..image_processing.quality import analyze_page_image, load_image
from .reader import inspect_pdf, open_pdf
from .renderer import RenderedPage, render_page, render_thumbnail
from .repair import RepairReport, copy_original, ensure_readable_pdf

Progress = Callable[[str, int, int], None]
Log = Callable[[str], None]


@dataclass
class PreparedPage:
    pdf_index: int
    original: Path
    processed: Path | None
    quality_path: Path
    quality: dict
    size_pt: tuple[float, float] = (0.0, 0.0)

    def to_dict(self) -> dict:
        return {
            "pdf_index": self.pdf_index + 1,
            "original": str(self.original),
            "processed": str(self.processed) if self.processed else None,
            "size_pt": [round(self.size_pt[0], 2), round(self.size_pt[1], 2)],
            "quality": self.quality,
        }


@dataclass
class PrepareResult:
    source: Path
    project_dir: Path
    info: dict
    repair: RepairReport
    pages: list[PreparedPage] = field(default_factory=list)
    dpi: int = 400
    elapsed_sec: float = 0.0
    report_path: Path | None = None

    def to_dict(self) -> dict:
        return {
            "source": str(self.source), "project_dir": str(self.project_dir),
            "dpi": self.dpi, "elapsed_sec": round(self.elapsed_sec, 2),
            "info": self.info, "repair": self.repair.to_dict(),
            "pages": [page.to_dict() for page in self.pages],
            "report_path": str(self.report_path) if self.report_path else None,
        }


def prepare_pdf(source: str | Path, project_dir: str | Path, *,
                dpi: int = 400, preprocess_images: bool = True,
                profile: str = "old_book", limit: int | None = None,
                progress: Progress | None = None,
                log: Log | None = None) -> PrepareResult:
    started = time.monotonic()
    def emit(message: str) -> None:
        if log is not None:
            log(message)

    src = Path(source).expanduser().resolve()
    project = Path(project_dir).expanduser().resolve()
    (project / "pdf").mkdir(parents=True, exist_ok=True)
    (project / "pages").mkdir(parents=True, exist_ok=True)
    emit(f"开始导入 PDF：{src.name}")

    if progress:
        progress("检查文件", 0, 1)
    info = inspect_pdf(src)
    emit(f"PDF 检查完成：{info.kind}")
    if info.error:
        # Keep the import even for an unreadable file: the repair stage may
        # still recover it, and the report must record what happened.
        pass

    original = copy_original(src, project / "pdf")
    if progress:
        progress("修复 PDF", 0, 1)
    repair = ensure_readable_pdf(original, project / "pdf")
    emit("PDF 修复检查完成")
    if not repair.output:
        report = PrepareResult(src, project, info.to_dict(), repair, dpi=dpi,
                               elapsed_sec=time.monotonic() - started)
        _write_report(project, report)
        raise RuntimeError(f"PDF 无法读取且修复失败: {repair.error or '未知错误'}")

    readable = repair.output
    if readable != original:
        emit("已使用修复后的 PDF")
        info = inspect_pdf(readable)

    with open_pdf(readable) as document:
        indexes = list(range(len(document)))
        if limit:
            indexes = indexes[:max(1, limit)]
        pages: list[PreparedPage] = []
        total = len(indexes)
        emit(f"开始渲染 {total} 页，DPI={dpi}")
        for done, index in enumerate(indexes, 1):
            if progress:
                progress("渲染与质量分析", done - 1, total)
            rendered: RenderedPage = render_page(document, index, project / "pages", dpi)
            render_thumbnail(document, index, project / "pages")
            size_pt = rendered.size_pt
            quality = analyze_page_image(rendered.path, size_pt=size_pt)
            processed: Path | None = None
            if preprocess_images and quality.needs_preprocess:
                image = load_image(rendered.path)
                result = preprocess(image, quality, profile=profile)
                if result.actions:
                    processed = save_image(
                        result.image,
                        rendered.path.parent / "processed.png")
            quality_path = rendered.path.parent / "quality.json"
            quality_path.write_text(json.dumps(
                {**quality.to_dict(),
                 "processed": str(processed) if processed else None},
                ensure_ascii=False, indent=2), encoding="utf-8")
            pages.append(PreparedPage(index, rendered.path, processed,
                                      quality_path, quality.to_dict(),
                                      rendered.size_pt))

    result = PrepareResult(src, project, info.to_dict(), repair, pages=pages,
                           dpi=dpi, elapsed_sec=time.monotonic() - started)
    _write_report(project, result)
    if progress:
        progress("完成", total, total)
    emit(f"导入完成：{len(pages)} 页")
    return result


def _write_report(project: Path, result: PrepareResult) -> None:
    report_path = project / "report.json"
    result.report_path = report_path
    report_path.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
                           encoding="utf-8")


def remove_project(project_dir: str | Path) -> None:
    """Explicit, user-triggered deletion; never called implicitly."""
    target = Path(project_dir)
    if target.exists():
        shutil.rmtree(target)
