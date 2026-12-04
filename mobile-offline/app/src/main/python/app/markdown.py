"""Compact Markdown representation of the translated book.

The EPUB remains the delivery format; Markdown is only a lightweight reading
preview / export for stage 1. It is derived from the same structured manuscript,
so no unit ids, blank units or internal markers are shown to the reader.
"""
from __future__ import annotations

import re
from typing import Any

from .manuscript import Manuscript, Unit

HEADING_PREFIX = {
    "h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### ",
    "h5": "##### ", "h6": "###### ",
}
LEFTOVER_RE = re.compile(r"⟪[^⟫]{0,140}⟫|⟦\d+⟧")


def clean(text: str) -> str:
    text = LEFTOVER_RE.sub("", text or "")
    return re.sub(r"[ \t]*\n[ \t]*", " ", text).strip()


def unit_markdown(unit: Unit, show_source: bool = False, shift: int = 0) -> str:
    body = clean(unit.translation_plain() or unit.source_plain())
    if not body:
        return ""
    tag = (unit.tag or "").lower()
    if tag in HEADING_PREFIX:
        level = min(6, int(tag[1]) + shift)
        prefix = "#" * level + " "
    elif unit.kind == "heading":
        prefix = "#" * min(6, 2 + shift) + " "
    elif unit.kind in {"toc", "list_item"}:
        prefix = "- "
    elif unit.kind == "note":
        prefix = "> "
    else:
        prefix = ""
    if unit.kind == "caption" and not prefix:
        body = f"*{body}*"
    line = prefix + body
    if show_source:
        src = clean(unit.source_plain())
        if src and src != body:
            line += "\n> **原文** " + src
    return line


def book_markdown(ms: Manuscript, show_source: bool = False,
                  units: list[Unit] | None = None, include_title: bool = True) -> str:
    chosen = units if units is not None else ms.visible_units()
    blocks: list[str] = []
    shift = 0
    if include_title and ms.title:
        blocks.append("# " + clean(ms.title))
        shift = 1
    last_doc = None
    for u in chosen:
        if u.is_blank():
            continue
        if last_doc is not None and u.doc_id != last_doc:
            blocks.append("---")
        last_doc = u.doc_id
        piece = unit_markdown(u, show_source, shift)
        if piece:
            blocks.append(piece)
    return "\n\n".join(blocks) + "\n"


def visible_payload(ms: Manuscript, offset: int = 0, limit: int = 60,
                    show_source: bool = False) -> dict[str, Any]:
    units = ms.visible_units()
    total = len(units)
    page = units[offset:offset + max(1, limit)]
    return {
        "title": ms.title,
        "total": total,
        "hidden_blank": len(ms.all_units()) - total,
        "offset": offset,
        "count": len(page),
        "markdown": book_markdown(ms, show_source, page, include_title=False),
        "units": [{
            "unit_id": u.unit_id, "ordinal": offset + i + 1,
            "kind": u.kind, "tag": u.tag, "chapter": u.chapter,
            "source": u.source_plain(), "translation": u.translation_plain(),
            "status": u.status, "note_refs": u.note_refs,
            "linked_notes": u.linked_notes, "downgraded": u.downgraded,
        } for i, u in enumerate(page)],
    }


def source_payload(ms: Manuscript, offset: int = 0, limit: int = 60,
                   doc_id: str = "") -> dict[str, Any]:
    """Original-only preview: no translation, no markers, paged by unit.

    The workbench may open a book before anything is translated, so the source
    text has to be readable on its own. ``doc_id`` restricts the view to one
    document, which keeps the chapter selector simple for long books.
    """
    visible = ms.visible_units()
    per_doc: dict[str, int] = {}
    for unit in visible:
        per_doc[unit.doc_id] = per_doc.get(unit.doc_id, 0) + 1
    units = [u for u in visible if not doc_id or u.doc_id == doc_id]
    total = len(units)
    limit = max(1, min(int(limit or 60), 300))
    offset = max(0, min(int(offset or 0), max(0, total - 1)))
    page = units[offset:offset + limit]
    rows: list[dict[str, Any]] = []
    for index, unit in enumerate(page):
        rows.append({
            "unit_id": unit.unit_id, "doc_id": unit.doc_id,
            "ordinal": offset + index + 1, "kind": unit.kind, "tag": unit.tag,
            "chapter": unit.chapter, "text": unit.source_plain(),
            "note_refs": list(unit.note_refs or []),
        })
    def label(doc: Any) -> str:
        title = str(doc.title or "").strip()
        if title and not re.search(r"\.x?html?$", title, re.I):
            return title
        first = next((u for u in doc.units if not u.is_blank()), None)
        if first is not None:
            chapter = str(first.chapter or "").strip()
            if chapter and not re.search(r"\.x?html?$", chapter, re.I):
                return chapter
            text = first.source_plain().strip()
            if text:
                return text[:40]
        return title or doc.doc_id

    return {
        "total": total, "offset": offset, "count": len(rows),
        "limit": limit,
        "hidden_blank": len(ms.all_units()) - len(visible),
        "documents": [{"doc_id": d.doc_id, "title": label(d),
                       "units": per_doc.get(d.doc_id, 0), "all_units": len(d.units)}
                      for d in ms.documents],
        "units": rows,
        "title": ms.title,
        "source_language": getattr(ms, "source_language", "en"),
    }
