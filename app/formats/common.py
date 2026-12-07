"""Shared primitives for the non-EPUB format adapters.

Every adapter produces the *same* structured ``Manuscript`` that EPUB uses, so
outline, glossary, linked notes, revisions, factual doubts and QA keep working.
The trick that preserves layout is that adapters never re-serialize the source:
they record exact text ranges (or XML text nodes) and, at export time, replace
only those ranges in the original bytes. Everything else is byte-identical.
"""
from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .. import languages
from ..manuscript import Document, Manuscript, Slot, Unit

MARKER_KEY = "et-project"
# Consume the marker's own trailing newline so stripping it restores the exact
# original line structure (important for TXT/Markdown layout checks).
MARKER_COMMENT_RE = re.compile(
    r"<!--\s*et-project:(\{[\s\S]*?\})\s*-->\r?\n?")


@dataclass
class SlotRef:
    """One write-back target, re-scanned from the original file at export time."""
    original: str                 # text as the translator sees it
    start: int = -1               # half-open range in the decoded source string
    end: int = -1
    locked: bool = False
    node: Any = None              # lxml element for XML-based formats
    attr: str = "text"            # "text" | "tail"
    escape: str = "none"          # "html" -> entity-escape on write-back


@dataclass
class Block:
    """One translation unit, assembled from a group of SlotRefs."""
    unit_id: str
    doc_id: str
    kind: str
    chapter: str
    order: int
    slots: list[SlotRef] = field(default_factory=list)
    tag: str = ""
    anchors: list[str] = field(default_factory=list)
    note_refs: list[str] = field(default_factory=list)
    tag_insert: int = -1          # where to inject data-et-unit for HTML blocks
    end: int = -1                 # where a separate per-unit translator note goes


def unit_id(doc_index: int, order: int) -> str:
    return f"d{doc_index:03d}-u{order:04d}"


def make_units(blocks: list[Block]) -> list[Unit]:
    return [Unit(
        unit_id=b.unit_id, doc_id=b.doc_id, kind=b.kind, chapter=b.chapter,
        order=b.order,
        slots=[Slot(index=i, original=s.original, locked=s.locked)
               for i, s in enumerate(b.slots)],
        anchors=list(b.anchors), tag=b.tag, note_refs=list(b.note_refs),
    ) for b in blocks]


def build_report() -> dict[str, Any]:
    """Same keys as epub_io.build_epub, so qa.run_checks stays format-agnostic."""
    return {"translated": 0, "downgraded": [], "unparsed": [], "marker_failures": [],
            "image_alts": 0, "image_appendix": 0, "translator_notes": 0,
            "backlinks_added": 0}


def verify_report() -> dict[str, Any]:
    """Same keys as epub_io.verify_epub, so QA never sees a missing-key failure."""
    return {"documents": 1, "entries": 1, "mimetype_ok": True,
            "has_project_marker": False, "image_appendix": False,
            "note_links": 0, "valid_links": 0, "broken_links": [],
            "backlinks": 0, "broken_backlinks": [], "translated_markers": 0,
            "translator_notes": 0, "outline_leak": False, "format_ok": True}


def final_values(unit: Unit) -> tuple[list[str] | None, bool]:
    """Per-slot text that must land in the output. None = leave source as-is.

    Mirrors epub_io._apply_unit: a marker mismatch downgrades the unit to a
    single text slot instead of silently dropping translated content.
    """
    if unit.translation is None:
        return None, False
    seg = unit.translation_segments()
    if set(seg) != {s.index for s in unit.slots}:
        plain = unit.translation_plain()
        first = True
        out: list[str] = []
        for s in unit.slots:
            if s.locked:
                out.append(s.original)
            elif first:
                out.append(plain)
                first = False
            else:
                out.append("\u200b")
        return out, True
    return [s.original if s.locked else seg.get(k, "")
            for k, s in enumerate(unit.slots)], False


def escape_value(slot: SlotRef, value: str) -> str:
    if slot.escape == "html":
        return value.replace("&", "&amp;").replace("<", "&lt;")
    return value


def write_back(blocks: list[Block], ms: Manuscript,
               report: dict[str, Any]) -> list[tuple[int, int, str]]:
    """Compute replacements; also writes XML-node targets in place.

    Returns (start, end, value) triples to be applied right-to-left on the
    decoded source string. Text adapters apply them; XML adapters ignore them.
    """
    replacements: list[tuple[int, int, str]] = []
    for b in blocks:
        u = ms.unit(b.unit_id)
        if u is None:
            continue
        vals, failed = final_values(u)
        if vals is None:
            continue
        if failed:
            report["marker_failures"].append(u.unit_id)
            report["downgraded"].append(u.unit_id)
            u.downgraded = True
        if len(vals) != len(b.slots):
            if u.unit_id not in report["marker_failures"]:
                report["marker_failures"].append(u.unit_id)
            continue
        report["translated"] += 1
        for s, value in zip(b.slots, vals):
            if s.locked:
                continue
            if s.node is not None:
                setattr(s.node, s.attr, value)
            elif s.start >= 0:
                replacements.append((s.start, s.end, escape_value(s, value)))
    return replacements


