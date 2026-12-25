"""Token-saving cross-platform PDF Vision OCR engine.

Works identically on:
- Windows desktops without a GPU (or for difficult pages like formulas/old prints),
  using PyMuPDF (fitz) for text-layer bypass + whitespace cropping + grayscale JPEG.
- Android offline devices (:engine), delegating page rendering, whitespace cropping,
  grayscale compression and 2-in-1 vertical stitching to Java's native PdfRenderer
  + Bitmap/Canvas so zero extra Python imaging wheels (Pillow/OpenCV) are needed.

Token-saving pipeline:
1. Text-layer bypass: pages with clean embedded text cost 0 vision tokens.
2. Blank-page skip: empty / margin-only pages are skipped locally.
3. Margin crop + grayscale + <=1280px JPEG (q=75): cuts vision tiles by ~70%.
4. 2-in-1 vertical stitching ([P1] / [P2]): halves system prompt & HTTP overhead.
5. Minimal JSON output {"p1":"...","p2":"..."} + local cross-page paragraph merge
   + pure-Python EPUB 3 assembly (via web_book.build_epub).
6. Per-page JSONL checkpointing (ocr_pages.jsonl) for zero-waste resume.

Desktop text-layer extraction is delegated lazily to `pdf_text_structure`, which
reconstructs reading order per column, unwraps logical paragraphs, maps TOC /
typographic headings to `# `/`## `, strips running headers/footers/page numbers,
and extracts inline superscript note markers plus bottom footnote zones as
`[^p{pg}_{label}]`. The lazy import keeps Android (no PyMuPDF) importable.

Chapter-end footnotes (contract v2): each chapter's matched footnotes are placed
at the END of THAT chapter inside `<section epub:type="footnotes">` with
bidirectional jump links (`#fn{local}` <-> `#r{local}`). No global
`OEBPS/notes.xhtml` is emitted (`notes=[]` passed to `web_book.WebPage`).
"""
from __future__ import annotations

import html as _html
import json
import os
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from . import connections, llm, pdf_figures, store, usage as usage_mod, web_book

SYSTEM_SINGLE = (
    "你是高精度图书OCR转录助手。只原样转录图片中的正文、标题与脚注，不要翻译、不要解释、不要总结。"
    "格式规则：主标题前加 `# `，小标题前加 `## `；脚注按 `[^编号] 内容` 放在页末；"
    "遇到插图、照片或图表，在其位置单独一行写 `[[图]]`，不要描述；"
    "忽略页眉、页脚与孤立页码。只输出严格JSON：{\"p1\":\"转录文本\"}"
)

SYSTEM_PAIR = (
    "你是高精度图书OCR转录助手。图片上下拼接了两页书页（上方为P1，下方为P2，中间有深色分隔线）。"
    "只原样转录两页中的正文、标题与脚注，不要翻译、不要解释、不要总结。"
    "格式规则：主标题前加 `# `，小标题前加 `## `；脚注按 `[^编号] 内容` 放在各自页末；"
    "遇到插图、照片或图表，在其位置单独一行写 `[[图]]`，不要描述；"
    "忽略页眉、页脚与孤立页码。只输出严格JSON：{\"p1\":\"上方页文本\",\"p2\":\"下方页文本\"}"
)


def parse_page_range(spec: str, total_pages: int) -> list[int]:
    """Parse 1-based page range spec like '1-10, 15, 20-25' into 0-based indices."""
    if total_pages <= 0:
        return []
    raw = str(spec or "").strip()
    if not raw:
        return list(range(total_pages))
    chosen: set[int] = set()
    for part in re.split(r"[,，;；\s]+", raw):
        if not part:
            continue
        if "-" in part:
            a_s, b_s = part.split("-", 1)
            try:
                a = max(1, int(a_s)) if a_s.strip() else 1
                b = min(total_pages, int(b_s)) if b_s.strip() else total_pages
            except ValueError:
                continue
            for p in range(min(a, b), max(a, b) + 1):
                chosen.add(p - 1)
        else:
            try:
                p = int(part)
            except ValueError:
                continue
            if 1 <= p <= total_pages:
                chosen.add(p - 1)
    return sorted(chosen) if chosen else list(range(total_pages))


def _is_clean_text_layer(text: str) -> bool:
    s = (text or "").strip()
    if len(s) < 40:
        return False
    words = re.findall(r"[^\W\d_]+", s, re.UNICODE)
    if len(words) < 6 and len(re.findall(r"[\u4e00-\u9fff]", s)) < 20:
        return False
    bad = sum(1 for w in words if len(w) > 22 or re.search(r"[bcdfghjklmnpqrstvwxz]{6,}", w, re.I))
    return (bad / max(1, len(words))) < 0.22


# ---------- Shared text helpers ----------

_CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9]")
_ASCII_ALNUM_RE = re.compile(r"[A-Za-z0-9]")
_ASCII_PUNCT_END = ".!?;:,"
_TERMINAL_PUNCT = ".!?。！？…"
_CLOSERS = "”’」』\"')]）】"
_LIST_RE = re.compile(r"^\s*(?:[-*•·]|\(?\d{1,3}[.)、]|[①-⑳])\s+")


