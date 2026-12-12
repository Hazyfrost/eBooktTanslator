"""Short-unit packing: several tiny structural units in ONE model request.

Why this exists
---------------
A book can have thousands of very short units (headings, one-line captions,
list items, short footnotes). For those, the fixed cost of a request -- the
system prompt, the HTTP round-trip, the JSON envelope -- dominates the actual
translation. Packing amortises that cost.

The safety contract
-------------------
* Only short, blank-free, note-free, bracket-free, unlocked units are packed.
  Anything that carries a note link, a locked slot, or square brackets still
  goes through the ordinary single-unit path (which has the graded recall,
  linked-note context and the bracket corrective passes).
* Every unit keeps its ``⟦n⟧`` slot markers. Inside a batch they are shifted to
  a *globally unique* index range, and a separator is placed between units.
* The returned text is split on that separator, and each segment must contain
  exactly its own marker indices, in ascending order, once each. If anything
  is off, the WHOLE batch is discarded and the units are fetched individually.
  No packed result is ever half-committed.
* The batch prompt contains exactly one real ``<SOURCE_MARKED>`` block; the
  instruction text deliberately never spells out those literal tokens, which
  would give the extractor (and the model) a second, empty source block.

Nothing here mutates the manuscript. Committing stays the pipeline's job, in
source order.

Token-optimisation additions
----------------------------
* Chapter-level exact skip (``should_skip_chapter``) and a conservative
  paragraph filter (``should_filter_unit``) with a Notes Priority that never
  drops explanatory notes.
* A greedy same-chapter JSON 1-to-1 batch planner (``plan_json_batches``) and a
  strict duplicate-key JSON parser (``parse_json_batch_response``).

All legacy exports (``SEG``, ``is_packable``, ``plan``, ``build_prompt``,
``split_output``, ``salvage_output``) keep their original behaviour so direct
callers such as ``scripts/verify_packing.py`` are unaffected.
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

from . import foreign, glossary as _glossary_mod, languages, rules
glossary = _glossary_mod
from .manuscript import MARKER_RE, Unit
from .schemas import TranslationSettings

SEG = "⟪ETSEG⟫"
PACK_MAX_CHARS = 600


# ---------------------------------------------------------------------------
# Chapter-level exact skip
# ---------------------------------------------------------------------------

SKIP_CHAPTER_TITLES = frozenset({
    "index", "bibliography", "references", "works cited",
    "further reading", "copyright", "acknowledgments",
})

NOTE_CHAPTER_TITLES = frozenset({
    "notes", "footnotes", "endnotes", "explanatory notes",
})


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def _first_heading_text(doc: Any, tag: str) -> str:
    for unit in (getattr(doc, "units", None) or []):
        if getattr(unit, "kind", "") != "heading":
            continue
        if (getattr(unit, "tag", "") or "").lower() != tag:
            continue
        text = unit.source_plain().strip()
        if text:
            return text
    return ""


def extract_chapter_title(doc: Any) -> str:
    """Chapter title by priority: first h1 -> first h2 -> html_title.

    Never consults ``doc.path`` / filename or arbitrary body paragraphs.
    """
    return (_first_heading_text(doc, "h1")
            or _first_heading_text(doc, "h2")
            or str(getattr(doc, "html_title", "") or "").strip())


def should_skip_chapter(doc: Any) -> bool:
    """Exact (stripped, case-insensitive) match against SKIP_CHAPTER_TITLES.

    Checks ``<title>`` (``doc.html_title``), first non-empty ``<h1>``, and
    first non-empty ``<h2>`` SEPARATELY. If ANY of the three matches, skip.
    Substring matching is forbidden.
    """
    if getattr(doc, "doc_id", "") == "@opf":
        return False
    candidates = (
        str(getattr(doc, "html_title", "") or ""),
        _first_heading_text(doc, "h1"),
        _first_heading_text(doc, "h2"),
    )
    for raw in candidates:
        title = _norm_title(raw)
        if title and title in SKIP_CHAPTER_TITLES:
            return True
    return False


def is_note_chapter(doc: Any) -> bool:
    """True when the chapter is a notes/footnotes/endnotes section."""
    title = _norm_title(extract_chapter_title(doc))
    return bool(title) and title in NOTE_CHAPTER_TITLES


# ---------------------------------------------------------------------------
# Conservative paragraph filter (with Notes Priority)
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[\u3400-\u9fff]")


def _has_unicode_letter(text: str) -> bool:
    """True if ``text`` contains at least one Unicode letter (any script)."""
    return any(unicodedata.category(ch).startswith("L") for ch in text)

_PAGE_NUMBER_RE = re.compile(
    r"^\s*(?:"
    r"\[?\s*(?:p|pp)\.?\s*\d+(?:\s*[-–—]\s*\d+)?\s*\]?"
    r"|-\s*\d+\s*-"
    r"|page\s+\d+"
    r"|\d{1,4}"
    r")\s*$",
    re.IGNORECASE,
)

# Standalone trailing/leading bracket page anchor inside prose, e.g. `[p. 14]`.
_INLINE_PAGE_TAG_RE = re.compile(r"\[\s*(?:p|pp)\.?\s*\d+(?:\s*[-–—]\s*\d+)?\s*\]", re.IGNORECASE)
_NOTE_ANCHOR_BRACKET_RE = re.compile(r"\[\s*\d+\s*\]")
_MONTH_NAME_RE = re.compile(
    r"\b(?:january|february|march|april|may|june|july|august|september|"
    r"october|november|december|jan|feb|mar|apr|aug|sept|oct|nov|dec)\b",
    re.IGNORECASE,
)
_INDEX_LIST_TAIL_RE = re.compile(
    r"(?:^|[,;:])\s*\d+(?:\s*[-–—]\s*\d+|nn?|ff)?(?:\s*,\s*\d+(?:\s*[-–—]\s*\d+|nn?|ff)?)+\s*$"
)
_INDEX_SINGLE_RANGE_RE = re.compile(
    r"^(?:[A-Za-z\u00c0-\u024f\s'.-]{1,40},\s*)?\d+\s*[-–—]\s*\d+(?:n|nn)?\s*$"
)

# Standalone citation entries ONLY: `Ibid.` / `op. cit.` with optional simple
# locator (e.g. `Ibid., p. 45.`). Normal sentences containing `pp.`, `Vol.`,
# `et al.` are NEVER matched here.
_STANDALONE_CITATION_RE = re.compile(
    r"^\s*(?:ibid\.?|op\.?\s*cit\.?)"
    r"(?:\s*,\s*(?:pp?\.?\s*)?\d+(?:\s*[-–—]\s*\d+)?)?"
    r"\s*\.?\s*$",
    re.IGNORECASE,
)

# Abbreviations whose trailing dot is NOT a sentence boundary.
_ABBR_DOT_RE = re.compile(
    r"\b(?:ibid|op|cit|pp?|vol|nos?|eds?|trans|et\s+al|figs?|ch|sec|cf|e\.g|i\.e|[A-Z])\.",
    re.IGNORECASE,
)

_PROSE_VERB_RE = re.compile(
    r"(?:[\"“”']|"
    r"\b(?:is|are|was|were|be|been|being|has|have|had|do|does|did|"
    r"argues?|argued|claims?|claimed|shows?|showed|means?|meant|"
    r"reveals?|revealed|suggests?|suggested|explains?|explained|"
    r"indicates?|indicated|demonstrates?|demonstrated|"
    r"notes?|noted|compares?|compared|refers?|referred|"
    r"reads?|read|writes?|wrote|written|says?|said|called|"
    r"added|omitted|changed|inserted|altered|published|printed|"
    r"edition|original|word|sentence|book|"
    r"must|should|would|could|can|will|may|might|"
    r"distinction|concept|important|because|"
    r"therefore|however|thus|hence|so that|in order to)\b)",
    re.IGNORECASE,
)

_SENTENCE_TERMINAL_RE = re.compile(r"[.!?。！？]\s*$")
_PROSE_PUNCT_RE = re.compile(r"[.!?。！？;；:：]")


def _sentence_clause_count(text: str) -> int:
    """Count sentence-level punctuation after stripping citation abbreviations."""
    cleaned = _ABBR_DOT_RE.sub("", text)
    return len(_PROSE_PUNCT_RE.findall(cleaned))


def _is_pure_digits_or_symbols(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    return not _has_unicode_letter(stripped)


def _is_standalone_page_number(text: str) -> bool:
    return bool(_PAGE_NUMBER_RE.match(text.strip()))


def _is_index_entry(text: str) -> bool:
    """Un-sentenced dense index entry: comma-separated locators or index ranges."""
    stripped = text.strip()
    if not stripped:
        return False
    if _SENTENCE_TERMINAL_RE.search(stripped):
        return False
    if _PROSE_VERB_RE.search(stripped):
        return False
    # Dates (e.g. "London, June 24, 1872"), footnote brackets (`[3]`, `[p. 1]`),
    # and edition banners (`EDITION OF 1872[2]`) are never book-index entries.
    if _INLINE_PAGE_TAG_RE.search(stripped) or _NOTE_ANCHOR_BRACKET_RE.search(stripped):
        return False
    if _MONTH_NAME_RE.search(stripped):
        return False
    if any(ch in stripped for ch in ".!?。！？:："):
        return False
    return bool(_INDEX_LIST_TAIL_RE.search(stripped) or _INDEX_SINGLE_RANGE_RE.match(stripped))


def _looks_like_pure_citation(text: str) -> bool:
    """Zero explanatory prose: only citation scaffolding + names/titles."""
    stripped = text.strip()
    if not stripped:
        return False
    if _PROSE_VERB_RE.search(stripped):
        return False
    if _sentence_clause_count(stripped) > 1:
        return False
    return True


def _is_standalone_citation(text: str) -> bool:
    """True ONLY for standalone ``Ibid.`` / ``op. cit.`` entries."""
    stripped = text.strip()
    if not stripped:
        return False
    return bool(_STANDALONE_CITATION_RE.match(stripped))


def _is_pure_bibliographic_note(text: str) -> bool:
    """Notes Priority: skip ONLY unmistakably pure citation-only entries."""
    stripped = text.strip()
    if not stripped:
        return True
    if _is_pure_digits_or_symbols(stripped):
        return True
    if _is_standalone_page_number(stripped):
        return True
    if _is_standalone_citation(stripped):
        return True
    return False


def should_filter_unit(unit: Unit, *, in_note_chapter: bool = False) -> tuple[bool, str]:
    """Return ``(skip, reason)`` for a unit.

    Notes Priority: when the unit is a note or lives in a notes chapter, only
    unmistakably pure bibliographic / locator strings are skipped. Everything
    ambiguous is translated (``(False, "")``).
    """
    text = unit.source_plain()
    if not text.strip():
        return (False, "")

    if unit.kind == "note" or in_note_chapter:
        if _is_pure_bibliographic_note(text):
            return (True, "note_citation")
        return (False, "")

    if _is_pure_digits_or_symbols(text):
        return (True, "digits_or_symbols")
    if _is_standalone_page_number(text):
        return (True, "page_number")
    if _is_index_entry(text):
        return (True, "index_entry")
    if _is_standalone_citation(text):
        return (True, "standalone_citation")
    return (False, "")


# ---------------------------------------------------------------------------
# Legacy packing (unchanged behaviour)
# ---------------------------------------------------------------------------

def is_packable(unit: Unit, settings: TranslationSettings,
                blocked: set[str] | None = None) -> bool:
    """Conservative eligibility: when in doubt, use the ordinary path.

    ``blocked`` holds units that carry per-unit translation memory (a confirmed
    pair from an existing Chinese translation); those must keep their own
    prompt instead of sharing a packed one.
    """
    if blocked and unit.unit_id in blocked:
        return False
    if not getattr(settings, "pack_short_units", True):
        return False
    if unit.kind == "caption":
        return False
    # Body<->note association is a core promise: those units keep their full
    # per-unit context instead of sharing a prompt.
    if unit.note_refs or unit.linked_notes:
        return False
    if any(s.locked for s in unit.slots):
        return False
    text = unit.source_plain()
    if not text.strip():
        return False
    cap = max(20, min(300, int(getattr(settings, "pack_short_chars", 80) or 80)))
    if len(text) > cap:
        return False
    # The reported [] / [editorial insertion] failure class must stay on the
    # single-unit path with its dedicated rules and corrective passes.
    if any(ch in text for ch in "[]［］"):
        return False
    # Embedded foreign-language snippets need the per-unit rule and prompt
    # hint; a packed batch has neither the space nor the recall context.
    if (getattr(settings, "foreign_language_policy", "keep_annotate") == "keep_annotate"
            and foreign.detect_spans(text, getattr(settings, "source_language", "en"))):
        return False
    if SEG in text or "<SOURCE_MARKED>" in text:
        return False
    return True


def plan(targets: list[Unit], settings: TranslationSettings,
         blocked: set[str] | None = None) -> list[dict[str, Any]]:
    """Group consecutive eligible units; everything else stays a singleton.

    Groups never cross a document boundary, and the returned list is always in
    source order, so the pipeline can commit results sequentially.
    """
    max_units = max(2, min(8, int(getattr(settings, "pack_max_units", 4) or 4)))
    max_chars = max(240, min(1200, max_units * 150))
    groups: list[dict[str, Any]] = []
    run: list[Unit] = []

    def flush_run(run: list[Unit]) -> None:
        i = 0
        while i < len(run):
            chunk: list[Unit] = []
            chars = 0
            while (i < len(run) and len(chunk) < max_units
                   and chars + len(run[i].source_plain()) <= max_chars):
                chunk.append(run[i])
                chars += len(run[i].source_plain())
                i += 1
            if len(chunk) >= 2:
                groups.append({"kind": "batch", "units": chunk})
            else:
                groups.extend({"kind": "single", "units": [u]} for u in chunk)

    for unit in targets:
        eligible = is_packable(unit, settings, blocked)
        if eligible and (not run or run[-1].doc_id == unit.doc_id):
            run.append(unit)
            continue
        if run:
            flush_run(run)
            run = []
        if eligible:
            run = [unit]
        else:
            groups.append({"kind": "single", "units": [unit]})
    if run:
        flush_run(run)
    return groups


def offsets(units: list[Unit]) -> list[int]:
    out: list[int] = []
    cursor = 0
    for unit in units:
        out.append(cursor)
        cursor += len(unit.slots)
    return out


def _shift(marked: str, delta: int) -> str:
    return MARKER_RE.sub(lambda m: f"⟦{int(m.group(1)) + delta}⟧", marked)


def outline_card(units: list[Unit],
                 outline_data: dict[str, Any] | None = None) -> str:
    """ONE compact shared card per batch, not one card per unit.

    Short headings are precisely where the chapter's argument matters most.
    Sending a tiny shared card keeps the outline-driven design without paying
    for N copies of it.
    """
    data = outline_data or {}
    book = data.get("book", {}) or {}
    thesis = str(book.get("thesis", "") or "").strip()[:180]
    ch = next((c for c in data.get("chapters", [])
               if c.get("doc_id") == units[0].doc_id), {}) or {}
    points = [str(p.get("text", ""))[:90]
              for p in (ch.get("points") or [])[:3] if isinstance(p, dict)]
    lines: list[str] = []
    if thesis:
        lines.append("全书核心命题：" + thesis)
    if points:
        lines.append("本章要点：" + "；".join(f"{i + 1}.{t}" for i, t in enumerate(points)))
    return "\n".join(lines)


def build_prompt(units: list[Unit], settings: TranslationSettings,
                 book_title: str = "", items: list[Any] | None = None,
                 name_hints: dict[str, str] | None = None,
                 annotated_names: list[str] | None = None,
                 lang: str = "en",
                 outline_data: dict[str, Any] | None = None,
                 target_lang: str = "zh-Hans") -> tuple[str, list[int]]:
    """Return (user_prompt, per-unit marker offsets).

    ``target_lang`` defaults to ``"zh-Hans"`` so existing callers keep the
    original Simplified-Chinese wording (Contract v2 §2.6).
    """
    offs = offsets(units)
    combined = SEG.join(_shift(u.source_marked(), off)
                        for u, off in zip(units, offs))
    pl = languages.profile(lang)["prompt_label"]
    tp = languages.target_profile(target_lang)
    target_label = f"{tp['name_zh']}（{tp['native_name']} / {tp['bcp47']}）"
    parts: list[str] = []
    if book_title:
        parts.append(f"书名：{book_title}")
    parts.append(f"章节：{units[0].chapter}")
    parts.append(
        f"【短段合并翻译】本次请求把 {len(units)} 个彼此独立的短结构单元放在同一个原文区块中，"
        f"单元之间用 {SEG} 分隔。这些分隔符不是文字内容，但必须原样保留在每段之间："
        "不得合并、删除、重排或改写分隔符，不得把某一段的译文挪到另一段。"
    )
    meta: list[str] = []
    for i, unit in enumerate(units, 1):
        locked = [s.index for s in unit.slots if s.locked]
        hint = (name_hints or {}).get(unit.unit_id, "")
        line = f"第 {i} 段｜类型：{unit.kind}｜locked 索引：{locked}"
        if hint:
            line += f"｜人名译名提示：{hint}"
        meta.append(line)
    parts.append("【各段说明（只读参考，不是待译内容）】\n" + "\n".join(meta))
    card = outline_card(units, outline_data)
    if card:
        parts.append("【本章卡（整组共用一份，只读；不是改写依据）】\n" + card)
    joined = "\n".join(u.source_plain() for u in units)
    rel = glossary.relevant(items or [], joined, lang)
    if rel:
        parts.append("【本批适用的锁定术语（只读）】\n" + glossary.format_for_prompt(rel))
    if annotated_names:
        parts.append("本书已括注过原名的人名（这些名字不要再标 ⟪P:⟫）："
                     + "、".join(annotated_names[:40]))
    # Do NOT spell the literal marker tokens here: the extractor would read a
    # second, empty source block. (See rules.user_prompt for the same rule.)
    parts.append(
        "【待译范围（重要）】本次唯一待译内容是最后「请翻译下列带占位符的原文」区块里的整块文本，"
        f"其中包含 {len(units)} 个短单元；上方所有【…】条目都是只读参考，不是待译内容，"
        f"不得抄进译文，其中出现的{pl}也不能成为跳过原文的理由。"
        f"整块文本里的每个单元都要逐字译成{target_label}；括号内的自然语言照常翻译，"
        "不得概括、不得合并单元、不得漏译任何一段。"
        "⟦数字⟧ 是全局编号：必须原样保留全部标记的数字、顺序与数量，"
        "不得跨单元移动标记；locked 索引对应的片段原样返回（本批通常没有）。"
        "只输出 JSON：text 为包含全部分隔符与标记的完整译文，"
        "terms_used 用空数组，outline_patch 与 fact_issues 一律用空数组（短段不产生大纲建议）。"
    )
    parts.append(f"请翻译下列带占位符的原文：\n<SOURCE_MARKED>\n{combined}\n</SOURCE_MARKED>")
    return "\n\n".join(p for p in parts if p), offs


def split_output(text: str, units: list[Unit],
                 offs: list[int]) -> list[str] | None:
    """Validate and de-shift a packed answer, or return None to fall back.

    A set-based marker check is not enough: a model that duplicates, drops or
    reorders a marker would still pass a set comparison while silently moving
    text between slots. We require the exact ascending index sequence.
    """
    if not text or SEG not in text:
        return None
    parts = text.split(SEG)
    if len(parts) != len(units):
        return None
    out: list[str] = []
    for unit, off, part in zip(units, offs, parts):
        seq = [int(m.group(1)) for m in MARKER_RE.finditer(part)]
        expected = list(range(off, off + len(unit.slots)))
        if seq != expected:
            return None
        out.append(MARKER_RE.sub(lambda m, _o=off: f"⟦{int(m.group(1)) - _o}⟧", part))
    return out


def salvage_output(text: str, units: list[Unit],
                   offs: list[int]) -> list[str | None] | None:
    """Per-unit validation for a packed answer (partial salvage).

    When ``SEG`` count matches ``len(units)``, returns a list where valid units
    hold their de-shifted translation string and malformed units are ``None`` so
    only the failed units need individual re-translation. Returns ``None`` if
    separators do not match or zero units are valid.
    """
    if not text or SEG not in text:
        return None
    parts = text.split(SEG)
    if len(parts) != len(units):
        return None
    out: list[str | None] = []
    valid_count = 0
    for unit, off, part in zip(units, offs, parts):
        matches = list(MARKER_RE.finditer(part))
        seq = [int(m.group(1)) for m in matches]
        expected = list(range(off, off + len(unit.slots)))
        if seq != expected or not matches or (part[:matches[0].start()] or "").strip():
            out.append(None)
            continue
        deshifted = MARKER_RE.sub(lambda m, _o=off: f"⟦{int(m.group(1)) - _o}⟧", part)
        out.append(deshifted)
        valid_count += 1
    return out if valid_count > 0 else None


# ---------------------------------------------------------------------------
# Greedy same-chapter JSON batch planner
# ---------------------------------------------------------------------------

_NON_PACKABLE_KINDS = frozenset({
    "heading", "table_cell", "caption", "note", "metadata",
})

# Rough per-unit JSON overhead: `"0": "..."` key + quotes + comma + newline.
_JSON_UNIT_OVERHEAD = 25
# System prompt + instruction boilerplate estimate (characters).
_SYSTEM_PROMPT_CHARS = 600
# Target output/input expansion ratio for Chinese from English.
_TARGET_EXPANSION = 1.6


def _pack_lane(unit: Unit) -> str:
    """Lane identifier so structural kinds (e.g. ``toc``) never mix with prose."""
    return "toc" if getattr(unit, "kind", "") == "toc" else "prose"


def _effective_char_cap(settings: TranslationSettings,
                        max_chars: int | None,
                        model_context_tokens: int) -> int:
    base = int(max_chars if max_chars is not None
               else getattr(settings, "pack_max_chars", 2500) or 2500)
    if base <= 0:
        base = 2500
    if model_context_tokens and model_context_tokens > 0:
        # Reserve room for system prompt + JSON wrapper + expansion so that
        # input + output fit within the context window cleanly.
        # Rough char-per-token ratio for mixed CJK/Latin is ~2.5.
        budget_chars = int(model_context_tokens * 2.5)
        budget_chars -= _SYSTEM_PROMPT_CHARS
        budget_chars -= _JSON_UNIT_OVERHEAD * 8  # headroom for a few units
        if budget_chars > 0:
            # Input chars + expanded output chars must fit.
            safe = int(budget_chars / (1.0 + _TARGET_EXPANSION))
            if safe > 0:
                base = min(base, safe)
    return max(1, base)


def _is_translatable(unit: Unit) -> bool:
    if unit.translation is not None:
        return False
    if unit.status in ("locked", "blank"):
        return False
    return True


def _is_json_packable(unit: Unit, settings: TranslationSettings,
                      blocked: set[str] | None,
                      effective_max_chars: int) -> bool:
    if not getattr(settings, "pack_short_units", True):
        return False
    if not _is_translatable(unit):
        return False
    if blocked and unit.unit_id in blocked:
        return False
    if unit.note_refs or getattr(unit, "linked_notes", None):
        return False
    if any(s.locked for s in unit.slots):
        return False
    if unit.kind in _NON_PACKABLE_KINDS:
        return False
    text = unit.source_marked()
    if not text.strip():
        return False
    plain = unit.source_plain()
    if any(ch in plain for ch in "[]［］"):
        return False
    if len(plain) > effective_max_chars:
        return False
    return True


# ---------------------------------------------------------------------------
# Dynamic batch sizing constants (contract §3)
# ---------------------------------------------------------------------------

INITIAL_TARGET_CHARS = 8000
MAX_TARGET_CHARS = 12000
MIN_TARGET_CHARS = 2000
HARD_MAX_SEGS = 60
MIN_MAX_SEGS = 10
COLON_OVERFLOW_FACTOR = 1.5

_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_STRUCTURAL_KINDS = frozenset({
    "heading", "table_cell", "caption", "note", "metadata",
    "note_refs", "linked_notes",
})


def is_heading_unit(unit: Unit) -> bool:
    """True when ``unit`` is a heading (kind or h1..h6 tag)."""
    if getattr(unit, "kind", "") == "heading":
        return True
    return (getattr(unit, "tag", "") or "").lower() in _HEADING_TAGS


def _is_structural_boundary(unit: Unit) -> bool:
    if is_heading_unit(unit):
        return True
    if getattr(unit, "kind", "") in _STRUCTURAL_KINDS:
        return True
    if getattr(unit, "note_refs", None) or getattr(unit, "linked_notes", None):
        return True
    if any(s.locked for s in unit.slots):
        return True
    return False


def _is_pullable(unit: Unit, blocked: set[str] | None) -> bool:
    """A unit eligible to be pulled into a JSON batch."""
    if not _is_translatable(unit):
        return False
    if blocked and unit.unit_id in blocked:
        return False
    if _is_structural_boundary(unit):
        return False
    plain = unit.source_plain()
    if not plain.strip():
        return False
    if any(ch in plain for ch in "[]［］"):
        return False
    return True


def pull_next_json_batch(
    queue: list[Unit],
    *,
    target_chars: int = INITIAL_TARGET_CHARS,
    max_segs: int = HARD_MAX_SEGS,
    blocked: set[str] | None = None,
) -> tuple[dict[str, Any], list[Unit]]:
    """Greedily pull the next JSON batch from ``queue``.

    Returns ``(group, remaining_queue)`` where ``group`` is
    ``{"kind": "batch"|"single", "units": [...]}``. Never crosses chapter
    (``doc_id``) or structural boundaries. Single over-limit units emit as
    ``"single"`` unclipped. Colon-boundary lookahead pulls one extra unit when
    the last unit ends with ``:`` / ``：``.
    """
    if not queue:
        return ({"kind": "single", "units": []}, [])
    hard_cap = min(max_segs, HARD_MAX_SEGS)
    first = queue[0]
    if not _is_pullable(first, blocked):
        return ({"kind": "single", "units": [first]}, queue[1:])

    doc_id = first.doc_id
    lane = _pack_lane(first)
    batch: list[Unit] = []
    batch_chars = 0
    idx = 0
    n = len(queue)

    while idx < n and len(batch) < hard_cap:
        unit = queue[idx]
        if unit.doc_id != doc_id or _pack_lane(unit) != lane:
            break
        if not _is_pullable(unit, blocked):
            break
        unit_chars = len(unit.source_marked()) + _JSON_UNIT_OVERHEAD
        if batch and batch_chars + unit_chars > target_chars:
            # Colon-boundary lookahead: pull one more unit if last ends with ':'.
            last_plain = batch[-1].source_plain().strip()
            if (last_plain.endswith(":") or last_plain.endswith("：")) \
                    and len(batch) < hard_cap \
                    and batch_chars + unit_chars <= int(target_chars * COLON_OVERFLOW_FACTOR):
                batch.append(unit)
                batch_chars += unit_chars
                idx += 1
            break
        batch.append(unit)
        batch_chars += unit_chars
        idx += 1

    if not batch:
        return ({"kind": "single", "units": [first]}, queue[1:])
    kind = "batch" if len(batch) >= 2 else "single"
    return ({"kind": kind, "units": batch}, queue[idx:])


def plan_json_batches(
    ordered_units: list[Unit],
    settings: TranslationSettings,
    *,
    max_chars: int | None = None,
    model_context_tokens: int = 0,
    blocked: set[str] | None = None,
    filter_decisions: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Greedy same-chapter JSON 1-to-1 batch planner.

    Preserves exact order of ``ordered_units``. Any non-packable unit flushes
    the current open batch and is emitted as a ``single`` in its exact
    position (only if still translatable). ``filter_decisions`` maps
    ``unit_id -> reason`` for units already filtered out; those are treated as
    non-packable and skipped from output (they are already locked upstream).
    """
    effective_max_chars = _effective_char_cap(settings, max_chars, model_context_tokens)
    decisions = filter_decisions or {}
    groups: list[dict[str, Any]] = []
    run: list[Unit] = []
    run_chars = 0
    run_doc: str | None = None
    run_lane: str | None = None

    def flush() -> None:
        nonlocal run, run_chars, run_doc, run_lane
        if not run:
            return
        if len(run) >= 2:
            groups.append({"kind": "batch", "units": list(run)})
        else:
            groups.append({"kind": "single", "units": list(run)})
        run = []
        run_chars = 0
        run_doc = None
        run_lane = None

    for unit in ordered_units:
        # Filtered units are already locked upstream; they break the run but
        # are not emitted again.
        if unit.unit_id in decisions:
            flush()
            continue

        packable = _is_json_packable(unit, settings, blocked, effective_max_chars)
        if not packable:
            flush()
            if _is_translatable(unit):
                groups.append({"kind": "single", "units": [unit]})
            continue

        unit_chars = len(unit.source_marked()) + _JSON_UNIT_OVERHEAD
        lane = _pack_lane(unit)
        if run and (run_doc != unit.doc_id
                    or run_lane != lane
                    or run_chars + unit_chars > effective_max_chars):
            flush()
        if not run:
            run_doc = unit.doc_id
            run_lane = lane
        run.append(unit)
        run_chars += unit_chars

    flush()
    return groups


