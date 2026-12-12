"""Outline-driven context.

Instead of attaching large amounts of raw source text to every unit, the
translator receives a compact outline card. Raw source is fetched only when a
graded-recall trigger fires; summaries never replace the original wording.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from . import outline, termref, memory
from .glossary import format_for_prompt, relevant
from .llm import Adapter
from .manuscript import Manuscript, Unit
from .schemas import TranslationSettings

# Paragraph-opening pronouns / demonstratives that depend on the immediately
# preceding paragraph for coreference resolution (gender, number, antecedent).
_PRONOUN_LEAD_RE = re.compile(
    r"^\s*[\"'“‘(\[]*\s*(?:He|She|It|They|This|That|These|Those|Such|His|Her|Its|Their|"
    r"The\s+former|The\s+latter|Il|Elle|Ils|Elles|Ce|Cette|Ces|Er|Sie|Es|Dies|Dieser|Diese)\b",
    re.I,
)


def prepare_book(ms: Manuscript, adapter: Adapter, settings: TranslationSettings,
                 progress: Callable[[str], None] | None = None,
                 cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Build the three-layer outline once; reuse it for every unit."""
    data = outline.build(ms, adapter, settings,
                         progress=lambda msg: progress(msg) if progress else None,
                         cancel=cancel)
    ms.chapter_summaries = {
        c["doc_id"]: "；".join(str(p.get("text", ""))[:120]
                              for p in (c.get("points") or [])[:8])[:1200]
        for c in data.get("chapters", [])
    }
    ms.concepts = sorted({str(c) for ch in data.get("chapters", [])
                          for c in ch.get("title_contract", {}).get("concepts", [])})[:80]
    ms.usage["outline_chunks"] = len(data.get("chapters", []))
    ms.usage["outline_version"] = data.get("version", 0)
    return {"chapters": len(data.get("chapters", [])),
            "version": data.get("version", 0),
            "generated_by": data.get("generated_by"),
            "index_terms": len(data.get("index", {})),
            "key_units": len(data.get("key_units", []))}


CONTEXT_MODES = ("fast", "steady", "slow")
CONTEXT_MODE_LABELS = {"fast": "快速翻译", "steady": "匀速翻译", "slow": "慢速翻译"}