def _is_cjk_char(ch: str) -> bool:
    return bool(ch) and bool(_CJK_RE.match(ch))


def _join_wrapped(prev: str, nxt: str) -> str:
    """Join two wrapped fragments without losing/adding spaces."""
    if not prev:
        return nxt
    if not nxt:
        return prev
    if prev.endswith("-") and len(prev) >= 2 and prev[-2].isalpha() and nxt[:1].isascii() and nxt[:1].isalpha():
        return prev[:-1] + nxt
    a = prev[-1]
    b = nxt[0]
    if _is_cjk_char(a) or _is_cjk_char(b):
        return prev + nxt
    if a.isspace() or b.isspace():
        return prev + nxt
    if _ASCII_WORD_RE.match(a) and _ASCII_WORD_RE.match(b):
        return prev + " " + nxt
    if a in _ASCII_PUNCT_END and _ASCII_ALNUM_RE.match(b):
        return prev + " " + nxt
    return prev + nxt


def _ends_terminal(s: str) -> bool:
    """True if prose ends with sentence-ending punctuation (ignoring trailing [^..] tokens)."""
    t = (s or "").rstrip()
    if not t:
        return False
    # Strip trailing footnote reference tokens like [^1] [^p3_2].
    while True:
        m = re.search(r"\[\^[^\]]+\]\s*$", t)
        if not m:
            break
        t = t[:m.start()].rstrip()
    while t and t[-1] in _CLOSERS:
        t = t[:-1].rstrip()
    return bool(t) and t[-1] in _TERMINAL_PUNCT


# ---------- Platform rendering adapters ----------

def _desktop_page_count(pdf_path: Path) -> int:
    import fitz
    with fitz.open(str(pdf_path)) as doc:
        return len(doc)


def pages_needing_ocr(pdf_path: Path, page_indices: list[int]) -> list[int]:
    """Cheap text-layer scan (no structuring): pages that would still need OCR.

    A page is fine without OCR when its text layer is clean, or when it is
    blank once rendered. Everything else needs OCR.
    """
    import fitz
    need: list[int] = []
    with fitz.open(str(pdf_path)) as doc:
        for idx in page_indices:
            page = doc[idx]
            text = page.get_text("text") or ""
            if _is_clean_text_layer(text):
                continue
            # Judge by the pixels: a page of text drawn as outlines can be a
            # single drawing with no text layer and no image.
            if not text.strip() and _render_page(page) is None:
                continue
            need.append(idx)
    return need


def damaged_pages(pdf_path: Path, page_indices: list[int]) -> list[int]:
    """Pages whose content cannot be read in full (truncated or broken file).

    MuPDF renders these as blank or partial pages without raising, so they used
    to pass for blank ones and their text was lost without a word.
    """
    import fitz
    bad: list[int] = []
    with fitz.open(str(pdf_path)) as doc:
        for idx in page_indices:
            try:
                page = doc[idx]
                ok = (doc.xref_get_key(page.xref, "Type")[1] == "/Page"
                      and all(doc.xref_is_stream(x) for x in page.get_contents()))
            except Exception:
                ok = False
            if not ok:
                bad.append(idx)
    return bad


def _desktop_extract_text(pdf_path: Path, page_indices: list[int],
                          figures_fn: Callable[[Any, int], list[tuple[Any, str]]] | None = None,
                          ) -> dict[int, str]:
    """Delegate structured text-layer extraction to pdf_text_structure (lazy import)."""
    from . import pdf_text_structure
    return pdf_text_structure.extract_structured_pages(
        pdf_path, page_indices, _is_clean_text_layer, figures_fn)


def _crop_and_compress_pixmap(pix: Any, max_side: int = 1280) -> bytes | None:
    """Trim white margins on a grayscale fitz.Pixmap and encode JPEG (q=75)."""
    import fitz
    w, h = pix.width, pix.height
    samples = pix.samples  # 1 byte per pixel (GRAY)
    n = pix.n
    step = 3
    min_x, min_y, max_x, max_y = w, h, -1, -1
    non_white = 0
    for y in range(0, h, step):
        row_off = y * w * n
        for x in range(0, w, step):
            if samples[row_off + x * n] < 238:
                non_white += 1
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    if non_white < 25 or max_x <= min_x or max_y <= min_y:
        return None  # blank or margin-only page

    pad = 16
    x0 = max(0, min_x - pad)
    y0 = max(0, min_y - pad)
    x1 = min(w, max_x + pad)
    y1 = min(h, max_y + pad)
    cw, ch = x1 - x0, y1 - y0
    cropped = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, cw, ch))
    cropped.copy(pix, fitz.IRect(x0, y0, x1, y1))

    scale = min(1.0, float(max_side) / max(1, cw, ch))
    if scale < 0.95:
        nw, nh = max(1, int(cw * scale)), max(1, int(ch * scale))
        doc_tmp = fitz.open()
        page_tmp = doc_tmp.new_page(width=nw, height=nh)
        page_tmp.insert_image(fitz.Rect(0, 0, nw, nh), pixmap=cropped)
        final_pix = page_tmp.get_pixmap(colorspace=fitz.csGRAY, alpha=False)
        doc_tmp.close()
        return final_pix.tobytes("jpeg", jpg_quality=75)
    return cropped.tobytes("jpeg", jpg_quality=75)


