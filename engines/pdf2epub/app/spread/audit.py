"""42 页疑似双页的逐页审计（M8.1）。

输出 `spreads_audit.json` 与 `spreads_audit/page_XXXX/`：
原图、候选左右图、中缝图、OCR 文本、几何分数、最终决策与理由。
只审计，不改 spreads.json / logical_pages.json。
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from PIL import Image

from ..config import Config
from ..ocr.base import OcrEngine
from ..ocr.paddle_v6 import PaddleV6Engine
from .ocr_validate import validate_seam_with_ocr


def _engine(cfg: Config) -> PaddleV6Engine:
    size = cfg.ocr.model.rsplit("_", 1)[-1]
    device = "gpu:0" if cfg.ocr.device == "gpu" else "cpu"
    return PaddleV6Engine(str(cfg.resolve(cfg.ocr.python)),
                          det_model=f"PP-OCRv6_{size}_det",
                          rec_model=f"PP-OCRv6_{size}_rec", device=device)


def audit_suspect_pages(project_dir: str | Path, cfg: Config, *,
                        engine: OcrEngine | None = None,
                        pages: list[int] | None = None,
                        limit: int | None = None,
                        progress=None) -> dict:
    project = Path(project_dir).expanduser().resolve()
    spreads = json.loads((project / "spreads.json").read_text(encoding="utf-8"))
    target = [entry for entry in spreads.get("pages", [])
              if entry.get("action") == "kept_single_low_confidence"]
    if pages:
        wanted = set(pages)
        target = [entry for entry in target
                  if int(entry.get("source_pdf_page", 0)) in wanted]
    if limit:
        target = target[:limit]

    own = engine is None
    if engine is None:
        engine = _engine(cfg)
    started = time.monotonic()
    entries: list[dict] = []
    audit_root = project / "spreads_audit"
    audit_root.mkdir(parents=True, exist_ok=True)
    try:
        for index, entry in enumerate(target, 1):
            if progress:
                progress("双页审计", index - 1, len(target))
            page = int(entry["source_pdf_page"])
            page_dir = audit_root / f"page_{page:04d}"
            page_dir.mkdir(parents=True, exist_ok=True)
            original = project / "pages" / f"page_{page:04d}" / "original.png"
            if not original.is_file():
                entries.append({"page": page, "decision": "missing",
                                "reasons": ["原始页图不存在"]})
                continue
            split = entry.get("split", {})
            gutter = int(split.get("gutter_x") or 0)
            if gutter <= 0:
                entries.append({"page": page, "decision": "uncertain",
                                "reasons": ["缺少候选中缝"]})
                continue
            shutil.copyfile(original, page_dir / "original.png")
            verdict = validate_seam_with_ocr(original, gutter, engine,
                                             workdir=page_dir)
            payload = {
                "page": page,
                "detection": entry.get("detection", {}),
                "candidate_gutter_x": gutter,
                "crop_left": split.get("crop_left"),
                "crop_right": split.get("crop_right"),
                "previous_validation": split.get("validation", {}),
                "ocr_verdict": verdict.to_dict(),
                "decision": verdict.decision,
                "reasons": verdict.reasons,
                "original": str(page_dir / "original.png"),
            }
            (page_dir / "audit.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            entries.append(payload)
        if progress:
            progress("双页审计", len(target), len(target))
    finally:
        if own:
            engine.close()

    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "pages_total": len(target),
        "split": sum(1 for item in entries if item.get("decision") == "split"),
        "single": sum(1 for item in entries if item.get("decision") == "single"),
        "uncertain": sum(1 for item in entries if item.get("decision") == "uncertain"),
        "elapsed_sec": round(time.monotonic() - started, 2),
        "entries": entries,
    }
    target_path = project / "spreads_audit.json"
    target_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    summary["path"] = str(target_path)
    return summary


def apply_audit(project_dir: str | Path, cfg, *, audit: dict | None = None) -> dict:
    """把审计判定为 split 的页面写回 spreads.json，并重建逻辑页。"""
    from .stage import split_project

    project = Path(project_dir).expanduser().resolve()
    if audit is None:
        audit = json.loads((project / "spreads_audit.json").read_text(encoding="utf-8"))
    spreads_path = project / "spreads.json"
    spreads = json.loads(spreads_path.read_text(encoding="utf-8"))
    entries = {int(item["source_pdf_page"]): item for item in spreads.get("pages", [])}
    applied = 0
    for item in audit.get("entries", []):
        if item.get("decision") != "split":
            continue
        page = int(item["page"])
        entry = entries.get(page)
        if entry is None or entry.get("action") == "split":
            continue
        original = project / "pages" / f"page_{page:04d}" / "original.png"
        seam = int(item["ocr_verdict"].get("seam_x") or item.get("candidate_gutter_x") or 0)
        if seam <= 0 or not original.is_file():
            continue
        from PIL import Image

        with Image.open(original) as image:
            width, height = image.size
            margin = max(1, int(width * 0.002))
            left_path = original.parent / "left.png"
            right_path = original.parent / "right.png"
            image.crop((0, 0, max(1, seam - margin), height)).save(left_path)
            image.crop((min(width - 1, seam + margin), 0, width, height)).save(right_path)
            crop_left = [0, 0, seam - margin, height]
            crop_right = [seam + margin, 0, width, height]
        entry["action"] = "split"
        entry["split"] = {
            "split": True, "left": str(left_path), "right": str(right_path),
            "crop_left": crop_left, "crop_right": crop_right,
            "gutter_x": seam,
            "confidence": float(item["ocr_verdict"].get("confidence", 0.8)),
            "validation": {"ok": True, "reasons": ["OCR audit: balanced sides, no crossing line"],
                           "source": "ocr_audit"},
        }
        entry["audit"] = {"decision": "split", "seam_x": seam,
                          "reason": item.get("reasons", [])}
        applied += 1
    spreads_path.write_text(json.dumps(spreads, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    result = split_project(project, cfg, force=False)
    return {"applied": applied, "logical_pages": len(result.pages),
            "stats": result.stats}