# ---------------------------------------------------------------------------
# JSON 1-to-1 batch prompt
# ---------------------------------------------------------------------------

_JSON_RULES = (
    "【短段合并翻译】本次请求把多个彼此独立的段落放在同一个 JSON 对象中，"
    "每个键对应一个独立段落。严格遵守以下 10 条规则：\n"
    "1. 每个键的值是该键对应原文的完整译文，键与原文一一对应。\n"
    "2. 严格 1-to-1：不得合并、拆分、移动、遗漏或新增任何键。\n"
    "3. 不得把某一段的译文挪到另一段。\n"
    "4. 不得输出空字符串值（原文非空时译文必须非空）。\n"
    "5. 必须原样保留每个值中的 ⟦数字⟧ 占位符，顺序与数量不得改变。\n"
    "6. 括号内的自然语言照常翻译，不得整段照抄原文。\n"
    "7. 只输出一个合法的 JSON 对象，不要输出任何解释、Markdown 或代码围栏。\n"
    "8. 键名必须与输入完全一致（字符串 \"0\"、\"1\" …），严禁输出 text、terms_used、outline_patch、fact_issues 等任何其他键。\n"
    "9. 所有值必须是字符串。\n"
    "10. 不得把只读参考（术语表、大纲、样例）抄进译文。"
)


