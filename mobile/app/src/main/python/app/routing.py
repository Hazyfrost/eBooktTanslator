"""Tiered model routing: strong model for what matters, light model for the rest.

"抓大放小" applied to *resources*, not to translation quality: every unit is
translated exactly once, but only the units where a weaker model is likely to
hurt the book (outline key sentences, headings, term-dense or very dense
paragraphs) go to the expensive model. Everything else -- ordinary narrative,
dialogue, short lines -- goes to the fast/cheap model.

Routing is decided once per run from local signals only (0 tokens), then
smoothed so tiers form contiguous runs: batches never mix tiers, and short
light gaps between strong units are absorbed instead of fragmenting batches.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

STRONG = "strong"
LIGHT = "light"

# Light runs shorter than this that sit between/next to strong units are
# promoted to strong, so a 5% key-sentence ratio does not shred batches.
MIN_LIGHT_RUN = 3
# A paragraph is "dense" (argument, legal, academic prose) when it is long AND
# its sentences are long on average.
DENSE_MIN_CHARS = 700
DENSE_AVG_WORDS = 32
# Locked glossary hits in one unit that make it term-critical.
TERM_HITS_STRONG = 2

_STRONG_KINDS = {"heading", "metadata"}
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?;:。！？；])\s+")
_WORD_RE = re.compile(r"[A-Za-zÀ-ÿ0-9’'\-]+")


def _is_dense(text: str) -> bool:
    if len(text) < DENSE_MIN_CHARS:
        return False
    sentences = [s for s in _SENT_SPLIT_RE.split(text) if s.strip()]
    if not sentences:
        return False
    words = len(_WORD_RE.findall(text))
    return words / len(sentences) >= DENSE_AVG_WORDS


def _locked_terms(glossary: Iterable[Any]) -> list[re.Pattern[str]]:
    out: list[re.Pattern[str]] = []
    for e in glossary or []:
        if getattr(e, "status", "") != "locked":
            continue
        src = str(getattr(e, "source", "") or "").strip()
        if len(src) >= 2:
            out.append(re.compile(r"(?<![A-Za-z0-9])" + re.escape(src) + r"(?![A-Za-z0-9])",
                                  re.IGNORECASE))
    return out


def unit_reason(unit: Any, *, key_ids: set[str], title_unit_id: str,
                term_patterns: list[re.Pattern[str]]) -> str:
    """Why ``unit`` needs the strong model; "" means the light model is fine."""
    uid = str(getattr(unit, "unit_id", "") or "")
    if uid and uid == title_unit_id:
        return "title"
    if getattr(unit, "kind", "") in _STRONG_KINDS:
        return "heading"
    if uid in key_ids:
        return "key_sentence"
    text = unit.source_plain() if hasattr(unit, "source_plain") else str(unit)
    if term_patterns:
        hits = 0
        for p in term_patterns:
            if p.search(text):
                hits += 1
                if hits >= TERM_HITS_STRONG:
                    return "term_dense"
    if _is_dense(text):
        return "dense"
    return ""


def plan(units: list[Any], *, outline_data: dict[str, Any] | None,
         glossary: Iterable[Any] = (), title_unit_id: str = "",
         min_light_run: int = MIN_LIGHT_RUN) -> tuple[dict[str, str], dict[str, int]]:
    """Return ``({unit_id: tier}, stats)`` for the units of one run.

    ``units`` must be in source order; smoothing only joins neighbours within
    the same document (batches never cross documents anyway).
    """
    key_ids = {str(x) for x in ((outline_data or {}).get("key_units") or [])}
    patterns = _locked_terms(glossary)
    reasons = [unit_reason(u, key_ids=key_ids, title_unit_id=title_unit_id,
                           term_patterns=patterns) for u in units]
    tiers = [STRONG if r else LIGHT for r in reasons]

    # Smooth: promote short light runs that touch a strong unit in the same doc.
    n = len(units)
    i = 0
    promoted = 0
    while i < n:
        if tiers[i] != LIGHT:
            i += 1
            continue
        j = i
        doc = getattr(units[i], "doc_id", "")
        while j < n and tiers[j] == LIGHT and getattr(units[j], "doc_id", "") == doc:
            j += 1
        left = i > 0 and tiers[i - 1] == STRONG and getattr(units[i - 1], "doc_id", "") == doc
        right = j < n and tiers[j] == STRONG and getattr(units[j], "doc_id", "") == doc
        if (j - i) < min_light_run and (left or right):
            for k in range(i, j):
                tiers[k] = STRONG
            promoted += j - i
        i = j

    out = {str(u.unit_id): t for u, t in zip(units, tiers)}
    stats: dict[str, int] = {"strong": tiers.count(STRONG), "light": tiers.count(LIGHT),
                             "smoothed": promoted}
    for r in reasons:
        if r:
            stats[f"reason_{r}"] = stats.get(f"reason_{r}", 0) + 1
    return out, stats
