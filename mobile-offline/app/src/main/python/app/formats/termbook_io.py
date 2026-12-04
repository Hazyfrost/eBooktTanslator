"""Optional end-of-book term concordance appendix (stage 2).

Every adapter appends a clearly delimited block at the *end* of the output.
Parsers, verifiers and re-import strip that block before scanning, so an
appendix never changes unit counts, line counts, tag signatures or XML
skeletons. Nothing is written when the user chooses not to keep it.
"""
from __future__ import annotations

import html as html_lib
import re
from typing import Any

BEGIN = "<!-- et-termbook:begin -->"
END = "<!-- et-termbook:end -->"
TXT_BEGIN = "=== 术语对照表（本机翻译台生成） ==="
TXT_END = "=== 术语对照表结束 ==="
DOCX_STYLE = "ETTermbook"
EPUB_NAME = "et-termbook.xhtml"
EPUB_ID = "et-termbook-appendix"
TITLE = "术语对照表"
CAPTION = "本表为本书英译中时使用的术语对照，译法以本次人工决定为准。"

_HTML_BLOCK_RE = re.compile(
    r"\r?\n?<!--\s*et-termbook:begin\s*-->[\s\S]*?<!--\s*et-termbook:end\s*-->\r?\n?",
    re.I)
_TXT_BLOCK_RE = re.compile(
    r"\r?\n?" + re.escape(TXT_BEGIN) + r"[\s\S]*?" + re.escape(TXT_END) + r"\r?\n?",
    re.I)
_DOCX_P_RE = re.compile(
    r"<w:p\b[^>]*>(?:(?!</w:p>)[\s\S])*?ETTermbook(?:(?!</w:p>)[\s\S])*?</w:p>",
    re.I)


def esc(text: str) -> str:
    return html_lib.escape(str(text), quote=True)


def html_block(rows: list[tuple[str, str]], newline: str = "\n") -> str:
    nl = "\r\n" if newline == "\r\n" else "\n"
    body = nl.join(
        f"<tr><td class='et-src'>{esc(src)}</td><td class='et-zh'>{esc(tgt)}</td></tr>"
        for src, tgt in rows)
    return (
        BEGIN + nl
        + '<section class="et-termbook" data-et-termbook="1">'
        + f"<h2>{TITLE}</h2><p>{CAPTION}</p>"
        + "<table><thead><tr><th>原文术语</th><th>简体中文译法</th></tr></thead>"
        + f"<tbody>{body}</tbody></table></section>" + nl + END
    )


def md_block(rows: list[tuple[str, str]], newline: str = "\n") -> str:
    nl = "\r\n" if newline == "\r\n" else "\n"
    body = nl.join(f"| {src} | {tgt} |" for src, tgt in rows)
    return (BEGIN + nl + nl + f"## {TITLE}" + nl + nl + CAPTION + nl + nl
            + "| 原文术语 | 简体中文译法 |" + nl + "| --- | --- |" + nl
            + body + nl + nl + END)


def txt_block(rows: list[tuple[str, str]], newline: str = "\n") -> str:
    nl = "\r\n" if newline == "\r\n" else "\n"
    body = nl.join(f"{src} → {tgt}" for src, tgt in rows)
    return nl.join([TXT_BEGIN, CAPTION, body, TXT_END])


def epub_xhtml(rows: list[tuple[str, str]]) -> str:
    body = "\n".join(
        f"<tr><td class='et-src'>{esc(src)}</td><td class='et-zh'>{esc(tgt)}</td></tr>"
        for src, tgt in rows)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-Hans" lang="zh-Hans">\n'
        f'<head><title>{TITLE}</title><meta charset="utf-8"/>'
        '<style>body{font-family:serif;line-height:1.6;margin:1em}'
        'table{border-collapse:collapse;width:100%}'
        'th,td{border-bottom:1px solid #ddd;padding:.35em .6em;text-align:left}'
        'th{font-weight:600}.et-src{font-family:monospace}</style></head>\n'
        f'<body><h1>{TITLE}</h1><p>{CAPTION}</p>'
        '<table><thead><tr><th>原文术语</th><th>简体中文译法</th></tr></thead>'
        f'<tbody>{body}</tbody></table></body></html>'
    )


def docx_paragraphs(rows: list[tuple[str, str]]) -> str:
    """WordprocessingML paragraphs, tagged by a dedicated paragraph style.

    The style id is intentionally not declared in styles.xml: Word falls back
    to the default style, while our own scanner can recognise and strip these
    paragraphs on re-import. No extra package part is added.
    """
    def para(text: str, heading: bool = False) -> str:
        return ("<w:p><w:pPr><w:pStyle w:val=\"" + DOCX_STYLE + "\"/>"
                + ("<w:outlineLvl w:val=\"0\"/>" if heading else "")
                + "</w:pPr><w:r><w:t xml:space=\"preserve\">"
                + esc(text) + "</w:t></w:r></w:p>")
    return para(TITLE, True) + para(CAPTION) + "".join(
        para(f"{src} → {tgt}") for src, tgt in rows)


def insert_html(text: str, rows: list[tuple[str, str]]) -> str:
    nl = "\r\n" if "\r\n" in text else "\n"
    block = html_block(rows, nl)
    close = re.search(r"</\s*body\s*>", text, re.I)
    if close:
        return text[:close.start()] + nl + block + nl + text[close.start():]
    return text + nl + block


def strip_text(text: str, fmt: str) -> str:
    """Remove all generated data (appendices + per-unit notes) before scanning.

    Every adapter funnels its parse / build / verify / re-read through this one
    function, so adding another generated block never needs new call sites.
    """
    from . import image_io as I
    from . import notes_io as N
    from . import translator_io as TR
    out = TR.strip_text(I.strip_text(_HTML_BLOCK_RE.sub("", text), fmt), fmt)
    if fmt == "txt":
        out = _TXT_BLOCK_RE.sub("", out)
    return N.strip_blocks(out, fmt)


def strip_docx_xml(data: bytes) -> bytes:
    """Strip appendix and note paragraphs before skeleton / unit scanning."""
    from . import notes_io as N
    from . import image_io as I
    from . import translator_io as TR
    if (b"ETTermbook" not in data and b"ETTranslatorNote" not in data
            and b"ETImageNote" not in data and b"ETTranslatorInfo" not in data):
        return data
    from lxml import etree
    try:
        root = etree.fromstring(data)
    except Exception:
        fallback = _DOCX_P_RE.sub("", data.decode("utf-8", "replace"))
        return N.DOCX_P_RE.sub("", fallback).encode("utf-8")
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    styles = {DOCX_STYLE, I.DOCX_STYLE, TR.DOCX_STYLE} | N.docx_styles()
    removed = 0
    for p in list(root.iter(ns + "p")):
        style = p.find("./" + ns + "pPr/" + ns + "pStyle")
        if style is not None and style.get(ns + "val") in styles:
            parent = p.getparent()
            if parent is not None:
                parent.remove(p)
                removed += 1
    if not removed:
        return data
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True,
                          standalone=True)


def verify_rows_present(text: str, fmt: str) -> bool:
    """Cheap check used by the verification suite."""
    if fmt == "txt":
        return TXT_BEGIN in text and TXT_END in text
    return BEGIN in text and END in text