BATCH_SYSTEM_APPEND = (
    "【短序号 JSON 批量协议】每个短字符串键（\"0\"、\"1\"…）对应一个独立自然段，"
    "严格一对一翻译：不得合并、拆分、移动、遗漏或新增任何键；"
    "每个值必须是该键对应原文的完整译文，不得为空；"
    "必须原样保留每个值中的 ⟦数字⟧ 占位符，顺序与数量不得改变；"
    "只输出一个合法 JSON 对象，不要输出解释、Markdown 或代码围栏；"
    "键名必须与输入完全一致，严禁输出 text、terms_used、outline_patch、fact_issues 等任何其他键。"
)


def build_json_batch_prompt(
    units: list[Unit],
    settings: TranslationSettings,
    book_title: str = "",
    recent: list[str] | None = None,
    glossary: list[Any] | None = None,
    rules_list: list[Any] | None = None,
    lang: str = "en",
    outline_data: dict[str, Any] | None = None,
    target_lang: str = "zh-Hans",
) -> tuple[str, dict[str, tuple[int, Unit, list[int]]]]:
    """Build the JSON 1-to-1 batch prompt.

    Returns ``(user_prompt, key_map)`` where ``key_map[key] = (idx, unit,
    local_slot_indices)`` and ``local_slot_indices`` are the unit's own slot
    indices (unshifted, since each JSON value is an isolated string).
    """
    key_map: dict[str, tuple[int, Unit, list[int]]] = {}
    source_obj: dict[str, str] = {}
    for idx, unit in enumerate(units):
        key = str(idx)
        key_map[key] = (idx, unit, [s.index for s in unit.slots])
        source_obj[key] = unit.source_marked()

    pl = languages.profile(lang)["prompt_label"]
    tp = languages.target_profile(target_lang)
    target_label = f"{tp['name_zh']}（{tp['native_name']} / {tp['bcp47']}）"
    parts: list[str] = []
    if book_title:
        parts.append(f"书名：{book_title}")
    if units:
        parts.append(f"章节：{units[0].chapter}")
    parts.append(_JSON_RULES)

    # Concise shared reference context (skipped in fast mode to match single-unit fast context).
    if outline_data and getattr(settings, "context_mode", "steady") != "fast":
        card = outline_card(units, outline_data)
        if card:
            parts.append("【本章卡（只读；不是改写依据）】\n" + card)
    if glossary:
        joined = "\n".join(u.source_plain() for u in units)
        try:
            rel = _glossary_mod.relevant(glossary, joined, lang)
        except Exception:
            rel = None
        if rel:
            try:
                parts.append("【本批适用的锁定术语（只读）】\n"
                             + _glossary_mod.format_for_prompt(rel))
            except Exception:
                pass
    if recent:
        tail = "\n".join(str(r) for r in recent[-3:] if str(r).strip())
        if tail:
            parts.append("【上文参考（只读，不是待译内容）】\n" + tail[:600])

    parts.append(
        "【待译范围（重要）】本次唯一待译内容是最后带标签的 JSON 区块中的键值对；"
        "上方所有【…】条目都是只读参考，不是待译内容，不得抄进译文，"
        f"其中出现的{pl}也不能成为跳过原文的理由。"
        f"每个键的值都要逐字译成{target_label}，不得概括、不得合并、不得漏译。"
    )
    source_json = json.dumps(source_obj, ensure_ascii=False)
    parts.append(f"<SOURCE_JSON>{source_json}</SOURCE_JSON>")
    return "\n\n".join(p for p in parts if p), key_map