_RENDER_TLS = threading.local()


def _thread_doc(pdf_path: Path) -> Any:
    """One open document per worker thread: reopening the PDF for every page
    re-parsed its xref each time, and MuPDF documents are not thread-safe."""
    import fitz
    key = str(pdf_path)
    cache = getattr(_RENDER_TLS, "docs", None)
    if cache is None:
        cache = _RENDER_TLS.docs = {}
    doc = cache.get(key)
    if doc is None:
        doc = cache[key] = fitz.open(key)
    return doc


def _close_thread_docs() -> None:
    for doc in (getattr(_RENDER_TLS, "docs", None) or {}).values():
        try:
            doc.close()
        except Exception:
            pass
    _RENDER_TLS.docs = {}


def _desktop_render_page(pdf_path: Path, page_idx: int, max_side: int = 1280) -> bytes | None:
    return _render_page(_thread_doc(pdf_path)[page_idx], max_side)


def _render_page(page: Any, max_side: int = 1280) -> bytes | None:
    """JPEG of the page without its margins, or None when the page is blank."""
    import fitz
    rect = page.rect
    zoom = min(2.2, max(1.2, float(max_side) / max(1.0, rect.width, rect.height)))
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY, alpha=False)
    return _crop_and_compress_pixmap(pix, max_side=max_side)


def _desktop_stitch_two(img1: bytes, img2: bytes) -> bytes:
    """Vertically stitch two cropped grayscale JPEGs with a dark divider."""
    import fitz
    p1 = fitz.Pixmap(img1)
    p2 = fitz.Pixmap(img2)
    bar_h = 18
    w = max(p1.width, p2.width)
    h = p1.height + bar_h + p2.height
    doc = fitz.open()
    pg = doc.new_page(width=w, height=h)
    pg.insert_image(fitz.Rect(0, 0, p1.width, p1.height), stream=img1)
    pg.draw_rect(fitz.Rect(0, p1.height, w, p1.height + bar_h), color=(0.25, 0.25, 0.25), fill=(0.25, 0.25, 0.25))
    pg.insert_image(fitz.Rect(0, p1.height + bar_h, p2.width, p1.height + bar_h + p2.height), stream=img2)
    scale = min(1.0, 2200.0 / max(1, w, h))
    out_pix = pg.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
    doc.close()
    return out_pix.tobytes("jpeg", jpg_quality=75)


def _android_page_count(pdf_path: Path) -> int:
    import android_server  # type: ignore[import-not-found]
    return int(android_server.pdf_page_count(str(pdf_path)))


def _android_render_page(pdf_path: Path, page_idx: int, max_side: int = 1280) -> bytes | None:
    import android_server  # type: ignore[import-not-found]
    data = android_server.render_pdf_page(str(pdf_path), int(page_idx), int(max_side))
    return bytes(data) if data else None


def _android_stitch_two(img1: bytes, img2: bytes) -> bytes:
    import android_server  # type: ignore[import-not-found]
    return bytes(android_server.stitch_pdf_pages(img1, img2))


def page_count(pdf_path: Path) -> int:
    if os.environ.get("ET_MOBILE") == "1":
        return _android_page_count(pdf_path)
    return _desktop_page_count(pdf_path)


def estimate_pdf(pdf_path: str | Path, page_range: str = "",
                 prefer_text_layer: bool = True, two_up: bool = True) -> dict[str, Any]:
    src = Path(pdf_path).expanduser()
    if not src.is_file() or src.suffix.lower() != ".pdf":
        raise ValueError(f"找不到有效的 PDF 文件：{src}")
    total = page_count(src)
    indices = parse_page_range(page_range, total)
    text_pages = 0
    if prefer_text_layer and os.environ.get("ET_MOBILE") != "1":
        text_pages = len(_desktop_extract_text(src, indices))
    vision_pages = max(0, len(indices) - text_pages)
    requests = ((vision_pages + 1) // 2) if two_up else vision_pages
    est_in = vision_pages * 360 + requests * 95
    est_out = vision_pages * 480
    est_cost = round(llm.cost_of(est_in, est_out), 4)
    return {
        "total_pages": total,
        "selected_pages": len(indices),
        "text_layer_pages": text_pages,
        "vision_pages": vision_pages,
        "batch_requests": requests,
        "est_tokens_in": est_in,
        "est_tokens_out": est_out,
        "est_tokens_total": est_in + est_out,
        "est_cost_usd": est_cost,
    }


# ---------- Checkpoint & EPUB builder ----------

def _load_checkpoint(wal_path: Path) -> dict[int, str]:
    out: dict[int, str] = {}
    if not wal_path.is_file():
        return out
    for line in wal_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            out[int(rec["page"])] = str(rec.get("text") or "")
        except Exception:
            continue
    return out


def _append_checkpoint(wal_path: Path, page_idx: int, text: str) -> None:
    wal_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"page": int(page_idx), "text": text}, ensure_ascii=False, separators=(",", ":")) + "\n"
    with wal_path.open("a", encoding="utf-8") as f:
        f.write(line)
        f.flush()


