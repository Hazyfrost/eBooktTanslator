"""M8.2 资源提取：图片、表格、公式、封面。

来源：
- MinerU middle_json 的 image/table/formula 块（含 bbox 与 table HTML）；
- 逻辑页图（用于裁切与整页图版回退）；
- 首页作为封面（后续 M8.4 可替换为真实封面）。

输出 `assets_manifest.json`，供 EPUB Builder 引用。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..parser.mineru import parse_middle_json


@dataclass
class Asset:
    id: str
    kind: str                 # image | table | formula | cover | page_plate
    source_pdf_page: int
    logical_page: int
    bbox_px: list[int]
    image_path: str = ""
    caption: str = ""
    html: str = ""
    latex: str = ""
    sha256: str = ""
    status: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind,
                "source_pdf_page": self.source_pdf_page,
                "logical_page": self.logical_page,
                "bbox_px": self.bbox_px, "image_path": self.image_path,
                "caption": self.caption, "html": self.html,
                "latex": self.latex, "sha256": self.sha256, "status": self.status}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _logical_pages(project: Path) -> list[dict]:
    manifest = project / "logical_pages.json"
    if manifest.is_file():
        return _load_json(manifest)["pages"]
    report = _load_json(project / "report.json")
    return [{"image_path": item["original"],
             "source_pdf_page": item["pdf_index"],
             "logical_id": f"L{item['pdf_index']:04d}",
             "width_px": item["quality"]["width_px"],
             "height_px": item["quality"]["height_px"]} for item in report["pages"]]


def _mineru_json(project: Path) -> Path | None:
    folder = project / "mineru"
    if not folder.is_dir():
        return None
    candidates = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def _sanitize_table(html: str) -> str:
    if not html:
        return ""
    html = re.sub(r"<script.*?</script>", "", html, flags=re.S | re.I)
    html = re.sub(r"on\w+\s*=", "data-", html, flags=re.I)
    return html if "<table" in html.lower() else ""


def _crop(image: np.ndarray, bbox: list[int], target: Path) -> bool:
    height, width = image.shape[:2]
    x0, y0, x1, y1 = bbox
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(width, x1), min(height, y1)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return False
    crop = image[y0:y1, x0:x1]
    if crop.size == 0:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image
    rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
    Image.fromarray(rgb).save(target, format="JPEG", quality=90, optimize=True)
    return True


def extract_assets(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    assets_dir = project / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    pages = _logical_pages(project)
    mineru_path = _mineru_json(project)
    assets: list[Asset] = []
    seen: set[tuple[int, str, tuple[int, int, int, int]]] = set()

    if mineru_path:
        middle = parse_middle_json(mineru_path)
        for page in pages:
            index = int(page.get("logical_page", 0)) if "logical_page" in page else pages.index(page)
            source_page = int(page.get("source_pdf_page", index + 1))
            image_path = Path(page["image_path"])
            image = cv2.imdecode(np.fromfile(str(image_path), dtype=np.uint8), cv2.IMREAD_COLOR)
            mineru_page = middle.page(index)
            if image is None or mineru_page is None:
                continue
            height, width = image.shape[:2]
            for block in mineru_page.blocks:
                if block.type not in ("figure", "table", "formula"):
                    continue
                bbox = [int(block.bbox_norm[0] * width), int(block.bbox_norm[1] * height),
                        int(block.bbox_norm[2] * width), int(block.bbox_norm[3] * height)]
                area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
                if area < width * height * 0.005:
                    continue  # binding holes / scan artifacts
                if bbox[0] < width * 0.18 and bbox[2] < width * 0.28:
                    continue  # left scan edge / binding holes
                if bbox[0] > width * 0.80:
                    continue  # right scan edge
                if block.type == "figure" and ((bbox[2] - bbox[0]) < width * 0.2
                                            or (bbox[3] - bbox[1]) < height * 0.10):
                    continue  # narrow margin artifact, not a real figure
                html = ""
                latex = ""
                for span in block.spans:
                    value = str(span.get("content", ""))
                    if block.type == "table":
                        html = _sanitize_table(value) or html
                    elif block.type == "formula":
                        latex = value or latex
                key = (index, block.type, tuple(bbox))
                if key in seen:
                    continue
                seen.add(key)
                asset_id = f"a{len(assets) + 1:04d}"
                target = assets_dir / f"{asset_id}.jpg"
                if not _crop(image, bbox, target):
                    continue
                caption = _caption_near(mineru_page, block.bbox_norm)
                assets.append(Asset(
                    id=asset_id, kind=block.type, source_pdf_page=source_page,
                    logical_page=index, bbox_px=bbox, image_path=str(target),
                    caption=caption, html=html, latex=latex,
                    sha256=_sha256(target), status="ok"))

    cover = _cover_asset(project, pages, assets_dir, assets)
    payload = {
        "cover": cover.to_dict() if cover else None,
        "items": [asset.to_dict() for asset in assets],
        "counts": {"image": sum(1 for a in assets if a.kind == "figure"),
                   "table": sum(1 for a in assets if a.kind == "table"),
                   "formula": sum(1 for a in assets if a.kind == "formula"),
                   "cover": 1 if cover else 0},
        "mineru_json": str(mineru_path) if mineru_path else None,
    }
    (project / "assets_manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def _caption_near(page: Any, bbox: list[float]) -> str:
    center_y = (bbox[1] + bbox[3]) / 2
    best, distance = "", 0.2
    for block in page.blocks:
        if block.type != "caption" or not block.text:
            continue
        block_y = (block.bbox_norm[1] + block.bbox_norm[3]) / 2
        delta = abs(block_y - center_y)
        if delta < distance:
            best, distance = block.text.strip(), delta
    return best


def _cover_asset(project: Path, pages: list[dict], assets_dir: Path,
                 assets: list[Asset]) -> Asset | None:
    if not pages:
        return None
    first = pages[0]
    source = Path(first["image_path"])
    if not source.is_file():
        return None
    target = assets_dir / "cover.jpg"
    image = cv2.imdecode(np.fromfile(str(source), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None
    from PIL import Image
    Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB)).save(
        target, format="JPEG", quality=90, optimize=True)
    return Asset(id="cover", kind="cover",
                 source_pdf_page=int(first.get("source_pdf_page", 1)),
                 logical_page=0, bbox_px=[0, 0, image.shape[1], image.shape[0]],
                 image_path=str(target), caption="", sha256=_sha256(target),
                 status="first_page")
