"""M2 编排：MinerU 版面 + PP-OCRv6 文字 → 统一 PageLayout / document.json。"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..config import Config
from ..ocr.base import OcrEngine
from ..ocr.paddle_v6 import PaddleV6Engine
from ..ocr.reocr import reocr_low_confidence
from ..parser.mineru import MineruError, MineruResult, parse_middle_json, run_mineru
from .fusion import fuse_page
from .orphans import repeated_orphan_texts, resolve_orphans
from .model import BookLayout, PageLayout

Progress = Callable[[str, int, int], None]


@dataclass
class BuildResult:
    project_dir: Path
    layout: BookLayout
    document_path: Path
    mineru_json: Path | None = None
    mineru_elapsed_sec: float = 0.0
    errors: list[str] = field(default_factory=list)
    reused_pages: int = 0

    def to_dict(self) -> dict:
        return {
            "project_dir": str(self.project_dir),
            "document": str(self.document_path),
            "mineru_json": str(self.mineru_json) if self.mineru_json else None,
            "mineru_elapsed_sec": round(self.mineru_elapsed_sec, 2),
            "errors": self.errors,
            "reused_pages": self.reused_pages,
            "stats": self.layout.stats(),
        }


def _load_report(project: Path) -> dict:
    report = project / "report.json"
    if not report.is_file():
        raise FileNotFoundError(f"缺少 M1 报告，请先运行 prepare: {report}")
    return json.loads(report.read_text(encoding="utf-8"))


def _engine_from_config(cfg: Config) -> PaddleV6Engine:
    size = cfg.ocr.model.rsplit("_", 1)[-1]
    device = "gpu:0" if cfg.ocr.device == "gpu" else "cpu"
    return PaddleV6Engine(
        str(cfg.resolve(cfg.ocr.python)),
        det_model=f"PP-OCRv6_{size}_det",
        rec_model=f"PP-OCRv6_{size}_rec",
        device=device,
    )


def reocr_page(project_dir: str | Path, cfg: Config, page_number: int, *,
               bbox: list[float] | None = None,
               engine: OcrEngine | None = None) -> dict:
    """单页/局部重识别；page_number 从 1 开始。不重跑 MinerU。"""
    from ..ocr.reocr import reocr_region

    project = Path(project_dir).expanduser().resolve()
    report = _load_report(project)
    page = next((item for item in report.get("pages", [])
                 if int(item["pdf_index"]) == page_number), None)
    if page is None:
        raise ValueError(f"项目中不存在第 {page_number} 页")
    image = Path(page["original"])
    own = engine is None
    if engine is None:
        engine = _engine_from_config(cfg)
    try:
        if bbox:
            result = reocr_region(image, bbox, engine)
        else:
            full = engine.recognize(str(image), page_index=page_number - 1)
            outcome = reocr_low_confidence(
                image, full, engine, threshold=cfg.ocr.retry_confidence,
                max_lines=cfg.ocr.reocr_max_lines)
            result = outcome.page
    finally:
        if own and engine is not None:
            engine.close()
    return result.to_dict()




def _layout_path(image: Path) -> Path:
    """Split pages share a directory; never let left/right overwrite one layout.json."""
    name = "layout.json" if image.stem.startswith("original") else f"{image.stem}.layout.json"
    return image.parent / name


CACHE_VERSION = "parse-cache-v2"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _layout_cache_key(image: Path, image_sha: str, cfg: Config) -> str:
    params = {
        "version": CACHE_VERSION,
        "image": image_sha,
        "ocr_model": cfg.ocr.model,
        "ocr_device": cfg.ocr.device,
        "ocr_lang": cfg.ocr.lang,
        "parser_tier": cfg.parser.tier,
        "parser_ocr_mode": cfg.parser.ocr_mode,
        "mineru_home": str(cfg.parser.home),
    }
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode("utf-8")).hexdigest()
def _all_pages_cached(pages_meta: list[dict], cfg: Config) -> bool:
    for page in pages_meta:
        image = Path(page["original"])
        layout_path = _layout_path(image)
        if not layout_path.is_file():
            return False
        try:
            data = json.loads(layout_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not data.get("blocks"):
            return False
        if data.get("cache_key") != _layout_cache_key(image, _sha256_file(image), cfg):
            return False
    return True
def _layout_from_dict(data: dict) -> PageLayout:
    from .model import LayoutBlock, LayoutLine

    blocks: list[LayoutBlock] = []
    for block in data.get("blocks", []):
        lines = [LayoutLine(text=line.get("text", ""),
                            bbox_pt=line.get("bbox_pt", [0, 0, 0, 0]),
                            bbox_px=line.get("bbox_px", [0, 0, 0, 0]),
                            score=float(line.get("score", 0) or 0),
                            order=int(line.get("order", 0) or 0))
                 for line in block.get("lines", [])]
        blocks.append(LayoutBlock(
            id=block.get("id", ""), type=block.get("type", "body"),
            bbox_pt=block.get("bbox_pt", [0, 0, 0, 0]),
            bbox_px=block.get("bbox_px", [0, 0, 0, 0]),
            order=int(block.get("order", 0) or 0), lines=lines,
            mineru_text=block.get("mineru_text", ""),
            source_type=block.get("source_type", ""),
            orphan=bool(block.get("orphan", False)),
            conflict=bool(block.get("conflict", False)),
            classification_reason=block.get("classification_reason", ""),
            classification_method=block.get("classification_method", "")))
    return PageLayout(
        pdf_index=int(data.get("pdf_index", 0)),
        width_pt=float(data.get("width_pt", 0) or 0),
        height_pt=float(data.get("height_pt", 0) or 0),
        width_px=int(data.get("width_px", 0) or 0),
        height_px=int(data.get("height_px", 0) or 0),
        blocks=blocks, ocr_model=data.get("ocr_model", ""),
        source_pdf_page=int(data.get("source_pdf_page", 0) or 0),
        logical_id=str(data.get("logical_id", "") or ""),
        source_sha256=str(data.get("source_sha256", "") or ""),
        cache_key=str(data.get("cache_key", "") or ""),
        reocr_attempted=int(data.get("reocr_attempted", 0) or 0),
        reocr_replaced=int(data.get("reocr_replaced", 0) or 0))

def build_layout(project_dir: str | Path, cfg: Config, *,
                 max_pages: int | None = None, use_mineru: bool = True,
                 use_ocr: bool = True, engine: OcrEngine | None = None,
                 reocr: bool = True, progress: Progress | None = None,
                 resume: bool = False) -> BuildResult:
    started = time.monotonic()
    project = Path(project_dir).expanduser().resolve()
    report = _load_report(project)
    pages_meta = report.get("pages", [])
    logical_manifest = project / "logical_pages.json"
    uses_logical = False
    if logical_manifest.is_file():
        logical = json.loads(logical_manifest.read_text(encoding="utf-8"))["pages"]
        pages_meta = [{
            "pdf_index": index + 1,
            "original": item["image_path"],
            "size_pt": [item["width_pt"], item["height_pt"]],
            "quality": {"width_px": item["width_px"], "height_px": item["height_px"],
                        "ppi": item["dpi"]},
            "source_pdf_page": item["source_pdf_page"],
            "logical_id": item["logical_id"],
        } for index, item in enumerate(logical)]
        uses_logical = True
    if not pages_meta:
        raise ValueError("report.json 中没有页面，无法构建文档模型")
    if max_pages:
        pages_meta = pages_meta[:max_pages]
    all_cached = bool(resume) and _all_pages_cached(pages_meta, cfg)

    pdf = project / "logical.pdf" if uses_logical else project / "pdf" / "repaired.pdf"
    if not uses_logical and not pdf.is_file():
        pdf = project / "pdf" / "original.pdf"
    if not pdf.is_file():
        raise FileNotFoundError(f"项目缺少 PDF: {pdf}")

    errors: list[str] = []
    mineru: MineruResult | None = None
    if use_mineru and not all_cached:
        reused = False
        if resume:
            candidates = sorted((project / "mineru").glob("*.json"),
                                key=lambda p: p.stat().st_mtime, reverse=True)
            if candidates:
                cand = candidates[0]
                try:
                    if cand.stat().st_mtime >= pdf.stat().st_mtime:
                        mineru = parse_middle_json(cand)
                        reused = True
                        if progress:
                            progress("MinerU 复用已有版面缓存", 1, 1)
                except Exception:
                    mineru = None
                    reused = False
        if not reused:
            if progress:
                progress("MinerU 版面解析", 0, 1)
            page_spec = f"1-{len(pages_meta)}" if max_pages else None
            try:
                mineru = run_mineru(cfg.resolve(cfg.parser.cli), pdf, project / "mineru",
                                    tier=cfg.parser.tier, ocr_mode=cfg.parser.ocr_mode,
                                    pages=page_spec, home=cfg.resolve(cfg.parser.home),
                                    timeout=float(cfg.parser.timeout_sec),
                                    idle_timeout=float(cfg.parser.idle_timeout_sec))
            except MineruError as exc:
                if not use_ocr:
                    raise
                errors.append(f"MinerU 版面解析失败，已自动降级为纯 PP-OCRv6: {exc}")
                if progress:
                    progress("MinerU 不可用，已自动降级为纯 PP-OCRv6 识别", 1, 1)
                mineru = None
            if progress:
                progress("MinerU 版面解析", 1, 1)

    own_engine = False
    if use_ocr and engine is None and not all_cached:
        engine = _engine_from_config(cfg)
        own_engine = True
    try:
        layouts: list[PageLayout] = []
        layout_paths: list[Path] = []
        total = len(pages_meta)
        reused_pages = 0
        for done, page in enumerate(pages_meta, 1):
            pdf_index = int(page["pdf_index"]) - 1
            image = Path(page["original"])
            layout_path = _layout_path(image)
            image_sha = _sha256_file(image)
            cache_key = _layout_cache_key(image, image_sha, cfg)
            if resume and layout_path.is_file():
                try:
                    cached = _layout_from_dict(
                        json.loads(layout_path.read_text(encoding="utf-8")))
                    if (cached.pdf_index == pdf_index and cached.blocks
                            and cached.cache_key == cache_key):
                        layouts.append(cached)
                        layout_paths.append(layout_path)
                        reused_pages += 1
                        if progress:
                            progress("断点续传（复用 layout）", done, total)
                        continue
                except (OSError, json.JSONDecodeError, KeyError, ValueError):
                    pass
            if progress:
                progress("OCR 与融合", done - 1, total)
            ocr = engine.recognize(str(image), page_index=pdf_index) if engine else None
            attempted = replaced = 0
            if ocr is not None and reocr and engine is not None:
                threshold = float(cfg.ocr.retry_confidence)
                if any(line.score < threshold for line in ocr.lines):
                    outcome = reocr_low_confidence(
                        image, ocr, engine, threshold=threshold,
                        max_lines=cfg.ocr.reocr_max_lines)
                    ocr = outcome.page
                    attempted, replaced = outcome.attempted, outcome.replaced
            size_pt = page.get("size_pt") or [0.0, 0.0]
            width_px = int(page["quality"].get("width_px") or (ocr.width if ocr else 0))
            height_px = int(page["quality"].get("height_px") or (ocr.height if ocr else 0))
            layout = fuse_page(
                pdf_index, ocr, mineru.page(pdf_index) if mineru else None,
                width_pt=float(size_pt[0]), height_pt=float(size_pt[1]),
                width_px=width_px, height_px=height_px,
            )
            layout.reocr_attempted = attempted
            layout.reocr_replaced = replaced
            layout.source_pdf_page = int(page.get("source_pdf_page") or pdf_index + 1)
            layout.logical_id = str(page.get("logical_id") or "")
            layout.source_sha256 = image_sha
            layout.cache_key = cache_key
            layout_path = _layout_path(image)
            layout_path.write_text(json.dumps(layout.to_dict(), ensure_ascii=False, indent=2),
                                   encoding="utf-8")
            layouts.append(layout)
            layout_paths.append(layout_path)
            if progress:
                progress("OCR 与融合", done, total)
    finally:
        if own_engine and engine is not None:
            engine.close()

    repeated = repeated_orphan_texts(layouts)
    orphan_reports = []
    for layout, layout_path in zip(layouts, layout_paths):
        orphan_reports.append(resolve_orphans(layout, repeated).to_dict())
        layout_path.write_text(
            json.dumps(layout.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        from ..database import record_cache_entries
        record_cache_entries(project, [
            {"stage": "parse_page",
             "key": layout.cache_key,
             "path": str(layout_path)}
            for layout, layout_path in zip(layouts, layout_paths)])
    except Exception:
        pass
    book = BookLayout(
        pages=layouts,
        mineru_version=mineru.version if mineru else "",
        ocr_model=cfg.ocr.model if use_ocr else "",
        elapsed_sec=time.monotonic() - started,
    )
    document_path = project / "document.json"
    document_path.write_text(json.dumps(
        {**book.to_dict(),
         "source": report.get("source"),
         "mineru_json": str(mineru.json_path) if mineru else None,
         "orphan_resolution": orphan_reports},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return BuildResult(project_dir=project, layout=book, document_path=document_path,
                       mineru_json=mineru.json_path if mineru else None,
                       mineru_elapsed_sec=mineru.elapsed_sec if mineru else 0.0,
                       errors=errors, reused_pages=reused_pages)