_FN_LINE_RE = re.compile(r"^\[\^([^\]]+)\]\s*(.*)$")
_REF_TOKEN_RE = re.compile(r"\[\^([^\]]+)\]")


def _norm_note_label(label: str) -> str:
    s = (label or "").strip()
    s = re.sub(r"^p\d+_", "", s)
    s = s.strip("[]()（）").strip()
    s = s.strip(".:：")
    return s


def _merge_para_text(prev_txt: str, s: str) -> str:
    """Seamlessly merge a new prose line into an open paragraph."""
    if not prev_txt:
        return s
    if not s:
        return prev_txt
    if prev_txt.endswith("-") and len(prev_txt) >= 2 and prev_txt[-2].isalpha() \
            and s[:1].isascii() and s[:1].isalpha():
        return prev_txt[:-1] + s
    a = prev_txt[-1]
    b = s[0]
    if _is_cjk_char(a) or _is_cjk_char(b):
        return prev_txt + s
    if a.isspace() or b.isspace():
        return prev_txt + s
    if _ASCII_WORD_RE.match(a) and _ASCII_WORD_RE.match(b):
        return prev_txt + " " + s
    if a in _ASCII_PUNCT_END and _ASCII_ALNUM_RE.match(b):
        return prev_txt + " " + s
    return prev_txt + s


