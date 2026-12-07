"""A1 最终双页审计：208 个物理页逐页决策、逻辑页映射与风险标记。

只读现有 spreads/logical/document 数据，不重新分割；风险页进入人工复核。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def _image_size(path: Path) -> tuple[int, int]:
    try:
        with Image.open(path) as image:
            return image.size
    except OSError:
        return 0, 0


def audit_final_spreads(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    spreads = _load(project / "spreads.json", {}).get("pages", [])
    logical = _load(project / "logical_pages.json", {}).get("pages", [])
    document = _load(project / "document.json", {}).get("pages", [])
    report = _load(project / "report.json", {})
    historical = {entry.get("page"): entry for entry in
                  _load(project / "spreads_audit.json", {}).get("entries", [])}
    logical_by_source: dict[int, list[dict]] = {}
    for page in logical:
        logical_by_source.setdefault(int(page.get("source_pdf_page", 0)), []).append(page)
    document_by_id = {page.get("logical_id"): page for page in document}
    report_pages = {int(page.get("pdf_index", 0)): page for page in report.get("pages", [])}
    thumb_dir = project / "spreads_final_audit" / "thumbs"
    thumb_dir.mkdir(parents=True, exist_ok=True)

    entries = []
    for spread in spreads:
        page_no = int(spread.get("source_pdf_page", 0))
        action = spread.get("action", "")
        detection = spread.get("detection", {})
        mapped = logical_by_source.get(page_no, [])
        expected = 2 if action == "split" else 1
        flags = []
        if len(mapped) != expected:
            flags.append(f"逻辑页数 {len(mapped)} != 期望 {expected}")
        left_right = []
        for page in mapped:
            doc_page = document_by_id.get(page.get("logical_id"), {})
            stats = doc_page.get("stats", {})
            x0, y0, x1, y1 = [int(v) for v in page.get("crop_coordinates", [0, 0, 0, 0])]
            width = int(page.get("width_px", 0))
            height = int(page.get("height_px", 0))
            if x1 <= x0 or y1 <= y0:
                flags.append(f"{page.get('logical_id')} 裁剪区域为空")
            if width <= 0 or height <= 0:
                flags.append(f"{page.get('logical_id')} 尺寸为 0")
            left_right.append({
                "logical_id": page.get("logical_id"),
                "status": page.get("status"),
                "crop_coordinates": [x0, y0, x1, y1],
                "width_px": width, "height_px": height,
                "lines": stats.get("lines", 0),
                "chars": sum(len(str(block.get("text") or
                             "\\n".join(line.get("text", "") for line in block.get("lines", []))))
                             for block in doc_page.get("blocks", [])),
                "avg_score": stats.get("avg_score", 0),
                "image_path": page.get("image_path"),
            })
        texts = [item.get("chars", 0) for item in left_right]
        if action == "split" and len(left_right) == 2:
            if min(texts) < 100:
                flags.append(f"分割侧内容过少: {texts}")
            if max(texts) > 0 and min(texts) / max(texts) < 0.2:
                flags.append(f"左右内容严重不平衡: {texts}")
        if action != "split" and detection.get("is_spread"):
            flags.append("单页决策但检测为双页")
        if page_no == 1 and action != "split":
            # Expected by the current policy, but still record it explicitly.
            pass
        historical_entry = historical.get(page_no)
        original = report_pages.get(page_no, {}).get("original", "")
        thumb = thumb_dir / f"page_{page_no:04d}.jpg"
        if original and Path(original).is_file():
            try:
                with Image.open(original) as image:
                    image = image.convert("RGB")
                    image.thumbnail((260, 360))
                    image.save(thumb, quality=78)
            except OSError:
                pass
        entries.append({
            "source_pdf_page": page_no,
            "original": original,
            "thumbnail": str(thumb) if thumb.is_file() else "",
            "action": action,
            "detection": detection,
            "detection_confidence": detection.get("confidence", 0),
            "candidate_gutter_x": detection.get("gutter_x"),
            "historical_audit": {
                "present": historical_entry is not None,
                "decision": (historical_entry or {}).get("decision", ""),
                "ocr_verdict": (historical_entry or {}).get("ocr_verdict", {}),
            },
            "logical_pages": left_right,
            "flags": flags,
            "verification_level": ("ocr_audited" if historical_entry else "mapping_only"),
            "needs_manual_review": bool(flags),
        })

    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "pages_total": len(entries),
        "split": sum(1 for item in entries if item["action"] == "split"),
        "single": sum(1 for item in entries if item["action"] == "single"),
        "mapping_ok": sum(1 for item in entries
                          if len(item["logical_pages"]) == (2 if item["action"] == "split" else 1)),
        "ocr_audited": sum(1 for item in entries if item["verification_level"] == "ocr_audited"),
        "mapping_only": sum(1 for item in entries if item["verification_level"] == "mapping_only"),
        "needs_manual_review": sum(1 for item in entries if item["needs_manual_review"]),
        "entries": entries,
    }
    (project / "spreads_final_audit.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# 最终双页审计", "",
             f"- 物理页：{summary['pages_total']}；split {summary['split']}；single {summary['single']}",
             f"- 映射正确：{summary['mapping_ok']}/{summary['pages_total']}",
             f"- 历史 OCR 审计：{summary['ocr_audited']}；仅映射审计：{summary['mapping_only']}",
             f"- 需人工复核：{summary['needs_manual_review']}", "",
             "| 页 | 决策 | 置信度 | 逻辑页 | 行/字 | 标记 | 审计级别 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for item in entries:
        pages = " / ".join(
            f"{side['logical_id']}({side['lines']}行/{side['chars']}字)"
            for side in item["logical_pages"])
        flags = "；".join(item["flags"]) or "—"
        lines.append(f"| {item['source_pdf_page']} | {item['action']} | "
                     f"{float(item['detection_confidence'] or 0):.2f} | {pages} | "
                     f"{flags} | {item['verification_level']} |")
    (project / "spreads_final_audit.md").write_text("\n".join(lines), encoding="utf-8")
    return summary
