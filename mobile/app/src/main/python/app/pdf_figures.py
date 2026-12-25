"""Keep illustrations when a PDF is turned into an EPUB (desktop only).

Both recognition routes used to return text only, so every photo, chart and map
silently vanished. This module finds the figures of one page and saves each as a
JPEG; the caller drops an ``![[name]]`` line into the page text where it belongs.

* Born-digital page: placed raster images, plus vector charts and ruled tables.
* Scanned page (one image covers the page) or outlined text: look at the pixels.
  A letter is never taller than a few percent of the page, so a tall connected
  shape is a picture, a diagram or a ruled table.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

FIGURE_LINE_RE = re.compile(r"^!\[\[([\w.\-]+)\]\]$")
#: The vision model marks an illustration it sees with this line.
MODEL_MARK = "[[图]]"
_MODEL_MARK_RE = re.compile(r"^\s*\[\[\s*图\s*\]\]\s*$")

_PARA_END = tuple(".!?。！？…\"”’」』)）")

MAX_PER_PAGE = 8
_DETECT_SIDE = 1400
_CROP_DPI = 200
_CROP_MAX_SIDE = 1600
_MANY_DRAWINGS = 2000


def figure_line(name: str) -> str:
    return f"![[{name}]]"


def repeated_xrefs(doc: Any) -> set[int]:
    """Images placed on many pages are logos or watermarks, not figures."""
    seen: Counter[int] = Counter()
    for i in range(len(doc)):
        try:
            seen.update({int(row[0]) for row in doc.get_page_images(i)})
        except Exception:
            continue
    limit = max(4, len(doc) // 5)
    return {xref for xref, n in seen.items() if n >= limit}


def _merge(rects: list[Any], gap: float) -> list[Any]:
    """Join rectangles that overlap or nearly touch."""
    todo = [+r for r in rects]
    changed = True
    while changed:
        changed = False
        out: list[Any] = []
        for r in todo:
            for k, o in enumerate(out):
                if (r + (-gap, -gap, gap, gap)).intersects(o):
                    out[k] = o | r
                    changed = True
                    break
            else:
                out.append(r)
        todo = out
    return todo


def _vector_figures(page: Any, area: float) -> list[Any]:
    import pymupdf as fitz
    drawings = [d for d in page.get_drawings()
                if abs(d["rect"].width * d["rect"].height) < area * 0.8]
    if not drawings:
        return []
    if len(drawings) > _MANY_DRAWINGS:  # clustering is quadratic; a map is one figure
        box = fitz.Rect(drawings[0]["rect"])
        for d in drawings[1:]:
            box |= d["rect"]
        clusters = [box]
    else:
        # Drawings use unrotated coordinates; the default clip does not.
        clusters = page.cluster_drawings(
            clip=fitz.Rect(page.rect * page.derotation_matrix).normalize(), drawings=drawings)
    words = page.get_text("words")
    out = []
    for box in clusters:
        box = fitz.Rect(box)
        size = box.width * box.height
        if box.width < 60 or box.height < 40 or size < area * 0.01:
            continue
        items = 0
        xs: set[int] = set()
        ys: set[int] = set()
        for d in drawings:
            if not box.intersects(d["rect"] + (-1, -1, 1, 1)):
                continue
            items += len(d["items"])
            r = d["rect"]
            if r.height <= 2.5 and r.width > 15:
                ys.add(round(r.y0 / 3))
            elif r.width <= 2.5 and r.height > 6:
                xs.add(round(r.x0 / 3))
            else:
                for it in d["items"]:
                    if it[0] == "re":
                        ys.update((round(it[1].y0 / 3), round(it[1].y1 / 3)))
                        xs.update((round(it[1].x0 / 3), round(it[1].x1 / 3)))
                    elif it[0] == "l":
                        a, b = it[1], it[2]
                        if abs(a.y - b.y) < 1:
                            ys.add(round(a.y / 3))
                        elif abs(a.x - b.x) < 1:
                            xs.add(round(a.x / 3))
        inside = sum((w[2] - w[0]) * (w[3] - w[1]) for w in words
                     if box.contains(fitz.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)))
        covered = inside / max(1.0, size)
        ruled_table = len(xs) >= 3 and len(ys) >= 3
        # A framed paragraph is mostly text with one or two strokes: not a figure.
        if ruled_table or (items >= 4 and covered < 0.25 and size >= area * 0.02):
            out.append(box)
    return out


def _pixel_figures(page: Any) -> list[Any]:
    """Tall connected shapes on the rendered page, in page coordinates."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []
    import pymupdf as fitz
    zoom = _DETECT_SIDE / max(1.0, page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY, alpha=False)
    gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    # Blurring first turns a halftone screen into solid grey.
    ink = (cv2.GaussianBlur(gray, (5, 5), 0) < 200).astype(np.uint8)
    h, w = ink.shape
    count, _labels, stats, _c = cv2.connectedComponentsWithStats(ink, connectivity=8)
    seeds = []
    for i in range(1, count):
        x, y, bw, bh, filled = (int(v) for v in stats[i])
        tall = bh >= h * 0.06 and bw >= w * 0.08
        # Light bands cut a photo into flat strips: solid, wide, taller than text.
        solid = bh >= h * 0.03 and bw >= w * 0.12 and filled >= bw * bh * 0.5
        if not (tall or solid):
            continue
        if bw > w * 0.93 and bh > h * 0.93 and filled < bw * bh * 0.35:
            continue  # scanner frame or page border
        seeds.append(fitz.Rect(x, y, x + bw, y + bh))
    boxes = [r for r in _merge(seeds, h * 0.015) if r.width * r.height >= w * h * 0.02]
    return [(r / zoom) * page.derotation_matrix for r in boxes]


