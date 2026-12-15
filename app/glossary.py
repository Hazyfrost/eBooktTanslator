"""Term governance: one concept, one locked translation, with traceability."""
from __future__ import annotations

import re
from typing import Any

from . import languages
from .manuscript import Manuscript
from .schemas import GlossaryEntry, TranslationSettings


def normalize(term: str) -> str:
    return re.sub(r"\s+", " ", term.strip().lower())


def entries(settings: TranslationSettings, ms: Manuscript | None = None) -> list[GlossaryEntry]:
    out = {normalize(e.source): e for e in settings.glossary}
    if ms:
        for raw in ms.glossary:
            try:
                e = GlossaryEntry(**raw)
            except Exception:
                continue
            out.setdefault(normalize(e.source), e)
    return list(out.values())


def term_pattern(source: str, lang: str = "en") -> re.Pattern[str]:
    """Language-aware surface variants. English behaviour is unchanged.

    French/German need their own morphology: a single English ``s|es|ies|ed|ing``
    suffix would miss ``chevaux``, ``Wertformen`` and ``Straße / Strasse``.
    One pattern is shared by glossary.relevant() and termbook.occurrences() so
    both always agree on what counts as a hit.
    """
    return languages.term_pattern(source, lang)


def relevant(items: list[GlossaryEntry], text: str,
             lang: str = "en") -> list[GlossaryEntry]:
    return [e for e in items if term_pattern(e.source, lang).search(text or "")]


def format_for_prompt(items: list[GlossaryEntry]) -> str:
    if not items:
        return "（本次未提供术语表。遇到专业术语时采用该领域长期通行的译法并在全书保持一致；不要臆造权威依据。）"
    lines = []
    for e in items:
        extra = []
        if e.domain:
            extra.append(f"领域：{e.domain}")
        if e.forbidden:
            extra.append(f"禁用译法：{'、'.join(e.forbidden)}")
        if e.note:
            extra.append(f"备注：{e.note}")
        lines.append(f"- {e.source} → {e.target}" + (f"（{'；'.join(extra)}）" if extra else ""))
    return "\n".join(lines)


def compact_for_prompt(items: list[GlossaryEntry], limit: int = 100) -> str:
    """System-prompt form: all agreed renderings, without per-term decoration.

    The system prompt is resent with every single request, so 100 verbose rows
    are pure repeated cost. Full detail (domain / forbidden / note) is still
    sent per unit, but only for terms that actually occur in that unit -- see
    ``context.context_bundle``. Entries with no agreed rendering are omitted:
    they cannot guide the model and only add noise.
    """
    rows = [e for e in items if (e.target or "").strip()][:limit]
    if not rows:
        return format_for_prompt([])
    return "\n".join(f"- {e.source} → {e.target}" for e in rows)


def term_coverage(ms: Manuscript, items: list[GlossaryEntry],
                  lang: str = "") -> dict[str, Any]:
    """Book-wide, measurable rendering consistency.

    ``consistency_report`` only inspects the model's self-reported terms_used,
    which a real gateway may omit. This instead walks the source text: for each
    term with a rendering, find the translated units where the term actually
    occurs and check whether the agreed rendering appears in that unit's
    translation. A miss means the model used some other wording — exactly the
    case a string-based rewrite cannot repair.
    """
    offenders: list[dict[str, str]] = []
    checked_terms = 0
    checked_units = 0
    covered = 0
    code = languages.normalize_code(lang or getattr(ms, "source_language", "en"))
    # Extract every translated unit's source/translation plain text ONCE, so the
    # per-term loop below never re-walks the manuscript or re-renders slots.
    translated_units = [
        (u, u.source_plain(), u.translation_plain())
        for u in ms.all_units() if u.translation is not None
    ]
    for e in items:
        target = (e.target or "").strip()
        if not target:
            continue
        pat = term_pattern(e.source, code)
        units = [(u, src, plain) for (u, src, plain) in translated_units
                 if pat.search(src)]
        if not units:
            continue
        checked_terms += 1
        checked_units += len(units)
        for u, _src, plain in units:
            if target in plain:
                covered += 1
            else:
                offenders.append({
                    "unit_id": u.unit_id, "source": e.source, "target": target,
                    "preview": plain[:160],
                })
    missed = checked_units - covered
    return {
        "checked_terms": checked_terms,
        "checked_units": checked_units,
        "covered": covered,
        "missed": missed,
        "ratio": round(covered / checked_units, 4) if checked_units else 1.0,
        "offenders": offenders[:50],
        "offenders_total": len(offenders),
    }


def consistency_report(ms: Manuscript, items: list[GlossaryEntry],
                       lang: str = "") -> dict[str, Any]:
    """Check locked terms, forbidden renderings and cross-chapter variation.

    The source-side hit test is language-aware: a German compound or a French
    inflected form must count as an occurrence of the locked term.
    """
    code = languages.normalize_code(lang or getattr(ms, "source_language", "en"))
    patterns = {e.source: term_pattern(e.source, code) for e in items}
    used: dict[str, set[str]] = {}
    for u in ms.all_units():
        for pair in u.terms_used:
            src = normalize(str(pair.get("source", "")))
            tgt = str(pair.get("target", "")).strip()
            if src and tgt:
                used.setdefault(src, set()).add(tgt)
    conflicts = [{"source": k, "targets": sorted(v)} for k, v in used.items() if len(v) > 1]

    locked_violations: list[dict[str, str]] = []
    forbidden_hits: list[dict[str, str]] = []
    # Cache each unit's source/translation plain text ONCE for the locked-term
    # loop below, instead of re-rendering slots for every locked term.
    units_cache = [(u, u.source_plain(), u.translation_plain())
                   for u in ms.all_units()]
    for e in items:
        if e.status != "locked":
            continue
        pat = patterns[e.source]
        for u, src, plain in units_cache:
            if not plain:
                continue
            if pat.search(src) and e.target and e.target not in plain:
                locked_violations.append({"unit_id": u.unit_id, "source": e.source, "target": e.target})
            for bad in e.forbidden:
                if bad and bad in plain:
                    forbidden_hits.append({"unit_id": u.unit_id, "term": e.source, "forbidden": bad})
    return {
        "locked_terms": len([e for e in items if e.status == "locked"]),
        "terms_observed": len(used),
        "conflicts": conflicts,
        "locked_violations": locked_violations[:50],
        "forbidden_hits": forbidden_hits[:50],
        "consistent": not conflicts and not locked_violations and not forbidden_hits,
    }
