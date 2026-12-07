"""M4 文献结构重建：段落、章节、页眉页脚、脚注、阅读顺序校验。

输入是 M2/M3 的 BookLayout（页 → 块 → 行），输出与页无关的结构层：
- paragraphs：跨页段落合并后的段落，保留起止页与来源块；
- chapters：按标题块划分的章节；
- notes：脚注/尾注及其与正文标记的匹配；
- issues：阅读顺序/栏位异常，供复核。

设计原则：只做有证据的结构推断；无法匹配的脚注保留并标记，不制造错误链接。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .model import BookLayout, LayoutBlock, LayoutLine, PageLayout
from .text_normalization import normalize_text, normalize_title
from .toc_parser import TocEntry, parse_toc

_HEADING_TYPES = {"title", "heading"}
_SKIP_TYPES = {"header", "footer", "page_number", "artifact"}
_NOTE_TYPES = {"footnote", "endnote"}
_SENTENCE_END = tuple("。！？.!?；;：:")
_CHAPTER_LIKE = re.compile(r"^\s*(?:CHAPTER|PART|BOOK)\s*[IVXLCDM0-9]+\b", re.I)
_STRUCTURAL_TITLE = re.compile(
    r"^(?:CHAPTER|PART|BOOK|VOLUME|CONTENTS|NOTES|INDEX|APPENDIX|"
    r"序言|前言|导论|目录|目次|附录|索引|第[一二三四五六七八九十百0-9]+[部篇章节卷])",
    re.I)
_MARKER_AT_START = re.compile(
    r"^\s*[\[\(（]?\s*(?:([①-⑳]|\*{1,3}(?!\*)|[†‡§¶°])|([0-9]{1,3}|[ivxlcdmIVXLCDM]{1,6})(?=[.)、:：\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef“”‘’\"'\[\(（\]\)）]|$))\s*[\]\)）]?\s*[.、:：]?\s*")
_BRACKET_MARKER = re.compile(r"[\[\(（]\s*([0-9]{1,3})\s*[\]\)）]")


@dataclass
class Paragraph:
    id: str
    text: str
    page_start: int
    page_end: int
    block_ids: list[str]
    type: str
    chapter_id: str = ""
    confidence: float = 0.0
    merged: bool = False
    source_pdf_page: int = 0
    logical_id: str = ""
    source_pages: list[int] = field(default_factory=list)
    original_text: str = ""
    normalized_text: str = ""
    text_source: str = "ocr"
    text_changes: list[dict] = field(default_factory=list)
    review_required: bool = False
    merge_reason: str = ""
    manual_correction: bool = False

    def to_dict(self) -> dict:
        return {"id": self.id, "text": self.text,
                "page_start": self.page_start, "page_end": self.page_end,
                "block_ids": self.block_ids, "type": self.type,
                "chapter_id": self.chapter_id,
                "confidence": round(self.confidence, 4), "merged": self.merged,
                "source_pdf_page": self.source_pdf_page,
                "logical_id": self.logical_id,
                "source_pages": self.source_pages,
                "original_text": self.original_text,
                "normalized_text": self.normalized_text,
                "text_source": self.text_source,
                "text_changes": self.text_changes,
                "review_required": self.review_required,
                "merge_reason": self.merge_reason,
                "manual_correction": self.manual_correction}


@dataclass
class Chapter:
    id: str
    title: str
    level: int
    page: int
    paragraph_ids: list[str] = field(default_factory=list)
    source_pdf_page: int = 0
    original_title: str = ""
    parent_id: str = ""
    printed_page: int | None = None
    toc_page: int = 0
    toc_confidence: float = 0.0
    entry_type: str = ""
    match_status: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "level": self.level,
                "page": self.page, "source_pdf_page": self.source_pdf_page,
                "original_title": self.original_title,
                "parent_id": self.parent_id,
                "printed_page": self.printed_page,
                "toc_page": self.toc_page,
                "toc_confidence": round(self.toc_confidence, 3),
                "entry_type": self.entry_type,
                "match_status": self.match_status,
                "paragraph_ids": self.paragraph_ids}


@dataclass
class Note:
    id: str
    marker: str
    number: str
    page: int
    block_id: str
    text: str
    paragraph_ids: list[str] = field(default_factory=list)
    matched: bool = False
    source_pdf_page: int = 0
    logical_id: str = ""
    bbox_px: list[float] = field(default_factory=list)
    match_confidence: float = 0.0
    review_status: str = "unmatched"
    match_status: str = "unmatched"
    decision_id: str = ""
    original_text: str = ""
    merged_note_ids: list[str] = field(default_factory=list)
    chapter_id: str = ""
    note_system_id: str = ""
    region_type: str = "footnote"
    line_ids: list[str] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    start_line_id: str = ""
    end_line_id: str = ""
    segmentation_confidence: float = 0.0
    matching_confidence: float = 0.0
    body_reference: list[str] = field(default_factory=list)
    provenance: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"id": self.id, "marker": self.marker, "number": self.number,
                "page": self.page, "block_id": self.block_id, "text": self.text,
                "paragraph_ids": self.paragraph_ids, "matched": self.matched,
                "source_pdf_page": self.source_pdf_page,
                "logical_id": self.logical_id,
                "bbox_px": self.bbox_px,
                "match_confidence": self.match_confidence,
                "review_status": self.review_status,
                "match_status": self.match_status,
                "decision_id": self.decision_id,
                "original_text": self.original_text,
                "merged_note_ids": self.merged_note_ids,
                "chapter_id": self.chapter_id,
                "note_system_id": self.note_system_id,
                "region_type": self.region_type,
                "line_ids": self.line_ids,
                "lines": self.lines,
                "start_line_id": self.start_line_id,
                "end_line_id": self.end_line_id,
                "segmentation_confidence": self.segmentation_confidence,
                "matching_confidence": self.matching_confidence,
                "body_reference": self.body_reference,
                "provenance": self.provenance}


@dataclass
class StructureResult:
    paragraphs: list[Paragraph]
    chapters: list[Chapter]
    notes: list[Note]
    issues: list[dict[str, Any]]
    stats: dict[str, Any]
    toc_entries: list[TocEntry] = field(default_factory=list)
    toc_pages: list[int] = field(default_factory=list)
    overlays: list[Paragraph] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"stats": self.stats,
                "chapters": [chapter.to_dict() for chapter in self.chapters],
                "paragraphs": [paragraph.to_dict() for paragraph in self.paragraphs],
                "notes": [note.to_dict() for note in self.notes],
                "issues": self.issues,
                "toc_entries": [entry.to_dict() for entry in self.toc_entries],
                "toc_pages": self.toc_pages,
                "overlays": [item.to_dict() for item in self.overlays]}


def _column_of(block: LayoutBlock, page: PageLayout) -> int:
    center = (block.bbox_px[0] + block.bbox_px[2]) / 2
    if page.width_px <= 0:
        return 0
    ratio = center / page.width_px
    if ratio < 0.42:
        return 0
    if ratio > 0.58:
        return 2
    return 1


def _reading_order_issues(page: PageLayout, blocks: list[LayoutBlock]) -> list[dict]:
    """Flag pages where MinerU order zigzags columns instead of column-major."""
    if len(blocks) < 3:
        return []
    flow = [block for block in blocks
            if block.type in ("body", "list", "ref_text", "footnote", "endnote")
            and (block.bbox_px[2] - block.bbox_px[0]) <= page.width_px * 0.6
            and (block.text or "").strip()
            and block.bbox_px[1] > page.height_px * 0.08
            and block.bbox_px[3] < page.height_px * 0.94
            and not re.fullmatch(r"\s*(?:\d{1,4}|[ivxlcdmIVXLCDM]{1,7})\s*",
                                 block.text or "")]
    if len(flow) < 3:
        return []
    columns = [_column_of(block, page) for block in flow]
    # Full-width blocks (headings, spanning paragraphs) legitimately sit between
    # columns; their presence makes a strict column-major order meaningless.
    if any(column == 1 for column in columns):
        return []
    counts = {column: columns.count(column) for column in set(columns)}
    # A real two-column page has several blocks in each column; centered
    # title-page fragments must not be mistaken for a column layout.
    if sum(1 for count in counts.values() if count >= 2) < 2:
        return []
    expected = sorted(flow, key=lambda block: (_column_of(block, page),
                                                 block.bbox_px[1], block.bbox_px[0]))
    if [block.id for block in expected] == [block.id for block in flow]:
        return []
    return [{"type": "reading_order", "page": page.pdf_index + 1,
             "detail": "块顺序与栏位顺序不一致"}]


_UNIT_SUFFIX_RE = re.compile(
    r"^\s*(?:[页頁年月日世纪卷册章节版条号多余餘万萬千百亿]|公[升顷亩里斤]|厘米|毫米|至\s*\d)")


def _marker_of(text: str) -> str:
    raw = text or ""
    match = _MARKER_AT_START.match(raw)
    if not match:
        return ""
    value = match.group(1) or match.group(2) or ""
    if value.isdigit() and not re.match(r"^\s*[\[\(（]", raw):
        if _UNIT_SUFFIX_RE.match(raw[match.end():]):
            return ""
    return value


def _normalize_note_text(note: Note) -> None:
    raw = note.text.strip()
    if not note.original_text:
        note.original_text = raw
    marker = _marker_of(raw)
    if not marker:
        return
    match = _MARKER_AT_START.match(raw)
    if match:
        note.text = raw[match.end():].strip()
        note.marker = marker


def _continuation_evidence(previous: Note, note: Note) -> bool:
    """Only join unmarked fragments when the text boundary itself supports it."""
    first = str(note.original_text or note.text).lstrip()
    last = str(previous.original_text or previous.text).rstrip()
    if not first or not last:
        return False
    # A lower-case or punctuation-led first line is a continuation cue.
    if first[0].islower() or first[0] in ".,;:，。；：、…-—)":
        return True
    # A hyphen at the previous line end is a strong continuation cue.
    if last.endswith("-"):
        return True
    return False


_INLINE_SECOND_NOTE = re.compile(
    r"([。！？!?])\s*(\*{1,3}(?!\*)|[①-⑳])(?=\s*[\u4e00-\u9fffA-Za-z0-9])")


def _line_bbox(line: dict) -> tuple[float, float, float, float] | None:
    box = line.get("bbox_px")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        return (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    except (TypeError, ValueError):
        return None


def _is_marker_only_line(line: dict) -> bool:
    text = str(line.get("text") or "").strip()
    if not text:
        return False
    match = _MARKER_AT_START.match(text)
    return bool(match) and match.end() == len(text)


def _same_2d_row(m_box: tuple[float, float, float, float],
                 t_box: tuple[float, float, float, float]) -> bool:
    if t_box[0] < m_box[0] - 20.0:
        return False
    inter = max(0.0, min(m_box[3], t_box[3]) - max(m_box[1], t_box[1]))
    shorter = max(1.0, min(m_box[3] - m_box[1], t_box[3] - t_box[1]))
    if inter / shorter >= 0.35:
        return True
    m_cy = (m_box[1] + m_box[3]) / 2.0
    t_cy = (t_box[1] + t_box[3]) / 2.0
    return abs(m_cy - t_cy) <= max(12.0, 0.75 * max(m_box[3] - m_box[1], t_box[3] - t_box[1]))


_HANGING_REF_RE = re.compile(r"^\s*参看(?:第\s*\d+|《)")
_STANDALONE_PAGE_REF_RE = re.compile(
    r"^\s*参看第\s*[0-9一二三四五六七八九十百—一\-~～、\s]+[頁页][。.!]?\s*$")
_CLOSED_NOTE_TAIL_RE = re.compile(
    r"(?:譯者）|译者）|譯者\)|译者\)|原注）|原注\)|编者注）|編者注）|原编者注）|原編者注）)\s*$")


def _is_tiny_hanging_glyph(line: dict) -> bool:
    """True when a tiny <=45x45px 1-char OCR box is likely a misread '*'."""
    text = str(line.get("text") or "").strip()
    if len(text) != 1 or _marker_of(text):
        return False
    box = _line_bbox(line)
    if box is None:
        return False
    return (box[2] - box[0]) <= 45.0 and (box[3] - box[1]) <= 45.0


def _reorder_hanging_markers(lines: list[dict]) -> list[dict]:
    """Place a hanging marker-only line before the text line on the same 2D row."""
    if len(lines) < 2:
        return lines
    ordered = list(lines)
    i = 1
    while i < len(ordered):
        cur = ordered[i]
        prev = ordered[i - 1]
        cur_box = _line_bbox(cur)
        prev_box = _line_bbox(prev)
        if (cur_box is not None and prev_box is not None
                and _same_2d_row(cur_box, prev_box)):
            if _is_marker_only_line(cur) and not _marker_of(str(prev.get("text") or "")):
                ordered[i - 1], ordered[i] = cur, prev
                i += 2
                continue
            if (_is_tiny_hanging_glyph(cur)
                    and cur_box[2] <= prev_box[0] + 25.0
                    and _HANGING_REF_RE.match(str(prev.get("text") or ""))):
                cur.setdefault("raw_ocr_text", cur.get("text", ""))
                cur["text"] = "*"
                ordered[i - 1], ordered[i] = cur, prev
                i += 2
                continue
        i += 1
    return ordered


def _split_multi_marker_notes(notes: list[Note]) -> list[Note]:
    """Split a block that contains more than one marker-led note.

    Handles 2D hanging marker-only lines (paired with their row text line),
    marker-led lines, and inline second notes after sentence-end punctuation.
    """
    result: list[Note] = []
    for note in notes:
        lines = _reorder_hanging_markers(note.lines or [])
        # Build (line_dict, text_segment) entries to allow inline splits
        # without ever deleting or altering the original line dicts.
        segments: list[tuple[dict, str]] = []
        for line in lines:
            raw_text = str(line.get("text", ""))
            cursor = 0
            found_inline = False
            for match in _INLINE_SECOND_NOTE.finditer(raw_text):
                cut = match.start(2)
                if cut > cursor:
                    found_inline = True
                    segments.append((line, raw_text[cursor:cut].rstrip()))
                    cursor = cut
            if found_inline:
                if cursor < len(raw_text):
                    segments.append((line, raw_text[cursor:].lstrip()))
            else:
                segments.append((line, raw_text))

        marker_indexes = []
        for index, (_, seg_text) in enumerate(segments):
            mk = _marker_of(seg_text)
            if not mk:
                continue
            if mk.isdigit() and index > 0:
                prev_tail = segments[index - 1][1].rstrip()
                if prev_tail.endswith(("第", "一", "—", "-", "～", "~")):
                    continue
            marker_indexes.append(index)
        computed_starts: list[int] = []
        for index in marker_indexes:
            start = index
            seg_line, seg_text = segments[index]
            match = _MARKER_AT_START.match(seg_text)
            remainder = seg_text[match.end():].strip() if match else ""
            paired_with_next = False
            if not remainder and index + 1 < len(segments):
                c_box = _line_bbox(seg_line)
                n_box = _line_bbox(segments[index + 1][0])
                if c_box is not None and n_box is not None and _same_2d_row(c_box, n_box):
                    paired_with_next = True
            if (not remainder and not paired_with_next
                    and index > 0 and not _marker_of(segments[index - 1][1])):
                start = index - 1
            computed_starts.append(max(0, start))

        # Split trailing `参看第...頁。` after a closed translator/editor note as a `*` note.
        for index in range(1, len(segments)):
            if index in computed_starts:
                continue
            seg_text = segments[index][1]
            prev_text = segments[index - 1][1]
            if (_STANDALONE_PAGE_REF_RE.match(seg_text)
                    and _CLOSED_NOTE_TAIL_RE.search(prev_text)):
                computed_starts.append(index)
        computed_starts = sorted(set(computed_starts))

        has_unmarked_prefix = False
        if computed_starts and computed_starts[0] > 0:
            s0 = computed_starts[0]
            idx0 = marker_indexes[0] if marker_indexes else s0
            mk0 = _marker_of(segments[idx0][1])
            prev_tail = segments[s0 - 1][1].rstrip()
            if (mk0 in {"**", "***"}
                    or ("②" <= mk0 <= "⑳")
                    or _STANDALONE_PAGE_REF_RE.match(segments[s0][1])
                    or prev_tail.endswith(("。", "！", "？", ".", "!", "?",
                                           "译者", "譯者", "原注", "编者注", "編者注"))):
                has_unmarked_prefix = True
            else:
                computed_starts[0] = 0

        starts = sorted(set(([0] if has_unmarked_prefix else []) + computed_starts))
        if len(starts) < 2:
            if lines is not note.lines and lines != note.lines:
                note.lines = lines
                note.line_ids = [line.get("line_id", "") for line in lines]
                note.start_line_id = note.line_ids[0] if note.line_ids else ""
                note.end_line_id = note.line_ids[-1] if note.line_ids else ""
            result.append(note)
            continue

        for group_index, start in enumerate(starts):
            end = starts[group_index + 1] if group_index + 1 < len(starts) else len(segments)
            seg_group = segments[start:end]
            if not seg_group:
                continue
            group_lines: list[dict] = []
            seen_ids: set[int] = set()
            for line_obj, _ in seg_group:
                if id(line_obj) not in seen_ids:
                    seen_ids.add(id(line_obj))
                    group_lines.append(line_obj)
            # Reconstruct text; if first segment is marker-only, join with space to next segment.
            seg_texts = [t.strip() for _, t in seg_group if t.strip()]
            if len(seg_texts) >= 2 and _is_marker_only_line({"text": seg_texts[0]}):
                raw = f"{seg_texts[0]} {seg_texts[1]}"
                if len(seg_texts) > 2:
                    raw = raw + "\n" + "\n".join(seg_texts[2:])
            else:
                raw = "\n".join(seg_texts).strip()
            # Strictly take leading marker of this group's reconstructed text.
            marker = _marker_of(raw)
            if not marker:
                marker = next((_marker_of(t) for _, t in seg_group if _marker_of(t)), "")
            if not marker and _STANDALONE_PAGE_REF_RE.match(raw):
                marker = "*"
            if has_unmarked_prefix and group_index == 0:
                effective_marker = ""
            else:
                effective_marker = marker or note.marker
            new_id = note.id if group_index == 0 else f"{note.id}-m{group_index + 1}"
            result.append(Note(
                id=new_id, marker=effective_marker,
                number=effective_marker or note.number, page=note.page,
                block_id=note.block_id, text=raw,
                original_text=raw,
                source_pdf_page=note.source_pdf_page,
                logical_id=note.logical_id, bbox_px=list(note.bbox_px),
                review_status=note.review_status, region_type=note.region_type,
                note_system_id=note.note_system_id,
                line_ids=[line.get("line_id", "") for line in group_lines],
                lines=group_lines,
                start_line_id=group_lines[0].get("line_id", ""),
                end_line_id=group_lines[-1].get("line_id", ""),
                segmentation_confidence=0.60,
                provenance={"builder": "multi_marker_split",
                            "parent_note_id": note.id},
            ))
    return result


_NOTE_COMPLETED_END = (
    "。", "！", "？", ".", "!", "?", "”", "’",
    "译者", "譯者", "原注", "编者注", "編者注",
)
_ATTRIBUTION_ONLY_RE = re.compile(
    r"^\s*[-—一]*\s*(?:译者|譯者|原注|黑格尔原注|原编者注|原編者注|编者注|編者注)[。.]?\s*$")
_IMPLIED_REF_NOTE_RE = re.compile(r"^\s*参看(?:第\s*[0-9一二三四五六七八九十百]+|《)")


def _merge_note_fragments(notes: list[Note], manual_groups: list[list[str]] | None = None) -> list[Note]:
    """Merge notes only with explicit continuation evidence or a manual group.

    Handles both same-page fragments (including detached attribution signatures
    like ``——譯者``) and cross-page footnote overflow where page P's last
    footnote ends mid-sentence and page P+1's first footnote has no marker.
    """
    group_of: dict[str, int] = {}
    for index, group in enumerate(manual_groups or []):
        for block_id in group:
            group_of[str(block_id)] = index
    merged: list[Note] = []
    seen_pages: set[int] = set()
    for note in notes:
        _normalize_note_text(note)
        first_on_page = note.page not in seen_pages
        seen_pages.add(note.page)
        note_unmarked = (
            not _marker_of(note.original_text)
            and (not note.marker or bool(re.fullmatch(r"n\d+", str(note.marker))))
            and not _IMPLIED_REF_NOTE_RE.match(note.text or "")
        )
        if merged:
            previous = merged[-1]
            prev_last_page = int((previous.provenance or {}).get("last_page", previous.page) or previous.page)
            if note.page == prev_last_page:
                same_manual_group = (str(previous.block_id) in group_of
                                     and group_of.get(str(previous.block_id))
                                     == group_of.get(str(note.block_id)))
                no_markers = (not _marker_of(note.original_text)
                              and not _marker_of(previous.original_text))
                is_attr = note_unmarked and bool(_ATTRIBUTION_ONLY_RE.match(note.text or ""))
                if same_manual_group or is_attr or (no_markers and _continuation_evidence(previous, note)):
                    previous.text = f"{previous.text.rstrip()} {note.text.lstrip()}"
                    previous.original_text = (
                        f"{previous.original_text.rstrip()} {note.original_text.lstrip()}")
                    previous.merged_note_ids.append(note.id)
                    previous.line_ids.extend(note.line_ids)
                    previous.lines.extend(note.lines)
                    previous.end_line_id = note.end_line_id or previous.end_line_id
                    previous.segmentation_confidence = min(
                        previous.segmentation_confidence or 0.8, 0.65)
                    previous.provenance = dict(previous.provenance)
                    previous.provenance["merge_child"] = note.id
                    continue
            elif first_on_page and note.page == prev_last_page + 1 and note_unmarked:
                prev_tail = (previous.text or "").rstrip()
                prev_incomplete = bool(prev_tail) and not prev_tail.endswith(_NOTE_COMPLETED_END)
                is_attr = bool(_ATTRIBUTION_ONLY_RE.match(note.text or ""))
                if prev_incomplete or is_attr:
                    previous.text = _join_text(previous.text.rstrip(), note.text.lstrip())
                    previous.original_text = (
                        f"{previous.original_text.rstrip()}\n{note.original_text.lstrip()}")
                    previous.merged_note_ids.append(note.id)
                    previous.line_ids.extend(note.line_ids)
                    previous.lines.extend(note.lines)
                    previous.end_line_id = note.end_line_id or previous.end_line_id
                    previous.segmentation_confidence = min(
                        previous.segmentation_confidence or 0.8, 0.70)
                    previous.provenance = dict(previous.provenance)
                    cont_pages = list(previous.provenance.get("continuation_pages", []))
                    if note.page not in cont_pages:
                        cont_pages.append(note.page)
                    previous.provenance["continuation_pages"] = cont_pages
                    previous.provenance["last_page"] = note.page
                    previous.provenance["cross_page_merge_child"] = note.id
                    continue
        merged.append(note)
    return merged


def _join_text(left: str, right: str) -> str:
    """Join a paragraph split across pages without losing a Latin word gap."""
    if left.endswith("-") and right[:1].islower():
        return left[:-1] + right
    if (left and right and left[-1].isascii() and left[-1].isalnum()
            and right[0].isascii() and right[0].isalnum()):
        return left + " " + right
    return left + right


def _ends_sentence(text: str) -> bool:
    return text.rstrip().endswith(_SENTENCE_END) or text.rstrip().endswith("-")


def _starts_new_paragraph(text: str) -> bool:
    stripped = text.lstrip()
    return bool(stripped) and (stripped[0].isupper() or stripped[0].isdigit())


def _normalized_heading(text: str) -> str:
    return " ".join((text or "").split()).lower()


def _is_major_heading(block: LayoutBlock, text: str) -> bool:
    match_text = " ".join(text.split())
    if block.type == "title":
        return bool(_STRUCTURAL_TITLE.match(match_text))
    return bool(_STRUCTURAL_TITLE.match(match_text))




_STAMP_HINT = re.compile(r"藏书|图书|馆|中央|学院|藏|★|☆")
_OVERLAY_PUNCT = tuple("。！？；")




def _chapter_roman(title: str) -> str:
    match = re.match(r"^(?:CHAPTER|第)?\s*([IVXLC]+)(?=\b|$)", title.strip(), re.I)
    return match.group(1).upper() if match else ""



_PART_WORDS = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4,
               "FIVE": 5, "SIX": 6, "SEVEN": 7, "EIGHT": 8,
               "NINE": 9, "TEN": 10}
_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}


def _part_number(title: str) -> int:
    match = re.search(r"PART\s*([IVXLC]+|[A-Z]+)", title.strip(), re.I)
    if not match:
        return 99
    token = match.group(1).upper()
    if token in _PART_WORDS:
        return _PART_WORDS[token]
    if token in _ROMAN_VALUES:
        return _ROMAN_VALUES[token]
    if all(ch in _ROMAN_VALUES for ch in token):
        total = 0
        for ch in token:
            value = _ROMAN_VALUES[ch]
            total = total - value if total < value else total + value
        return total or 99
    return 99


def _normalize_toc_tree(entries: list[TocEntry], chapters: list[Chapter],
                        paragraphs: list[Paragraph]) -> None:
    """Repair OCR TOC order/parents using actual chapter and paragraph pages."""
    if not entries:
        return
    chapter_by_id = {chapter.id: chapter for chapter in chapters}
    paragraph_by_id = {paragraph.id: paragraph for paragraph in paragraphs}
    part_chapters = sorted(
        [chapter for chapter in chapters
         if chapter.level == 1 and chapter.title.strip().upper().startswith("PART")],
        key=lambda chapter: chapter.page)
    part_entries = [entry for entry in entries if entry.entry_type == "part"]
    part_entries.sort(key=lambda entry: (_part_number(entry.title),
                                         entries.index(entry)))
    for index, entry in enumerate(entries):
        if not entry.parent_id_ocr:
            entry.parent_id_ocr = entry.parent_id
    part_by_page: list[tuple[int, TocEntry]] = []
    for entry, chapter in zip(part_entries, part_chapters):
        entry.parent_id = ""
        entry.chapter_id = chapter.id
        entry.paragraph_id = ""
        entry.match_status = "matched_part"
        entry.sort_page = chapter.page
        part_by_page.append((chapter.page, entry))
    if not part_by_page and part_entries:
        part_by_page = [(entry.sort_page or entry.page, entry) for entry in part_entries]

    def part_for_page(page: int) -> TocEntry | None:
        chosen = None
        for start, entry in part_by_page:
            if page >= start:
                chosen = entry
        return chosen

    chapter_entry_by_id: dict[str, TocEntry] = {}
    for entry in entries:
        if entry.entry_type == "part" or entry.paragraph_id:
            continue
        chapter = chapter_by_id.get(entry.chapter_id)
        if chapter is not None and chapter.id not in chapter_entry_by_id:
            chapter_entry_by_id[chapter.id] = entry

    for entry in entries:
        if entry.entry_type == "part":
            continue
        chapter = chapter_by_id.get(entry.chapter_id)
        target_page = 0
        if entry.paragraph_id:
            paragraph = paragraph_by_id.get(entry.paragraph_id)
            if paragraph is not None:
                if paragraph.chapter_id in chapter_by_id:
                    chapter = chapter_by_id[paragraph.chapter_id]
                    entry.chapter_id = chapter.id
                target_page = paragraph.page_start
            else:
                entry.paragraph_id = ""
        if chapter is None:
            entry.parent_id = ""
            entry.sort_page = target_page or entry.page
            continue
        if not target_page:
            target_page = chapter.page
        entry.sort_page = target_page
        part = part_for_page(chapter.page)
        if entry.paragraph_id and chapter.id in chapter_entry_by_id:
            entry.parent_id = chapter_entry_by_id[chapter.id].id
        elif part is not None:
            entry.parent_id = part.id
        else:
            entry.parent_id = ""

    ordered = sorted(
        entries,
        key=lambda entry: (
            entry.sort_page or entry.page,
            0 if entry.entry_type == "part" else
            1 if not entry.paragraph_id else 2,
            paragraph_by_id.get(entry.paragraph_id).page_start
            if entry.paragraph_id in paragraph_by_id else 0,
            entries.index(entry),
        ))
    for index, entry in enumerate(ordered, 1):
        entry.sort_seq = index


def _title_key(text: str) -> str:
    value = normalize_text(text).text.lower()
    value = re.sub(r"^(?:chapter|part|book|volume)\s*[ivxlcdm0-9]*[.)、:：\s-]*",
                   "", value)
    value = re.sub(r"^[ivxlcdm]+[.)、:：\s-]+", "", value)
    value = re.sub(r"^\d{1,3}[.)、:：\s-]+", "", value)
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", value)




_TOP_TOC = re.compile(
    r"^(?:[IVXLC]+[.)、]|CHAPTER\b|第[一二三四五六七八九十百0-9]+章|"
    r"NOTES?\b|INDEX\b|CONTENTS?\b)", re.I)


def _is_top_toc_entry(entry: TocEntry) -> bool:
    return bool(_TOP_TOC.match(entry.title.strip()))


def _printed_page_index(book: BookLayout) -> dict[int, int]:
    """Best-effort printed page -> logical page map from OCR page labels."""
    labels: dict[int, int] = {}
    for page in book.pages:
        for block in page.blocks:
            if block.type not in ("page_number", "header", "footer"):
                continue
            match = re.search(r"\d{1,4}", block.text or "")
            if not match:
                continue
            printed = int(match.group(0))
            logical = page.pdf_index + 1
            if 1 <= printed <= 500 and printed not in labels:
                labels[printed] = logical
    # Fill consecutive gaps between two observed labels.
    items = sorted(labels.items(), key=lambda item: item[1])
    for (left_label, left_page), (right_label, right_page) in zip(items, items[1:]):
        if right_page <= left_page:
            continue
        if right_label - left_label == right_page - left_page:
            for step in range(1, right_page - left_page):
                labels.setdefault(left_label + step, left_page + step)
    # Extrapolate the nearest labelled body pages backwards/forwards.
    if items:
        base_label, base_page = items[-1]
        for page_index in range(1, base_page):
            labels.setdefault(base_label - (base_page - page_index), page_index)
    return labels


def _page_offset(book: BookLayout) -> int:
    """Most common (logical page - printed Arabic page) from page headers."""
    from collections import Counter
    offsets: list[int] = []
    for page in book.pages:
        for block in page.blocks:
            if block.type not in ("page_number", "header", "footer"):
                continue
            match = re.search(r"\d{1,4}", block.text or "")
            if not match:
                continue
            printed = int(match.group(0))
            if 1 <= printed <= 500:
                offsets.append((page.pdf_index + 1) - printed)
    return Counter(offsets).most_common(1)[0][0] if offsets else 0

def _overlay_kind(block: LayoutBlock, page: PageLayout, text: str) -> str:
    """Conservative overlay evidence; never used as the only source of truth."""
    normalized = " ".join(text.split())
    if not normalized:
        return ""
    first_page_title = page.pdf_index == 0 and block.type == "title"
    if first_page_title:
        return ""
    if block.type == "title" and not _is_major_heading(block, normalized):
        # 全大写短标题更像节标题；只有带印章线索/居中覆盖证据才进入 overlay。
        if normalized.isascii() and normalized.upper() == normalized and len(normalized) <= 80:
            return ""
        return "title_uncertain"
    if (len(normalized) <= 40
            and not normalized.endswith(_OVERLAY_PUNCT)
            and _STAMP_HINT.search(normalized)
            and page.width_px > 0 and page.height_px > 0):
        center_x = ((block.bbox_px[0] + block.bbox_px[2]) / 2) / page.width_px
        center_y = ((block.bbox_px[1] + block.bbox_px[3]) / 2) / page.height_px
        if 0.15 <= center_x <= 0.85 and 0.08 <= center_y <= 0.92:
            return "stamp"
    return ""



def _overlay_lines(block: LayoutBlock, page: PageLayout) -> list[LayoutLine]:
    """Detect a stamp/overlay line embedded inside a normal body block."""
    if block.type != "body" or len(block.lines) < 4 or page.width_px <= 0:
        return []
    heights = sorted(max(1.0, line.bbox_px[3] - line.bbox_px[1])
                     for line in block.lines)
    median = heights[len(heights) // 2] if heights else 1.0
    found: list[LayoutLine] = []
    for line in block.lines:
        text = (line.text or "").strip()
        if not text or len(text) > 24 or not _STAMP_HINT.search(text):
            continue
        height = max(1.0, line.bbox_px[3] - line.bbox_px[1])
        center_x = ((line.bbox_px[0] + line.bbox_px[2]) / 2) / page.width_px
        if height < median * 1.35 or not 0.30 <= center_x <= 0.70:
            continue
        if text.endswith(_OVERLAY_PUNCT):
            continue
        found.append(line)
    return found


def _stable_id(prefix: str, page: PageLayout, block: LayoutBlock) -> str:
    logical = page.logical_id or f"L{page.pdf_index + 1:04d}"
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", str(block.id)).strip("-") or "block"
    return f"{prefix}-{logical}-{safe}"
def _note_line_id(page: PageLayout, block: LayoutBlock, line: LayoutLine) -> str:
    value = "|".join([
        page.logical_id or f"L{page.pdf_index + 1:04d}",
        str(block.id),
        ",".join(f"{v:.2f}" for v in line.bbox_px),
        " ".join((line.text or "").split()),
    ])
    return "ln-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _note_family(marker: str) -> str:
    if marker in {"*", "**", "***", "†", "‡", "§", "¶", "°", "※", '"', "'", "′"}:
        return "symbol"
    if marker and all("①" <= ch <= "⑳" for ch in marker):
        return "circled"
    if marker.isdigit():
        return "numeric"
    if marker and all(ch in "ivxlcdmIVXLCDM" for ch in marker):
        return "roman"
    if marker and all(ch.isalpha() for ch in marker):
        return "alpha"
    return "unknown"


def build_structure(book: BookLayout, *, merge_cross_page: bool = True,
                    manual_note_merges: list[list[str]] | None = None) -> StructureResult:
    paragraphs: list[Paragraph] = []
    chapters: list[Chapter] = []
    notes: list[Note] = []
    overlays: list[Paragraph] = []
    issues: list[dict] = []
    headers_removed = 0
    footnotes_seen = 0
    current_chapter: Chapter | None = None
    toc = parse_toc(book)
    toc_pages = toc.pages

    # Repeated top-of-page headings are running heads, not chapters.
    heading_counts: dict[str, int] = {}
    for page in book.pages:
        for block in page.blocks:
            if block.type in _HEADING_TYPES and block.lines:
                key = _normalized_heading(block.text)
                if key and len(key) <= 80:
                    heading_counts[key] = heading_counts.get(key, 0) + 1

    major_present = any(
        block.type in _HEADING_TYPES and block.lines
        and _is_major_heading(block, block.text)
        and heading_counts.get(_normalized_heading(block.text), 0) < 3
        for page in book.pages for block in page.blocks)
    has_title_text = any(block.type == "title" and (block.text or "").strip()
                       for page in book.pages for block in page.blocks)
    fallback_major = not major_present and not has_title_text

    for page in book.pages:
        blocks = sorted(page.blocks, key=lambda block: block.order)
        for block in blocks:
            if block.type in ("header", "footer"):
                clean_text = (block.text or "").replace("\n", "").strip()
                if len(clean_text) > 45 and any(p in clean_text for p in "，。；、：！？"):
                    block.type = "body"
        issues.extend(_reading_order_issues(page, blocks))
        body_blocks = [block for block in blocks if block.type not in _SKIP_TYPES]
        headers_removed += sum(1 for block in blocks if block.type in _SKIP_TYPES)
        source_page = int(page.source_pdf_page or page.pdf_index + 1)
        logical_id = page.logical_id or f"L{page.pdf_index + 1:04d}"

        if page.pdf_index + 1 in toc_pages:
            for block in body_blocks:
                text = (block.text or "").strip()
                if not text:
                    continue
                normalized = (normalize_title(text) if block.type in _HEADING_TYPES
                              else normalize_text(text))
                paragraphs.append(Paragraph(
                    id=_stable_id("p", page, block), text=normalized.text,
                    page_start=page.pdf_index + 1, page_end=page.pdf_index + 1,
                    block_ids=[block.id], type="toc", chapter_id="",
                    confidence=block.confidence, source_pdf_page=source_page,
                    logical_id=logical_id, source_pages=[source_page],
                    original_text=text, normalized_text=normalized.text,
                    text_source=("normalized" if normalized.changed else "ocr"),
                    text_changes=normalized.changes,
                    review_required=normalized.review_required))
            continue

        for block in body_blocks:
            if not block.lines:
                continue
            text = block.text.strip()
            stamp_lines = _overlay_lines(block, page)
            if stamp_lines:
                for line_index, line in enumerate(stamp_lines, 1):
                    stamp_text = (line.text or "").strip()
                    normalized = normalize_text(stamp_text)
                    overlay = Paragraph(
                        id=f"{_stable_id('p', page, block)}-o{line_index}",
                        text=normalized.text,
                        page_start=page.pdf_index + 1, page_end=page.pdf_index + 1,
                        block_ids=[block.id], type="unknown_overlay", chapter_id="",
                        confidence=line.score, source_pdf_page=source_page,
                        logical_id=logical_id, source_pages=[source_page],
                        original_text=stamp_text, normalized_text=normalized.text,
                        text_source=("normalized" if normalized.changed else "ocr"),
                        text_changes=normalized.changes, review_required=True)
                    overlay.merge_reason = "embedded_stamp_line"
                    overlays.append(overlay)
                    issues.append({"type": "unknown_overlay",
                                   "page": page.pdf_index + 1,
                                   "id": overlay.id, "kind": "embedded_stamp_line",
                                   "text": stamp_text[:120],
                                   "bbox": list(line.bbox_px)})
                text = "\n".join(line.text for line in block.lines
                                 if line not in stamp_lines).strip()
            if not text:
                continue
            overlay_kind = _overlay_kind(block, page, text)
            if overlay_kind and block.type not in _NOTE_TYPES:
                normalized = (normalize_title(text) if block.type in _HEADING_TYPES
                              else normalize_text(text))
                overlay = Paragraph(
                    id=_stable_id("p", page, block), text=normalized.text,
                    page_start=page.pdf_index + 1, page_end=page.pdf_index + 1,
                    block_ids=[block.id], type="unknown_overlay", chapter_id="",
                    confidence=block.confidence, source_pdf_page=source_page,
                    logical_id=logical_id, source_pages=[source_page],
                    original_text=text, normalized_text=normalized.text,
                    text_source=("normalized" if normalized.changed else "ocr"),
                    text_changes=normalized.changes, review_required=True)
                overlays.append(overlay)
                issues.append({"type": "unknown_overlay", "page": page.pdf_index + 1,
                               "id": overlay.id, "kind": overlay_kind,
                               "text": text[:120], "bbox": block.bbox_px})
                continue
            if block.type in _NOTE_TYPES:
                footnotes_seen += 1
                marker = _marker_of(text) or f"n{footnotes_seen}"
                note_lines = [{
                    "line_id": _note_line_id(page, block, line),
                    "text": line.text,
                    "bbox_px": list(line.bbox_px),
                    "score": line.score,
                    "order": line.order,
                } for line in block.lines]
                notes.append(Note(
                    id=_stable_id("note", page, block), marker=marker, number=marker,
                    page=page.pdf_index + 1, block_id=block.id, text=text,
                    source_pdf_page=source_page, logical_id=logical_id,
                    bbox_px=list(block.bbox_px), review_status="unmatched",
                    region_type=block.type,
                    note_system_id=f"{_note_family(marker)}:unscoped",
                    line_ids=[item["line_id"] for item in note_lines],
                    lines=note_lines,
                    start_line_id=note_lines[0]["line_id"] if note_lines else "",
                    end_line_id=note_lines[-1]["line_id"] if note_lines else "",
                    segmentation_confidence=0.80,
                    provenance={"builder": "structure", "block_type": block.type},
                ))
                continue
            chapter_like = bool(_CHAPTER_LIKE.match(text)) and len(text) < 120
            first_page_title = page.pdf_index == 0 and block.type == "title"
            if block.type in _HEADING_TYPES or chapter_like:
                key = _normalized_heading(text)
                count = heading_counts.get(key, 0)
                top = block.bbox_px[1] < page.height_px * 0.12
                if count >= 3 and (top or text.isupper()) and not first_page_title:
                    headers_removed += 1
                    continue
                if (count >= 2 and text.isupper() and len(text) < 60
                        and not first_page_title):
                    headers_removed += 1
                    continue
                if current_chapter and key == _normalized_heading(current_chapter.title):
                    continue
                major = (_is_major_heading(block, text) or chapter_like
                         or first_page_title or fallback_major)
                if major and len(text.replace("\n", "")) >= 3:
                    current_chapter = Chapter(
                        id=_stable_id("ch", page, block), title=text,
                        level=1, page=page.pdf_index + 1, source_pdf_page=source_page)
                    chapters.append(current_chapter)
                    paragraph = Paragraph(
                        id=_stable_id("p", page, block), text=text,
                        page_start=page.pdf_index + 1, page_end=page.pdf_index + 1,
                        block_ids=[block.id], type="heading",
                        chapter_id=current_chapter.id,
                        confidence=block.confidence,
                        source_pdf_page=source_page, logical_id=logical_id,
                        source_pages=[source_page])
                    paragraphs.append(paragraph)
                    current_chapter.paragraph_ids.append(paragraph.id)
                    continue
                # Minor heading: keep as a section heading inside the chapter.
                paragraph = Paragraph(
                    id=_stable_id("p", page, block), text=text,
                    page_start=page.pdf_index + 1, page_end=page.pdf_index + 1,
                    block_ids=[block.id], type="heading",
                    chapter_id=current_chapter.id if current_chapter else "",
                    confidence=block.confidence,
                    source_pdf_page=source_page, logical_id=logical_id,
                    source_pages=[source_page])
                paragraphs.append(paragraph)
                if current_chapter:
                    current_chapter.paragraph_ids.append(paragraph.id)
                continue

            paragraph = Paragraph(
                id=_stable_id("p", page, block), text=text,
                page_start=page.pdf_index + 1, page_end=page.pdf_index + 1,
                block_ids=[block.id], type=block.type,
                chapter_id=current_chapter.id if current_chapter else "",
                confidence=block.confidence,
                source_pdf_page=source_page, logical_id=logical_id,
                source_pages=[source_page], review_required=bool(stamp_lines))
            paragraphs.append(paragraph)
            if current_chapter:
                current_chapter.paragraph_ids.append(paragraph.id)

    merged = 0
    if merge_cross_page:
        merged_paragraphs: list[Paragraph] = []
        for paragraph in paragraphs:
            previous = merged_paragraphs[-1] if merged_paragraphs else None
            if (previous is not None and paragraph.page_start == previous.page_end + 1
                    and paragraph.type == "body" and previous.type == "body"
                    and not _ends_sentence(previous.text)
                    and not _starts_new_paragraph(paragraph.text)):
                previous.text = _join_text(previous.text, paragraph.text)
                previous.page_end = paragraph.page_end
                previous.block_ids.extend(paragraph.block_ids)
                previous.merged = True
                previous.confidence = min(previous.confidence, paragraph.confidence)
                if paragraph.source_pdf_page not in previous.source_pages:
                    previous.source_pages.append(paragraph.source_pdf_page)
                merged += 1
                continue
            merged_paragraphs.append(paragraph)
        paragraphs = merged_paragraphs

    # Same-page continuation: a stamp/overlay or OCR block split can create two
    # body blocks that are one natural paragraph. Merge only with geometric
    # evidence; a sentence end or a new capitalized/numbered start blocks it.
    same_page_merged = 0
    page_by_number = {page.pdf_index + 1: page for page in book.pages}
    block_map: dict[tuple[int, str], LayoutBlock] = {}
    for page in book.pages:
        for block in page.blocks:
            block_map[(page.pdf_index + 1, block.id)] = block
    merged_same: list[Paragraph] = []
    for paragraph in paragraphs:
        previous = merged_same[-1] if merged_same else None
        if (previous is not None
                and previous.page_start == previous.page_end == paragraph.page_start == paragraph.page_end
                and previous.type == paragraph.type == "body"
                and previous.chapter_id == paragraph.chapter_id
                and not _ends_sentence(previous.text)
                and not _starts_new_paragraph(paragraph.text)):
            page = page_by_number.get(paragraph.page_start)
            previous_block = block_map.get(
                (previous.page_start, previous.block_ids[-1])) if previous.block_ids else None
            current_block = block_map.get(
                (paragraph.page_start, paragraph.block_ids[0])) if paragraph.block_ids else None
            if previous_block is not None and current_block is not None:
                height = max(1.0, min(
                    previous_block.bbox_px[3] - previous_block.bbox_px[1],
                    current_block.bbox_px[3] - current_block.bbox_px[1]))
                gap = current_block.bbox_px[1] - previous_block.bbox_px[3]
                overlap = (min(previous_block.bbox_px[2], current_block.bbox_px[2])
                           - max(previous_block.bbox_px[0], current_block.bbox_px[0]))
                width = min(previous_block.bbox_px[2] - previous_block.bbox_px[0],
                            current_block.bbox_px[2] - current_block.bbox_px[0])
                max_gap = max(height * 1.8, (page.height_px if page else 0) * 0.015)
                if (-height * 0.5 <= gap <= max_gap
                        and overlap >= 0.45 * max(1.0, width)):
                    previous.text = _join_text(previous.text, paragraph.text)
                    previous.page_end = paragraph.page_end
                    previous.block_ids.extend(paragraph.block_ids)
                    previous.merged = True
                    previous.merge_reason = "same_page_continuation"
                    previous.confidence = min(previous.confidence, paragraph.confidence)
                    if paragraph.source_pdf_page not in previous.source_pages:
                        previous.source_pages.append(paragraph.source_pdf_page)
                    same_page_merged += 1
                    continue
        merged_same.append(paragraph)
    paragraphs = merged_same

    # Text normalization is deliberately in the structure layer: it does not
    # touch OCR/MinerU output or the parse cache, and the original text stays
    # on every paragraph for audit/revert.
    for paragraph in paragraphs:
        original = paragraph.text
        normalized = normalize_text(original)
        paragraph.original_text = original
        paragraph.normalized_text = normalized.text
        paragraph.text_changes = normalized.changes
        paragraph.review_required = paragraph.review_required or normalized.review_required
        paragraph.text_source = ("normalized" if normalized.changed else "ocr")
        paragraph.text = normalized.text
    for chapter in chapters:
        original = chapter.title
        chapter.original_title = original
        chapter.title = normalize_title(original).text

    by_title: dict[str, list[Chapter]] = {}
    by_key: dict[str, list[Chapter]] = {}
    for chapter in chapters:
        by_title.setdefault(_normalized_heading(chapter.title), []).append(chapter)
        key = _title_key(chapter.title)
        if key:
            by_key.setdefault(key, []).append(chapter)
    entry_by_id = {entry.id: entry for entry in toc.entries}
    # An all-caps wrapped continuation under a PART belongs to the PART title.
    for entry in list(toc.entries):
        if entry.match_status != "unmatched" or not entry.title.isupper():
            continue
        parent = entry_by_id.get(entry.parent_id)
        if parent is not None and parent.entry_type == "part":
            parent.title = normalize_title(f"{parent.title} {entry.title}").text
            toc.entries.remove(entry)

    for entry in toc.entries:
        candidates = by_title.get(_normalized_heading(entry.title), [])
        if not candidates:
            candidates = by_key.get(_title_key(entry.title), [])
        # 目录中的部/篇/部分通常没有同名正文标题，不强行匹配。
        if len(candidates) == 1 and entry.entry_type not in (
                "part", "division", "section_part", "front_matter"):
            chapter = candidates[0]
            chapter.level = entry.level
            chapter.printed_page = entry.printed_page
            chapter.toc_page = entry.page
            chapter.toc_confidence = entry.confidence
            chapter.entry_type = entry.entry_type
            chapter.match_status = "matched"
            entry.chapter_id = chapter.id
            entry.match_status = "matched"

    # A chapter number is stable even when OCR copied a wrong printed page.
    # Map by Roman numeral only; do not copy a suspicious page number.
    roman_chapters: dict[str, list[Chapter]] = {}
    for chapter in chapters:
        roman = _chapter_roman(chapter.title)
        if roman and not chapter.match_status:
            roman_chapters.setdefault(roman, []).append(chapter)
    for entry in toc.entries:
        if entry.match_status != "unmatched":
            continue
        roman = _chapter_roman(entry.title)
        candidates = roman_chapters.get(roman, []) if roman else []
        if len(candidates) != 1:
            continue
        chapter = candidates[0]
        chapter.level = entry.level
        chapter.toc_page = entry.page
        chapter.toc_confidence = 0.55
        chapter.entry_type = entry.entry_type
        chapter.match_status = "matched_roman"
        entry.chapter_id = chapter.id
        entry.match_status = "matched_roman"

    # TOC OCR often loses chapter wording but keeps a page number. Only use a
    # page-near match when it is unique and does not contradict an existing
    # chapter title; never force IV -> IX merely because pages are adjacent.
    claimed_chapters = {chapter.id for chapter in chapters if chapter.match_status}
    for entry in toc.entries:
        if (entry.match_status != "unmatched"
                or entry.printed_page is None
                or not _is_top_toc_entry(entry)
                or entry.entry_type in ("part", "division", "section_part", "front_matter")):
            continue
        entry_key = _title_key(entry.title)
        candidates: list[tuple[int, Chapter]] = []
        for chapter in chapters:
            if chapter.id in claimed_chapters:
                continue
            distance = abs(int(chapter.page) - int(entry.printed_page))
            if distance > 4:
                continue
            if re.match(r"^(?:PART|第[一二三四五六七八九十百0-9]+[部篇])",
                        chapter.title.strip(), re.I):
                continue
            chapter_key = _title_key(chapter.title)
            if chapter_key and entry_key and chapter_key != entry_key:
                continue
            candidates.append((distance, chapter))
        if not candidates:
            continue
        candidates.sort(key=lambda item: item[0])
        if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
            continue
        chapter = candidates[0][1]
        claimed_chapters.add(chapter.id)
        chapter.level = entry.level
        chapter.printed_page = entry.printed_page
        chapter.toc_page = entry.page
        chapter.toc_confidence = 0.65
        chapter.entry_type = entry.entry_type
        chapter.match_status = "matched_page"
        entry.chapter_id = chapter.id
        entry.match_status = "matched_page"

    # A PART has no body chapter of its own; link it to its first linked child.
    def first_linked(entry: TocEntry) -> TocEntry | None:
        for child in (item for item in toc.entries if item.parent_id == entry.id):
            if child.chapter_id:
                return child
            found = first_linked(child)
            if found is not None:
                return found
        return None

    for entry in toc.entries:
        if entry.match_status != "unmatched" or entry.entry_type != "part":
            continue
        child = first_linked(entry)
        if child is not None:
            entry.chapter_id = child.chapter_id
            entry.paragraph_id = child.paragraph_id
            entry.match_status = "matched_part"

    # Section entries can link to a real heading paragraph inside the chapter.
    heading_by_key: dict[str, list[Paragraph]] = {}
    for paragraph in paragraphs:
        if paragraph.type == "heading" and paragraph.chapter_id:
            key = _title_key(paragraph.text)
            if key:
                heading_by_key.setdefault(key, []).append(paragraph)
    for entry in toc.entries:
        if entry.match_status != "unmatched":
            continue
        if entry.entry_type in ("part", "division", "section_part", "front_matter"):
            continue
        # A page-less, number-less line is often a wrapped continuation of the
        # previous TOC entry, not a section title.
        if entry.printed_page is None and not re.match(r"^\d{1,3}[.、]", entry.title):
            continue
        key = _title_key(entry.title)
        candidates = heading_by_key.get(key, []) if key else []
        if len(candidates) != 1:
            # OCR often drops “The” or corrupts one letter. Only prefix or
            # very high similarity may match; suffix fragments are rejected.
            if len(key) < 12:
                continue
            scored: list[tuple[float, Paragraph]] = []
            for heading_key, heading_list in heading_by_key.items():
                if heading_key.startswith(key) or key.startswith(heading_key):
                    if min(len(key), len(heading_key)) >= 12:
                        scored.append((0.95, heading_list[0]))
                        continue
                if heading_key.endswith(key) and len(key) >= 12:
                    scored.append((0.85, heading_list[0]))
                    continue
                ratio = SequenceMatcher(None, key, heading_key).ratio()
                if ratio >= 0.90:
                    scored.append((ratio, heading_list[0]))
            if not scored:
                continue
            scored.sort(key=lambda item: item[0], reverse=True)
            if len(scored) > 1 and scored[0][0] == scored[1][0]:
                continue
            paragraph = scored[0][1]
        else:
            paragraph = candidates[0]
        entry.chapter_id = paragraph.chapter_id
        entry.paragraph_id = paragraph.id
        entry.match_status = "matched_section"

    for entry in toc.entries:
        if entry.match_status != "matched" or not entry.parent_id:
            continue
        parent = entry_by_id.get(entry.parent_id)
        if parent and parent.chapter_id:
            chapter = next((c for c in chapters if c.id == entry.chapter_id), None)
            if chapter is not None:
                chapter.parent_id = parent.chapter_id

    _normalize_toc_tree(toc.entries, chapters, paragraphs)
    notes = _merge_note_fragments(_split_multi_marker_notes(notes), manual_note_merges)
    # Assign a chapter scope from page position.  This is deliberately not
    # used as proof of a body link; it only bounds the search space.
    ordered_chapters = sorted(chapters, key=lambda item: item.page)
    for note in notes:
        scope = [chapter for chapter in ordered_chapters
                 if chapter.page <= note.page]
        if scope:
            note.chapter_id = scope[-1].id
    for note in notes:
        if not note.marker.isdigit():
            continue
        pattern = re.compile(rf"[\[\(（]\s*{re.escape(note.marker)}\s*[\]\)）]")
        for paragraph in paragraphs:
            if paragraph.type != "body":
                continue
            if pattern.search(paragraph.text):
                note.paragraph_ids.append(paragraph.id)
        note.matched = bool(note.paragraph_ids)

    stats = {
        "pages": len(book.pages),
        "paragraphs": len(paragraphs),
        "chapters": len(chapters),
        "sections": sum(1 for paragraph in paragraphs
                        if paragraph.type == "heading" and paragraph.chapter_id),
        "notes": len(notes),
        "notes_matched": sum(1 for note in notes if note.matched),
        "notes_unmatched": sum(1 for note in notes if not note.matched),
        "merged_paragraphs": merged,
        "merged_same_page": same_page_merged,
        "headers_removed": headers_removed,
        "reading_order_issues": sum(1 for issue in issues
                                    if issue["type"] == "reading_order"),
        "toc_entries": len(toc.entries),
        "toc_pages": len(toc_pages),
        "unknown_overlays": len(overlays),
    }
    return StructureResult(paragraphs, chapters, notes, issues, stats,
                           toc.entries, sorted(toc_pages), overlays)


def _apply_text_corrections(project: Path, result: StructureResult) -> None:
    path = project / "manual_text_corrections.json"
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result.issues.append({"type": "manual_correction_error", "detail": str(exc)})
        return
    by_id = {paragraph.id: paragraph for paragraph in result.paragraphs}
    for correction in data.get("corrections", []):
        paragraph = by_id.get(str(correction.get("paragraph_id", "")))
        old = str(correction.get("old_prefix", ""))
        new = str(correction.get("new_prefix", ""))
        if paragraph is None or not old or not new:
            result.issues.append({"type": "manual_correction_missing",
                                  "detail": str(correction)})
            continue
        if old not in paragraph.text:
            result.issues.append({"type": "manual_correction_no_match",
                                  "id": paragraph.id,
                                  "detail": "old_prefix 未找到"})
            continue
        paragraph.original_text = paragraph.original_text or paragraph.text
        paragraph.text = paragraph.text.replace(old, new, 1)
        paragraph.normalized_text = normalize_text(paragraph.text).text
        paragraph.text = paragraph.normalized_text
        paragraph.text_source = "manual"
        paragraph.manual_correction = True
        paragraph.review_required = False
        paragraph.text_changes.append({"kind": "manual_prefix",
                                       "reason": "用户确认遮挡文字",
                                       "old": old, "new": new})


def structure_project(project_dir: str | Path) -> tuple[StructureResult, Path]:
    project = Path(project_dir).expanduser().resolve()
    document = project / "document.json"
    if not document.is_file():
        raise FileNotFoundError(f"缺少 document.json，请先运行 parse: {document}")
    book = _book_from_json(json.loads(document.read_text(encoding="utf-8")))
    manual_merges = []
    merge_path = project / "manual_note_merges.json"
    if merge_path.is_file():
        try:
            manual_merges = json.loads(
                merge_path.read_text(encoding="utf-8")).get("groups", [])
        except (OSError, json.JSONDecodeError):
            manual_merges = []
    result = build_structure(book, manual_note_merges=manual_merges)
    _apply_text_corrections(project, result)
    target = project / "structure.json"
    target.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
                      encoding="utf-8")
    # Reuse the conservative note audit in the normal structure command so a
    # one-click pipeline does not have to remember a separate audit step.
    try:
        from .footnotes import apply_notes_audit, audit_notes
        from .note_decisions import apply_note_decisions
        audit_notes(project)
        apply_notes_audit(project)
        apply_note_decisions(project)
    except Exception as exc:  # noqa: BLE001 - structure must still be usable
        result.issues.append({"type": "note_audit_error", "detail": str(exc)})
    # The note audit runs after build_structure(). Refresh the summary from the
    # audited structure instead of reporting the pre-audit numeric-only count.
    try:
        audited = json.loads(target.read_text(encoding="utf-8"))
        audited_notes = audited.get("notes", [])
        result.stats["notes_matched"] = sum(1 for note in audited_notes
                                            if note.get("matched"))
        result.stats["notes_unmatched"] = sum(1 for note in audited_notes
                                              if not note.get("matched"))
        audited["stats"] = result.stats
        target.write_text(json.dumps(audited, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    except (OSError, json.JSONDecodeError):
        pass
    return result, target


def _book_from_json(data: dict) -> BookLayout:
    from .model import LayoutBlock, LayoutLine, PageLayout

    pages: list[PageLayout] = []
    for page in data.get("pages", []):
        blocks: list[LayoutBlock] = []
        for block in page.get("blocks", []):
            lines = [LayoutLine(text=line["text"], bbox_pt=line["bbox_pt"],
                                bbox_px=line["bbox_px"], score=line["score"],
                                order=line.get("order", 0))
                     for line in block.get("lines", [])]
            blocks.append(LayoutBlock(
                id=block["id"], type=block["type"], bbox_pt=block["bbox_pt"],
                bbox_px=block["bbox_px"], order=block["order"], lines=lines,
                mineru_text=block.get("mineru_text", ""),
                source_type=block.get("source_type", ""),
                orphan=block.get("orphan", False),
                mineru_similarity=block.get("mineru_similarity") or -1.0,
                conflict=block.get("conflict", False),
                reocr=block.get("reocr", False)))
        pages.append(PageLayout(
            pdf_index=page["pdf_index"], width_pt=page["width_pt"],
            height_pt=page["height_pt"], width_px=page["width_px"],
            height_px=page["height_px"], blocks=blocks,
            source_pdf_page=int(page.get("source_pdf_page", 0) or 0),
            logical_id=str(page.get("logical_id", "") or ""),
            ocr_model=page.get("ocr_model", ""),
            reocr_attempted=int(page.get("reocr_attempted", 0) or 0),
            reocr_replaced=int(page.get("reocr_replaced", 0) or 0)))
    return BookLayout(pages=pages)
