"""Image-text appendix shared by the five native containers.

The image binary is never touched. A translated image gets its Chinese text in
the accessibility description (alt / docPr) and in a separate end-of-book
appendix, so no translation unit moves and no note link changes. Generated
blocks are wrapped in markers and stripped by every parser / verifier, exactly
like the term concordance and translator notes.
"""
from __future__ import annotations

import html as html_lib
import re
from pathlib import Path
from typing import Any

BEGIN = "<!-- et-image:begin -->"
END = "<!-- et-image:end -->"
TXT_BEGIN = "=== 图片文字译文（本机翻译台生成） ==="
TXT_END = "=== 图片文字译文结束 ==="
DOCX_STYLE = "ETImageNote"
TITLE = "图片文字译文"
CAPTION = "以下为所选图片内文字的简体中文译文。原图未改动，图中文字仍为原文；图内文字译法以本附录为准。"

_HTML_BLOCK_RE = re.compile(
    r"\r?\n?<!--\s*et-image:begin\s*-->[\s\S]*?<!--\s*et-image:end\s*-->\r?\n?", re.I)
_TXT_BLOCK_RE = re.compile(
    r"\r?\n?" + re.escape(TXT_BEGIN) + r"[\s\S]*?" + re.escape(TXT_END) + r"\r?\n?", re.I)


ALT_STRIP_RE = re.compile(r"\s+alt\s*=\s*([\"']).*?\1", re.I)


def esc(text: Any) -> str:
    return html_lib.escape(str(text), quote=True)