def context_bundle(ms: Manuscript, unit: Unit, items: list[Any],
                   settings: TranslationSettings,
                   mode: str | None = None,
                   outline_data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build the per-unit context at the chosen depth.

    All three modes keep the non-negotiable parts: linked notes (the
    body-note association), matched locked terms, the section heading and
    slot/locked information. Only auxiliary outline/recall material scales.
    ``steady`` is byte-for-byte the previous default behaviour.

    ``outline_data`` lets one run reuse a single in-memory copy of the
    three-layer outline instead of re-reading/re-parsing outline.json for
    every paragraph of a 3000-unit book.
    """
    selected = mode or getattr(settings, "context_mode", "steady")
    if selected not in CONTEXT_MODES:
        selected = "steady"
    data = outline_data if outline_data is not None else (outline.load(ms.book_id) or {})
    if not isinstance(data, dict):
        data = {}
    c = outline.card(ms, unit, data, settings)
    bundle: dict[str, Any] = {**c, "context_mode": selected}

    # Resolve immediate preceding non-blank unit for concurrency fallback / pronoun anchor.
    prev_unit = None
    doc_obj = ms.document(unit.doc_id)
    if doc_obj:
        pos = next((i for i, u in enumerate(doc_obj.units) if u.unit_id == unit.unit_id), -1)
        if pos > 0:
            for pu in reversed(doc_obj.units[:pos]):
                if (pu.source_plain() or "").strip():
                    prev_unit = pu
                    break

    if selected == "fast":
        # Short context: no book/chapter cards, no recall excerpt.
        # However, if the paragraph begins with an anaphoric pronoun/demonstrative,
        # keep a tiny (~120 char) antecedent anchor from the previous paragraph.
        needs_pronoun_anchor = bool(_PRONOUN_LEAD_RE.match(unit.source_plain() or ""))
        prev_zh = str(bundle.get("previous_translation") or "").strip()
        for key in ("outline_book", "outline_chapter", "previous_translation",
                    "version", "argument_position", "recall", "neighbours"):
            bundle.pop(key, None)
        if needs_pronoun_anchor:
            if prev_zh:
                bundle["previous_translation"] = prev_zh[-120:]
            elif prev_unit is not None:
                bundle["previous_source_tail"] = prev_unit.source_plain().strip()[-140:]
    elif not bundle.get("previous_translation") and prev_unit is not None:
        # In steady/slow mode with concurrency > 1, the previous unit may still be
        # in-flight. Fall back to the tail of the previous unit's source text.
        bundle["previous_source_tail"] = prev_unit.source_plain().strip()[-180:]
    if selected == "slow":
        # Long context: fuller outline cards plus neighbouring source text.
        ch = next((x for x in data.get("chapters", [])
                   if x.get("doc_id") == unit.doc_id), {})
        book = data.get("book", {}) or {}
        thesis = str(book.get("thesis", "") or "")[:1200]
        if thesis:
            bundle["outline_book"] = "全书核心命题：" + thesis
        pts = [str(p.get("text", "")) for p in (ch.get("points") or [])[:16]]
        steps = [str(s) for s in (ch.get("steps") or [])[:12]]
        detail = ""
        if pts:
            detail += "本章要点：" + "；".join(f"{i + 1}.{t[:200]}" for i, t in enumerate(pts))
        if steps:
            detail += "\n论证步骤：" + " → ".join(s[:160] for s in steps)
        if detail:
            bundle["outline_chapter"] = detail[:2400]
        if bundle.get("previous_translation"):
            bundle["previous_translation"] = bundle["previous_translation"][:400]
        doc = ms.document(unit.doc_id)
        if doc:
            lo = max(0, unit.order - 2)
            hi = min(len(doc.units), unit.order + 3)
            lines: list[str] = []
            for x in doc.units[lo:hi]:
                if x.unit_id == unit.unit_id or x.is_blank():
                    continue
                label = "前段" if x.order < unit.order else "后段"
                lines.append(f"{label}｜{x.source_plain()[:300]}")
            if lines:
                bundle["neighbours"] = "\n".join(lines)[:1600]

    # Linked notes stay in every card: body-note association is a core promise.
    # NEVER prefix these with "[uid]": that shape is indistinguishable from
    # editorial square brackets in the source and made models treat real
    # bracketed source text as if it were reference metadata. Internal unit
    # ids are also deliberately hidden from the prompt.
    notes: list[str] = []
    for i, uid in enumerate(unit.note_refs):
        nu = ms.unit(uid)
        if nu:
            rendered = (nu.translation_plain()[:600]
                        or "（该注释尚未翻译，上面原文仅作语义参考，不是待译内容）")
            notes.append(f"注释 {i + 1}｜原文：{nu.source_plain()[:600]}"
                         f"｜译文：{rendered}")
    if notes:
        bundle["notes"] = notes

    # Reference renderings for terms outside the glossary (termbook -> manual/
    # template glossary -> dictionary -> Wikipedia -> web), cached per book.
    try:
        hint_text = termref.format_for_unit(ms.book_id, unit.source_plain())
    except Exception:
        hint_text = ""
    if hint_text:
        bundle["term_hints"] = hint_text

    # Global translation memory: exact repeated paragraphs are shown as a
    # reference only. The book glossary and the source still win.
    try:
        mem_rows = memory.lookup(unit.source_plain(), target_lang=getattr(settings, "target_language", "zh-Hans"))
    except Exception:
        mem_rows = []
    if mem_rows:
        bundle["memory_hint"] = memory.format_hint(mem_rows)

    rel = relevant(items, unit.source_plain(),
                   getattr(ms, "source_language", settings.source_language))
    bundle["glossary"] = format_for_prompt(rel) if rel else ""

    if selected == "fast":
        bundle["recall_hit"] = False
        bundle["recall_reasons"] = []
        bundle.pop("recall", None)
    else:
        hit, reasons = outline.needs_recall(ms, unit, data, settings)
        bundle["recall_hit"] = hit
        bundle["recall_reasons"] = reasons
        if hit:
            text = outline.recall_text(ms, unit, data, reasons)
            if text:
                bundle["recall"] = text
    return bundle