def apply_replacements(text: str, replacements: list[tuple[int, int, str]],
                       insertions: list[tuple[int, str]] | None = None) -> str:
    """Right-to-left surgery keeps earlier offsets valid.

    Insertions and replacements MUST be applied in one single right-to-left
    pass: applying all insertions first would shift every later replacement.
    """
    ops: list[tuple[int, int, str]] = list(replacements)
    ops += [(pos, pos, fragment) for pos, fragment in (insertions or [])]
    out = text
    for start, end, value in sorted(ops, key=lambda x: (x[0], x[1]), reverse=True):
        out = out[:start] + value + out[end:]
    return out


def _resolve_target_language(book_id: str, ms: Manuscript,
                             target_language: str | None) -> str:
    """Resolve target language: arg -> ms -> stored settings -> zh-Hans."""
    if target_language:
        return languages.normalize_code(target_language)
    attr = getattr(ms, "target_language", None)
    if attr:
        return languages.normalize_code(attr)
    try:
        from .. import store
        settings = store.load_settings(book_id)
        stored = getattr(settings, "target_language", None)
        if stored:
            return languages.normalize_code(stored)
    except Exception:
        pass
    return "zh-Hans"


def marker_payload(book_id: str, ms: Manuscript, fmt: str,
                   target_language: str | None = None) -> dict[str, Any]:
    source_language = languages.normalize_code(
        getattr(ms, "source_language", "en") or "en")
    resolved_target = _resolve_target_language(book_id, ms, target_language)
    return {
        "book_id": book_id,
        "generator": "ebook-translator/stage1",
        "format": fmt,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "source_language": source_language,
        "target_language": resolved_target,
        "unit_count": len(ms.all_units()),
    }


def marker_comment(payload: dict[str, Any]) -> str:
    return "<!-- et-project:" + json.dumps(payload, ensure_ascii=False,
                                           separators=(",", ":")) + " -->"


def read_marker(text: str) -> dict[str, Any]:
    m = MARKER_COMMENT_RE.search(text)
    if not m:
        return {}
    try:
        data = json.loads(m.group(1))
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def strip_marker(text: str) -> str:
    return MARKER_COMMENT_RE.sub("", text)


def decode_bytes(data: bytes, declared: str = "") -> tuple[str, str, bytes]:
    """Return (text, encoding, bom). Encoding is reused verbatim on write-back."""
    if data.startswith(b"\xef\xbb\xbf"):
        # "utf-8-sig" round-trips the BOM through encode_text().
        return data[3:].decode("utf-8", "replace"), "utf-8-sig", b""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace").lstrip("\ufeff"), "utf-16", b""
    candidates = [declared] if declared else []
    candidates += ["utf-8", "gb18030", "big5", "latin-1"]
    for enc in candidates:
        if not enc:
            continue
        try:
            return data.decode(enc), enc, b""
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace"), "utf-8", b""


def encode_text(text: str, encoding: str, bom: bytes = b"") -> bytes:
    low = encoding.lower().replace("_", "-")
    if low == "utf-16":
        return text.encode("utf-16")
    if low == "utf-8-sig":
        return b"\xef\xbb\xbf" + text.encode("utf-8", "replace")
    return bom + text.encode(encoding, "replace")


def html_entity_decode(raw: str) -> str:
    return html_lib.unescape(raw)


def new_manuscript(book_id: str, title: str, source: str, fmt: str,
                   encoding: str = "utf-8", created: str = "") -> Manuscript:
    return Manuscript(
        book_id=book_id, title=title, source_epub=source, opf_path="",
        source_format=fmt, source_encoding=encoding,
        created_at=created or datetime.now().isoformat(timespec="seconds"),
    )


def parse_report(ms: Manuscript, fmt: str, existing_book_id: str = "",
                 unparsed: list[str] | None = None) -> dict[str, Any]:
    return {
        "format": fmt,
        "documents": len(ms.documents),
        "units": len(ms.all_units()),
        "note_links": len(ms.note_links),
        "resolved_note_links": sum(1 for l in ms.note_links if l.note_unit_id),
        "unparsed_documents": unparsed or [],
        "title": ms.title,
        "existing_book_id": existing_book_id,
    }


def document(doc_id: str, path: str, title: str, blocks: list[Block],
             spine_order: int = 0) -> Document:
    return Document(doc_id=doc_id, path=path, title=title,
                    spine_order=spine_order, units=make_units(blocks))