# ---------------------------------------------------------------------------
# Output token budget
# ---------------------------------------------------------------------------

def batch_output_max_tokens(units: list[Unit], target_language: str = "zh",
                            model_max_tokens: int = 0) -> int:
    """Dynamic output-token budget for a JSON batch (>= 4096).

    Reserves generous headroom so 8000..12000-char batches are not starved.
    Capped only by ``model_max_tokens`` when it is > 0; otherwise allows up to
    16384.
    """
    total_chars = sum(len(u.source_plain()) for u in units)
    budget = max(4096, int(total_chars * 1.9) + len(units) * 48 + 768)
    if model_max_tokens and model_max_tokens > 0:
        budget = min(budget, model_max_tokens)
    else:
        budget = min(budget, 16384)
    return max(1, budget)


# ---------------------------------------------------------------------------
# Strict JSON batch response parsing
# ---------------------------------------------------------------------------

class DuplicateKeyError(ValueError):
    """Raised by the object_pairs_hook when a JSON object repeats a key."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise DuplicateKeyError(key)
        out[key] = value
    return out


_FENCE_RE = re.compile(r"^\s*```(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n?[ \t]*```\s*$")


def _loads_strict(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_reject_duplicate_keys)


def _rescue_unlocked_markers(unit: Unit, value: str) -> str | None:
    """Salvage omitted slot markers when ALL slots in the unit are unlocked."""
    if any(s.locked for s in unit.slots) or not unit.slots:
        return None
    matches = list(MARKER_RE.finditer(value))
    if not matches:
        if len(unit.slots) == 1 and value.strip():
            return f"⟦{unit.slots[0].index}⟧{value}"
        return None
    if len(unit.slots) < 2:
        return None
    indices = [int(m.group(1)) for m in matches]
    expected = [s.index for s in unit.slots]
    if len(indices) != len(set(indices)) or not set(indices).issubset(set(expected)):
        return None
    segments: dict[int, str] = {}
    leading = value[:matches[0].start()]
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(value)
        segments[int(m.group(1))] = value[m.end():end]
    if leading.strip():
        segments[expected[0]] = leading + segments.get(expected[0], "")
    rebuilt = "".join(f"⟦{s.index}⟧{segments.get(s.index, '')}" for s in unit.slots)
    return rebuilt if rules.validate_markers(unit, rebuilt) else None


def _validate_obj(obj: Any, expected_items: dict[str, Unit]) -> tuple[dict[str, str] | None, str]:
    if not isinstance(obj, dict):
        return (None, "not_object")
    expected_keys = set(expected_items.keys())
    got_keys = set(obj.keys())
    if got_keys != expected_keys:
        missing = expected_keys - got_keys
        extra = got_keys - expected_keys
        if missing:
            return (None, f"missing_keys:{','.join(sorted(missing))}")
        return (None, f"extra_keys:{','.join(sorted(extra))}")
    out: dict[str, str] = {}
    for key, unit in expected_items.items():
        value = obj.get(key)
        if not isinstance(value, str):
            return (None, f"non_string_value:{key}")
        src = unit.source_plain().strip()
        if src and not value.strip():
            return (None, f"empty_value:{key}")
        if not rules.validate_markers(unit, value):
            rescued = _rescue_unlocked_markers(unit, value)
            if rescued is None:
                return (None, f"marker_mismatch:{key}")
            value = rescued
        out[key] = value
    return (out, "")


def parse_json_batch_response(
    raw_text: str | None,
    payload: dict[str, Any] | None,
    expected_items: dict[str, Unit],
    *,
    finish_reason: str = "",
) -> tuple[dict[str, str] | None, str]:
    """Parse and strictly validate a JSON 1-to-1 batch response.

    Returns ``(mapping, "")`` on success or ``(None, reason)`` on failure.
    ``finish_reason == "length"`` is rejected FIRST (truncated output).
    Duplicate keys fail immediately. A single outer Markdown fence is stripped
    only when the raw parse fails. If ``raw_text`` is empty and ``payload`` is
    a dict, the payload is validated directly.
    """
    if str(finish_reason or "").lower() == "length":
        return (None, "truncated_length")
    text = raw_text or ""
    if text.strip():
        # Step 1: raw parse.
        try:
            obj = _loads_strict(text)
        except DuplicateKeyError:
            return (None, "duplicate_key")
        except (json.JSONDecodeError, ValueError):
            # Step 2: strip ONE complete outer Markdown fence and retry.
            m = _FENCE_RE.match(text)
            if not m:
                return (None, "json_decode_error")
            try:
                obj = _loads_strict(m.group(1))
            except DuplicateKeyError:
                return (None, "duplicate_key")
            except (json.JSONDecodeError, ValueError):
                return (None, "json_decode_error")
        return _validate_obj(obj, expected_items)

    # Empty raw text: fall back to the structured payload if present.
    if isinstance(payload, dict):
        return _validate_obj(payload, expected_items)
    return (None, "empty_response")
