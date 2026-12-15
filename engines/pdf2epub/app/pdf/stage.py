"""M1 编排：导入 → 修复 → 渲染 → 质量分析 → 预处理 → 报告。"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import fitz

from ..image_processing.enhancement import preprocess, save_image
from ..image_processing.quality import analyze_page_image, load_image
from .reader import inspect_pdf, open_pdf
from .renderer import RenderedPage, render_page, render_thumbnail
from .repair import RepairReport, copy_original, ensure_readable_pdf

Progress = Callable[[str, int, int], None]
Log = Callable[[str], None]


def page_dir(base: Path, index: int) -> Path:
    return base / f"page_{index + 1:04d}"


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
    dpi: int = 250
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


def _load_quality(quality_path: Path) -> dict | None:
    try:
        return json.loads(quality_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _reusable_page(project: Path, index: int, dpi: int) -> PreparedPage | None:
    base = page_dir(project / "pages", index)
    original = base / "original.png"
    quality_path = base / "quality.json"
    thumb = base / "thumb.png"
    if not (original.exists() and quality_path.exists() and thumb.exists()):
        return None
    data = _load_quality(quality_path)
    if not data:
        return None
    rendered_dpi = data.get("dpi_rendered")
    if rendered_dpi is None:
        rendered_dpi = data.get("ppi")
    if rendered_dpi != dpi:
        return None
    processed_raw = data.get("processed")
    processed = Path(processed_raw) if processed_raw else None
    if processed is not None and not processed.exists():
        processed = None
    size_pt = data.get("size_pt") or [0.0, 0.0]
    try:
        size_pt_tuple = (float(size_pt[0]), float(size_pt[1]))
    except (TypeError, ValueError, IndexError):
        size_pt_tuple = (0.0, 0.0)
    quality = {k: v for k, v in data.items() if k != "processed"}
    return PreparedPage(index, original, processed, quality_path, quality,
                        size_pt_tuple)


def _process_page(document: fitz.Document, index: int, project: Path, dpi: int,
                  preprocess_images: bool, profile: str) -> PreparedPage:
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
         "dpi_rendered": dpi,
         "processed": str(processed) if processed else None},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return PreparedPage(index, rendered.path, processed, quality_path,
                        quality.to_dict(), rendered.size_pt)


def prepare_pdf(source: str | Path, project_dir: str | Path, *,
                dpi: int = 250, preprocess_images: bool = True,
                profile: str = "old_book", limit: int | None = None,
                resume: bool = True,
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
        total = len(indexes)
        emit(f"开始渲染 {total} 页，DPI={dpi}")

        pages: list[PreparedPage] = []
        lock = threading.Lock()
        done_count = 0

        def report_progress() -> None:
            nonlocal done_count
            with lock:
                done_count += 1
                current = done_count
            if progress:
                progress("渲染与质量分析", current, total)

        if total <= 1:
            for index in indexes:
                reused = _reusable_page(project, index, dpi) if resume else None
                if reused is not None:
                    pages.append(reused)
                else:
                    pages.append(_process_page(document, index, project, dpi,
                                              preprocess_images, profile))
                report_progress()
        else:
            max_workers = max(1, min(6, os.cpu_count() or 4))
            local = threading.local()
            opened: list[fitz.Document] = []
            opened_lock = threading.Lock()

            def get_document() -> fitz.Document:
                doc = getattr(local, "document", None)
                if doc is None:
                    doc = fitz.open(str(readable))
                    local.document = doc
                    with opened_lock:
                        opened.append(doc)
                return doc

            def worker(index: int) -> PreparedPage:
                if resume:
                    reused = _reusable_page(project, index, dpi)
                    if reused is not None:
                        report_progress()
                        return reused
                page = _process_page(get_document(), index, project, dpi,
                                     preprocess_images, profile)
                report_progress()
                return page

            try:
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    pages = list(pool.map(worker, indexes))
            finally:
                with opened_lock:
                    for doc in opened:
                        try:
                            doc.close()
                        except Exception:
                            pass
                    opened.clear()

        pages.sort(key=lambda page: page.pdf_index)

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
