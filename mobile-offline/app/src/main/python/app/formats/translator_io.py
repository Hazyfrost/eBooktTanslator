"""Optional translator / credits block placed at the end of an export."""
from __future__ import annotations

import re
from html import escape as html_escape
from xml.sax.saxutils import escape as xml_escape

HTML_BEGIN = "<!-- et-translator-info:start -->"
HTML_END = "<!-- et-translator-info:end -->"
TXT_BEGIN = "<!-- et-translator-info:start -->"
TXT_END = "<!-- et-translator-info:end -->"
DOCX_STYLE = "ETTranslatorInfo"

_BLOCK_RE = re.compile(
    re.escape(HTML_BEGIN) + r"[\s\S]*?" + re.escape(HTML_END), re.IGNORECASE)


def _lines(info: str) -> list[str]:
    return [x.strip() for x in str(info or "").strip().splitlines() if x.strip()]


def html_block(info: str) -> str:
    lines = _lines(info)
    if not lines:
        return ""
    body = "".join("<p>" + html_escape(line) + "</p>" for line in lines)
    return (HTML_BEGIN + '<section class="et-translator-info" data-et-translator-info="1">'
            "<h2>译者信息</h2>" + body + "</section>" + HTML_END)


def text_block(info: str, fmt: str, nl: str = "\n") -> str:
    lines = _lines(info)
    if not lines:
        return ""
    if fmt == "md":
        head = "## 译者信息"
    else:
        head = "译者信息\n=========="
    body = nl.join(lines)
    return TXT_BEGIN + nl + head + nl + nl + body + nl + TXT_END


def _docx_p(text: str, bold: bool = False) -> str:
    rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return ('<w:p><w:pPr><w:pStyle w:val="' + DOCX_STYLE + '"/></w:pPr>'
            '<w:r>' + rpr + '<w:t xml:space="preserve">' + xml_escape(text)
            + "</w:t></w:r></w:p>")


def docx_paragraphs(info: str) -> str:
    lines = _lines(info)
    if not lines:
        return ""
    return _docx_p("译者信息", True) + "".join(_docx_p(line) for line in lines)


def strip_text(text: str, fmt: str) -> str:
    return _BLOCK_RE.sub("", str(text or ""))
