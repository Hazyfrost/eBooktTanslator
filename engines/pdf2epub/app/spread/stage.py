"""双页检测/分割编排：生成逻辑页清单与 logical.pdf，供 OCR/MinerU 使用。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
import pymupdf as fitz

from ..config import Config
from .detect import SpreadDetection, detect_spread

Progress = Callable[[str, int, int], None]


@dataclass
class LogicalPage:
    logical_id: str
    source_pdf_page: int          # 1-based physical PDF page
    image_path: Path
    crop: list[int]               # [x0, y0, x1, y1] in original pixels
    width_px: int
    height_px: int
    width_pt: float
    height_pt: float
    dpi: int
    split_confidence: float
    status: str                   # single | split | kept_low_confidence
    printed_page_number: int | None = None
    processing_history: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"logical_id": self.logical_id,
                "source_pdf_page": self.source_pdf_page,
                "image_path": str(self.image_path),
                "crop_coordinates": self.crop,
                "width_px": self.width_px, "height_px": self.height_px,
                "width_pt": round(self.width_pt, 2),
                "height_pt": round(self.height_pt, 2),
                "dpi": self.dpi,
                "split_confidence": round(self.split_confidence, 4),
                "status": self.status,
                "printed_page_number": self.printed_page_number,
                "processing_history": self.processing_history}


@dataclass
class SpreadResult:
    project: Path
    pages: list[LogicalPage]
    manifest_path: Path
    spreads_path: Path
    logical_pdf: Path
    stats: dict[str, Any]

    def to_dict(self) -> dict:
        return {"stats": self.stats, "manifest": str(self.manifest_path),
                "spreads": str(self.spreads_path), "logical_pdf": str(self.logical_pdf)}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_image(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"无法读取页图: {path}")
    return image


def _build_logical_pdf(pages: list[LogicalPage], target: Path) -> None:
    """Use JPEG-compressed, width-limited images: MinerU rejects huge PDFs."""
    import io

    from PIL import Image

    document = fitz.open()
    try:
        for page in pages:
            width_pt = page.width_px * 72.0 / max(1, page.dpi)
            height_pt = page.height_px * 72.0 / max(1, page.dpi)
            with Image.open(page.image_path) as image:
                image = image.convert("RGB")
                if image.width > 1800:
                    ratio = 1800 / image.width
                    image = image.resize((1800, max(1, int(image.height * ratio))))
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=82, optimize=True)
            pdf_page = document.new_page(width=width_pt, height=height_pt)
            pdf_page.insert_image(pdf_page.rect, stream=buffer.getvalue())
        document.save(target)
    finally:
        document.close()


def _process_page(page: dict[str, Any], cfg: Config,
                  manual_value: float | str | None) -> dict[str, Any]:
    """Detect/split a single physical page and return its decision entry."""
    from .split import split_spread

    source_page = int(page["pdf_index"])          # report 内已为 1-based
    image_path = Path(page["original"])
    digest = _sha256(image_path)
    image = _load_image(image_path)
    detection = detect_spread(image, min_aspect=cfg.spread.min_aspect,
                              threshold=cfg.spread.threshold)
    entry: dict[str, Any] = {"source_pdf_page": source_page,
                             "image_sha256": digest,
                             "detection": detection.to_dict(),
                             "action": "single"}
    if (source_page == 1 and cfg.spread.skip_first_page
            and manual_value is None):
        entry["action"] = "single"
        entry["skip_reason"] = "first page cover"
    elif manual_value == "single":
        entry["action"] = "single"
        entry["manual"] = "single"
    elif isinstance(manual_value, (int, float)):
        detection.is_spread = True
        detection.gutter_x = float(manual_value)
        detection.confidence = 1.0
        entry["manual"] = detection.gutter_x
    if detection.is_spread and entry.get("skip_reason") != "first page cover":
        result = split_spread(image_path, image_path.parent, detection,
                              margin_ratio=cfg.spread.seam_margin_ratio,
                              deskew=cfg.spread.deskew)
        entry["split"] = result.to_dict()
        if result.split:
            entry["action"] = "split"
        else:
            entry["action"] = "kept_single_low_confidence"
    return entry


def _fast_portrait_decision(page: dict[str, Any], cfg: Config) -> dict[str, Any] | None:
    """Return a single-page decision without decoding the image, or None."""
    quality = page.get("quality") or {}
    w_px = int(quality.get("width_px") or 0)
    h_px = int(quality.get("height_px") or 0)
    fast_aspect_limit = min(0.85, cfg.spread.min_aspect * 0.8)
    if w_px >= 40 and h_px >= 40 and (w_px / h_px) < fast_aspect_limit:
        aspect = w_px / h_px
        detection = SpreadDetection(
            False, 0.0, 0.5, aspect,
            reasons=[f"竖版单页（宽高比 {aspect:.2f}），跳过双页切分"])
        return {"source_pdf_page": int(page["pdf_index"]),
                "image_sha256": _sha256(Path(page["original"])),
                "detection": detection.to_dict(),
                "action": "single"}
    return None


def split_project(project_dir: str | Path, cfg: Config, *,
                  force: bool = False, manual: dict[int, float | str] | None = None,
                  progress: Progress | None = None) -> SpreadResult:
    started = time.monotonic()
    project = Path(project_dir).expanduser().resolve()
    report_path = project / "report.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"缺少 report.json，请先运行 prepare: {report_path}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    physical = report.get("pages", [])
    manual = manual or {}
    cache: dict[str, Any] = {}
    spreads_path = project / "spreads.json"
    if spreads_path.is_file() and not force:
        try:
            cache = json.loads(spreads_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            cache = {}
    cached_pages: list[dict[str, Any]] = list(cache.get("pages", []))
    if force:
        cached_pages = []
    cached = {item.get("image_sha256"): item for item in cached_pages}

    # Phase 1: resolve cached / fast-portrait pages; collect the rest for parallel work.
    decisions: list[dict[str, Any] | None] = [None] * len(physical)
    pending: list[tuple[int, dict[str, Any], float | str | None]] = []
    for index, page in enumerate(physical):
        source_page = int(page["pdf_index"])
        manual_value = manual.get(source_page)
        cached_page = cached.get(_sha256(Path(page["original"])))
        if cached_page and manual_value is None:
            decisions[index] = cached_page
            continue
        if manual_value is None:
            fast = _fast_portrait_decision(page, cfg)
            if fast is not None:
                decisions[index] = fast
                cached_pages.append(fast)
                continue
        pending.append((index, page, manual_value))

    # Phase 2: parallelize remaining pages that need detect/split.
    if pending:
        workers = max(1, min(6, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [(index, pool.submit(_process_page, page, cfg, manual_value))
                       for index, page, manual_value in pending]
            for done, (index, future) in enumerate(futures, 1):
                if progress:
                    progress("双页检测与分割", done - 1, len(futures))
                entry = future.result()
                decisions[index] = entry
                cached_pages.append(entry)

    # Phase 3: build logical pages in deterministic physical order.
    logical: list[LogicalPage] = []
    for page, decision in zip(physical, decisions):
        assert decision is not None
        source_page = int(page["pdf_index"])
        if decision["action"] == "split" and "split" in decision:
            split_info = decision["split"]
            left = Path(split_info["left"])
            right = Path(split_info["right"])
            for side, path, crop in (("L", left, split_info["crop_left"]),
                                     ("R", right, split_info["crop_right"])):
                width_px = crop[2] - crop[0]
                height_px = crop[3] - crop[1]
                dpi = int(page["quality"].get("ppi") or page.get("dpi") or 300)
                logical.append(LogicalPage(
                    logical_id=f"L{len(logical) + 1:04d}",
                    source_pdf_page=source_page, image_path=path, crop=crop,
                    width_px=width_px, height_px=height_px,
                    width_pt=width_px * 72.0 / max(1, dpi),
                    height_pt=height_px * 72.0 / max(1, dpi), dpi=dpi,
                    split_confidence=float(split_info.get("confidence", 0.0)),
                    status="split",
                    processing_history=[f"detect v1", "split", "validate"]))
        else:
            width_px = int(page["quality"].get("width_px") or 0)
            height_px = int(page["quality"].get("height_px") or 0)
            size_pt = page.get("size_pt") or [0.0, 0.0]
            dpi = int(page["quality"].get("ppi") or 300)
            logical.append(LogicalPage(
                logical_id=f"L{len(logical) + 1:04d}", source_pdf_page=source_page,
                image_path=Path(page["original"]), crop=[0, 0, width_px, height_px],
                width_px=width_px, height_px=height_px,
                width_pt=float(size_pt[0]), height_pt=float(size_pt[1]), dpi=dpi,
                split_confidence=float(decision.get("detection", {}).get("confidence", 0.0)),
                status="single" if decision.get("action") == "single" else "kept_low_confidence",
                processing_history=["detect v1", decision.get("action", "single")]))

    spreads_path.write_text(json.dumps(
        {"version": 1, "pages": cached_pages}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    manifest_path = project / "logical_pages.json"
    manifest_path.write_text(json.dumps(
        {"version": 1, "pages": [page.to_dict() for page in logical]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    logical_pdf = project / "logical.pdf"

    spreads_split = sum(1 for decision in decisions if decision["action"] == "split")
    src_pdf = project / "pdf" / "repaired.pdf"
    if not src_pdf.is_file():
        src_pdf = project / "pdf" / "original.pdf"
    if spreads_split == 0 and len(logical) == len(physical) and src_pdf.is_file():
        if logical_pdf.exists():
            logical_pdf.unlink()
        shutil.copy2(src_pdf, logical_pdf)
    else:
        _build_logical_pdf(logical, logical_pdf)

    stats = {
        "physical_pages": len(physical),
        "logical_pages": len(logical),
        "spreads_split": spreads_split,
        "kept_single": sum(1 for decision in decisions
                           if decision["action"] in ("single", "kept_single_low_confidence")),
        "elapsed_sec": round(time.monotonic() - started, 2),
    }
    return SpreadResult(project, logical, manifest_path, spreads_path,
                        logical_pdf, stats)
