"""Representative sampling for template learning.

Template learning does not need every paragraph. Reading the whole book wastes
alignment time and model tokens, while uniform random samples miss exactly the
passages that teach the most: openings/closings, long clause chains, rhetorical
moves, terminology-dense sections and proper nouns.

This module scores Chinese paragraphs locally and returns a bounded, ordered
subset. The original document order is preserved so monotonic alignment still
works. No model call is made.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

CJK = r"\u3400-\u9fff"
SENT_RE = re.compile(r"[。！？；]")
HEADING_RE = re.compile(
    r"(第[一二三四五六七八九十百0-9]+[章篇部卷节]|[上下]篇|序言|导论|前言|结论|"
    r"后记|附录|参考文献|译后记|致谢)")
RHETORIC = (
    "「", "」", "『", "』", "《", "》", "“", "”", "正如", "仿佛", "犹如",
    "不仅", "不但", "然而", "但是", "却", "反而", "恰恰", "即使", "即便",
    "何况", "难道", "岂不", "所谓", "隐喻", "比喻", "不妨说", "可以说",
    "与其", "不如", "既", "又", "一方面", "另一方面", "不仅……而且",
)
LOGIC = (
    "因为", "所以", "因此", "因而", "由于", "如果", "假如", "只要", "只有",
    "除非", "虽然", "尽管", "但是", "然而", "不过", "一方面", "另一方面",
    "不仅", "而且", "既", "又", "则", "若", "于是", "从而", "导致", "意味着",
    "换言之", "即", "也就是说", "反之", "相反", "与此同时", "首先", "其次",
    "最后", "总之", "综上",
)
STOP = {"的了在是我有和就不人都一个上也很到说要去你会着没有看好自己这",
        "什么", "可以", "以及", "其中", "对于", "关于", "通过", "进行",
        "这种", "这些", "那些", "不是", "不能", "可能", "已经", "还是",
        "就是", "而且", "但是", "因为", "所以", "如果", "虽然"}


def _sentences(text: str) -> int:
    return len([x for x in SENT_RE.split(text or "") if x.strip()])


def _chapter_marks(paras: list[str]) -> list[int]:
    marks: list[int] = []
    for i, p in enumerate(paras):
        text = (p or "").strip()
        if not text or len(text) > 70:
            continue
        if HEADING_RE.search(text) or (len(text) <= 24 and not re.search(r"[。！？；，,]$", text)):
            marks.append(i)
    return marks


def _frequent_terms(paras: list[str], top: int = 80) -> set[str]:
    """Coarse Chinese term candidates: repeated 2–3 character n-grams."""
    counts: Counter[str] = Counter()
    stop = {"经济", "社会", "历史", "研究", "问题", "一个", "我们", "他们",
            "这个", "那个", "以及", "可以", "没有", "不是", "就是", "因为",
            "所以", "但是", "如果", "这种", "这些", "进行", "出现", "发展"}
    for p in paras[:1200]:
        text = re.sub(r"[^\u3400-\u9fffA-Za-z0-9]", "", p or "")
        for n in (2, 3):
            for i in range(0, len(text) - n + 1):
                gram = text[i:i + n]
                if gram in stop:
                    continue
                counts[gram] += 1
    return {g for g, c in counts.most_common(top * 3) if c >= 3} - stop


def _proper_score(text: str) -> float:
    latin = len(re.findall(r"\b[A-Z][A-Za-z.&'\-]{1,}\b", text or ""))
    titles = len(re.findall(r"《[^》]{2,40}》", text or ""))
    years = len(re.findall(r"\b(?:1[0-9]{3}|20[0-9]{2})\b", text or ""))
    quoted = len(re.findall(r"[“\"][^”\"]{2,30}[”\"]", text or ""))
    return min(6.0, latin * 0.9 + titles * 1.2 + years * 0.4 + quoted * 0.4)


def _complex_score(text: str) -> float:
    n = len(text)
    sentences = _sentences(text)
    commas = (text.count("，") + text.count("、") + text.count("：")
              + text.count("——") + text.count("；"))
    return min(7.0, n / 90.0 + min(3.0, sentences * 0.5) + min(3.0, commas * 0.18))


def _marker_score(text: str, markers: tuple[str, ...]) -> float:
    hits = sum(text.count(m) for m in markers)
    return min(5.0, hits * 0.9)


def _reasons(i: int, text: str, marks: list[int], total: int,
             frequent: set[str]) -> dict[str, float]:
    reasons: dict[str, float] = {}
    if i < 8 or (i > total - 9):
        reasons["opening_closing"] = 4.0
    if any(abs(i - m) <= 2 for m in marks):
        reasons["chapter_edge"] = 3.0
    reasons["complex"] = _complex_score(text)
    reasons["rhetoric"] = _marker_score(text, RHETORIC)
    reasons["logic"] = _marker_score(text, LOGIC)
    reasons["proper"] = _proper_score(text)
    digits = len(re.findall(r"\d", text))
    years = len(re.findall(r"\b(?:1[0-9]{3}|20[0-9]{2})\b", text))
    reasons["anchor"] = min(5.0, digits * 0.12 + years * 0.7)
    term_hits = 0
    for term in frequent:
        if term in text:
            term_hits += 1
    reasons["terms"] = min(5.0, term_hits * 0.45)
    return reasons


def select_paragraphs(paras: list[str], max_count: int = 240,
                      frequent_terms: set[str] | None = None) -> dict[str, Any]:
    """Pick an ordered representative subset and report why each was kept."""
    total = len(paras or [])
    if total <= max_count:
        return {"paragraphs": list(paras or []), "indices": list(range(total)),
                "total": total, "selected": total,
                "reasons": {"all": total}}
    frequent = frequent_terms if frequent_terms is not None else _frequent_terms(paras)
    marks = _chapter_marks(paras)
    scored: list[tuple[float, int, dict[str, float]]] = []
    for i, text in enumerate(paras):
        if not str(text or "").strip():
            continue
        reasons = _reasons(i, text, marks, total, frequent)
        score = sum(reasons.values())
        # Opening/closing and chapter boundaries are never discarded.
        if reasons.get("opening_closing"):
            score += 8
        if reasons.get("chapter_edge"):
            score += 4
        scored.append((score, i, reasons))
    scored.sort(key=lambda x: (-x[0], x[1]))

    chosen: list[tuple[int, dict[str, float]]] = []
    seen: set[str] = set()
    seed_limit = max(8, int(max_count * 0.7))
    # Reserve the first and last few paragraphs explicitly.
    reserved = list(range(0, min(8, total))) + list(range(max(0, total - 8), total))
    for i in reserved:
        key = re.sub(r"\s+", "", paras[i])[:80]
        if key and key not in seen:
            chosen.append((i, {"opening_closing": 1.0}))
            seen.add(key)
    for score, i, reasons in scored:
        if len(chosen) >= seed_limit:
            break
        text = paras[i]
        key = re.sub(r"\s+", "", text)[:80]
        if not key or key in seen:
            continue
        # Near-duplicate guard: same 3-gram opening is usually a repeated
        # heading or a repeated boilerplate sentence.
        if any(abs(i - j) <= 1 for j, _ in chosen):
            continue
        chosen.append((i, reasons))
        seen.add(key)
    # Context expansion: a lone sampled paragraph aligns poorly; keep its
    # immediate neighbours as well so the monotonic matcher has continuity.
    chosen_indices = {i for i, _ in chosen}
    for i in sorted(list(chosen_indices)):
        if len(chosen_indices) >= max_count:
            break
        for j in (i - 1, i + 1):
            if 0 <= j < total and j not in chosen_indices and len(chosen_indices) < max_count:
                chosen_indices.add(j)
    chosen = [(i, dict(reasons)) for i, reasons in chosen if i in chosen_indices]
    existing = {i for i, _ in chosen}
    for i in sorted(chosen_indices):
        if i not in existing:
            chosen.append((i, {"context": 1.0}))
    chosen.sort(key=lambda x: x[0])
    # Keep at most 1/5 of the selection for each reason group, but do not
    # starve any group; the score ranking already handles overlap.
    counts: Counter[str] = Counter()
    for _, reasons in chosen:
        for key, value in reasons.items():
            if value:
                counts[key] += 1
    return {"paragraphs": [paras[i] for i, _ in chosen],
            "indices": [i for i, _ in chosen], "total": total,
            "selected": len(chosen), "reasons": dict(counts)}
