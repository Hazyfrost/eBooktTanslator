"""目录页识别与目录项解析（独立于正文标题识别）。

只从 PageLayout 的文本行/坐标读取；不修改 document.json，不重跑 OCR。
目录项先作为 TocEntry 保存，之后才尝试与正文 chapter 匹配。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .model import BookLayout, PageLayout, LayoutLine
from .text_normalization import normalize_text, normalize_title

_LEADER = re.compile(r"[.·…]{2,}")
_TRAILING_PAGE = re.compile(r"(?P<title>.+?)[\s.·…]{2,}(?P<page>\d{1,4})\s*$")
_TITLE_ONLY = re.compile(r"[.·…]{2,}")
_PAGE_ONLY = re.compile(r"^[.·…\s]*(\d{1,4})$")
_ROMAN_ONLY = re.compile(r"^[ivxlcdmIVXLCDM]{1,7}$")
_TOC_TITLE = re.compile(r"^\s*(?:上卷目录|下卷目录|目录|目次|contents)\s*$", re.I)
_PART = re.compile(r"^第[一二三四五六七八九十百0-9]+部(?!分)")
_DIVISION = re.compile(r"^第[一二三四五六七八九十百0-9]+[篇編]")
_SECTION = re.compile(r"^第[一二三四五六七八九十百0-9]+部分")
_CHAPTER = re.compile(r"^第[一二三四五六七八九十百0-9]+章")
_SECTION2 = re.compile(r"^第[一二三四五六七八九十百0-9]+节")
_CN_ITEM = re.compile(r"^[甲乙丙丁戊己庚辛壬癸][、.]")
_NUM_ITEM = re.compile(r"^\d{1,3}[.、]\s*")
_NOTE_ITEM = re.compile(r"^注释[一二三四五六七八九十0-9]*")
_PART_EN = re.compile(r"^(?:PART|BOOK|VOLUME)\b", re.I)
_ROMAN_ITEM = re.compile(r"^[IVXLC]+\.\s*")


@dataclass
class TocEntry:
    id: str
    title: str
    level: int
    printed_page: int | None
    page: int                 # PDF/logical page index (1 based)
    source_pdf_page: int
    logical_id: str
    entry_type: str
    confidence: float = 0.0
    parent_id: str = ""
    parent_id_ocr: str = ""
    chapter_id: str = ""
    paragraph_id: str = ""
    match_status: str = "unmatched"
    sort_page: int = 0
    sort_seq: int = 0
    x_px: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title, "level": self.level,
            "printed_page": self.printed_page, "page": self.page,
            "source_pdf_page": self.source_pdf_page, "logical_id": self.logical_id,
            "entry_type": self.entry_type, "confidence": round(self.confidence, 3),
            "parent_id": self.parent_id, "parent_id_ocr": self.parent_id_ocr,
            "chapter_id": self.chapter_id,
            "paragraph_id": self.paragraph_id,
            "match_status": self.match_status, "sort_page": self.sort_page,
            "sort_seq": self.sort_seq, "x_px": round(self.x_px, 1),
        }


@dataclass
class TocParseResult:
    entries: list[TocEntry] = field(default_factory=list)
    pages: set[int] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)


def _line_texts(page: PageLayout, *, content_only: bool = False) -> list[LayoutLine]:
    skip = {"header", "footer", "page_number"} if content_only else set()
    lines = [line for block in sorted(page.blocks, key=lambda b: b.order)
             if block.type not in skip
             for line in block.lines if (line.text or "").strip()]
    lines.sort(key=lambda line: (round(line.bbox_px[1], 1), line.bbox_px[0]))
    return lines


def is_toc_page(page: PageLayout) -> bool:
    texts = [line.text.strip() for line in _line_texts(page)]
    if not texts:
        return False
    title_hit = any(_TOC_TITLE.match(text) for text in texts[:4])
    head_joined = " ".join(texts[:8])
    header_hit = ("目录" in head_joined[:24] or "目次" in head_joined[:24]
                  or ("目" in head_joined[:16] and "录" in head_joined[:16]))
    leaders = sum(1 for text in texts if _LEADER.search(text))
    page_numbers = sum(1 for text in texts if _TRAILING_PAGE.search(text) or _PAGE_ONLY.match(text))
    index_lines = sum(len(block.lines) for block in page.blocks if block.type == "index")
    if index_lines >= 8 and header_hit:
        return True
    if index_lines >= 10 and page_numbers >= 3 and (header_hit or title_hit):
        return True
    return (title_hit and (leaders >= 1 or page_numbers >= 1)) or (
        not title_hit and leaders >= 5 and page_numbers >= 5)


def _entry_type(title: str) -> str:
    if _PART.match(title) or _PART_EN.match(title):
        return "part"
    if _DIVISION.match(title):
        return "division"
    if _SECTION.match(title):
        return "section_part"
    if _CHAPTER.match(title):
        return "chapter"
    if _SECTION2.match(title):
        return "section"
    if _CN_ITEM.match(title):
        return "item"
    if _NUM_ITEM.match(title):
        return "item_num"
    if _NOTE_ITEM.match(title):
        return "note"
    if title.startswith(("序言", "前言", "导论")):
        return "front_matter"
    return "entry"


def _numbered_level(title: str, x_px: float, base_x: float) -> int:
    if _PART.match(title) or _PART_EN.match(title):
        return 1
    if _ROMAN_ITEM.match(title):
        return 3
    if _DIVISION.match(title):
        return 2
    if _SECTION.match(title):
        return 3
    if _CHAPTER.match(title):
        return 4
    if _SECTION2.match(title):
        return 5
    if _CN_ITEM.match(title):
        return 5
    if _NUM_ITEM.match(title) or _NOTE_ITEM.match(title):
        return 6
    if title.startswith(("序言", "前言", "导论")):
        return 1
    # 无编号：只根据缩进给一个保守层级；不改变 title。
    indent = max(0.0, x_px - base_x)
    if indent < 20:
        return 2
    if indent < 60:
        return 4
    if indent < 120:
        return 5
    return 6



def _make_entry(line: LayoutLine, page: PageLayout, index: int,
                title: str, printed_page: int | None, base_x: float) -> TocEntry:
    normalized = normalize_title(title).text
    return TocEntry(
        id=f"toc-{page.pdf_index + 1:04d}-{index:03d}",
        title=normalized, level=_numbered_level(normalized, line.bbox_px[0], base_x),
        printed_page=printed_page, page=page.pdf_index + 1,
        source_pdf_page=int(page.source_pdf_page or page.pdf_index + 1),
        logical_id=page.logical_id or f"L{page.pdf_index + 1:04d}",
        entry_type=_entry_type(normalized), confidence=(0.85 if printed_page is not None else 0.7),
        x_px=line.bbox_px[0])


def _parse_line(line: LayoutLine, page: PageLayout, index: int,
                base_x: float) -> TocEntry | None:
    raw = (line.text or "").strip()
    if not raw or _TOC_TITLE.match(raw):
        return None
    match = _TRAILING_PAGE.search(raw)
    if not match:
        normalized = normalize_title(raw).text
        if not (_PART.match(normalized) or _DIVISION.match(normalized)
                or _SECTION.match(normalized) or _CHAPTER.match(normalized)):
            return None
        return TocEntry(
            id=f"toc-{page.pdf_index + 1:04d}-{index:03d}",
            title=normalized, level=_numbered_level(normalized, line.bbox_px[0], base_x),
            printed_page=None, page=page.pdf_index + 1,
            source_pdf_page=int(page.source_pdf_page or page.pdf_index + 1),
            logical_id=page.logical_id or f"L{page.pdf_index + 1:04d}",
            entry_type=_entry_type(normalized), confidence=0.75,
            x_px=line.bbox_px[0])
    title = match.group("title")
    title = _TITLE_ONLY.sub(" ", title)
    title = " ".join(title.split())
    if not title or title.isdigit():
        return None
    normalized = normalize_title(title).text
    level = _numbered_level(normalized, line.bbox_px[0], base_x)
    et = _entry_type(normalized)
    return TocEntry(
        id=f"toc-{page.pdf_index + 1:04d}-{index:03d}",
        title=normalized, level=level, printed_page=int(match.group("page")),
        page=page.pdf_index + 1,
        source_pdf_page=int(page.source_pdf_page or page.pdf_index + 1),
        logical_id=page.logical_id or f"L{page.pdf_index + 1:04d}",
        entry_type=et, confidence=0.85, x_px=line.bbox_px[0])


def parse_toc(book: BookLayout) -> TocParseResult:
    result = TocParseResult()
    for page in book.pages:
        if not is_toc_page(page):
            continue
        result.pages.add(page.pdf_index + 1)
        lines = _line_texts(page, content_only=True)
        base_x = min((line.bbox_px[0] for line in lines), default=0.0)
        page_entries: list[TocEntry] = []
        pending: tuple[LayoutLine, int, str] | None = None

        def flush(printed: int | None) -> None:
            nonlocal pending
            if pending is None:
                return
            line, line_index, title = pending
            page_entries.append(_make_entry(line, page, line_index, title, printed, base_x))
            pending = None

        for index, line in enumerate(lines):
            raw = (line.text or "").strip()
            if not raw or _TOC_TITLE.match(raw) or _ROMAN_ONLY.match(raw):
                continue
            if raw.strip().upper() == "PAGE":
                continue
            page_only = _PAGE_ONLY.match(raw)
            if page_only:
                flush(int(page_only.group(1)))
                continue
            match = _TRAILING_PAGE.search(raw)
            if match:
                flush(None)
                title = _TITLE_ONLY.sub(" ", match.group("title"))
                title = " ".join(title.split())
                if title and not title.isdigit():
                    page_entries.append(_make_entry(
                        line, page, index, title, int(match.group("page")), base_x))
                continue
            # OCR often puts the title and its page number on separate lines.
            title = _TITLE_ONLY.sub(" ", raw)
            title = " ".join(title.split())
            if not title or title.isdigit():
                continue
            if pending is not None:
                flush(None)
            pending = (line, index, title)
        flush(None)
        if len(page_entries) < 2:
            result.warnings.append(
                f"目录页 {page.pdf_index + 1} 仅解析出 {len(page_entries)} 项")
            continue
        result.entries.extend(page_entries)

    # OCR often wraps a long TOC title onto the next line without a page.
    # Merge only clear continuations; keep numbered entries and page-bearing
    # entries untouched.
    merged: list[TocEntry] = []
    for entry in result.entries:
        if merged and entry.printed_page is None:
            previous = merged[-1]
            starts_fragment = bool(entry.title[:1].islower())
            previous_open = previous.title.rstrip().endswith((" of", " the", " and", ",", "—", "-"))
            if starts_fragment or previous_open:
                previous.title = normalize_title(
                    f"{previous.title} {entry.title}").text
                continue
        merged.append(entry)
    result.entries = merged

    # Parent is nearest previous entry with smaller level.
    stack: list[TocEntry] = []
    for entry in result.entries:
        while stack and stack[-1].level >= entry.level:
            stack.pop()
        if stack:
            entry.parent_id = stack[-1].id
            entry.parent_id_ocr = entry.parent_id
        stack.append(entry)
    return result
