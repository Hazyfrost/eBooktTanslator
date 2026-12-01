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
"""
from __future__ import annotations

from typing import Any

from . import foreign, glossary, languages
from .manuscript import MARKER_RE, Unit
from .schemas import TranslationSettings

SEG = "⟪ETSEG⟫"
PACK_MAX_CHARS = 600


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
                 outline_data: dict[str, Any] | None = None) -> tuple[str, list[int]]:
    """Return (user_prompt, per-unit marker offsets)."""
    offs = offsets(units)
    combined = SEG.join(_shift(u.source_marked(), off)
                        for u, off in zip(units, offs))
    pl = languages.profile(lang)["prompt_label"]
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
        "整块文本里的每个单元都要逐字译成简体中文；括号内的自然语言照常翻译，"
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