def _pages_to_epub(pages_text: list[tuple[int, str]], title: str, out_epub: Path,
                   figures_dir: Path | None = None) -> dict[str, Any]:
    """Merge cross-page paragraphs, split chapters, bind footnotes per chapter, build EPUB 3."""
    # ---- Pass 1: parse pages into a flat block stream with page provenance ----
    blocks: list[dict[str, Any]] = []
    cur_para: dict[str, Any] | None = None
    prev_page: int | None = None
    images: dict[str, bytes] = {}
    held: list[dict[str, Any]] = []  # figures met inside an unfinished paragraph

    def _flush_para() -> None:
        nonlocal cur_para
        if cur_para is not None and cur_para.get("text", "").strip():
            blocks.append(cur_para)
        cur_para = None
        blocks.extend(held)
        held.clear()

    for pg, raw in pages_text:
        page_break = prev_page is not None and pg != prev_page
        prev_page = pg
        # Strip any accidental NUL sentinel (never expected, but defensive).
        raw = (raw or "").replace("\x00", "")
        in_page_para_break = False
        fn_cont: dict[str, Any] | None = None
        first_body_line = True
        after_figure = False
        for line in raw.splitlines():
            s = line.strip()
            m_fig = pdf_figures.FIGURE_LINE_RE.match(s)
            if m_fig:
                src_img = (figures_dir / m_fig.group(1)) if figures_dir else None
                if src_img is not None and src_img.is_file():
                    fig = {"kind": "figure", "name": f"images/{src_img.name}", "text": "", "pg": pg}
                    images[fig["name"]] = src_img.read_bytes()
                    if cur_para is not None and not _ends_terminal(cur_para.get("text", "")):
                        held.append(fig)
                    else:
                        _flush_para()
                        blocks.append(fig)
                fn_cont = None
                after_figure = True
                continue
            if not s and after_figure:
                continue  # the blank line belongs to the figure, not the paragraph
            after_figure = False
            if not s:
                # Blank line flushes the current prose paragraph / footnote continuation.
                _flush_para()
                fn_cont = None
                in_page_para_break = True
                continue
            m_fn = _FN_LINE_RE.match(s)
            if m_fn:
                _flush_para()
                fn_cont = {
                    "kind": "footnote_def",
                    "label": m_fn.group(1).strip(),
                    "text": m_fn.group(2).strip(),
                    "pg": pg,
                }
                blocks.append(fn_cont)
                in_page_para_break = False
                first_body_line = False
                continue
            if s.startswith("# "):
                _flush_para()
                fn_cont = None
                blocks.append({"kind": "heading", "level": 1, "text": s[2:].strip(), "pg": pg})
                in_page_para_break = False
                first_body_line = False
                continue
            if s.startswith("## "):
                _flush_para()
                fn_cont = None
                blocks.append({"kind": "heading", "level": 2, "text": s[3:].strip(), "pg": pg})
                in_page_para_break = False
                first_body_line = False
                continue
            if _LIST_RE.match(s):
                _flush_para()
                fn_cont = None
                blocks.append({"kind": "list", "text": s, "pg": pg})
                in_page_para_break = False
                first_body_line = False
                continue
            # Footnote continuation on the same page.
            if fn_cont is not None:
                fn_cont["text"] = (fn_cont["text"] + " " + s).strip()
                continue
            # Body prose line.
            is_first_body_of_page = first_body_line and page_break
            first_body_line = False
            if is_first_body_of_page and not in_page_para_break and cur_para is not None \
                    and cur_para.get("kind") == "para":
                prev_txt = cur_para.get("text", "")
                # Merge across page boundary when the previous paragraph is unfinished,
                # hyphenated, or the new line begins with a lowercase ASCII letter.
                if (not _ends_terminal(prev_txt)) or prev_txt.endswith("-") \
                        or (s[:1].isascii() and s[:1].islower()):
                    cur_para["text"] = _merge_para_text(prev_txt, s)
                    continue
            if cur_para is not None and not _ends_terminal(cur_para.get("text", "")):
                cur_para["text"] = _merge_para_text(cur_para["text"], s)
            else:
                _flush_para()
                cur_para = {"kind": "para", "text": s, "pg": pg}
            in_page_para_break = False
        # End of page: keep cur_para open for cross-page merge.
        fn_cont = None
        if raw.splitlines() and raw.splitlines()[-1].strip() == "":
            _flush_para()
    _flush_para()

    # ---- Pass 2: split into chapters by H1, merging cover/front-matter headings ----
    chapters: list[dict[str, Any]] = []
    cur_ch: dict[str, Any] | None = None

    def _chapter_has_prose(ch: dict[str, Any]) -> bool:
        return any(b["kind"] in ("para", "list", "figure") for b in ch["blocks"])

    for b in blocks:
        if b["kind"] == "heading" and b.get("level") == 1:
            if cur_ch is None:
                cur_ch = {"title": (b["text"] or title or "正文")[:80] or "正文", "blocks": [b]}
                chapters.append(cur_ch)
                continue
            # Merge consecutive H1s with no intervening prose into the same chapter.
            if not _chapter_has_prose(cur_ch):
                cur_ch["blocks"].append(b)
                if cur_ch["title"] == (title or "正文") and b["text"]:
                    cur_ch["title"] = b["text"][:80]
                continue
            cur_ch = {"title": (b["text"] or title or "正文")[:80] or "正文", "blocks": [b]}
            chapters.append(cur_ch)
        else:
            if cur_ch is None:
                cur_ch = {"title": title or "正文", "blocks": []}
                chapters.append(cur_ch)
            cur_ch["blocks"].append(b)
    if not chapters:
        chapters = [{"title": title or "正文",
                     "blocks": [{"kind": "para", "text": "（未识别出有效文字）", "pg": 0}]}]

    # ---- Pass 3: collect footnote defs ----
    note_defs: list[dict[str, Any]] = []
    for ci, ch in enumerate(chapters):
        for b in ch["blocks"]:
            if b["kind"] == "footnote_def":
                note_defs.append({
                    "pg": b["pg"],
                    "label": b["label"],
                    "norm": _norm_note_label(b["label"]),
                    "text": b["text"],
                    "ch_idx": ci,
                })

    used_notes: set[int] = set()

    def _find_note(ref_label: str, ref_pg: int, ch_idx: int) -> int | None:
        norm = _norm_note_label(ref_label)
        # (a) exact same-page + same normalized label
        for ni, nd in enumerate(note_defs):
            if ni in used_notes:
                continue
            if nd["pg"] == ref_pg and nd["norm"] == norm:
                return ni
        # (b) normalized label match in unused global defs
        for ni, nd in enumerate(note_defs):
            if ni in used_notes:
                continue
            if nd["norm"] == norm:
                return ni
        # (c) nearest-page fallback (prefer same chapter)
        best: tuple[int, int] | None = None
        best_ni: int | None = None
        for ni, nd in enumerate(note_defs):
            if ni in used_notes:
                continue
            dist = abs(nd["pg"] - ref_pg)
            ch_penalty = 0 if nd["ch_idx"] == ch_idx else 1
            key = (ch_penalty, dist)
            if best is None or key < best:
                best = key
                best_ni = ni
        return best_ni

    # ---- Pass 4: build WebPages with per-chapter notes and noteref links ----
    web_pages: list[web_book.WebPage] = []
    total_paras = 0
    total_notes = 0

    for ci, ch in enumerate(chapters):
        # chapter_notes: list of (local, disp, note_txt)
        chapter_notes: list[tuple[int, str, str]] = []
        note_local: dict[int, int] = {}
        cited_local: set[int] = set()
        html_blocks: list[str] = []

        def _ensure_local(ni: int, disp_hint: str = "") -> int:
            if ni in note_local:
                return note_local[ni]
            local = len(chapter_notes) + 1
            note_local[ni] = local
            disp = disp_hint or note_defs[ni]["norm"] or str(local)
            chapter_notes.append((local, disp, note_defs[ni]["text"]))
            used_notes.add(ni)
            return local

        def _render_text_with_refs(text: str, ref_pg: int) -> str:
            out_parts: list[str] = []
            pos = 0
            for m in _REF_TOKEN_RE.finditer(text):
                plain = text[pos:m.start()]
                if plain:
                    out_parts.append(_html.escape(plain))
                ref_label = m.group(1)
                ni = _find_note(ref_label, ref_pg, ci)
                if ni is None:
                    out_parts.append(_html.escape(m.group(0)))
                else:
                    display = _norm_note_label(ref_label) or ""
                    local = _ensure_local(ni, display)
                    disp = display or str(local)
                    disp_esc = _html.escape(disp)
                    if local in cited_local:
                        out_parts.append(
                            f'<a epub:type="noteref" href="#fn{local}"><sup>[{disp_esc}]</sup></a>'
                        )
                    else:
                        cited_local.add(local)
                        out_parts.append(
                            f'<a epub:type="noteref" id="r{local}" href="#fn{local}"><sup>[{disp_esc}]</sup></a>'
                        )
                pos = m.end()
            tail = text[pos:]
            if tail:
                out_parts.append(_html.escape(tail))
            return "".join(out_parts)

        for b in ch["blocks"]:
            if b["kind"] == "footnote_def":
                continue
            if b["kind"] == "figure":
                html_blocks.append(f'<figure><img src="{b["name"]}" alt="" style="max-width:100%"/></figure>')
                continue
            if b["kind"] == "heading":
                lvl = 1 if b.get("level", 1) == 1 else 2
                txt = _render_text_with_refs(b["text"], b.get("pg", 0))
                html_blocks.append(f"<h{lvl}>{txt}</h{lvl}>")
                total_paras += 1
            elif b["kind"] == "list":
                txt = _render_text_with_refs(b["text"], b.get("pg", 0))
                html_blocks.append(f"<p>{txt}</p>")
                total_paras += 1
            else:
                txt = _render_text_with_refs(b["text"], b.get("pg", 0))
                html_blocks.append(f"<p>{txt}</p>")
                total_paras += 1

        # Attach orphan notes belonging to this chapter (defs never cited).
        for ni, nd in enumerate(note_defs):
            if nd["ch_idx"] == ci and ni not in used_notes:
                _ensure_local(ni)

        # Append chapter-end footnotes section with bidirectional jump links.
        if chapter_notes:
            html_blocks.append('<section epub:type="footnotes">')
            html_blocks.append('<hr/>')
            html_blocks.append('<h2>注释</h2>')
            for local, disp, note_txt in chapter_notes:
                esc_note = _html.escape(note_txt)
                html_blocks.append(
                    f'<aside epub:type="footnote" id="fn{local}">'
                    f'<p><a epub:type="backlink" href="#r{local}">[{_html.escape(disp)}] ↩</a> {esc_note}</p>'
                    f'</aside>'
                )
            html_blocks.append('</section>')

        if not html_blocks:
            html_blocks.append("<p></p>")

        wp = web_book.WebPage(
            url=f"ocr://chapter-{ci + 1}",
            title=ch["title"],
            blocks=html_blocks,
            notes=[],
            include=True,
        )
        web_pages.append(wp)
        total_notes += len(chapter_notes)

    # Attach any remaining orphan notes to the last chapter so none are lost.
    remaining = [ni for ni in range(len(note_defs)) if ni not in used_notes]
    if remaining and web_pages:
        last = web_pages[-1]
        extra_blocks: list[str] = []
        # Reuse the last chapter's local numbering by starting after its existing notes.
        # Count existing footnote asides in the last page's blocks.
        existing = sum(1 for blk in last.blocks if 'epub:type="footnote"' in blk)
        next_local = existing + 1
        for ni in remaining:
            disp = note_defs[ni]["norm"] or str(next_local)
            esc_note = _html.escape(note_defs[ni]["text"])
            extra_blocks.append(
                f'<aside epub:type="footnote" id="fn{next_local}">'
                f'<p><a epub:type="backlink" href="#r{next_local}">[{_html.escape(disp)}] ↩</a> {esc_note}</p>'
                f'</aside>'
            )
            next_local += 1
            total_notes += 1
            used_notes.add(ni)
        # Insert into the existing footnotes section if present, else append a new one.
        if any('epub:type="footnotes"' in blk for blk in last.blocks):
            # Find closing </section> of the footnotes section and insert before it.
            for i in range(len(last.blocks) - 1, -1, -1):
                if last.blocks[i] == '</section>':
                    last.blocks[i:i] = extra_blocks
                    break
        else:
            last.blocks.append('<section epub:type="footnotes">')
            last.blocks.append('<hr/>')
            last.blocks.append('<h2>注释</h2>')
            last.blocks.extend(extra_blocks)
            last.blocks.append('</section>')

    built = web_book.build_epub(web_pages, title=title or "OCR Book", out_path=out_epub,
                                local_images=images)
    return {
        "epub_path": str(built),
        "chapters": len(chapters),
        "paragraphs": total_paras,
        "notes": total_notes,
        "figures": len(images),
    }


