"""A4 独立页面视觉资产巡检。

不依赖 MinerU image 块：用 OCR 行框遮罩原页文字，计算“无法由文字行解释的墨迹”
（图版/照片/地图/手绘/表格线/印章）。候选进入人工复核，不自动删除或替换内容。
"""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def _analyze(image: np.ndarray, line_boxes: list[list[float]]) -> tuple[bool, dict, list[int]]:
    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    ink = (gray < 170).astype(np.uint8)
    mask = np.zeros_like(ink)
    border = int(min(width, height) * 0.05)
    mask[:border, :] = 1
    mask[-border:, :] = 1
    mask[:, :border] = 1
    mask[:, -border:] = 1
    for box in line_boxes:
        try:
            x0, y0, x1, y1 = [int(v) for v in box]
        except (TypeError, ValueError):
            continue
        cv2.rectangle(mask, (max(0, x0 - 4), max(0, y0 - 4)),
                      (min(width - 1, x1 + 4), min(height - 1, y1 + 4)), 1, -1)
    residual = cv2.bitwise_and(ink, cv2.bitwise_not(mask))
    ink_count = int(ink.sum())
    residue_count = int(residual.sum())
    residue_ratio = residue_count / max(1, width * height)
    ink_ratio = ink_count / max(1, width * height)
    unexplained = residue_count / max(1, ink_count)
    candidate = bool(
        (ink_count > 0 and residue_ratio > 0.008 and unexplained > 0.25)
        or (ink_count > 0 and not line_boxes and ink_ratio > 0.01)
    )
    # Largest residual component gives a review crop.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(residual, 8)
    box = []
    if count > 1:
        index = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        x, y, w, h, _ = stats[index]
        box = [int(x), int(y), int(x + w), int(y + h)]
    return candidate, {
        "ink_ratio": round(ink_ratio, 4),
        "residual_ratio": round(residue_ratio, 4),
        "unexplained_ink": round(unexplained, 4),
        "ocr_line_boxes": len(line_boxes),
    }, box


def audit_page_assets(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    logical = _load(project / "logical_pages.json", {}).get("pages", [])
    document = _load(project / "document.json", {}).get("pages", [])
    doc_by_id = {page.get("logical_id"): page for page in document}
    manifest = _load(project / "assets_manifest.json", {"items": [], "counts": {}})
    existing = {(int(item.get("source_pdf_page", 0)), item.get("kind"))
                for item in manifest.get("items", [])}
    out_dir = project / "assets_final_audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    candidates = []
    for item in logical:
        image_path = Path(item.get("image_path", ""))
        if not image_path.is_file():
            continue
        image = cv2.imdecode(np.fromfile(str(image_path), dtype=np.uint8),
                             cv2.IMREAD_COLOR)
        if image is None:
            continue
        doc_page = doc_by_id.get(item.get("logical_id"), {})
        boxes = [line.get("bbox_px") for block in doc_page.get("blocks", [])
                 for line in block.get("lines", [])]
        candidate, stats, box = _analyze(image, boxes)
        entry = {
            "logical_id": item.get("logical_id"),
            "source_pdf_page": int(item.get("source_pdf_page", 0)),
            "image_path": str(image_path),
            "candidate": candidate,
            "stats": stats,
            "bbox_px": box,
            "existing_asset": any(kind for source, kind in existing
                                     if source == int(item.get("source_pdf_page", 0))),
            "status": "candidate_needs_review" if candidate else "not_visual",
        }
        if candidate and box:
            height, width = image.shape[:2]
            x0, y0, x1, y1 = box
            pad = 15
            crop = image[max(0, y0 - pad):min(height, y1 + pad),
                         max(0, x0 - pad):min(width, x1 + pad)]
            if crop.size:
                crop_path = out_dir / f"{item.get('logical_id')}_candidate.jpg"
                cv2.imwrite(str(crop_path), crop, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                entry["crop_path"] = str(crop_path)
        candidates.append(entry)
    summary = {
        "pages_checked": len(candidates),
        "candidates": sum(1 for item in candidates if item["candidate"]),
        "needs_review": sum(1 for item in candidates if item["candidate"]),
        "existing_assets": len(manifest.get("items", [])),
        "entries": candidates,
    }
    (project / "assets_final_audit.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return {key: summary[key] for key in (
        "pages_checked", "candidates", "needs_review", "existing_assets")}
