"""EPUB 3 构建（M7）：结构层 → XHTML/OPF/NAV/CSS + 脚注双向链接。

不依赖 ebooklib，直接写 zip：mimetype 必须第一个且不压缩。
"""

from __future__ import annotations

import html
import json
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/package.opf"
    media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

CSS = """body { font-family: serif; line-height: 1.7; margin: 5%; }
h1 { font-size: 1.6em; margin: 1.2em 0 0.8em; }
h2 { font-size: 1.2em; }
p { text-indent: 2em; margin: 0.4em 0; }
p.no-indent { text-indent: 0; }
.noteref { vertical-align: super; font-size: 0.75em; }
aside.footnote { font-size: 0.9em; border-top: 1px solid #999; margin-top: 1em; padding-top: 0.5em; }
figure.asset, figure.formula { margin: 1em 0; text-align: center; }
figure img, .cover img { max-width: 100%; height: auto; }
.table-wrap { overflow-x: auto; margin: 1em 0; }
.asset-caption { font-size: 0.9em; color: #444; }
.backlink { text-decoration: none; margin-left: 0.4em; }
.pdf-page-bar { font-size: 0.78em; color: #666; border-top: 1px dashed #ccc; margin: 1.4em 0 0.6em; padding-top: 0.35em; text-align: center; }
.pdf-pagebreak::before { content: attr(data-page-label); }
.pdf-pagebreak-inline { display: inline; font-size: 0.78em; color: #666; margin: 0 0.35em; border-bottom: 1px dotted #bbb; }
p.align-center, h2.align-center { text-align: center; text-indent: 0; }
p.align-right, h2.align-right { text-align: right; text-indent: 0; }
.note-meta { font-size: 0.85em; color: #555; font-weight: bold; }
.note-meta::before { content: attr(data-note-meta); }
"""




def _toc_href(entry: dict, links: dict[str, str]) -> str:
    link = links.get(str(entry.get("chapter_id", "") or ""), "")
    paragraph_id = str(entry.get("paragraph_id", "") or "")
    return f"{link}#{paragraph_id}" if link and paragraph_id else link


def _toc_sort_key(entry: dict, links: dict[str, str]) -> tuple:
    link = links.get(str(entry.get("chapter_id", "") or ""))
    match = re.search(r"chapter(\d+)", link or "")
    chapter_order = int(match.group(1)) if match else 9999
    return (int(entry.get("sort_page", 0) or 0),
            int(entry.get("sort_seq", 0) or 0),
            chapter_order,
            str(entry.get("title", "")))


def _toc_nav(entries: list[dict], links: dict[str, str]) -> str:
    by_id = {str(entry.get("id", "")): entry for entry in entries}
    children: dict[str, list[dict]] = {}
    roots: list[dict] = []
    for entry in entries:
        parent = str(entry.get("parent_id", "") or "")
        if parent and parent in by_id:
            children.setdefault(parent, []).append(entry)
        else:
            roots.append(entry)

    def subtree_order(entry: dict) -> tuple:
        values = [_toc_sort_key(entry, links)]
        values.extend(subtree_order(child)
                      for child in children.get(str(entry.get("id", "")), []))
        return min(values)

    roots.sort(key=subtree_order)
    for key in children:
        children[key].sort(key=subtree_order)

    def render(entry: dict, seen: set[str]) -> str:
        entry_id = str(entry.get("id", ""))
        if entry_id in seen:
            return ""
        seen.add(entry_id)
        label = _esc(str(entry.get("title", "")))
        chapter_id = str(entry.get("chapter_id", "") or "")
        link = _toc_href(entry, links)
        nested = "".join(render(child, seen)
                         for child in children.get(entry_id, []))
        if link:
            inner = f'<a href="{link}">{label}</a>'
        elif nested:
            inner = f'<span class="toc-unmatched">{label}</span>'
        else:
            return ""
        if nested:
            inner += f"<ol>{nested}</ol>"
        return f"<li>{inner}</li>"

    seen: set[str] = set()
    return "".join(render(entry, seen) for entry in roots)


def _toc_page(entries: list[dict], links: dict[str, str]) -> str:
    """Full parsed TOC page; unmatched entries stay as text, never fake links."""
    by_id = {str(entry.get("id", "")): entry for entry in entries}
    children: dict[str, list[dict]] = {}
    roots: list[dict] = []
    for entry in entries:
        parent = str(entry.get("parent_id", "") or "")
        if parent and parent in by_id:
            children.setdefault(parent, []).append(entry)
        else:
            roots.append(entry)

    roots.sort(key=lambda entry: _toc_sort_key(entry, links))
    for key in children:
        children[key].sort(key=lambda entry: _toc_sort_key(entry, links))

    def render(entry: dict, seen: set[str]) -> str:
        entry_id = str(entry.get("id", ""))
        if entry_id in seen:
            return ""
        seen.add(entry_id)
        label = _esc(str(entry.get("title", "")))
        page = entry.get("printed_page")
        page_text = f'<span class="toc-page">{_esc(str(page))}</span>' if page else ""
        link = _toc_href(entry, links)
        inner = f'<a href="{link}">{label}</a>' if link else (
            f'<span class="toc-unmatched">{label}</span>')
        inner += page_text
        nested = "".join(render(child, seen)
                         for child in children.get(entry_id, []))
        if nested:
            inner += f"<ol>{nested}</ol>"
        return f"<li>{inner}</li>"

    seen: set[str] = set()
    body = "".join(render(entry, seen) for entry in roots)
    return (
        "<h1>目录</h1>"
        "<p>以下为 OCR 解析出的完整目录。未匹配到正文的条目保留原文，"
        "不生成虚假链接。</p>"
        f"<ol class=\"toc-full\">{body}</ol>"
    )


