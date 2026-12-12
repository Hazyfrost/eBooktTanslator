#!/usr/bin/env python3
"""Blind verification suite for structured PDF text-layer -> EPUB3 reconstruction.

Tests only via public APIs:
  - app.pdf_vision_ocr.run_vision_ocr / estimate_pdf
  - app.epub_io.parse_epub
  - EPUB ZIP / XHTML inspection

Uses PyMuPDF (fitz) synthetic PDFs, ET_LLM_MOCK=1, tempfile.TemporaryDirectory.
"""
from __future__ import annotations

import os
import sys
import re
import zipfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["ET_LLM_MOCK"] = "1"

import fitz  # PyMuPDF

from app import pdf_vision_ocr as pvo
from app import epub_io


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _new_doc() -> "fitz.Document":
    return fitz.open()


def _add_page(doc: "fitz.Document", w: float = 612, h: float = 792) -> "fitz.Page":
    return doc.new_page(width=w, height=h)


def _insert(page: "fitz.Page", x: float, y: float, text: str,
            size: float = 11, font: str = "helv") -> None:
    page.insert_text((x, y), text, fontsize=size, fontname=font)


def _insert_cjk(page: "fitz.Page", x: float, y: float, text: str,
                size: float = 11) -> None:
    # Try a CJK-capable font; fall back to default if unavailable.
    for fname in ("china-s", "japan", "cjk"):
        try:
            page.insert_text((x, y), text, fontsize=size, fontname=fname)
            return
        except Exception:
            continue
    # Last resort: default font (may render boxes but text layer still present)
    page.insert_text((x, y), text, fontsize=size, fontname="helv")


def _save(doc: "fitz.Document", path: Path) -> None:
    doc.save(str(path))
    doc.close()


def _read_epub_text(epub_path: str | Path) -> str:
    """Concatenate all XHTML text from an EPUB (crude but sufficient)."""
    chunks: list[str] = []
    with zipfile.ZipFile(str(epub_path)) as zf:
        for name in zf.namelist():
            if name.lower().endswith((".xhtml", ".html", ".htm")):
                raw = zf.read(name).decode("utf-8", errors="replace")
                # strip tags
                txt = re.sub(r"<[^>]+>", " ", raw)
                txt = re.sub(r"\s+", " ", txt)
                chunks.append(txt)
    return " ".join(chunks)


def _read_epub_file(epub_path: str | Path, suffix: str) -> str | None:
    with zipfile.ZipFile(str(epub_path)) as zf:
        for name in zf.namelist():
            if name.endswith(suffix):
                return zf.read(name).decode("utf-8", errors="replace")
    return None


def _epub_xhtml_files(epub_path: str | Path) -> dict[str, str]:
    out: dict[str, str] = {}
    with zipfile.ZipFile(str(epub_path)) as zf:
        for name in zf.namelist():
            if name.lower().endswith((".xhtml", ".html", ".htm")):
                out[name] = zf.read(name).decode("utf-8", errors="replace")
    return out


