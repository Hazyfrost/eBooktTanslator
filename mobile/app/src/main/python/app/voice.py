"""Whose voice is this paragraph?

A published book is not only the author's text. It carries the translator's
preface and notes, an editor's foreword, publisher blurbs and copyright pages.
Learning a "translation method" from those passages would imitate the wrong
person, so the studio classifies every candidate block first:

    author      the author's own prose (including a preface/introduction the
                author wrote) -- the only voice a template may be learned from
    quoted      a quotation the author chose to include; still the author's
                book, so it may be used, but it is labelled separately
    translator  a translator's preface / note / afterword
    editor      an editor's or series editor's note / foreword by someone else
    publisher   copyright, blurb, ISBN, production credits
    unknown     not enough evidence

Heuristics run first (cheap, offline); only the genuinely uncertain
front/back-matter blocks are sent to the model, and only the block text --
never the whole book.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

AUTHOR = "author"
QUOTED = "quoted"
TRANSLATOR = "translator"
EDITOR = "editor"
PUBLISHER = "publisher"
UNKNOWN = "unknown"

ALLOWED = (AUTHOR, QUOTED)

ZH_MARKERS: dict[str, tuple[str, ...]] = {
    TRANSLATOR: ("译者序", "译者的话", "译者前言", "译后记", "译者注", "译注",
                 "译者附记", "翻译说明", "翻译体例", "中译本序", "译本序",
                 "翻译过程", "译名说明"),
    EDITOR: ("编者按", "编者注", "编者的话", "编后记", "编者前言", "校订者",
             "点校说明", "整理者", "丛书序", "推荐序", "他序"),
    PUBLISHER: ("出版说明", "内容简介", "内容提要", "版权页", "图书在版编目",
                "责任编辑", "封面设计", "版式设计", "定价", "版权所有",
                "印次", "开本", "字数"),
}
EN_MARKERS: dict[str, tuple[str, ...]] = {
    TRANSLATOR: ("translator's note", "translator's preface", "note on the translation",
                 "translated by", "translation copyright", "a note on translations",
                 "translator's introduction"),
    EDITOR: ("editor's note", "editor's preface", "editorial note", "edited by",
             "foreword by", "preface by", "series editor", "introduction by"),
    PUBLISHER: ("publisher's note", "all rights reserved", "copyright ©", "copyright (c)",
                "isbn", "printed in", "book design", "cover design", "first published"),
}
FR_MARKERS: dict[str, tuple[str, ...]] = {
    TRANSLATOR: ("note du traducteur", "préface du traducteur", "traduit par"),
    EDITOR: ("note de l'éditeur", "avant-propos de", "édité par"),
    PUBLISHER: ("tous droits réservés", "dépôt légal", "isbn"),
}
DE_MARKERS: dict[str, tuple[str, ...]] = {
    TRANSLATOR: ("anmerkung des übersetzers", "vorwort des übersetzers",
                 "übersetzt von"),
    EDITOR: ("anmerkung des herausgebers", "vorwort von", "herausgegeben von"),
    PUBLISHER: ("alle rechte vorbehalten", "isbn", "druck"),
}
MARKERS = {"en": EN_MARKERS, "fr": FR_MARKERS, "de": DE_MARKERS}

CJK = re.compile(r"[\u3400-\u9fff]")
QUOTE_START = ('"', "“", "「", "『", "‘", "> ")
NOTE_PREFIX = re.compile(r"^\s*(?:\[|【|（|\()?\s*(?:译者注|译注|编者注|編者注|"
                         r"translator'?s note|editor'?s note)", re.I)


FRONT_HINTS = ("序", "前言", "后记", "致谢", "附录", "凡例",
              "foreword", "preface", "acknowledg", "afterword", "appendix",
              "prologue", "epilogue", "avant-propos", "vorwort")


def _marker_hits(text: str, lang: str) -> list[tuple[str, str]]:
    haystack = (text or "").casefold()
    hits: list[tuple[str, str]] = []
    tables = [MARKERS.get(lang or "en", EN_MARKERS), ZH_MARKERS]
    for table in tables:
        for voice, markers in table.items():
            for marker in markers:
                if marker.casefold() in haystack:
                    hits.append((voice, marker))
    return hits


def _looks_quoted(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return False
    if stripped.startswith(QUOTE_START) and stripped.endswith(('"', "”", "」", "』", "’")):
        return True
    # A short block ending with an attribution dash is usually an epigraph.
    return bool(re.search(r"[—–-]{1,2}\s*[A-Z\u4e00-\u9fff][^。！？]{0,40}$", stripped)) \
        and len(stripped) <= 320


def classify(text: str, lang: str = "en", position: float = 0.5,
             kind: str = "paragraph", heading: str = "") -> dict[str, Any]:
    """Heuristic voice of one block. ``position`` is 0..1 inside the book."""
    sample = (text or "")[:400]
    combined = (heading or "") + "\n" + sample
    hits = _marker_hits(combined, lang)
    if hits:
        # Publisher production lines outrank translator/editor claims.
        for voice in (PUBLISHER, TRANSLATOR, EDITOR):
            for hit_voice, marker in hits:
                if hit_voice == voice:
                    return {"voice": voice, "reason": f"标记「{marker}」",
                            "confidence": "high"}
    if NOTE_PREFIX.search(sample):
        return {"voice": TRANSLATOR if "译" in sample[:30] else EDITOR,
                "reason": "注文以译者／编者标记开头", "confidence": "high"}
    if kind in ("metadata", "toc"):
        return {"voice": UNKNOWN, "reason": "目录／元数据不参与学习",
                "confidence": "high"}
    if _looks_quoted(sample):
        return {"voice": QUOTED, "reason": "整段引文（作者引用）", "confidence": "medium"}
    # Front/back-matter *headings* are the only genuinely ambiguous zone: an
    # author's own preface is the author, a "Foreword" may be someone else's.
    # Position alone is not evidence -- a short excerpt's first paragraph is
    # ordinary body text.
    front = (heading or "") + " " + sample[:80]
    if any(hint in front.casefold() for hint in FRONT_HINTS):
        return {"voice": UNKNOWN, "reason": "序／前言／附录等前后附文，需模型判断",
                "confidence": "low"}
    return {"voice": AUTHOR, "reason": "正文默认", "confidence": "medium"}


def classify_units(units: Iterable[Any], lang: str = "en") -> dict[str, dict[str, Any]]:
    """Classify manuscript units. Body pages stay author without a model call."""
    items = list(units)
    total = max(1, len(items))
    out: dict[str, dict[str, Any]] = {}
    for index, unit in enumerate(items):
        row = classify(unit.source_plain(), lang,
                       position=index / total, kind=getattr(unit, "kind", "paragraph"),
                       heading=getattr(unit, "chapter", "") or "")
        row.update({"unit_id": getattr(unit, "unit_id", ""),
                    "excerpt": unit.source_plain()[:160]})
        out[unit.unit_id] = row
    return out


def classify_paragraphs(paras: list[str], lang: str = "zh") -> list[dict[str, Any]]:
    total = max(1, len(paras))
    out: list[dict[str, Any]] = []
    for index, text in enumerate(paras):
        row = classify(text, "zh", position=index / total)
        row.update({"index": index, "excerpt": text[:160]})
        out.append(row)
    return out


def refine(adapter: Any, rows: list[dict[str, Any]], lang: str = "en",
           limit: int = 40) -> list[dict[str, Any]]:
    """Ask the model only about low-confidence blocks (front/back matter)."""
    if adapter is None:
        return rows
    pending = [r for r in rows if r.get("confidence") == "low"][:limit]
    if not pending:
        return rows
    blocks = "\n".join(f"<BLOCK {i + 1}>{r['excerpt'][:600]}</BLOCK {i + 1}>"
                       for i, r in enumerate(pending))
    system = (
        "你是书籍版本分析助手。判断每个区块的作者归属，只输出严格 JSON。\n"
        f"源语言：{lang}。可选：author（作者本人写的正文、自序、致谢、作者引文）、"
        "quoted（作者在文中引用的他人文字）、translator（译者序／译注／译后记）、"
        "editor（编者按、他人序、丛书序）、publisher（版权页、内容简介、出版说明、"
        "责任编辑等出版信息）。只根据文字本身与称呼线索判断，不要臆测。\n"
        '输出：{"blocks":[{"i":1,"voice":"author","why":"简短依据"}]}'
    )
    try:
        result = adapter.complete(system, blocks, "voice_filter")
        payload = result.payload if isinstance(result.payload, dict) else {}
        for row in payload.get("blocks") or []:
            try:
                i = int(row.get("i", 0)) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= i < len(pending):
                voice = str(row.get("voice", ""))
                if voice in (AUTHOR, QUOTED, TRANSLATOR, EDITOR, PUBLISHER):
                    pending[i]["voice"] = voice
                    pending[i]["confidence"] = "model"
                    pending[i]["reason"] = str(row.get("why", ""))[:80]
    except Exception:
        pass
    return rows


def allowed(voice: str) -> bool:
    return voice in ALLOWED
