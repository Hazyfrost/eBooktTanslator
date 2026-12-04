"""Per-unit translator notes for every container (stage 2).

A confirmed fact issue may add a note of the form ``〔译者注：…〕``. It is always
a separate, clearly marked element right after the unit's own translation -
never part of the sentence, never a replacement for the author's footnote, and
never a rewrite of the ``⟦n⟧`` slots. EPUB writes an ``<aside>``; HTML/Markdown
write a marked ``<span>`` / comment block; DOCX writes a dedicated paragraph;
TXT uses plain-text sentinels so the exported book stays readable as text.

Every generated block is wrapped in sentinels and stripped before parsing or
structure comparison, so notes can never change unit counts, line counts, tag
signatures or XML skeletons. All strips are funnelled through
termbook_io.strip_text / strip_docx_xml, so an export that carries both a
concordance and notes is still a single clean book.
"""
from __future__ import annotations

import html as html_lib
import re
from typing import Any

BEGIN = "<!-- et-note:begin -->"
END = "<!-- et-note:end -->"
TXT_BEGIN = "=== 译者注（本机翻译台生成） ==="
TXT_END = "=== 译者注结束 ==="
DOCX_STYLE = "ETTranslatorNote"
CSS_CLASS = "et-translator-note"
MARK_ATTR = "data-et-translator-note"

BLOCK_RE = re.compile(
    r"<!--\s*et-note:begin\s*-->[\s\S]*?<!--\s*et-note:end\s*-->\r?\n?", re.I)
# No leading newline here: notes are inserted *after* the unit's own EOL, so
# consuming one would delete a real line ending and break layout fidelity.
TXT_BLOCK_RE = re.compile(
    re.escape(TXT_BEGIN) + r"[\s\S]*?" + re.escape(TXT_END) + r"\r?\n?", re.I)
DOCX_P_RE = re.compile(
    r"<w:p\b[^>]*>(?:(?!</w:p>)[\s\S])*?ETTranslatorNote(?:(?!</w:p>)[\s\S])*?</w:p>",
    re.I)


def esc(text: str) -> str:
    return html_lib.escape(str(text), quote=True)


def strip_blocks(text: str, fmt: str = "") -> str:
    """Remove generated note blocks before scanning or structure comparison."""
    out = BLOCK_RE.sub("", text)
    if fmt == "txt":
        out = TXT_BLOCK_RE.sub("", out)
    return out


def count_in_text(text: str) -> int:
    return text.count(BEGIN) + text.count(TXT_BEGIN)


def html_block(note: str) -> str:
    """An inline element: valid inside p / li / td / h*, unlike an <aside>.

    The whole thing sits between two sentinels and is stripped before any
    structural comparison, so it never becomes a ``data-et-unit`` block.
    """
    return (BEGIN + '<span class="' + CSS_CLASS + '" ' + MARK_ATTR + '="1">'
            + esc(note) + "</span>" + END)


def text_block(note: str, newline: str = "\n") -> str:
    """Markdown: a note on its own lines; the trailing newline is consumed on strip."""
    nl = "\r\n" if newline == "\r\n" else "\n"
    return BEGIN + nl + str(note) + nl + END + nl


def txt_block(note: str, newline: str = "\n") -> str:
    """TXT: no HTML comments in a plain-text book."""
    nl = "\r\n" if newline == "\r\n" else "\n"
    return nl.join([TXT_BEGIN, str(note), TXT_END]) + nl


def note_insertions(blocks: list[Any], notes: dict[str, str] | None) -> list[tuple[int, str]]:
    """Pair each confirmed note with its unit's own end offset."""
    out: list[tuple[int, str]] = []
    for b in blocks:
        note = (notes or {}).get(b.unit_id)
        if not note or getattr(b, "end", -1) < 0:
            continue
        out.append((b.end, str(note)))
    return out


def docx_paragraph(note: str) -> str:
    return ("<w:p><w:pPr><w:pStyle w:val=\"" + DOCX_STYLE + "\"/></w:pPr>"
            "<w:r><w:t xml:space=\"preserve\">" + esc(note)
            + "</w:t></w:r></w:p>")


def docx_styles() -> set[str]:
    return {DOCX_STYLE}


def count_in_docx(data: bytes) -> int:
    return data.count(b"ETTranslatorNote")


def strip_docx_xml(data: bytes) -> bytes:
    """Fallback stripper; the shared one in termbook_io handles both styles."""
    if b"ETTranslatorNote" not in data:
        return data
    from lxml import etree
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        root = etree.fromstring(data)
    except Exception:
        return DOCX_P_RE.sub("", data.decode("utf-8", "replace")).encode("utf-8")
    removed = 0
    for p in list(root.iter(ns + "p")):
        style = p.find("./" + ns + "pPr/" + ns + "pStyle")
        if style is not None and style.get(ns + "val") == DOCX_STYLE:
            parent = p.getparent()
            if parent is not None:
                parent.remove(p)
                removed += 1
    if not removed:
        return data
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True,
                          standalone=True)