DEFAULT_VISION_CONCURRENCY = 6
MAX_VISION_CONCURRENCY = 12
VISION_PAGE_TIMEOUT = float(os.environ.get("ET_PDF_VISION_TIMEOUT", "90"))
VISION_MAX_ATTEMPTS = int(os.environ.get("ET_PDF_VISION_ATTEMPTS", "2"))


def run_vision_ocr(
    pdf_path: str | Path,
    job_dir: Path,
    out_epub: Path,
    *,
    title: str = "",
    page_range: str = "",
    max_side: int = 1280,
    prefer_text_layer: bool = True,
    two_up: bool = True,
    concurrency: int = 0,
    text_only: bool = False,
    progress: Callable[[str, int, int, str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    src = Path(pdf_path).expanduser()
    is_mobile = os.environ.get("ET_MOBILE") == "1"
    total_pages = page_count(src)
    indices = parse_page_range(page_range, total_pages)
    if not indices:
        raise ValueError("没有可识别的页面")

    wal_path = job_dir / "ocr_pages.jsonl"
    cached = _load_checkpoint(wal_path)
    results: dict[int, str] = {i: cached[i] for i in indices if i in cached}

    def _check_cancel() -> None:
        if cancel and cancel():
            raise RuntimeError("CANCELLED")

    figures_dir = job_dir / "figures"
    # Figures the model reported but nothing could be cut out for, by page.
    missed_figures: dict[int, int] = {}
    decoration: set[int] = set()
    damaged: list[int] = []
    if not is_mobile:
        damaged = damaged_pages(src, indices)
        try:
            import fitz
            with fitz.open(str(src)) as doc:
                decoration = pdf_figures.repeated_xrefs(doc)
        except Exception:
            decoration = set()

    # 1. Text-layer bypass (0 token) on desktop
    _check_cancel()
    remaining = [i for i in indices if i not in results]
    if prefer_text_layer and not is_mobile and remaining:
        def _text_page_figures(page: Any, idx: int) -> list[tuple[Any, str]]:
            _check_cancel()
            return [(box, pdf_figures.figure_line(name)) for box, name in
                    pdf_figures.save_figures(page, idx, figures_dir, decoration)]

        extracted = _desktop_extract_text(src, remaining, _text_page_figures)
        _check_cancel()
        for idx, txt in extracted.items():
            results[idx] = txt
            _append_checkpoint(wal_path, idx, txt)
        remaining = [i for i in remaining if i not in results]
    _check_cancel()

    if progress:
        progress("预处理与文字层分流", len(results), len(indices),
                 f"已跳过 {len(results)} 页（缓存/文字层），待识图 {len(remaining)} 页")

    if text_only:
        # Born-digital book routed here from local OCR: pages without a clean
        # text layer were verified blank, so no model call is needed.
        for idx in remaining:
            results[idx] = ""
            _append_checkpoint(wal_path, idx, "")
        remaining = []

    # 2+3. Plan 2-in-1 pairs or singles. Rendering now happens lazily inside
    # each worker, so the first requests go out immediately and rendering
    # overlaps network time (it used to render every page before the first call).
    tasks: list[tuple[list[int]]] = []
    i = 0
    while i < len(remaining):
        if two_up and i + 1 < len(remaining):
            tasks.append(([remaining[i], remaining[i + 1]],))
            i += 2
        else:
            tasks.append(([remaining[i]],))
            i += 1

    def _render(idx: int) -> bytes | None:
        return _android_render_page(src, idx, max_side) if is_mobile else _desktop_render_page(src, idx, max_side)

    def _build_request(idxs: list[int]) -> tuple[list[int], bytes, str, str] | None:
        imgs = []
        for idx in idxs:
            img = _render(idx)
            if not img:
                with lock:
                    results[idx] = ""
                    _append_checkpoint(wal_path, idx, "")
            else:
                imgs.append((idx, img))
        if len(imgs) == 2:
            (idx1, b1), (idx2, b2) = imgs
            stitched = _android_stitch_two(b1, b2) if is_mobile else _desktop_stitch_two(b1, b2)
            return ([idx1, idx2], stitched, SYSTEM_PAIR,
                    f"请转录上方 P1(第{idx1+1}页) 与下方 P2(第{idx2+1}页) 的全部文字。")
        if len(imgs) == 1:
            idx1, b1 = imgs[0]
            return ([idx1], b1, SYSTEM_SINGLE, f"请转录第{idx1+1}页的全部文字。")
        return None

    # 4. Concurrent vision calls
    # Bound the per-page wait: the translation defaults (120 s x many retries)
    # let one bad page stall the run for many minutes.
    adapter: Any = None
    if tasks:
        conn = connections.effective()
        conn = {**conn, "timeout": min(float(conn.get("timeout") or 120), VISION_PAGE_TIMEOUT)}
        try:
            adapter = llm.get_adapter(conn=conn)
        except TypeError:
            adapter = llm.get_adapter()
        if hasattr(adapter, "max_attempts"):
            adapter.max_attempts = VISION_MAX_ATTEMPTS
        if cancel:
            adapter.cancel = cancel
    lock = threading.Lock()
    done_pages = len(results)
    tokens_in = 0
    tokens_out = 0
    failed: dict[int, str] = {}
    requests_made = [0]

    def do_task(item: tuple[list[int]]) -> None:
        nonlocal done_pages
        _check_cancel()
        idxs = item[0]
        try:
            req = _build_request(idxs)
            if req is None:
                with lock:
                    done_pages += len(idxs)
                return
            _do_task(req)
        except llm.LLMCancelled:
            raise
        except RuntimeError as exc:
            if str(exc) == "CANCELLED":
                raise
            _page_failed(idxs, exc)
        except Exception as exc:
            _page_failed(idxs, exc)

    def _page_failed(idxs: list[int], exc: Exception) -> None:
        # One bad page must not sink the whole book: record it, leave it out
        # of the checkpoint (a re-run retries exactly these pages) and go on.
        nonlocal done_pages
        with lock:
            for idx_p in idxs:
                failed[idx_p] = str(exc)[:200]
            done_pages += len(idxs)
            if progress:
                progress("视觉模型识图", min(done_pages, len(indices)), len(indices),
                         f"第 {', '.join(str(x+1) for x in idxs)} 页识别失败，已跳过：{str(exc)[:80]}")

    def _do_task(item: tuple[list[int], bytes, str, str]) -> None:
        nonlocal done_pages, tokens_in, tokens_out
        idxs, img_bytes, sys_p, user_p = item
        res = adapter.complete_vision(sys_p, user_p, img_bytes, "image/jpeg", "pdf_ocr")
        payload = res.payload if isinstance(res.payload, dict) else {}
        requests_made[0] += 1
        if len(idxs) == 2:
            t1 = str(payload.get("p1") or payload.get("original_text") or "").strip()
            t2 = str(payload.get("p2") or "").strip()
            texts = [t1, t2]
        else:
            t1 = str(payload.get("p1") or payload.get("original_text") or payload.get("translation") or "").strip()
            texts = [t1]
        # Blank pages never get this far, so "no text" is a lost page unless the
        # page is a picture. Ask once more for that page alone, then report it.
        ready: list[tuple[int, str]] = []
        empty: list[int] = []
        for idx_p, txt_p in zip(idxs, texts):
            txt_p = _with_figures(idx_p, txt_p)
            if txt_p:
                ready.append((idx_p, txt_p))
            else:
                empty.append(idx_p)
        with lock:
            tokens_in += int(getattr(res, "tokens_in", 0) or 0)
            tokens_out += int(getattr(res, "tokens_out", 0) or 0)
            for idx_p, txt_p in ready:
                results[idx_p] = txt_p
                _append_checkpoint(wal_path, idx_p, txt_p)
            done_pages += len(ready)
            usage_mod.record(int(getattr(res, "tokens_in", 0) or 0),
                             int(getattr(res, "tokens_out", 0) or 0),
                             model=str(getattr(res, "model", "") or ""),
                             purpose="pdf_ocr", book_id="")
            if progress and ready:
                progress("视觉模型识图", min(done_pages, len(indices)), len(indices),
                         f"完成第 {', '.join(str(x+1) for x, _t in ready)} 页")
        for idx_p in empty:
            if len(idxs) == 1:
                raise ValueError("模型没有返回这一页的文字")
            do_task(([idx_p],))

    def _with_figures(idx: int, txt: str) -> str:
        """Cut the page's figures out and put them where they belong."""
        figs: list[tuple[Any, str]] = []
        height = 1.0
        if not is_mobile:
            try:
                page = _thread_doc(src)[idx]
                height = float(page.rect.height or 1.0)
                figs = pdf_figures.save_figures(page, idx, figures_dir, decoration)
            except Exception:
                figs = []  # a figure problem must not cost the page its text
        placed, missed = pdf_figures.place_in_text(txt, figs, height)
        if missed:
            with lock:
                missed_figures[idx] = missed
        return placed

    if tasks:
        workers = max(1, min(MAX_VISION_CONCURRENCY, int(concurrency or DEFAULT_VISION_CONCURRENCY)))
        pool = ThreadPoolExecutor(max_workers=workers)
        futs: list[Any] = []
        stop_event = threading.Event()

        def _abort_pool() -> None:
            abort = getattr(adapter, "abort", None)
            if callable(abort):
                try:
                    abort()
                except Exception:
                    pass
            for f in futs:
                try:
                    f.cancel()
                except Exception:
                    pass
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                pool.shutdown(wait=False)

        if cancel is not None:
            def _watcher() -> None:
                while not stop_event.wait(0.1):
                    if cancel():
                        _abort_pool()
                        return

            threading.Thread(target=_watcher, name="pdf-ocr-cancel-watch", daemon=True).start()

        try:
            futs.extend(pool.submit(do_task, t) for t in tasks)
            for fut in as_completed(futs):
                if cancel and cancel():
                    _abort_pool()
                    raise RuntimeError("CANCELLED")
                try:
                    fut.result()
                except llm.LLMCancelled as exc:
                    _abort_pool()
                    raise RuntimeError("CANCELLED") from exc
                except RuntimeError as exc:
                    if str(exc) == "CANCELLED":
                        _abort_pool()
                    raise
        except BaseException:
            _abort_pool()
            raise
        finally:
            stop_event.set()
            if cancel and cancel():
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    pool.shutdown(wait=False)
            else:
                pool.shutdown(wait=True)

    if tasks and failed and len(failed) >= len(remaining):
        sample = next(iter(failed.values()))
        raise RuntimeError(f"所有待识别页面都失败了，请检查视觉模型配置：{sample}")

    # 5. Build EPUB 3 locally (0 token)
    _check_cancel()
    if progress:
        progress("生成 EPUB 3", len(indices), len(indices), "正在合并跨页段落并构建 EPUB…")
    ordered = [(idx, results.get(idx, "")) for idx in indices]
    epub_info = _pages_to_epub(ordered, title or src.stem, out_epub, figures_dir)
    return {
        **epub_info,
        "pages_total": len(indices),
        "vision_requests": requests_made[0],
        "failed_pages": sorted(i + 1 for i in failed),
        "failed_errors": {str(i + 1): e for i, e in sorted(failed.items())[:20]},
        # Broken in the file itself: running the job again cannot help.
        "damaged_pages": [i + 1 for i in damaged],
        "missed_figure_pages": sorted(i + 1 for i in missed_figures),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": round(llm.cost_of(tokens_in, tokens_out), 6),
    }