def _strip_tags(html: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", txt).strip()


def _run(pdf_path: Path, out_epub: Path, **kw):
    """Invoke run_vision_ocr with a unique per-scenario job_dir.

    The public signature is:
        run_vision_ocr(pdf_path, job_dir: Path, out_epub: Path, *, ...)
    We derive a unique job_dir from out_epub so that ocr_pages.jsonl never
    collides across scenarios, and create it before the call.
    """
    job_dir = out_epub.parent / (out_epub.stem + "_job")
    job_dir.mkdir(parents=True, exist_ok=True)
    return pvo.run_vision_ocr(
        pdf_path,
        job_dir,
        out_epub,
        title=kw.pop("title", "Test Book"),
        **kw,
    )


def _pass(msg: str) -> None:
    print(f"[PASS] {msg}")


def _parse_epub(epub_path: Path):
    """Return (Manuscript, report_dict) from epub_io.parse_epub.

    parse_epub returns a (Manuscript, report) tuple; be defensive about shape
    so a schema change does not silently break the suite.
    """
    parsed = epub_io.parse_epub(epub_path)
    assert parsed is not None, "parse_epub returned None"
    if isinstance(parsed, tuple):
        ms = parsed[0]
        report = parsed[1] if len(parsed) > 1 and isinstance(parsed[1], dict) else {}
    else:
        ms = parsed
        report = {}
    assert ms is not None, "parse_epub returned no Manuscript"
    return ms, report


def _all_units(ms) -> list:
    """Manuscript stores units per-document; use all_units() when available."""
    fn = getattr(ms, "all_units", None)
    if callable(fn):
        return list(fn())
    # Fallback: flatten documents[].units.
    out = []
    for d in getattr(ms, "documents", []) or []:
        out.extend(getattr(d, "units", []) or [])
    return out


# ---------------------------------------------------------------------------
# Scenario 1: intra-page unwrap + cross-page continuation
# ---------------------------------------------------------------------------

def scenario_1_unwrap_and_cross_page(tmp: Path) -> None:
    pdf_path = tmp / "s1.pdf"
    out_epub = tmp / "s1.epub"

    doc = _new_doc()
    header = "Book Title — Running Header"

    # --- Page 1 ---
    p1 = _add_page(doc)
    _insert(p1, 50, 40, header, size=9)
    _insert(p1, 300, 770, "1", size=9)
    # Paragraph 1 wrapped across 4 narrow lines, ending hyphenated.
    _insert(p1, 50, 120, "The rise of modern political", size=11)
    _insert(p1, 50, 136, "thought was shaped by the", size=11)
    _insert(p1, 50, 152, "long history of inter-", size=11)
    _insert(p1, 50, 168, "nationalism and the study", size=11)

    # --- Page 2 ---
    p2 = _add_page(doc)
    _insert(p2, 50, 40, header, size=9)
    _insert(p2, 300, 770, "2", size=9)
    # Continuation of paragraph 1.
    _insert(p2, 50, 120, "of historical processes.", size=11)
    # Paragraph 2: Chinese wrapped across 3 physical lines, first-line indent.
    _insert_cjk(p2, 70, 170, "这是第一段被PDF硬换行", size=11)
    _insert_cjk(p2, 50, 186, "拆分的中文字句，应当无缝", size=11)
    _insert_cjk(p2, 50, 202, "接回同一自然段。", size=11)

    # --- Page 3 (running-header frequency threshold) ---
    p3 = _add_page(doc)
    _insert(p3, 50, 40, header, size=9)
    _insert(p3, 300, 770, "3", size=9)
    _insert(p3, 50, 120, "A closing paragraph on the third page.", size=11)

    _save(doc, pdf_path)

    res = _run(pdf_path, out_epub, prefer_text_layer=True)
    assert res.get("epub_path"), "run_vision_ocr returned no epub_path"
    assert Path(res["epub_path"]).exists(), "epub not written"

    # Inspect chapter XHTML paragraphs.
    files = _epub_xhtml_files(out_epub)
    body_html = " ".join(
        html for name, html in files.items()
        if "notes" not in name.lower() and "nav" not in name.lower()
    )
    body_text = _strip_tags(body_html)

    # (a) Cross-page continuation joined into one paragraph.
    assert "internationalism and the study of historical processes." in body_text, (
        "cross-page paragraph not joined: missing 'internationalism and the study of historical processes.'"
    )
    # Ensure no broken mid-sentence paragraph split: the phrase must appear
    # inside a single <p> element.
    p_blocks = re.findall(r"<p[^>]*>(.*?)</p>", body_html, flags=re.S | re.I)
    joined_ok = any(
        "internationalism and the study of historical processes." in _strip_tags(b)
        for b in p_blocks
    )
    assert joined_ok, "cross-page sentence not contained in a single <p>"

    # (b) Chinese lines joined without extra spaces.
    assert "拆分的中文字句，应当无缝接回同一自然段。" in body_text, (
        "Chinese wrapped lines not joined cleanly"
    )

    # (c) Running header + isolated page numbers stripped.
    assert header not in body_text, "running header leaked into body"
    # Isolated page numbers should not appear as standalone paragraphs.
    for num in ("1", "2", "3"):
        for b in p_blocks:
            bt = _strip_tags(b)
            assert bt != num, f"isolated page number '{num}' leaked as paragraph"

    _pass("scenario 1: unwrap + cross-page continuation + header/footer strip")


# ---------------------------------------------------------------------------
# Scenario 2: chapter hierarchy from TOC + typography
# ---------------------------------------------------------------------------

def scenario_2_chapter_hierarchy(tmp: Path) -> None:
    pdf_path = tmp / "s2.pdf"
    out_epub = tmp / "s2.epub"

    doc = _new_doc()
    # Page 1: Chapter 1 heading + body
    p1 = _add_page(doc)
    _insert(p1, 50, 100, "Chapter 1 Origins", size=18)
    _insert(p1, 50, 160, "Body text of chapter one describing origins.", size=11)
    _insert(p1, 50, 176, "More prose continues here for the first chapter.", size=11)

    # Page 2: Section 1.1 heading + body
    p2 = _add_page(doc)
    _insert(p2, 50, 100, "Section 1.1 Early Stage", size=14)
    _insert(p2, 50, 160, "Body text of section one point one.", size=11)
    _insert(p2, 50, 176, "Additional prose for the early stage section.", size=11)

    # Page 3: Chapter 2 heading + body
    p3 = _add_page(doc)
    _insert(p3, 50, 100, "Chapter 2 Synthesis", size=18)
    _insert(p3, 50, 160, "Body text of chapter two on synthesis.", size=11)
    _insert(p3, 50, 176, "Concluding prose for the second chapter.", size=11)

    doc.set_toc([
        [1, "Chapter 1 Origins", 1],
        [2, "Section 1.1 Early Stage", 2],
        [1, "Chapter 2 Synthesis", 3],
    ])
    _save(doc, pdf_path)

    res = _run(pdf_path, out_epub, prefer_text_layer=True)
    assert res.get("chapters", 0) >= 2, (
        f"expected >=2 chapters, got {res.get('chapters')}"
    )

    ms, _report = _parse_epub(out_epub)

    all_text = " ".join(_strip_tags(h) for h in _epub_xhtml_files(out_epub).values())

    assert "Chapter 1 Origins" in all_text, "missing 'Chapter 1 Origins' heading"
    assert "Chapter 2 Synthesis" in all_text, "missing 'Chapter 2 Synthesis' heading"

    # ms.toc non-empty.
    assert getattr(ms, "toc", None), "ms.toc is empty"

    # Headings remain 'heading' units. Manuscript stores units per-document;
    # use all_units() (flattening documents[].units) rather than ms.units.
    units = _all_units(ms)
    assert units, "Manuscript has no units at all"
    heading_units = [u for u in units if getattr(u, "kind", "") == "heading"]
    assert heading_units, "no heading units found (kind=='heading')"

    # Heading unit text must include the chapter titles. Unit text lives in
    # slots; source_plain() concatenates them.
    def _unit_text(u) -> str:
        fn = getattr(u, "source_plain", None)
        if callable(fn):
            return fn()
        return "".join(getattr(s, "original", "") for s in getattr(u, "slots", []) or [])

    heading_texts = [_unit_text(u) for u in heading_units]
    assert any("Chapter 1 Origins" in t for t in heading_texts), (
        f"Chapter 1 Origins not a heading unit: {heading_texts!r}"
    )
    assert any("Chapter 2 Synthesis" in t for t in heading_texts), (
        f"Chapter 2 Synthesis not a heading unit: {heading_texts!r}"
    )
    assert any("Section 1.1 Early Stage" in t for t in heading_texts), (
        f"Section 1.1 Early Stage not a heading unit: {heading_texts!r}"
    )

    # Headings must also be emitted as real <h1>/<h2> markup.
    files = _epub_xhtml_files(out_epub)
    h1h2 = []
    for html in files.values():
        h1h2.extend(re.findall(r"<h[12][^>]*>(.*?)</h[12]>", html, flags=re.S | re.I))
    h_texts = [_strip_tags(h) for h in h1h2]
    assert any("Chapter 1 Origins" in t for t in h_texts), (
        "Chapter 1 Origins not in an <h1>/<h2>"
    )
    assert any("Chapter 2 Synthesis" in t for t in h_texts), (
        "Chapter 2 Synthesis not in an <h1>/<h2>"
    )

    _pass("scenario 2: chapter hierarchy from TOC + typography")


# ---------------------------------------------------------------------------
# Scenario 3: superscripts, multi-line footnotes, per-page reset, EPUB3 links
# ---------------------------------------------------------------------------

def scenario_3_footnotes(tmp: Path) -> None:
    pdf_path = tmp / "s3.pdf"
    out_epub = tmp / "s3.epub"

    doc = _new_doc()

    # --- Page 1: Chapter 1 ---
    p1 = _add_page(doc)
    _insert(p1, 50, 100, "Chapter 1 First", size=18)
    # Body with genuine superscript "1" (small, elevated).
    _insert(p1, 50, 160, "The primary thesis", size=11)
    # superscript marker: small font, elevated by ~4pt
    _insert(p1, 155, 156, "1", size=6.5)
    # non-note year, normal baseline
    _insert(p1, 50, 180, "published in 2024", size=11)
    # separator line
    p1.draw_line(fitz.Point(50, 700), fitz.Point(560, 700))
    # multi-line footnote
    _insert(p1, 50, 720, "1. First chapter note line one", size=8)
    _insert(p1, 50, 734, "continues smoothly onto line two.", size=8)

    # --- Page 2: Chapter 2 ---
    p2 = _add_page(doc)
    _insert(p2, 50, 100, "Chapter 2 Next", size=18)
    _insert(p2, 50, 160, "The second claim", size=11)
    _insert(p2, 150, 156, "1", size=6.5)
    p2.draw_line(fitz.Point(50, 700), fitz.Point(560, 700))
    _insert(p2, 50, 720, "1. Second chapter note also numbered one.", size=8)

    _save(doc, pdf_path)

    res = _run(pdf_path, out_epub, prefer_text_layer=True)
    assert res.get("notes", 0) == 2, f"expected 2 notes, got {res.get('notes')}"

    ms, report = _parse_epub(out_epub)

    # (1) No global notes.xhtml — footnotes live inside each chapter document.
    assert _read_epub_file(out_epub, "notes.xhtml") is None, (
        "global notes.xhtml must NOT exist (chapter-end footnotes only)"
    )

    # (2) report["note_links"] is an int count; ms.note_links is a list of
    # NoteLink objects. Verify BOTH: the count and the actual link records.
    report_note_links = report.get("note_links")
    assert isinstance(report_note_links, int), (
        f"report['note_links'] should be an int count, got {type(report_note_links).__name__}"
    )
    assert report_note_links == 2, f"expected 2 note_links, got {report_note_links}"

    ms_note_links = getattr(ms, "note_links", None)
    assert isinstance(ms_note_links, list), (
        f"ms.note_links should be a list, got {type(ms_note_links).__name__}"
    )
    assert len(ms_note_links) == 2, f"expected 2 ms.note_links, got {len(ms_note_links)}"

    # Locate chapter documents by heading text.
    files = _epub_xhtml_files(out_epub)
    ch_files = {n: h for n, h in files.items()
                if re.search(r"ch\d+\.xhtml$", n) and "notes" not in n.lower()}

    ch1_name = ch1_html = ch2_name = ch2_html = None
    for name, html in ch_files.items():
        txt = _strip_tags(html)
        if "Chapter 1 First" in txt:
            ch1_name, ch1_html = name, html
        if "Chapter 2 Next" in txt:
            ch2_name, ch2_html = name, html
    assert ch1_html is not None, "chapter 1 document not found"
    assert ch2_html is not None, "chapter 2 document not found"

    # Map note unit ids -> owning document title (e.g. ch001.xhtml), so we can
    # verify each NoteLink resolves to a note unit inside its OWN chapter.
    unit_to_doc: dict[str, str] = {}
    for doc_obj in getattr(ms, "documents", []) or []:
        doc_name = Path(str(getattr(doc_obj, "path", "") or getattr(doc_obj, "title", ""))).name
        for u in getattr(doc_obj, "units", []) or []:
            uid = getattr(u, "unit_id", "")
            if uid:
                unit_to_doc[uid] = doc_name

    # Each link must resolve to a note unit (note_unit_id set), carry a
    # backlink target anchor, and resolve inside its own chapter document.
    for link in ms_note_links:
        ref_id = getattr(link, "ref_id", "?")
        note_unit_id = getattr(link, "note_unit_id", "")
        note_anchor = getattr(link, "note_anchor", "")
        assert note_unit_id, f"note link {ref_id} did not resolve to a note unit"
        assert note_anchor, f"note link {ref_id} has no note anchor"

        # Determine which chapter document this link's ref lives in.
        ref_doc = None
        for name, html in files.items():
            if re.search(
                r'<a[^>]*epub:type="noteref"[^>]*id="' + re.escape(str(ref_id)) + r'"',
                html,
            ) or re.search(
                r'<a[^>]*id="' + re.escape(str(ref_id)) + r'"[^>]*epub:type="noteref"',
                html,
            ):
                ref_doc = Path(name).name
                break
        assert ref_doc is not None, f"could not locate noteref id={ref_id} in any chapter"

        owner = unit_to_doc.get(note_unit_id)
        assert owner is not None, (
            f"note unit {note_unit_id} for link {ref_id} not found in any chapter document"
        )
        assert owner == ref_doc, (
            f"cross-chapter mixup: noteref {ref_id} in {ref_doc} resolves to "
            f"note {note_unit_id} in {owner}"
        )

    # (3) Chapter 1: chapter-end footnotes section, noteref -> #fn1 (id=r1),
    # and its own aside footnote id=fn1 with the multi-line note + backlink.
    assert re.search(r'<section[^>]*epub:type="footnotes"', ch1_html), (
        "chapter 1 missing <section epub:type=\"footnotes\">"
    )
    assert re.search(
        r'<a[^>]*epub:type="noteref"[^>]*href="#fn1"', ch1_html
    ) or re.search(
        r'<a[^>]*href="#fn1"[^>]*epub:type="noteref"', ch1_html
    ), "chapter 1 noteref does not link to #fn1"
    assert re.search(
        r'<a[^>]*epub:type="noteref"[^>]*id="r1"', ch1_html
    ) or re.search(
        r'<a[^>]*id="r1"[^>]*epub:type="noteref"', ch1_html
    ), "chapter 1 noteref missing id=\"r1\""

    ch1_aside = None
    for m in re.finditer(
        r'<aside[^>]*epub:type="footnote"[^>]*id="fn1"[^>]*>(.*?)</aside>',
        ch1_html, flags=re.S | re.I,
    ):
        ch1_aside = m.group(1)
        break
    if ch1_aside is None:
        for m in re.finditer(
            r'<aside[^>]*id="fn1"[^>]*epub:type="footnote"[^>]*>(.*?)</aside>',
            ch1_html, flags=re.S | re.I,
        ):
            ch1_aside = m.group(1)
            break
    assert ch1_aside is not None, "chapter 1 missing <aside epub:type=\"footnote\" id=\"fn1\">"
    ch1_aside_text = _strip_tags(ch1_aside)
    assert "First chapter note line one continues smoothly onto line two." in ch1_aside_text, (
        f"chapter 1 aside fn1 missing its multi-line note: {ch1_aside_text!r}"
    )
    assert "Second chapter note" not in ch1_aside_text, (
        "cross-chapter note mixup: chapter 1 aside contains chapter 2's note"
    )
    assert re.search(
        r'<a[^>]*epub:type="backlink"[^>]*href="#r1"', ch1_aside
    ) or re.search(
        r'<a[^>]*href="#r1"[^>]*epub:type="backlink"', ch1_aside
    ), "chapter 1 aside fn1 missing <a epub:type=\"backlink\" href=\"#r1\">"

    # (4) Chapter 2: its own chapter-end footnotes section with #fn1 ->
    # "Second chapter note also numbered one." + backlink href="#r1".
    assert re.search(r'<section[^>]*epub:type="footnotes"', ch2_html), (
        "chapter 2 missing <section epub:type=\"footnotes\">"
    )
    assert re.search(
        r'<a[^>]*epub:type="noteref"[^>]*href="#fn1"', ch2_html
    ) or re.search(
        r'<a[^>]*href="#fn1"[^>]*epub:type="noteref"', ch2_html
    ), "chapter 2 noteref does not link to #fn1"
    assert re.search(
        r'<a[^>]*epub:type="noteref"[^>]*id="r1"', ch2_html
    ) or re.search(
        r'<a[^>]*id="r1"[^>]*epub:type="noteref"', ch2_html
    ), "chapter 2 noteref missing id=\"r1\""

    ch2_aside = None
    for m in re.finditer(
        r'<aside[^>]*epub:type="footnote"[^>]*id="fn1"[^>]*>(.*?)</aside>',
        ch2_html, flags=re.S | re.I,
    ):
        ch2_aside = m.group(1)
        break
    if ch2_aside is None:
        for m in re.finditer(
            r'<aside[^>]*id="fn1"[^>]*epub:type="footnote"[^>]*>(.*?)</aside>',
            ch2_html, flags=re.S | re.I,
        ):
            ch2_aside = m.group(1)
            break
    assert ch2_aside is not None, "chapter 2 missing <aside epub:type=\"footnote\" id=\"fn1\">"
    ch2_aside_text = _strip_tags(ch2_aside)
    assert "Second chapter note also numbered one." in ch2_aside_text, (
        f"chapter 2 aside fn1 missing its note: {ch2_aside_text!r}"
    )
    assert "First chapter note" not in ch2_aside_text, (
        "cross-chapter note mixup: chapter 2 aside contains chapter 1's note"
    )
    assert re.search(
        r'<a[^>]*epub:type="backlink"[^>]*href="#r1"', ch2_aside
    ) or re.search(
        r'<a[^>]*href="#r1"[^>]*epub:type="backlink"', ch2_aside
    ), "chapter 2 aside fn1 missing <a epub:type=\"backlink\" href=\"#r1\">"

    # (5) "published in 2024" stays plain body text, not a footnote link.
    ch1_body = _strip_tags(ch1_html)
    assert "published in 2024" in ch1_body, "year 2024 missing from body"
    for m in re.finditer(r"<a[^>]*epub:type=\"noteref\"[^>]*>(.*?)</a>", ch1_html, flags=re.S):
        assert "2024" not in _strip_tags(m.group(1)), "year 2024 wrongly turned into noteref"

    _pass("scenario 3: superscripts, multi-line footnotes, per-page reset, EPUB3 links")


# ---------------------------------------------------------------------------
# Scenario 4: two-column reading order
# ---------------------------------------------------------------------------

def scenario_4_two_column(tmp: Path) -> None:
    pdf_path = tmp / "s4.pdf"
    out_epub = tmp / "s4.epub"

    doc = _new_doc()
    p = _add_page(doc)
    _insert(p, 50, 100, "Two Column Study", size=18)

    # Insert interleaved to stress reading-order reconstruction.
    # Left column x=50..240, right column x=310..500, y=140..220.
    _insert(p, 50, 140, "Left top line one.", size=11)
    _insert(p, 310, 140, "Right top line one.", size=11)
    _insert(p, 50, 160, "Left bottom line two.", size=11)
    _insert(p, 310, 160, "Right bottom line two.", size=11)

    _save(doc, pdf_path)

    res = _run(pdf_path, out_epub, prefer_text_layer=True)
    assert Path(res["epub_path"]).exists(), "epub not written"

    text = _read_epub_text(out_epub)
    text = re.sub(r"\s+", " ", text)

    idx_left_top = text.find("Left top line one.")
    idx_left_bottom = text.find("Left bottom line two.")
    idx_right_top = text.find("Right top line one.")
    idx_right_bottom = text.find("Right bottom line two.")

    assert idx_left_top >= 0, "missing left top line"
    assert idx_left_bottom >= 0, "missing left bottom line"
    assert idx_right_top >= 0, "missing right top line"
    assert idx_right_bottom >= 0, "missing right bottom line"

    # Left column sentences precede right column sentences.
    assert idx_left_top < idx_right_top, "left top should precede right top"
    assert idx_left_bottom < idx_right_top, "left column should precede right column"
    assert idx_left_top < idx_left_bottom, "left column order broken"

    _pass("scenario 4: two-column reading order")


# ---------------------------------------------------------------------------
# Scenario 5: mixed clean text layer + image-only scan fallback
# ---------------------------------------------------------------------------

def scenario_5_mixed_fallback(tmp: Path) -> None:
    pdf_path = tmp / "s5.pdf"
    out_epub = tmp / "s5.epub"

    doc = _new_doc()

    # Page 1: clean text layer (>= 60 chars).
    p1 = _add_page(doc)
    _insert(p1, 50, 100, "This is a clean text layer page with plenty of words.", size=11)
    _insert(p1, 50, 120, "It contains more than sixty characters of real text.", size=11)
    _insert(p1, 50, 140, "So it should bypass vision OCR entirely.", size=11)

    # Page 2: image-only page (raster image, zero text layer).
    p2 = _add_page(doc)
    # Build a small raster image via a pixmap.
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 200), 0)
    pix.clear_with(255)
    # Draw a black rectangle into the pixmap.
    for y in range(50, 150):
        for x in range(50, 150):
            pix.set_pixel(x, y, (0, 0, 0))
    p2.insert_image(fitz.Rect(100, 100, 400, 400), pixmap=pix)

    _save(doc, pdf_path)

    res = _run(pdf_path, out_epub, prefer_text_layer=True)
    assert res.get("vision_requests", -1) == 1, (
        f"expected vision_requests==1, got {res.get('vision_requests')}"
    )

    ms, _report = _parse_epub(out_epub)
    assert ms is not None, "parse_epub returned no Manuscript for mixed PDF"

    _pass("scenario 5: mixed clean text layer + image-only fallback")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    print("=== verify_pdf_text_layout ===")
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            scenario_1_unwrap_and_cross_page(tmp)
            scenario_2_chapter_hierarchy(tmp)
            scenario_3_footnotes(tmp)
            scenario_4_two_column(tmp)
            scenario_5_mixed_fallback(tmp)
    except AssertionError as exc:
        print(f"[FAIL] {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print(f"[ERROR] {exc}")
        return 2
    print("=== ALL PASS ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