def find_figures(page: Any, decoration: set[int] | None = None) -> list[Any]:
    """Figure rectangles of one page, in the coordinates text extraction uses."""
    import pymupdf as fitz
    area = max(1.0, page.rect.width * page.rect.height)
    here = {int(row[0]) for row in page.get_images(full=False)}
    skip = here & (decoration or set())
    infos = page.get_image_info(xrefs=bool(skip))
    rects = []
    scanned = False
    for info in infos:
        box = fitz.Rect(info["bbox"])
        if box.width * box.height >= area * 0.8:
            scanned = True
        elif info.get("xref", 0) in skip and skip:
            continue
        elif box.width >= 40 and box.height >= 40:
            rects.append(box)
    text_len = len((page.get_text("text") or "").strip())
    if scanned or text_len < 20:
        found = _pixel_figures(page)
        if text_len > 200:  # designed page: a background is not an illustration
            found = [r for r in found if r.width * r.height < area * 0.85]
        rects = found or rects
    else:
        rects += _vector_figures(page, area)
    rects = _merge(rects, 4.0)
    rects.sort(key=lambda r: (r.y0, r.x0))
    return rects[:MAX_PER_PAGE]


def save_figures(page: Any, page_idx: int, out_dir: Path,
                 decoration: set[int] | None = None) -> list[tuple[Any, str]]:
    """Save this page's figures; returns ``[(bbox, file name)]`` top to bottom."""
    import pymupdf as fitz
    out: list[tuple[Any, str]] = []
    for k, box in enumerate(find_figures(page, decoration), 1):
        clip = ((box + (-3, -3, 3, 3)) * page.rotation_matrix) & page.rect
        if clip.is_empty:
            continue
        zoom = min(_CROP_DPI / 72, _CROP_MAX_SIDE / max(1.0, clip.width, clip.height))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip,
                              colorspace=fitz.csRGB, alpha=False)
        if pix.is_unicolor:
            continue
        name = f"p{page_idx + 1:04d}_{k}.jpg"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / name).write_bytes(pix.tobytes("jpeg", jpg_quality=85))
        out.append((box, name))
    return out


def place_in_text(text: str, figures: list[tuple[Any, str]], page_height: float) -> tuple[str, int]:
    """Put figure lines into OCR text. Returns ``(text, figures the model saw but
    that could not be cut out)``.

    The model's own marks say where they belong; when their number does not match
    what was found, the height on the page decides.
    """
    lines = (text or "").splitlines()
    marks = [i for i, ln in enumerate(lines) if _MODEL_MARK_RE.match(ln)]
    if figures and len(marks) == len(figures):
        for i, (_box, name) in zip(marks, figures):
            lines[i] = figure_line(name)
        return "\n".join(lines).strip(), 0
    lines = [ln for ln in lines if not _MODEL_MARK_RE.match(ln)]
    if not figures:
        return "\n".join(lines).strip(), len(marks)
    end = next((i for i, ln in enumerate(lines) if ln.lstrip().startswith("[^")), len(lines))
    # Paragraph boundaries of the body, with how much text precedes each.
    bounds = [(0, 0)]
    seen = 0
    for i in range(end):
        seen += len(lines[i].strip())
        last = i + 1 >= end
        if last or not lines[i + 1].strip() or lines[i].rstrip().endswith(_PARA_END):
            bounds.append((i + 1, seen))
    for box, name in reversed(figures):
        want = max(0.0, min(1.0, box.y0 / max(1.0, page_height))) * seen
        at = min(bounds, key=lambda b: abs(b[1] - want))[0]
        lines.insert(at, figure_line(name))
    return "\n".join(lines).strip(), 0