def _appendix_rows(project: Path, structure: dict | None = None) -> list[dict]:
    rows: list[dict] = []
    for item in (structure or {}).get("overlays", []):
        if str(item.get("text", "")).strip():
            rows.append({"kind": "覆盖物/待复核", "page": item.get("page_start"),
                         "id": item.get("id"), "reason": "unknown_overlay",
                         "text": item.get("text", ""), "image": ""})
    path = project / "artifacts_final_audit.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        for item in data.get("artifacts", []):
            if str(item.get("text", "")).strip():
                rows.append({"kind": "文字片段", "page": item.get("source_pdf_page") or item.get("page"),
                             "id": item.get("block_id"), "reason": item.get("classification_reason", ""),
                             "text": item.get("text", ""), "image": item.get("crop", "")})
    visual = project / "assets_final_audit.json"
    if visual.is_file():
        try:
            data = json.loads(visual.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        for item in data.get("entries", []):
            if item.get("candidate") and item.get("crop_path"):
                rows.append({"kind": "视觉候选", "page": item.get("source_pdf_page"),
                             "id": item.get("logical_id"), "reason": "页面视觉候选，待确认",
                             "text": "", "image": item.get("crop_path")})
    return rows


def _appendix_html(rows: list[dict], copied: dict[str, str]) -> str:
    parts = ["<h1>未归类片段（待复核）</h1>",
             "<p>以下内容来自原页，因无法可靠归入正文或资产类型而单独保留，"
             "未经过人工确认。它们不应被当作已确认正文。</p>"]
    for row in rows:
        parts.append(f"<section><h2>第 {_esc(str(row.get('page', '')))} 页 · "
                     f"{_esc(str(row.get('kind', '')))}</h2>")
        parts.append(f"<p class=\"asset-caption\">ID {_esc(str(row.get('id', '')))}；"
                     f"{_esc(str(row.get('reason', '')))}</p>")
        if row.get("text"):
            parts.append(f"<blockquote><p>{_esc(row['text'])}</p></blockquote>")
        image = row.get("image", "")
        if image and image in copied:
            parts.append(f'<figure class="asset"><img src="{copied[image]}" '
                         f'alt="待复核片段"/></figure>')
        parts.append("</section>")
    return "".join(parts)
def _load_assets(project: Path) -> dict:
    path = project / "assets_manifest.json"
    if not path.is_file():
        try:
            from ..document.assets import extract_assets

            return extract_assets(project)
        except Exception as exc:
            report_path = project / "report.json"
            has_pages = False
            if report_path.is_file():
                try:
                    has_pages = bool(json.loads(report_path.read_text(encoding="utf-8")).get("pages"))
                except (OSError, json.JSONDecodeError):
                    has_pages = True
            if has_pages or (project / "logical_pages.json").is_file():
                raise RuntimeError(f"资产提取失败，拒绝静默生成无资产 EPUB: {exc}") from exc
            return {"cover": None, "items": [], "counts": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _asset_html(asset: dict, file_name: str) -> str:
    kind = asset.get("kind", "figure")
    caption = _esc(asset.get("caption", ""))
    if kind == "table" and asset.get("html"):
        table = asset["html"]
        return (f'<div class="table-wrap">{table}'
                f'<p class="asset-caption">{caption}</p></div>'
                f'<figure class="asset"><img src="assets/{file_name}" alt="表格原图"/></figure>')
    if kind == "formula" and asset.get("latex"):
        return (f'<figure class="formula"><img src="assets/{file_name}" alt="公式"/>'
                f'<figcaption>{caption or "公式"}（原图；LaTeX: {_esc(asset["latex"])}）'
                f'</figcaption></figure>')
    alt = caption or ("插图" if kind == "figure" else kind)
    caption_html = f"<figcaption>{caption}</figcaption>" if caption else ""
    return (f'<figure class="asset"><img src="assets/{file_name}" alt="{_esc(alt)}"/>'
            f'{caption_html}</figure>')

def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def _noteref_html(text: str, refs: list[tuple]) -> str:
    """Place each note reference at its OCR marker, not blindly at paragraph end.

    Accepts refs as ``(note_id, marker, parent_ref)`` or
    ``(note_id, marker, parent_ref, anchor_left)``.
    """
    norm = lambda value: (value or "").replace("\n", "")

    def _build_pattern(marker: str) -> re.Pattern:
        escaped = re.escape(str(marker))
        if str(marker).isascii() and str(marker).isdigit():
            return re.compile(rf"\[\s*{escaped}\s*\]|[\(（]\s*{escaped}\s*[\)）]")
        if set(str(marker)) == {"*"}:
            return re.compile(
                rf"\[\s*{escaped}\s*\]|[\(（]\s*{escaped}\s*[\)）]"
                rf"|(?<!\*){escaped}(?!\*)")
        return re.compile(
            rf"\[\s*{escaped}\s*\]|[\(（]\s*{escaped}\s*[\)）]|{escaped}")

    def _suffix_score(preceding: str, anchor: str) -> int:
        prec = norm(preceding)
        anc = norm(anchor)
        for size in range(min(len(prec), len(anc)), 0, -1):
            if prec.endswith(anc[-size:]):
                return size
        return 0

    normalized: list[tuple[str, str, str, str]] = []
    for ref in refs:
        anchor_left = ref[3] if len(ref) >= 4 else ""
        normalized.append((ref[0], ref[1], ref[2], norm(anchor_left)))

    # spans: (start, end, note_id, display_override_or_None, parent_ref)
    spans: list[tuple[int, int, str, str | None, str]] = []
    used_notes: set[str] = set()
    # First pass: match refs that have anchor_left so they claim their exact occurrence;
    # second pass: remaining refs claim in order.
    ordered_refs = sorted(
        enumerate(normalized),
        key=lambda item: (0 if item[1][3] else 1, item[0]),
    )
    for _, (note_id, marker, parent_ref, anchor_left) in ordered_refs:
        pattern = _build_pattern(marker)
        unclaimed = [
            m for m in pattern.finditer(text)
            if not any(s < m.end() and m.start() < e for s, e, *_ in spans)
        ]
        if not unclaimed:
            continue
        chosen = unclaimed[0]
        if anchor_left and len(unclaimed) > 1:
            tail = anchor_left[-15:]
            chosen = max(
                unclaimed,
                key=lambda m: _suffix_score(text[max(0, m.start() - 40):m.start()], tail),
            )
        spans.append((chosen.start(), chosen.end(), note_id, None, parent_ref))
        used_notes.add(note_id)

    # Fallback: if pattern didn't match, try placing at anchor_left in text.
    unplaced: list[tuple[str, str, str]] = []
    for note_id, marker, parent_ref, anchor_left in normalized:
        if note_id in used_notes:
            continue
        insert_at = -1
        if len(anchor_left) >= 4:
            tail = anchor_left[-15:]
            # Try exact tail or shortest unique suffix >= 6 chars on newline-stripped text.
            flat_text = norm(text)
            needle = ""
            if tail in flat_text:
                needle = tail
            else:
                for size in range(6, len(tail)):
                    cand = tail[-size:]
                    if flat_text.count(cand) == 1:
                        needle = cand
                        break
            if needle:
                # Map end position in flat_text back to original text index.
                flat_end = flat_text.find(needle) + len(needle)
                count = 0
                for idx, ch in enumerate(text):
                    if ch != "\n":
                        count += 1
                    if count == flat_end:
                        insert_at = idx + 1
                        break
        if insert_at >= 0:
            spans.append((insert_at, insert_at, note_id, f"[{marker}]", parent_ref))
            used_notes.add(note_id)
        else:
            unplaced.append((note_id, marker, parent_ref))

    spans.sort(key=lambda item: item[0])
    body: list[str] = []
    cursor = 0
    for start, end, note_id, display_override, parent_ref in spans:
        body.append(_esc(text[cursor:start]))
        label = display_override if display_override is not None else text[start:end]
        body.append(
            f'<a class="noteref" epub:type="noteref" id="{parent_ref}" '
            f'href="notes.xhtml#{note_id}">{_esc(label)}</a>')
        cursor = end
    body.append(_esc(text[cursor:]))
    for note_id, marker, parent_ref in unplaced:
        body.append(
            f'<a class="noteref" epub:type="noteref" id="{parent_ref}" '
            f'href="notes.xhtml#{note_id}">[{_esc(marker)}]</a>')
    return "".join(body)


def _xhtml(title: str, body: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">
<head><meta charset="utf-8"/><title>{_esc(title)}</title>
<link rel="stylesheet" type="text/css" href="style.css"/></head>
<body>{body}</body></html>"""


def _extract_pdf_page_info(project: Path, structure: dict) -> dict[int, dict]:
    """Extract per-page PDF metadata (printed page, running header, blocks)."""
    doc_path = project / "document.json"
    document: dict = {}
    if doc_path.is_file():
        try:
            document = json.loads(doc_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            document = {}

    pages_info: dict[int, dict] = {}
    printed_by_pdf: dict[int, int] = {}
    for page in document.get("pages", []):
        page_no = int(page.get("pdf_index", -1)) + 1
        if page_no <= 0:
            continue
        source_pdf_page = int(page.get("source_pdf_page") or page_no)
        width_px = float(page.get("width_px", 0) or 0)
        height_px = float(page.get("height_px", 0) or 0)
        blocks_map: dict[str, dict] = {}
        printed_page: int | None = None
        running_header = ""
        for block in page.get("blocks", []):
            bid = str(block.get("id") or "")
            if bid:
                blocks_map[bid] = block
            btype = str(block.get("type") or "")
            clean = " ".join(str(block.get("text") or "").split())
            if not clean:
                continue
            if btype == "page_number" and printed_page is None:
                m = re.match(r"^(?:第\s*)?([0-9]{1,4})(?:\s*[页頁])?$", clean)
                if m:
                    printed_page = int(m.group(1))
            elif btype in ("header", "footer") and len(clean) <= 45:
                if printed_page is None and len(clean) <= 30:
                    m = re.search(r"(?:^\s*([0-9]{1,4})\b|\b([0-9]{1,4})\s*$)", clean)
                    if m:
                        printed_page = int(m.group(1) or m.group(2))
                if btype == "header" and not running_header and not clean.isdigit():
                    hdr = re.sub(r"^\s*[0-9]{1,4}\s+|\s+[0-9]{1,4}\s*$", "", clean).strip()
                    if hdr and not hdr.isdigit():
                        running_header = hdr
        if printed_page is not None:
            printed_by_pdf[page_no] = printed_page
        pages_info[page_no] = {
            "pdf_page": page_no,
            "source_pdf_page": source_pdf_page,
            "printed_page": printed_page,
            "running_header": running_header,
            "width_px": width_px,
            "height_px": height_px,
            "blocks": blocks_map,
            "label": "",
        }

    # Interpolate small numeric gaps in printed_page.
    known = sorted(printed_by_pdf.items())
    for (p_a, pr_a), (p_b, pr_b) in zip(known, known[1:]):
        gap = p_b - p_a
        if 1 < gap <= 10 and (pr_b - pr_a) == gap:
            for offset in range(1, gap):
                p_mid = p_a + offset
                if p_mid in pages_info and pages_info[p_mid]["printed_page"] is None:
                    pages_info[p_mid]["printed_page"] = pr_a + offset

    # Ensure pages referenced in structure exist even when document.json is absent.
    for paragraph in structure.get("paragraphs", []):
        for key in ("page_start", "page_end"):
            pno = int(paragraph.get(key, 0) or 0)
            if pno > 0 and pno not in pages_info:
                pages_info[pno] = {
                    "pdf_page": pno,
                    "source_pdf_page": pno,
                    "printed_page": None,
                    "running_header": "",
                    "width_px": 0.0,
                    "height_px": 0.0,
                    "blocks": {},
                    "label": "",
                }

    for pno, info in pages_info.items():
        parts = [f"PDF 第 {pno} 页"]
        if info["printed_page"] is not None:
            parts.append(f"原书第 {info['printed_page']} 页")
        head = " · ".join(parts)
        info["label"] = (
            f"{head} ｜ {info['running_header']}"
            if info["running_header"] else head
        )
    return pages_info


def _paragraph_align_class(paragraph: dict, page_info: dict[int, dict]) -> str:
    """Detect centered or right-aligned single-line blocks from OCR geometry."""
    pno = int(paragraph.get("page_start", 0) or 0)
    info = page_info.get(pno)
    if not info or not info.get("width_px"):
        return ""
    width_px = float(info["width_px"])
    block_ids = paragraph.get("block_ids") or []
    if not block_ids:
        return ""
    block = info.get("blocks", {}).get(str(block_ids[0]))
    if not block:
        return ""
    if len(block.get("lines") or []) > 1:
        return ""
    bbox = block.get("bbox_px")
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return ""
    try:
        x0, _, x1, _ = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return ""
    bw = x1 - x0
    center_ratio = ((x0 + x1) / 2.0) / width_px
    if abs(center_ratio - 0.5) <= 0.08 and bw <= 0.65 * width_px:
        return "align-center no-indent"
    if x0 >= 0.42 * width_px and bw <= 0.55 * width_px:
        return "align-right no-indent"
    return ""


def _inject_inline_pagebreaks(inner_html: str, boundaries: list[tuple[int, int, str]]) -> str:
    """Inject empty-text inline pagebreak spans at plain-text offsets without breaking tags."""
    if not boundaries:
        return inner_html
    visible_to_raw: list[int] = []
    i = 0
    n = len(inner_html)
    while i < n:
        ch = inner_html[i]
        if ch == "<":
            end = inner_html.find(">", i)
            if end == -1:
                break
            i = end + 1
            continue
        if ch == "&":
            semi = inner_html.find(";", i)
            if semi != -1 and semi - i <= 10:
                visible_to_raw.append(i)
                i = semi + 1
                continue
        visible_to_raw.append(i)
        i += 1
    visible_len = len(visible_to_raw)
    inserts: list[tuple[int, str]] = []
    for offset, pno, label in boundaries:
        if offset < 0 or offset > visible_len:
            continue
        raw = visible_to_raw[offset] if offset < visible_len else n
        esc_label = _esc(label)
        span = (
            f'<span class="pdf-pagebreak pdf-pagebreak-inline" '
            f'epub:type="pagebreak" id="page-{pno:04d}" '
            f'title="{esc_label}" data-page-label="— {esc_label} —"></span>'
        )
        inserts.append((raw, span))
    inserts.sort(key=lambda item: item[0], reverse=True)
    out = inner_html
    for raw, span in inserts:
        out = out[:raw] + span + out[raw:]
    return out


def _cross_page_boundaries(paragraph: dict, page_info: dict[int, dict]) -> list[tuple[int, int, str]]:
    """Find plain-text offsets inside a merged paragraph where subsequent PDF pages begin."""
    p_start = int(paragraph.get("page_start", 0) or 0)
    p_end = int(paragraph.get("page_end", p_start) or p_start)
    if p_start <= 0 or p_end <= p_start:
        return []
    text = str(paragraph.get("text") or "")
    block_ids = [str(bid) for bid in (paragraph.get("block_ids") or [])]
    source_pages = paragraph.get("source_pages") or []
    boundaries: list[tuple[int, int, str]] = []
    search_from = 0
    for pno in range(p_start + 1, p_end + 1):
        info = page_info.get(pno)
        if not info:
            continue
        if len(source_pages) == len(block_ids) and source_pages:
            pids = [bid for bid, pg in zip(block_ids, source_pages) if int(pg or 0) == pno]
        elif pno == p_end and block_ids:
            pids = [block_ids[-1]]
        else:
            pids = []
        btext = ""
        for bid in pids:
            blk = info.get("blocks", {}).get(bid)
            if blk and str(blk.get("text") or "").strip():
                btext = str(blk.get("text") or "").strip()
                break
        if not btext:
            continue
        snippet = btext[:16].strip()
        pos = text.find(snippet, search_from)
        if pos < 0 and len(snippet) > 8:
            pos = text.find(snippet[:8], search_from)
        if pos >= 0:
            boundaries.append((pos, pno, info["label"]))
            search_from = pos + 1
    return boundaries


def _page_attrs(paragraph: dict, page_info: dict[int, dict]) -> str:
    p_start = int(paragraph.get("page_start", 0) or 0)
    p_end = int(paragraph.get("page_end", p_start) or p_start)
    if p_start <= 0:
        return ""
    attrs = [f'data-pdf-page="{p_start}"']
    if p_end > p_start:
        attrs.append(f'data-pdf-page-end="{p_end}"')
    printed = page_info.get(p_start, {}).get("printed_page")
    if printed is not None:
        attrs.append(f'data-printed-page="{printed}"')
    return " " + " ".join(attrs)


def build_epub(project_dir: str | Path, output: str | Path | None = None, *,
               preserve_pdf_layout: bool = False) -> dict[str, Any]:
    project = Path(project_dir).expanduser().resolve()
    structure_path = project / "structure_corrected.json"
    if not structure_path.is_file():
        structure_path = project / "structure.json"
    if not structure_path.is_file():
        raise FileNotFoundError("缺少 structure.json / structure_corrected.json")
    structure = json.loads(structure_path.read_text(encoding="utf-8"))
    chapters = structure.get("chapters", [])
    paragraphs = {item["id"]: item for item in structure.get("paragraphs", [])}
    notes = structure.get("notes", [])

    paragraphs_by_chapter: dict[str, list[dict]] = {}
    for paragraph in structure.get("paragraphs", []):
        paragraphs_by_chapter.setdefault(paragraph.get("chapter_id") or "", []).append(paragraph)

    note_refs: dict[str, list[tuple[str, str]]] = {}  # paragraph id -> [(note id, marker)]
    for index, note in enumerate(notes, 1):
        note_id = f"fn{index}"
        note["_epub_id"] = note_id
        note["_backlink"] = f"ref{index}"
        for paragraph_id in note.get("paragraph_ids", [])[:1]:
            marker = note.get("matched_marker") or note.get("marker", str(index))
            anchor_left = note.get("anchor_left", "")
            note_refs.setdefault(paragraph_id, []).append(
                (note_id, marker, note["_backlink"], anchor_left))

    out = Path(output) if output else project / "output" / "book.epub"
    out.parent.mkdir(parents=True, exist_ok=True)
    from ..metadata import detect_metadata

    metadata = detect_metadata(project)
    title = metadata.get("title") or _title(project)
    language = {"zh": "zh-CN", "en": "en"}.get(
        str(metadata.get("language") or "zh"), str(metadata.get("language") or "zh"))
    files: dict[str, str] = {}
    binary_files: dict[str, bytes] = {}
    asset_manifest = _load_assets(project)
    chapter_files: list[tuple[str, str]] = []
    paragraph_file: dict[str, str] = {}
    if chapters:
        chapter_ids = {chapter.get("id") for chapter in chapters}
        unassigned = [item for item in structure.get("paragraphs", [])
                      if item.get("chapter_id") not in chapter_ids
                      and (item.get("text") or "").strip()]
        if unassigned:
            first_page = min(int(chapter.get("page", 1)) for chapter in chapters)
            last_page = max(int(chapter.get("page", 1)) for chapter in chapters)
            front = [item for item in unassigned
                     if int(item.get("page_start", 0)) < first_page]
            back = [item for item in unassigned if item not in front
                    and int(item.get("page_start", 0)) > last_page]
            middle = [item for item in unassigned if item not in front and item not in back]
            front_title = "Front Matter" if language == "en" else "前置页"
            back_title = "Back Matter" if language == "en" else "后置页"
            if front:
                chapters.insert(0, {"id": "front-matter", "title": front_title,
                                 "level": 1, "page": 0,
                                 "paragraph_ids": [item["id"] for item in front]})
            if back or middle:
                chapters.append({"id": "back-matter", "title": back_title,
                                 "level": 1, "page": last_page,
                                 "paragraph_ids": [item["id"] for item in back + middle]})
    if not chapters:
        chapters = [{"id": "ch-001", "title": title,
                     "paragraph_ids": [item["id"] for item in paragraphs.values()]}]
        paragraphs_by_chapter[""] = list(paragraphs.values())

    # Attach assets to the chapter whose page range contains their source page.
    ordered = sorted(chapters, key=lambda item: int(item.get("page", 1)))
    assets_by_chapter: dict[str, list[dict]] = {chapter["id"]: [] for chapter in ordered}
    for asset in asset_manifest.get("items", []):
        page = int(asset.get("source_pdf_page", 1))
        owner = ordered[0]["id"] if ordered else ""
        for chapter in ordered:
            if page >= int(chapter.get("page", 1)):
                owner = chapter["id"]
        assets_by_chapter.setdefault(owner, []).append(asset)

    page_info = _extract_pdf_page_info(project, structure) if preserve_pdf_layout else {}
    emitted_pages: dict[int, str] = {}

    chapter_links: dict[str, str] = {}
    for number, chapter in enumerate(chapters, 1):
        filename = f"chapter{number:03d}.xhtml"
        body = [f"<h1>{_esc(chapter.get('title', ''))}</h1>"]
        ids = chapter.get("paragraph_ids") or []
        items = [paragraphs[pid] for pid in ids if pid in paragraphs]
        if not items:
            items = paragraphs_by_chapter.get(chapter["id"], [])
        chapter_title = (chapter.get("title") or "").strip()
        for paragraph in items:
            p_start = int(paragraph.get("page_start", 0) or 0)
            if (preserve_pdf_layout and p_start > 0
                    and p_start not in emitted_pages and p_start in page_info):
                label = _esc(page_info[p_start]["label"])
                body.append(
                    f'<div class="pdf-page-bar">'
                    f'<span class="pdf-pagebreak" epub:type="pagebreak" '
                    f'id="page-{p_start:04d}" title="{label}" '
                    f'data-page-label="{label}"></span></div>')
                emitted_pages[p_start] = filename

            paragraph_text = (paragraph.get("text") or "").strip()
            normalize = lambda value: "".join(value.split())
            p_attrs = _page_attrs(paragraph, page_info) if preserve_pdf_layout else ""
            if normalize(paragraph_text) == normalize(chapter_title):
                # Keep a stable anchor for a TOC section that points at the
                # chapter's own title paragraph.
                body[0] = (f'<h1 id="{_esc(paragraph["id"])}"{p_attrs}>'
                           f'{_esc(chapter.get("title", ""))}</h1>')
                continue
            align_cls = _paragraph_align_class(paragraph, page_info) if preserve_pdf_layout else ""
            if paragraph.get("type") == "heading":
                cls_attr = f' class="{align_cls}"' if align_cls else ""
                body.append(
                    f'<h2 id="{_esc(paragraph["id"])}"{cls_attr}{p_attrs}>'
                    f'{_esc(paragraph["text"])}</h2>')
                continue
            refs = note_refs.get(paragraph["id"], [])
            inner_html = _noteref_html(paragraph["text"], refs)
            if preserve_pdf_layout:
                boundaries = [
                    (off, pno, lbl)
                    for off, pno, lbl in _cross_page_boundaries(paragraph, page_info)
                    if pno not in emitted_pages
                ]
                if boundaries:
                    inner_html = _inject_inline_pagebreaks(inner_html, boundaries)
                    for _, pno, _ in boundaries:
                        emitted_pages[pno] = filename
            cls_attr = f' class="{align_cls}"' if align_cls else ""
            body.append(f'<p{cls_attr}{p_attrs}>{inner_html}</p>')
        for asset in assets_by_chapter.get(chapter["id"], []):
            image_path = Path(asset.get("image_path", ""))
            if not image_path.is_file():
                continue
            file_name = f"{asset['id']}.jpg"
            binary_files[f"OEBPS/assets/{file_name}"] = image_path.read_bytes()
            body.append(_asset_html(asset, file_name))
        for paragraph in items:
            paragraph_file[paragraph["id"]] = filename
        files[f"OEBPS/{filename}"] = _xhtml(chapter.get("title", ""), "".join(body))
        chapter_files.append((chapter.get("title", str(number)), filename))
        chapter_links[str(chapter.get("id", ""))] = filename

    appendix_rows = _appendix_rows(project, structure)
    appendix_file = ""
    if appendix_rows:
        copied: dict[str, str] = {}
        for index, row in enumerate(appendix_rows, 1):
            source = row.get("image", "")
            if source and Path(source).is_file() and source not in copied:
                suffix = Path(source).suffix.lower() or ".jpg"
                name = f"u{index:04d}{suffix}"
                binary_files[f"OEBPS/unclassified/{name}"] = Path(source).read_bytes()
                copied[source] = f"unclassified/{name}"
        appendix_file = "unclassified.xhtml"
        files["OEBPS/unclassified.xhtml"] = _xhtml(
            "未归类片段", _appendix_html(appendix_rows, copied))

    for note in notes:
        if note.get("matched") and note.get("paragraph_ids"):
            target_file = paragraph_file.get(note["paragraph_ids"][0], "")
            note["_chapter_file"] = target_file
            if not target_file:
                # Keep the note visible, but never emit a backlink to a
                # fragment that was not rendered in any chapter.
                note["_backlink"] = ""
    # A matched note can point at a heading that was rendered without a
    # noteref anchor. Never emit a backlink fragment that is not present.
    for note in notes:
        chapter_file = note.get("_chapter_file", "")
        backlink = note.get("_backlink", "")
        if chapter_file and backlink:
            content = files.get(f"OEBPS/{chapter_file}", "")
            if f'id="{backlink}"' not in content:
                note["_backlink"] = ""
    has_notes = bool(notes)
    note_body = ["<h1>注释</h1>"]
    for index, note in enumerate(notes, 1):
        meta_span = ""
        if preserve_pdf_layout:
            pno = int(note.get("page", 0) or 0)
            cont_pages = (note.get("provenance") or {}).get("continuation_pages") or []
            if cont_pages and pno:
                last_p = max([pno] + [int(p) for p in cont_pages])
                pdf_part = f"PDF 第 {pno}–{last_p} 页"
                pr1 = page_info.get(pno, {}).get("printed_page")
                pr2 = page_info.get(last_p, {}).get("printed_page")
                printed_part = f" · 原书第 {pr1}–{pr2} 页" if pr1 is not None and pr2 is not None else ""
            elif pno:
                pdf_part = f"PDF 第 {pno} 页"
                pr1 = page_info.get(pno, {}).get("printed_page")
                printed_part = f" · 原书第 {pr1} 页" if pr1 is not None else ""
            else:
                pdf_part = ""
                printed_part = ""
            marker_badge = str(note.get("matched_marker") or note.get("marker") or "")
            badge_parts = []
            if pdf_part:
                badge_parts.append(f"[{pdf_part}{printed_part}]")
            if marker_badge:
                badge_parts.append(marker_badge)
            if badge_parts:
                meta_span = f'<span class="note-meta" data-note-meta="{_esc(" ".join(badge_parts) + " ")}"></span>'
        note_body.append(
            f'<aside class="footnote" epub:type="footnote" id="{note["_epub_id"]}">'
            f'<p class="no-indent">{meta_span}{_esc(note.get("text", ""))}'
            + (f'<a class="backlink" href="{note["_chapter_file"]}#{note["_backlink"]}">↩</a>'
               if note.get("matched") and note.get("_chapter_file")
               and note.get("_backlink")
               else ("" if note.get("matched")
                     else '<span class="unmatched">（未匹配到正文标记）</span>'))
            + '</p></aside>')
    if has_notes:
        files["OEBPS/notes.xhtml"] = _xhtml("注释", "".join(note_body))

    toc_entries = structure.get("toc_entries", [])
    if toc_entries:
        nav_items = _toc_nav(toc_entries, chapter_links)
        order = [int(match.group(1)) for match in re.finditer(
            r'href="chapter(\d+)\.xhtml"', nav_items)]
        if order != sorted(order):
            # EPUBCheck requires toc links in spine order; fall back to the
            # flat chapter order rather than emitting an invalid reading order.
            nav_items = ""
    else:
        nav_items = ""
    if not nav_items:
        nav_items = "".join(f'<li><a href="{name}">{_esc(label)}</a></li>'
                           for label, name in chapter_files)
    if appendix_file:
        nav_items += f'<li><a href="{appendix_file}">未归类片段（待复核）</a></li>'
    full_toc_file = ""
    if toc_entries:
        full_toc_file = "toc.xhtml"
        files[f"OEBPS/{full_toc_file}"] = _xhtml(
            "目录", _toc_page(toc_entries, chapter_links))
        nav_items = (f'<li><a href="{full_toc_file}">完整目录（含未匹配项）</a></li>'
                     + nav_items)
    page_list_nav = ""
    if preserve_pdf_layout and emitted_pages:
        page_items = []
        for pno in sorted(emitted_pages):
            ch_file = emitted_pages[pno]
            pr = page_info.get(pno, {}).get("printed_page")
            lbl = f"PDF 第 {pno} 页 · 原书第 {pr} 页" if pr is not None else f"PDF 第 {pno} 页"
            page_items.append(f'<li><a href="{ch_file}#page-{pno:04d}">{_esc(lbl)}</a></li>')
        page_list_nav = (
            '<nav epub:type="page-list" hidden="hidden">'
            f'<h1>页码列表</h1><ol>{"".join(page_items)}</ol></nav>'
        )
    files["OEBPS/nav.xhtml"] = _xhtml(
        "目录",
        f'<nav epub:type="toc"><h1>目录</h1><ol>{nav_items}</ol></nav>{page_list_nav}',
    )
    files["OEBPS/style.css"] = CSS
    cover = asset_manifest.get("cover")
    cover_added = False
    if cover and Path(cover.get("image_path", "")).is_file():
        binary_files["OEBPS/cover.jpg"] = Path(cover["image_path"]).read_bytes()
        files["OEBPS/cover.xhtml"] = _xhtml(
            "封面", '<div class="cover"><img src="cover.jpg" alt="封面"/></div>')
        cover_added = True
    manifest_items = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                      '<item id="css" href="style.css" media-type="text/css"/>']
    if cover_added:
        manifest_items.insert(0, '<item id="cover-image" href="cover.jpg" media-type="image/jpeg" properties="cover-image"/>')
        manifest_items.append('<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>')
    for name in sorted(binary_files):
        if name.startswith("OEBPS/assets/"):
            href = "assets/" + name.rsplit("/", 1)[1]
        elif name.startswith("OEBPS/unclassified/"):
            href = "unclassified/" + name.rsplit("/", 1)[1]
        else:
            continue
        file_name = name.rsplit("/", 1)[1]
        asset_id = re.sub(r"[^A-Za-z0-9_-]", "_", file_name.rsplit(".", 1)[0])
        media = "image/png" if file_name.lower().endswith(".png") else "image/jpeg"
        manifest_items.append(
            f'<item id="asset_{asset_id}" href="{href}" media-type="{media}"/>')
    spine_items = []
    if cover_added:
        spine_items.append('<itemref idref="cover" linear="yes"/>')
    if full_toc_file:
        manifest_items.append(
            '<item id="tocpage" href="toc.xhtml" media-type="application/xhtml+xml"/>')
        spine_items.append('<itemref idref="tocpage"/>')
    for number, (label, name) in enumerate(chapter_files, 1):
        manifest_items.append(f'<item id="ch{number}" href="{name}" media-type="application/xhtml+xml"/>')
        spine_items.append(f'<itemref idref="ch{number}"/>')
    if appendix_file:
        manifest_items.append('<item id="unclassified" href="unclassified.xhtml" media-type="application/xhtml+xml"/>')
        spine_items.append('<itemref idref="unclassified"/>')
    if has_notes:
        manifest_items.append('<item id="notes" href="notes.xhtml" media-type="application/xhtml+xml"/>')
        spine_items.append('<itemref idref="notes"/>')

    identifier = f"urn:uuid:{uuid.uuid4()}"
    language = str(metadata.get("language") or "zh")
    language = {"zh": "zh-CN", "en": "en"}.get(language, language)
    creators = "".join(f"<dc:creator>{_esc(name)}</dc:creator>"
                       for name in metadata.get("authors", []))
    publisher = (f"<dc:publisher>{_esc(metadata['publisher'])}</dc:publisher>"
                 if metadata.get("publisher") else "")
    date = (f"<dc:date>{_esc(metadata['year'])}</dc:date>"
            if metadata.get("year") else "")
    opf = f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid"
         xml:lang="{language}">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">{identifier}</dc:identifier>
    <dc:title>{_esc(title)}</dc:title>
    <dc:language>{language}</dc:language>
    {creators}{publisher}{date}
    <meta property="dcterms:modified">{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}</meta>
    {"<meta name=\"cover\" content=\"cover-image\"/>" if cover_added else ""}
  </metadata>
  <manifest>{''.join(manifest_items)}</manifest>
  <spine>{''.join(spine_items)}</spine>
</package>"""
    files["OEBPS/package.opf"] = opf

    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", CONTAINER)
        for name, content in files.items():
            archive.writestr(name, content, compress_type=zipfile.ZIP_DEFLATED)
        for name, content in binary_files.items():
            archive.writestr(name, content, compress_type=zipfile.ZIP_STORED)
    return {"path": str(out), "chapters": len(chapter_files),
            "notes": sum(1 for note in notes if note.get("matched")),
            "title": title}


def _title(project: Path) -> str:
    report = project / "report.json"
    if report.is_file():
        try:
            source = Path(json.loads(report.read_text(encoding="utf-8")).get("source", "")).stem
            if source:
                return source
        except (json.JSONDecodeError, OSError):
            pass
    return project.name