def translated(images: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [r for r in (images or []) if str(r.get("translation", "")).strip()]


def alt_map(images: list[dict[str, Any]] | None) -> dict[str, str]:
    """Only the unambiguous image filename→translation pairs are used for alt."""
    rows = translated(images)
    unique: dict[str, set[str]] = {}
    for r in rows:
        name = str(r.get("filename", "")).strip()
        if name:
            unique.setdefault(name, set()).add(str(r["translation"]))
    return {name: next(iter(values)) for name, values in unique.items() if len(values) == 1}


def _heading(r: dict[str, Any], i: int) -> str:
    return f"图片 {i} · {r.get('filename', '')}〔{r.get('image_id', '')}〕"


def html_block(images: list[dict[str, Any]], newline: str = "\n") -> str:
    nl = "\r\n" if newline == "\r\n" else "\n"
    parts: list[str] = []
    for i, r in enumerate(translated(images), 1):
        original = esc(r.get("original_text", "")).replace("\n", "<br/>")
        zh = esc(r.get("translation", "")).replace("\n", "<br/>")
        parts.append(
            "<section class='et-image' data-et-image='" + esc(r.get("image_id", "")) + "'>" +
            f"<h2>{esc(_heading(r, i))}</h2>" +
            f"<p class='et-label'>图片内原文</p><p class='et-src'>{original}</p>" +
            f"<p class='et-label'>简体中文译文</p><p class='et-zh'>{zh}</p></section>")
    return (BEGIN + nl + '<section class="et-image-appendix">' +
            f"<h2>{TITLE}</h2><p>{CAPTION}</p>" + nl.join(parts) + "</section>" + nl + END)


def md_block(images: list[dict[str, Any]], newline: str = "\n") -> str:
    nl = "\r\n" if newline == "\r\n" else "\n"
    parts: list[str] = []
    for i, r in enumerate(translated(images), 1):
        parts.append("### " + esc(_heading(r, i)) + nl + nl +
                     "图片内原文：" + str(r.get("original_text", "")).replace("\n", " / ") + nl + nl +
                     "简体中文译文：" + str(r.get("translation", "")) + nl)
    return (BEGIN + nl + nl + "## " + TITLE + nl + nl + CAPTION + nl + nl
            + nl.join(parts) + END)


def txt_block(images: list[dict[str, Any]], newline: str = "\n") -> str:
    nl = "\r\n" if newline == "\r\n" else "\n"
    parts: list[str] = []
    for i, r in enumerate(translated(images), 1):
        parts.append(_heading(r, i) + nl +
                     "图片内原文：" + str(r.get("original_text", "")).replace("\n", " / ") + nl +
                     "简体中文译文：" + str(r.get("translation", "")))
    return nl.join([TXT_BEGIN, TITLE, CAPTION] + parts + [TXT_END])


def docx_paragraphs(images: list[dict[str, Any]]) -> str:
    def para(text: str, heading: bool = False) -> str:
        return ("<w:p><w:pPr><w:pStyle w:val=\"" + DOCX_STYLE + "\"/>"
                + ("<w:outlineLvl w:val=\"0\"/>" if heading else "")
                + "</w:pPr><w:r><w:t xml:space=\"preserve\">"
                + esc(text) + "</w:t></w:r></w:p>")
    out = para(TITLE, True) + para(CAPTION)
    for i, r in enumerate(translated(images), 1):
        out += para(_heading(r, i), True)
        out += para("图片内原文：" + str(r.get("original_text", "")).replace("\n", " / "))
        out += para("简体中文译文：" + str(r.get("translation", "")))
    return out


def insert_html(text: str, images: list[dict[str, Any]]) -> str:
    nl = "\r\n" if "\r\n" in text else "\n"
    block = html_block(images, nl)
    close = re.search(r"</\s*body\s*>", text, re.I)
    if close:
        return text[:close.start()] + nl + block + nl + text[close.start():]
    return text + nl + block


def strip_text(text: str, fmt: str) -> str:
    out = _HTML_BLOCK_RE.sub("", text)
    if fmt in ("txt", "md"):
        out = _TXT_BLOCK_RE.sub("", out)
    return out


def verify_rows_present(text: str, fmt: str) -> bool:
    if fmt in ("txt", "md"):
        return TXT_BEGIN in text and TXT_END in text
    return BEGIN in text and END in text


_ID_RE = re.compile(r"〔\s*(img-\d+)\s*〕")
_SECTION_RE = re.compile(
    r"<section[^>]*data-et-image=['\"]([^'\"]+)['\"][^>]*>([\s\S]*?)</section>", re.I)
_P_RE = re.compile(r"<p\b([^>]*)>([\s\S]*?)</p>", re.I)


def _plain_rows(block: str) -> dict[str, dict[str, str]]:
    import html as html_lib
    out: dict[str, dict[str, str]] = {}
    current = ""
    for line in block.splitlines():
        m = _ID_RE.search(line)
        if m:
            current = m.group(1)
            out.setdefault(current, {"original_text": "", "translation": ""})
            continue
        if not current:
            continue
        if line.startswith("图片内原文："):
            out[current]["original_text"] = line.split("：", 1)[1].strip()
        elif line.startswith("简体中文译文："):
            out[current]["translation"] = line.split("：", 1)[1].strip()
    return out


def read_appendix(path: Path, fmt: str) -> dict[str, dict[str, str]]:
    """Recover externally edited image translations from an exported book."""
    from .common import decode_bytes
    p = Path(path)
    if not p.is_file():
        return {}
    if fmt == "docx":
        import zipfile
        from lxml import etree
        try:
            with zipfile.ZipFile(p) as zin:
                root = etree.fromstring(zin.read("word/document.xml"))
            ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            lines = []
            for para in root.iter(ns + "p"):
                style = para.find("./" + ns + "pPr/" + ns + "pStyle")
                if style is None or style.get(ns + "val") != DOCX_STYLE:
                    continue
                lines.append("".join(t.text or "" for t in para.iter(ns + "t")))
            return _plain_rows("\n".join(lines))
        except Exception:
            return {}
    text, _enc, _bom = decode_bytes(p.read_bytes())
    marker = BEGIN if fmt in ("html", "md") else TXT_BEGIN
    end = END if fmt in ("html", "md") else TXT_END
    start_at = text.find(marker)
    end_at = text.find(end, start_at + len(marker)) if start_at >= 0 else -1
    if start_at < 0 or end_at < 0:
        return {}
    block = text[start_at + len(marker):end_at]
    if fmt == "html":
        out: dict[str, dict[str, str]] = {}
        for m in _SECTION_RE.finditer(block):
            row = {"original_text": "", "translation": ""}
            for pm in _P_RE.finditer(m.group(2)):
                attrs, body = pm.group(1), pm.group(2)
                value = html_lib.unescape(re.sub(r"<[^>]+>", "", body)).strip()
                if "et-src" in attrs:
                    row["original_text"] = value
                elif "et-zh" in attrs:
                    row["translation"] = value
            out[m.group(1)] = row
        return out
    return _plain_rows(block)
