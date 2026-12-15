"""Structured manuscript: the single source of truth shared by every stage.

A unit is one block-level element of an XHTML document. Its visible text is split
into ordered slots (each element's .text / .tail). Translation only ever rewrites
slot text; tags, attributes, epub:type and href values are never regenerated.
That is what keeps note references, back-links and styling intact.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MARKER_RE = re.compile(r"⟦(\d+)⟧")


@dataclass
class Slot:
    index: int
    original: str
    locked: bool = False


@dataclass
class Unit:
    unit_id: str
    doc_id: str
    kind: str
    chapter: str
    order: int
    slots: list[Slot] = field(default_factory=list)
    anchors: list[str] = field(default_factory=list)
    translation: str | None = None
    status: str = "pending"  # pending | translated | locked | failed | blank
    note_refs: list[str] = field(default_factory=list)
    linked_notes: list[str] = field(default_factory=list)
    downgraded: bool = False
    terms_used: list[dict[str, str]] = field(default_factory=list)
    tag: str = ""
    annotated_names: list[str] = field(default_factory=list)
    # PDF text extraction: page number, bounding box, font size and the
    # original line splits. Other formats leave this empty.
    layout: dict[str, Any] = field(default_factory=dict)

    def is_blank(self) -> bool:
        """Nothing readable in either the source or the translation."""
        return not self.source_plain().strip() and not self.translation_plain().strip()

    def source_marked(self) -> str:
        return "".join(f"⟦{s.index}⟧{s.original}" for s in self.slots)

    def source_plain(self) -> str:
        return "".join(s.original for s in self.slots)

    def translation_segments(self) -> dict[int, str]:
        if self.translation is None:
            return {}
        matches = list(MARKER_RE.finditer(self.translation))
        out: dict[int, str] = {}
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(self.translation)
            out[int(m.group(1))] = self.translation[m.end():end]
        return out

    def translation_plain(self) -> str:
        """Exactly what lands in the EPUB: locked slots always keep their source."""
        if self.translation is None:
            return ""
        seg = self.translation_segments()
        return "".join(s.original if s.locked else seg.get(s.index, "") for s in self.slots)


@dataclass
class NoteLink:
    ref_id: str
    from_doc_id: str
    from_unit_id: str
    href: str
    note_doc_id: str = ""
    note_unit_id: str = ""
    note_anchor: str = ""
    backlink_added: bool = False


@dataclass
class Document:
    doc_id: str
    path: str
    title: str = ""
    spine_order: int = -1
    units: list[Unit] = field(default_factory=list)
    html_title: str = ""


@dataclass
class Manuscript:
    book_id: str
    title: str
    source_epub: str
    opf_path: str
    documents: list[Document] = field(default_factory=list)
    note_links: list[NoteLink] = field(default_factory=list)
    toc: list[dict[str, str]] = field(default_factory=list)
    resources: list[str] = field(default_factory=list)
    title_unit_id: str = ""
    settings: dict[str, Any] = field(default_factory=dict)
    glossary: list[dict[str, Any]] = field(default_factory=list)
    chapter_summaries: dict[str, str] = field(default_factory=dict)
    concepts: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=lambda: {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "requests": 0})
    annotated_names: list[str] = field(default_factory=list)
    created_at: str = ""
    # Source container. Defaults keep projects created before multi-format
    # support loadable without migration.
    source_format: str = "epub"
    source_encoding: str = "utf-8"
    # Source language is persisted with the manuscript so glossary/termbook/QA
    # keep using the right morphology even when called outside a Pipeline.
    source_language: str = "en"
    # PDF parsing stores page/box/font hints; harmless for every other format.
    layout: dict[str, Any] = field(default_factory=dict)
    # Lazy O(1) unit lookup index. Excluded from to_dict()/asdict() and from
    # equality/repr so serialized output stays byte-for-byte identical.
    _unit_index: dict[str, Unit] | None = field(
        default=None, init=False, repr=False, compare=False)

    def all_units(self) -> list[Unit]:
        return [u for d in self.documents for u in d.units]

    def visible_units(self) -> list[Unit]:
        """Reading preview only: blank / whitespace-only units are not displayed."""
        return [u for u in self.all_units() if not u.is_blank()]

    def _total_unit_count(self) -> int:
        return sum(len(d.units) for d in self.documents)

    def invalidate_index(self) -> None:
        """Drop the cached lookup index; it is rebuilt on next ``unit()`` call."""
        self._unit_index = None

    def unit(self, unit_id: str) -> Unit | None:
        index = self._unit_index
        if index is None or len(index) != self._total_unit_count():
            index = {}
            for d in self.documents:
                for u in d.units:
                    index[u.unit_id] = u
            self._unit_index = index
        found = index.get(unit_id)
        if found is None and len(index) != self._total_unit_count():
            # Units were added/removed since the index was built; rebuild once.
            self.invalidate_index()
            return self.unit(unit_id)
        return found

    def document(self, doc_id: str) -> Document | None:
        return next((d for d in self.documents if d.doc_id == doc_id), None)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # asdict() would include the private index; strip it defensively.
        data.pop("_unit_index", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Manuscript":
        documents = [
            Document(
                doc_id=d["doc_id"], path=d["path"], title=d.get("title", ""),
                spine_order=d.get("spine_order", -1),
                units=[Unit(**{**u, "slots": [Slot(**s) for s in u.get("slots", [])]}) for u in d.get("units", [])],
                html_title=d.get("html_title", ""),
            )
            for d in data.get("documents", [])
        ]
        return cls(
            book_id=data["book_id"], title=data.get("title", ""),
            source_epub=data.get("source_epub", ""), opf_path=data.get("opf_path", ""),
            documents=documents,
            note_links=[NoteLink(**n) for n in data.get("note_links", [])],
            toc=data.get("toc", []), resources=data.get("resources", []),
            title_unit_id=data.get("title_unit_id", ""),
            settings=data.get("settings", {}), glossary=data.get("glossary", []),
            chapter_summaries=data.get("chapter_summaries", {}),
            concepts=data.get("concepts", []), usage=data.get("usage", {}),
            annotated_names=data.get("annotated_names", []),
            created_at=data.get("created_at", ""),
            source_format=data.get("source_format", "epub"),
            source_encoding=data.get("source_encoding", "utf-8"),
            source_language=data.get("source_language", "en"),
            layout=data.get("layout", {}) or {},
        )


def save_json(path: Path, data: Any, compact: bool = False) -> None:
    """Atomic-ish JSON write that survives Windows file locks.

    The UI polls task.json while a background thread rewrites it. On Windows,
    os.replace() fails with WinError 5 if a reader briefly holds the destination,
    so we retry and only then fall back to an in-place rewrite. A unique temp
    name also prevents two writers from clobbering each other's temp file.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if compact:
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    else:
        payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(payload, encoding="utf-8")
    try:
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.01 * (attempt + 1))
        path.write_text(payload, encoding="utf-8")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
