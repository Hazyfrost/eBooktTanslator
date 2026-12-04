"""Text-layer PDF input adapter (stage 3D).

A PDF has no faithful "write the translation back into the same slots" path:
replacing text inside fixed-position line boxes breaks the layout and needs
Chinese font embedding. So a text PDF is explicitly **input-only**: we extract a
normalised Markdown intermediate, translate that with the ordinary pipeline, and
export Markdown (or any Calibre-derived target the user chooses).

The original PDF is kept untouched. The quality report from pdf_quality.py is
returned with the import result; when it blocks, the translation endpoints
refuse to run, so nonsense OCR text never reaches a model.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .. import config
from ..manuscript import Manuscript
from . import pdf_quality as Q, text_io

EXTENSIONS = (".pdf",)
INTERMEDIATE_DIR = config.DATA_DIR / "intermediate"


def _fitz():
    try:
        import fitz  # PyMuPDF
        return fitz
    except ImportError as exc:
        raise ValueError(
            "读取文字型 PDF 需要 PyMuPDF。请在项目虚拟环境中执行 "
            "`.venv/Scripts/python.exe -m pip install \"pymupdf>=1.24,<2\"` 后重试。"
        ) from exc


def _markdown(paragraphs: list[Q.Paragraph], body_size: float) -> str:
    out: list[str] = []
    for p in paragraphs:
        text = p.text.strip()
        if not text:
            continue
        if p.kind == Q.CLASS_HEADING:
            level = 1 if p.size >= body_size * 1.6 else 2
            out.append("#" * level + " " + text.replace("\n", " "))
        elif p.kind == Q.CLASS_LIST and not Q.LIST_RE.match(text):
            out.append("- " + text)
        else:
            out.append(text)
        out.append("")  # blank line => one unit per paragraph for text_io.scan
    return "\n".join(out).rstrip() + "\n"


def parse(path: str | Path, gibberish_threshold: float = 0.28,
          repair_breaks: bool = True) -> tuple[Manuscript, dict[str, Any]]:
    source = Path(path)
    fitz = _fitz()
    try:
        doc = fitz.open(str(source))
    except Exception as exc:
        raise ValueError(f"无法打开 PDF：{exc}") from exc
    try:
        quality = Q.analyze(doc, gibberish_threshold, repair_breaks)
    finally:
        doc.close()

    paragraphs: list[Q.Paragraph] = quality.get("paragraphs") or []
    text = _markdown(paragraphs, quality["body_font_size"])
    INTERMEDIATE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{source.resolve()}|{source.stat().st_size}".encode()).hexdigest()[:16]
    mid = INTERMEDIATE_DIR / f"pdf-{key}.md"
    mid.write_text(text, encoding="utf-8")

    ms, report = text_io.parse(mid)
    ms.layout["origin_format"] = "pdf"
    ms.layout["original_container"] = str(source.resolve())
    ms.layout["intermediate"] = str(mid)
    public_quality = {k: v for k, v in quality.items() if k != "paragraphs"}
    report.update({
        "format": "pdf", "source_format": "pdf",
        "intermediate_path": str(mid),
        "intermediate_characters": len(text),
        "pdf_quality": public_quality,
        "output_policy": (
            "文字型 PDF 只作为输入；主导出是规范化的 Markdown，"
            "可在导出后用 Calibre 转换为 EPUB / DOCX / PDF / MOBI / AZW3 等格式。"
        ),
    })
    return ms, report
