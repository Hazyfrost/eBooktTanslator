"""Format registry: one Manuscript model, several same-format containers.

Public API used by pipeline / main:
    detect(path), info(fmt), parse(path), build(...), verify(...),
    read_exported_units(path), output_extension(ms), supported_suffixes()
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import epub_io
from ..manuscript import Manuscript
from . import docx_io, html_io, image_io, termbook_io as TB, text_io

EXT_TO_FORMAT: dict[str, str] = {
    ".epub": "epub",
    ".docx": "docx",
    ".html": "html",
    ".htm": "html",
    ".xhtml": "html",
    ".txt": "txt",
    ".text": "txt",
    ".md": "md",
    ".markdown": "md",
    ".mdown": "md",
    ".pdf": "pdf",
    ".mobi": "mobi",
    ".azw3": "azw3",
}

FORMAT_INFO: dict[str, dict[str, Any]] = {
    "epub": {"label": "EPUB", "default_ext": ".epub",
             "media_type": "application/epub+zip",
             "suffixes": (".epub",), "role": "native"},
    "docx": {"label": "Word 文档", "default_ext": ".docx",
             "media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "suffixes": (".docx",), "role": "native"},
    "html": {"label": "网页 / HTML", "default_ext": ".html",
             "media_type": "text/html; charset=utf-8",
             "suffixes": html_io.EXTENSIONS, "role": "native"},
    "txt": {"label": "纯文本", "default_ext": ".txt",
            "media_type": "text/plain; charset=utf-8",
            "suffixes": text_io.TXT_EXTENSIONS, "role": "native"},
    "md": {"label": "Markdown", "default_ext": ".md",
           "media_type": "text/markdown; charset=utf-8",
           "suffixes": text_io.MD_EXTENSIONS, "role": "native"},
    # Stage 3: PDF is input-only (no fixed-layout PDF write-back); MOBI/AZW3
    # are handled through the locally installed Calibre as an intermediary.
    "pdf": {"label": "文字型 PDF", "default_ext": ".pdf",
            "media_type": "application/pdf", "suffixes": (".pdf",),
            "role": "input-only"},
    "mobi": {"label": "MOBI（经 Calibre）", "default_ext": ".mobi",
             "media_type": "application/x-mobipocket-ebook",
             "suffixes": (".mobi",), "role": "via-calibre"},
    "azw3": {"label": "AZW3（经 Calibre）", "default_ext": ".azw3",
             "media_type": "application/vnd.amazon.ebook",
             "suffixes": (".azw3",), "role": "via-calibre"},
}


def detect(path: str | Path) -> str:
    return EXT_TO_FORMAT.get(Path(path).suffix.lower(), "")


def info(fmt: str) -> dict[str, Any]:
    return FORMAT_INFO.get(fmt, FORMAT_INFO["epub"])


def supported_suffixes() -> tuple[str, ...]:
    return tuple(EXT_TO_FORMAT)


def supported_text() -> str:
    return "、".join(v["label"] for v in FORMAT_INFO.values())


def output_extension(ms: Manuscript) -> str:
    """Keep the exact source suffix (e.g. .htm stays .htm, .markdown stays .markdown)."""
    suffix = Path(ms.source_epub or "").suffix.lower()
    if suffix in EXT_TO_FORMAT:
        return suffix
    return info(ms.source_format)["default_ext"]


def role(fmt: str) -> str:
    """native | via-calibre | input-only."""
    return str(info(fmt).get("role", "native"))


IMAGE_FORMATS = {"epub", "docx", "html", "txt", "md"}


def supports_images(fmt: str) -> bool:
    """Native containers can keep an image-text appendix without changing a byte of the image."""
    return fmt in IMAGE_FORMATS


def supports_translator_notes(fmt: str) -> bool:
    """Confirmed translator notes are written into every supported container."""
    return fmt in FORMAT_INFO


def supports_termbook_appendix(fmt: str) -> bool:
    """The concordance is plain text, so every supported format can carry it."""
    return fmt in FORMAT_INFO


def parse(path: str | Path) -> tuple[Manuscript, dict[str, Any]]:
    path = Path(path)
    fmt = detect(path)
    if not fmt:
        raise ValueError(f"不支持的文件格式：{path.suffix or '(无扩展名)'}；"
                         f"目前支持 {', '.join(supported_suffixes())}")
    if fmt == "epub":
        ms, report = epub_io.parse_epub(path)
        ms.source_format = "epub"
    elif fmt == "docx":
        ms, report = docx_io.parse(path)
    elif fmt == "html":
        ms, report = html_io.parse(path)
    elif fmt == "pdf":
        from . import pdf_io  # deferred: PyMuPDF is an optional dependency
        ms, report = pdf_io.parse(path)
    elif fmt in ("mobi", "azw3"):
        from . import mobi_io  # deferred: needs the optional Calibre install
        ms, report = mobi_io.parse(path)
    else:
        ms, report = text_io.parse(path)
    report["source_format"] = fmt
    report["role"] = role(fmt)
    return ms, report


def build(ms: Manuscript, out_path: str | Path, source_path: str | Path | None = None,
          images: list[dict[str, Any]] | None = None,
          include_image_appendix: bool = True,
          translator_notes: dict[str, str] | None = None,
          termbook_rows: list[tuple[str, str]] | None = None,
          translator_info: str = "") -> tuple[Path, dict[str, Any]]:
    fmt = ms.source_format
    source = Path(source_path or ms.source_epub)
    if fmt == "epub":
        tb_xhtml = TB.epub_xhtml(termbook_rows) if termbook_rows else ""
        return epub_io.build_epub(ms, Path(out_path), source, images=images,
                                  include_image_appendix=include_image_appendix,
                                  translator_notes=translator_notes,
                                  termbook_xhtml=tb_xhtml,
                                  translator_info=translator_info)
    kwargs = {"images": images, "include_image_appendix": include_image_appendix,
              "translator_notes": translator_notes, "termbook_rows": termbook_rows,
              "translator_info": translator_info}
    if fmt == "docx":
        return docx_io.build(ms, Path(out_path), source, **kwargs)
    if fmt == "html":
        return html_io.build(ms, Path(out_path), source, **kwargs)
    return text_io.build(ms, Path(out_path), source, **kwargs)


def verify(path: str | Path, ms: Manuscript | None = None) -> dict[str, Any]:
    path = Path(path)
    fmt = (ms.source_format if ms else detect(path)) or "epub"
    if fmt == "epub":
        return epub_io.verify_epub(path, ms)
    if fmt == "docx":
        return docx_io.verify(path, ms)
    if fmt == "html":
        return html_io.verify(path, ms)
    return text_io.verify(path, ms)


def read_exported_units(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    fmt = detect(path) or "epub"
    if fmt == "epub":
        return epub_io.read_exported_units(path)
    if fmt == "docx":
        return docx_io.read_exported_units(path)
    if fmt == "html":
        return html_io.read_exported_units(path)
    return text_io.read_exported_units(path)


def read_image_appendix(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    fmt = detect(path)
    if fmt == "epub":
        return epub_io.read_image_appendix(path)
    if fmt in ("docx", "html", "txt", "md"):
        return image_io.read_appendix(path, fmt)
    return {}
