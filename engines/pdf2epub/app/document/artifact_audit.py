"""A2 artifact / orphan 可追溯审计与索引。

为历史 document.json 补齐 artifact 分类理由，并生成逐条可视化索引。
不删除任何文本；只补 `classification_reason` / `classification_method`。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from PIL import Image

from .structure import _book_from_json


def _reason_for(block, page) -> str:
    if block.type != "artifact":
        return block.classification_reason
    text = (block.text or "").strip()
    width = block.bbox_px[2] - block.bbox_px[0]
    if not text:
        return "legacy_empty_artifact"
    if width < page.width_px * 0.08 and (
            block.bbox_px[2] < page.width_px * 0.16
            or block.bbox_px[0] > page.width_px * 0.84):
        return "legacy_edge_strip"
    return "legacy_artifact_unclassified"


def audit_artifacts(project_dir: str | Path, *, apply: bool = False) -> dict:
    project = Path(project_dir).expanduser().resolve()
    path = project / "document.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    book = _book_from_json(data)
    report_dir = project / "artifacts_review"
    report_dir.mkdir(parents=True, exist_ok=True)
    artifacts = []
    orphans = []
    for page in book.pages:
        image = None
        for block in page.blocks:
            if block.type != "artifact" and not block.orphan:
                continue
            reason = _reason_for(block, page)
            if block.type == "artifact" and not block.classification_reason:
                block.classification_reason = reason
                block.classification_method = "legacy_backfill_v1"
            crop_path = ""
            if image is None:
                # Page image is not stored in PageLayout; use the page's original image
                # from report/logical manifest when available later in the caller.
                pass
            entry = {
                "page": page.pdf_index + 1,
                "source_pdf_page": page.source_pdf_page,
                "logical_id": page.logical_id,
                "block_id": block.id,
                "type": block.type,
                "orphan": block.orphan,
                "text": block.text,
                "bbox_px": block.bbox_px,
                "confidence": block.confidence,
                "line_count": len(block.lines),
                "classification_reason": block.classification_reason,
                "classification_method": block.classification_method,
                "needs_human_review": bool(block.text.strip() or block.orphan),
                "crop": crop_path,
            }
            (artifacts if block.type == "artifact" else orphans).append(entry)

    # Render artifact crops when the original page image is available.
    report = json.loads((project / "report.json").read_text(encoding="utf-8"))
    images = {int(item.get("pdf_index", 0)): item.get("original", "")
              for item in report.get("pages", [])}
    for entry in artifacts:
        source = images.get(entry["page"])
        if not source or not Path(source).is_file():
            continue
        x0, y0, x1, y1 = [int(v) for v in entry["bbox_px"]]
        try:
            with Image.open(source) as page_image:
                page_image = page_image.convert("RGB")
                pad = 20
                box = (max(0, x0 - pad), max(0, y0 - pad),
                       min(page_image.width, x1 + pad), min(page_image.height, y1 + pad))
                if box[2] <= box[0] or box[3] <= box[1]:
                    continue
                crop = page_image.crop(box)
                target = report_dir / f"p{entry['page']:04d}_{entry['block_id']}.jpg"
                crop.save(target, quality=85)
                entry["crop"] = str(target)
        except OSError:
            pass

    summary = {
        "artifact_total": len(artifacts),
        "artifact_with_text": sum(1 for item in artifacts if item["text"].strip()),
        "artifact_empty": sum(1 for item in artifacts if not item["text"].strip()),
        "artifact_needs_review": sum(1 for item in artifacts if item["needs_human_review"]),
        "orphan_total": len(orphans),
        "orphan_lines": sum(item["line_count"] for item in orphans),
        "orphan_needs_review": sum(1 for item in orphans if item["needs_human_review"]),
        "artifacts": artifacts,
        "orphans": orphans,
    }
    (project / "artifacts_final_audit.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (project / "orphan_review.json").write_text(
        json.dumps(orphans, ensure_ascii=False, indent=2), encoding="utf-8")

    if apply:
        backup = project / "document_pre_artifact_reasons.json"
        if not backup.is_file():
            shutil.copy2(path, backup)
        output = {**data, **book.to_dict()}
        path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return {key: summary[key] for key in (
        "artifact_total", "artifact_with_text", "artifact_empty",
        "artifact_needs_review", "orphan_total", "orphan_lines",
        "orphan_needs_review")}
