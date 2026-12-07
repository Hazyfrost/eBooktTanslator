"""Outline-driven translation (stage A/B).

Three layers: title contract -> chapter card -> book card. Every point carries
unit_id references so a summary can always be traced back to the source.

The outline is working data only: it lives in the local project directory and
is never written into the exported EPUB or any report attachment. It is shown
temporarily in the revision view and can be edited there.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Callable

from . import languages, store
from .manuscript import Manuscript, Unit
from .schemas import TranslationSettings

# Analysing every 4.2k-char slice of a 700-unit single-document book would cost
# hundreds of thousands of preparation tokens for a summary that is only used
# as context. Sample evenly instead; ordinary multi-block chapters are below
# this cap and keep their full coverage.
MAX_BLOCKS_PER_CHAPTER = 6

DEFAULTS: dict[str, Any] = {
    "points_per_chapter": 5,
    "key_sentence_ratio": 0.05,
    "recall_sensitivity": "medium",
}

# Default English prompt kept as a constant for older callers; build() asks
# languages.title_system() for the actual book language.
TITLE_SYSTEM = languages.title_system("en")

EXTRACT_SYSTEM = """你在按「标题预期卡」提取章节重点。只输出 JSON：
{"points":[{"text":"中文要点","unit_ids":["d001-u0003"],"answers":"对应哪个预期问题"}],
 "steps":["本章论证步骤，按原文顺序"],
 "outside_title":["正文有、但标题没有概括到的重要内容（含 unit_ids）"],
 "unfulfilled":["标题承诺但正文未见的内容"]}
每条要点必须给出证据所在的 unit_id；不得添加原文没有的观点；不得翻译全文。"""

BOOK_SYSTEM = """你把各章卡片综合为全书大纲。只输出 JSON：
{"thesis":"一句话核心命题","argument_chain":[{"from":"章标题","to":"章标题","relation":"递进/转折/反驳/例证"}],
 "concept_evolution":["跨章概念的语义变化"],"key_chapters":["需要重点翻译的章"],"conflicts":["章间矛盾或术语漂移"]}
输入是章卡而不是原文；不得臆造章卡里没有的内容。"""

OPINION_SYSTEM = """用户会对大纲提出修改意见。只输出 JSON：
{"patches":[{"type":"book_thesis|chapter_point|chapter_step|term|argument_chain",
"chapter_id":"doc_id 或空","target":"要改的旧内容","replacement":"新内容",
"reason":"理由","evidence_unit_ids":["unit_id"],"confidence":0.0}]}
证据必须来自用户意见或原文 unit_id；没有证据的观点性改写不要输出。"""

NEGATION_RE = re.compile(
    r"\b(not|never|neither|nor|unless|without|cannot|only if|if and only if|"
    r"more than|less than|no more than|at least|except|provided that)\b", re.I)
PRONOUN_RE = re.compile(
    r"\b(it|they|this|that|these|those|such|the former|the latter|the same|ibid)\b", re.I)
CROSSREF_RE = re.compile(
    r"(see (above|below|infra|supra)|cf\.|op\. cit\.|loc\. cit\.|as we (saw|shall see)|"
    r"in the (previous|following|next) chapter|[“\"])", re.I)
NUMBER_RE = re.compile(r"\b(1[5-9]\d{2}|20\d{2})\b")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]{3,}")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# --- UI language (Contract v3 §3.7) -----------------------------------------
# The outline meta-language stays concise Chinese by default (approved), while
# entities / proper nouns always keep their original-language form. The
# parameter is optional and extensible so a future UI i18n layer can pass any
# BCP-47 tag without touching call sites.
DEFAULT_UI_LANGUAGE = "zh-Hans"


def _ui_language(ui_language: str | None = None) -> str:
    """Normalise a UI language tag; never raises on unknown/custom tags."""
    tag = (ui_language or DEFAULT_UI_LANGUAGE).strip() or DEFAULT_UI_LANGUAGE
    try:
        return languages.normalize(tag) if hasattr(languages, "normalize") else tag
    except Exception:
        return tag


def _lang_profile(tag: str | None) -> dict[str, Any]:
    """Safe profile lookup: zh-Hans / zh-Hant / zh-TW / zh-HK / ko / custom tags."""
    try:
        return languages.profile(tag or DEFAULT_UI_LANGUAGE) or {}
    except Exception:
        try:
            return languages.profile("en") or {}
        except Exception:
            return {}


def _recall_patterns(tag: str | None) -> dict[str, Any]:
    """Safe recall-pattern lookup with a word-regex fallback (no KeyError)."""
    try:
        return languages.recall_patterns(tag or DEFAULT_UI_LANGUAGE) or {}
    except Exception:
        return {"word": WORD_RE}


def _word_re(tag: str | None):
    return _recall_patterns(tag).get("word") or WORD_RE


def _meta_language_note(ui_language: str | None = None) -> str:
    """One-line instruction appended to outline system prompts."""
    tag = _ui_language(ui_language)
    if tag.lower().startswith("zh"):
        return "元语言：简体中文，简洁；人名、书名、术语等专有名词保留原文，不译。"
    return ("Meta-language: concise English; keep entities and proper nouns "
            "(names, titles, terms) in their original language.")


def extract_system(ui_language: str = DEFAULT_UI_LANGUAGE) -> str:
    return EXTRACT_SYSTEM + "\n" + _meta_language_note(ui_language)


def book_system(ui_language: str = DEFAULT_UI_LANGUAGE) -> str:
    return BOOK_SYSTEM + "\n" + _meta_language_note(ui_language)


def opinion_system(ui_language: str = DEFAULT_UI_LANGUAGE) -> str:
    return OPINION_SYSTEM + "\n" + _meta_language_note(ui_language)


def title_system(source_language: str | None = None,
                 ui_language: str = DEFAULT_UI_LANGUAGE) -> str:
    """Title-contract system prompt for the book language + UI meta-language."""
    try:
        base = languages.title_system(source_language or "en")
    except Exception:
        base = TITLE_SYSTEM
    return base + "\n" + _meta_language_note(ui_language)


def params(settings: TranslationSettings) -> dict[str, Any]:
    return {
        "points_per_chapter": max(3, min(8, int(settings.points_per_chapter or 5))),
        "key_sentence_ratio": min(0.30, max(0.01, float(settings.key_sentence_ratio or 0.05))),
        "recall_sensitivity": settings.recall_sensitivity or "medium",
    }


def load(book_id: str) -> dict[str, Any]:
    return store.load_outline(book_id)


def _empty(book_id: str, settings: TranslationSettings) -> dict[str, Any]:
    return {
        "book_id": book_id, "version": 0, "updated_at": now(),
        "generated_by": "none", "model": "", "params": params(settings),
        "book": {"thesis": "", "argument_chain": [], "concept_evolution": [],
                 "key_chapters": [], "conflicts": []},
        "chapters": [], "index": {}, "key_units": [], "history": [],
    }


def _visible(doc_units: list[Unit]) -> list[Unit]:
    return [u for u in doc_units if not u.is_blank() and u.doc_id != "@opf"]


def _headings(doc_units: list[Unit]) -> list[str]:
    return [u.source_plain().strip()[:120] for u in doc_units
            if u.kind == "heading" and u.source_plain().strip()][:20]


def _blocks(doc_units: list[Unit], max_chars: int = 4200) -> list[list[Unit]]:
    units = _visible(doc_units)
    out: list[list[Unit]] = []
    cur: list[Unit] = []
    size = 0
    for u in units:
        if u.kind == "heading" and cur:
            out.append(cur)
            cur, size = [], 0
        cur.append(u)
        size += len(u.source_plain())
        if size >= max_chars:
            out.append(cur)
            cur, size = [], 0
    if cur:
        out.append(cur)
    return out


def _call(adapter: Any, system: str, user: str, purpose: str) -> dict[str, Any]:
    try:
        payload = adapter.complete(system, user, purpose,
                                   timeout=45, max_tokens=1200).payload
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _valid_ids(ms: Manuscript, ids: Any, limit: int = 6) -> list[str]:
    if not isinstance(ids, list):
        return []
    return [str(x) for x in ids if isinstance(x, str) and ms.unit(str(x))][:limit]


def _fallback_chapter(ms: Manuscript, doc: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    """Deterministic outline when no live model is available (also used on errors).

    The title contract actively guides extraction: candidate blocks are ranked by
    how much of the title vocabulary they contain, so the chapter points answer
    what the heading promised instead of just taking the first N paragraphs.
    Short-only documents (TOC, front matter) still get a traceable point, but
    are flagged for human review rather than silently producing an empty card.
    """
    heads = _headings(doc.units)
    title = (doc.title or "").strip() or "（无标题章节）"
    word_re = _word_re(getattr(ms, "source_language", None) or "en")
    keywords = {w.lower() for w in word_re.findall(title) if len(w) > 3}
    contract = {
        "scope": title, "questions": [f"本章围绕「{title}」要回答什么？"],
        "expected_claims": [], "concepts": sorted(keywords)[:8],
        "relation": "按目录顺序承接前后章",
    }
    candidates: list[tuple[int, int, dict[str, Any]]] = []
    for order, block in enumerate(_blocks(doc.units)):
        visible = [u for u in block if not u.is_blank()]
        if not visible:
            continue
        body = [u for u in visible
                if u.kind != "heading" and len(u.source_plain().strip()) > 30]
        pool = body or visible
        u = max(pool, key=lambda x: len(x.source_plain().strip()))
        text = re.sub(r"\s+", " ", u.source_plain().strip())[:110]
        if not text:
            continue
        blob = " ".join(x.source_plain().lower() for x in visible)
        score = sum(1 for k in keywords if k in blob)
        candidates.append((score, -order, {
            "text": text, "unit_ids": _valid_ids(ms, [u.unit_id]),
            "short": not bool(body),
        }))
    # Title relevance first; original reading order breaks ties.
    candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)

    kept = candidates[:cfg["points_per_chapter"]]
    points: list[dict[str, Any]] = []
    outside: list[dict[str, Any]] = []
    for _, _, item in kept:
        points.append({"text": item["text"], "unit_ids": item["unit_ids"],
                       "answers": "标题预期"})
        low = item["text"].lower()
        if keywords and not any(k in low for k in keywords):
            outside.append({"text": item["text"], "unit_ids": item["unit_ids"]})
    short_only = bool(kept) and all(c[2]["short"] for c in kept)
    unfulfilled: list[str] = []
    if not points:
        unfulfilled.append("标题所指内容未在正文中定位到，需人工核查")
    elif short_only:
        unfulfilled.append("本章只有短句或目录条目，要点由标题预期卡推定，需人工核查")
    return {
        "doc_id": doc.doc_id, "title": title,
        "confidence": 0.25 if short_only else 0.35,
        "title_contract": contract,
        "headings": heads,
        "points": points,
        "steps": heads[:6] or [f"{title}：论证展开"],
        "outside_title": outside[:4],
        "unfulfilled": unfulfilled,
        "key_units": [p["unit_ids"][0] for p in points[:2] if p.get("unit_ids")],
        "generated_by": "fallback",
    }


def _extract_block(adapter: Any, contract: dict[str, Any],
                   block: list[Any],
                   ui_language: str = DEFAULT_UI_LANGUAGE) -> dict[str, Any]:
    src = "\n".join(f"[{u.unit_id}] {u.source_plain()[:600]}" for u in block)[:9000]
    return _call(adapter, extract_system(ui_language),
                 f"标题预期卡：{contract}\n\n本章原文片段：\n{src}", "outline_extract")


def _chapter_card(ms: Manuscript, doc: Any, adapter: Any,
                  settings: TranslationSettings, cfg: dict[str, Any],
                  live: bool, block_workers: int = 1,
                  ui_language: str = DEFAULT_UI_LANGUAGE) -> dict[str, Any]:
    """Analyse one document; safe to run in a worker thread."""
    if not live:
        return _fallback_chapter(ms, doc, cfg)
    units = _visible(doc.units)
    heads = _headings(doc.units)
    head_text = "\n".join(heads[:12])
    first = "\n".join(u.source_plain()[:500] for u in units[:2])
    last = "\n".join(u.source_plain()[:400] for u in units[-1:])
    tc = _call(adapter, title_system(getattr(settings, "source_language", None),
                                     ui_language),
               f"章节标题：{doc.title}\n小节标题：\n{head_text}\n首段：\n{first}\n末段：\n{last}",
               "outline_title")
    contract = {
        "scope": str(tc.get("scope", ""))[:300],
        "questions": [str(x)[:180] for x in tc.get("questions", []) if isinstance(x, str)][:6],
        "expected_claims": [str(x)[:180] for x in tc.get("expected_claims", []) if isinstance(x, str)][:6],
        "concepts": [str(x)[:60] for x in tc.get("concepts", []) if isinstance(x, str)][:12],
        "relation": str(tc.get("relation", ""))[:200],
    }
    pts: list[dict[str, Any]] = []
    steps: list[str] = []
    outside: list[Any] = []
    unfulfilled: list[Any] = []
    blocks = _blocks(doc.units)
    if len(blocks) > MAX_BLOCKS_PER_CHAPTER:
        step = (len(blocks) - 1) / (MAX_BLOCKS_PER_CHAPTER - 1)
        blocks = [blocks[round(i * step)] for i in range(MAX_BLOCKS_PER_CHAPTER)]
    if block_workers > 1 and len(blocks) > 1:
        with ThreadPoolExecutor(max_workers=min(block_workers, len(blocks)),
                                thread_name_prefix="outline-block") as pool:
            got_blocks = list(pool.map(
                lambda b: _extract_block(adapter, contract, b, ui_language), blocks))
    else:
        got_blocks = [_extract_block(adapter, contract, b, ui_language) for b in blocks]
    for got in got_blocks:
        for p in got.get("points", []) if isinstance(got.get("points"), list) else []:
            if not isinstance(p, dict):
                continue
            uid = _valid_ids(ms, p.get("unit_ids"))
            if uid:
                pts.append({"text": str(p.get("text", ""))[:220], "unit_ids": uid,
                            "answers": str(p.get("answers", ""))[:120]})
        steps += [str(x)[:180] for x in got.get("steps", []) if isinstance(x, str)][:4]
        outside += [x for x in got.get("outside_title", []) if isinstance(x, (str, dict))][:2]
        unfulfilled += [x for x in got.get("unfulfilled", []) if isinstance(x, str)][:2]
    if not pts:
        return _fallback_chapter(ms, doc, cfg)
    title = doc.title
    if re.search(r"\.(x?html?|htm)$", title, re.I):
        title = next((h.strip() for h in heads if h.strip()), title)
    return {
        "doc_id": doc.doc_id, "title": title, "confidence": 0.8,
        "title_contract": contract, "headings": heads,
        "points": pts[:cfg["points_per_chapter"]],
        "steps": steps[:8], "outside_title": outside[:4],
        "unfulfilled": unfulfilled[:4],
        "key_units": [p["unit_ids"][0] for p in pts[:2] if p.get("unit_ids")],
        "generated_by": "model",
    }


def build(ms: Manuscript, adapter: Any, settings: TranslationSettings,
          progress: Callable[[str], None] | None = None,
          cancel: Callable[[], bool] | None = None,
          ui_language: str = DEFAULT_UI_LANGUAGE) -> dict[str, Any]:
    cfg = params(settings)
    ui_language = _ui_language(ui_language)
    live = getattr(adapter, "name", "") != "mock"
    data = _empty(ms.book_id, settings)
    data["generated_by"] = "model" if live else "fallback"
    data["model"] = getattr(adapter, "model", "") or "fallback"

    docs = [d for d in ms.documents if d.doc_id != "@opf" and d.units]
    chapters: list[dict[str, Any]] = [None] * len(docs)  # type: ignore[list-item]
    workers = 1
    if live:
        configured = int(getattr(settings, "concurrency", 1) or 1)
        workers = max(1, min(4, configured, len(docs)))
    serial = workers <= 1 or len(docs) <= 1
    if serial:
        for i, doc in enumerate(docs):
            if cancel and cancel():
                break
            if progress:
                progress(f"大纲 {i + 1}/{len(docs)}：{doc.title}")
            try:
                chapters[i] = _chapter_card(
                    ms, doc, adapter, settings, cfg, live,
                    block_workers=max(1, min(4, configured)) if live else 1,
                    ui_language=ui_language)
            except Exception:
                chapters[i] = _fallback_chapter(ms, doc, cfg)
    else:
        done = 0
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="outline") as pool:
            futures = {
                pool.submit(_chapter_card, ms, doc, adapter, settings, cfg, live, 1,
                            ui_language): i
                for i, doc in enumerate(docs)
            }
            for future in as_completed(futures):
                i = futures[future]
                try:
                    chapters[i] = future.result()
                except Exception:
                    chapters[i] = _fallback_chapter(ms, docs[i], cfg)
                done += 1
                if progress:
                    progress(f"大纲 {done}/{len(docs)}：{docs[i].title}")
                if cancel and cancel():
                    break
    chapters = [c if c is not None else _fallback_chapter(ms, docs[i], cfg)
                for i, c in enumerate(chapters)]
    data["chapters"] = chapters

    if live and chapters:
        compact = "\n".join(
            f"[{c['doc_id']}] {c['title']}｜要点：" + "；".join(
                str(p.get("text", ""))[:80] for p in c["points"][:5])
            for c in chapters)[:12000]
        book = _call(adapter, book_system(ui_language),
                     f"各章卡片：\n{compact}", "outline_book")
        if book.get("thesis"):
            data["book"] = {
                "thesis": str(book.get("thesis", ""))[:400],
                "argument_chain": [x for x in book.get("argument_chain", []) if isinstance(x, dict)][:20],
                "concept_evolution": [str(x)[:200] for x in book.get("concept_evolution", []) if isinstance(x, str)][:10],
                "key_chapters": [str(x)[:120] for x in book.get("key_chapters", []) if isinstance(x, str)][:10],
                "conflicts": [str(x)[:200] for x in book.get("conflicts", []) if isinstance(x, str)][:10],
            }
        else:
            _fallback_book(data, chapters, ms)
    else:
        _fallback_book(data, chapters, ms)

    data["index"] = build_index(ms, data, settings)
    data["key_units"] = key_units(ms, data, settings)
    data["version"] = int(load(ms.book_id).get("version", 0)) + 1
    data["updated_at"] = now()
    store.save_outline(ms.book_id, data)
    store.append_outline_history(ms.book_id, {
        "version": data["version"], "at": data["updated_at"], "kind": "build",
        "generated_by": data["generated_by"], "chapters": len(chapters),
    })
    return data


def _fallback_book(data: dict[str, Any], chapters: list[dict[str, Any]], ms: Manuscript) -> None:
    titles = [c["title"] for c in chapters[:12]]
    data["book"] = {
        "thesis": f"《{ms.title or '本书'}》依次讨论：" + "；".join(titles[:6]),
        "argument_chain": [{"from": titles[i], "to": titles[i + 1], "relation": "承接"}
                           for i in range(min(len(titles) - 1, 8))],
        "concept_evolution": [], "key_chapters": titles[:3], "conflicts": [],
    }


def build_index(ms: Manuscript, data: dict[str, Any],
                settings: TranslationSettings) -> dict[str, list[str]]:
    keys: set[str] = set()
    for ch in data.get("chapters", []):
        for c in ch.get("title_contract", {}).get("concepts", []) or []:
            if isinstance(c, str) and len(c) > 2:
                keys.add(c.lower())
    for g in settings.glossary or []:
        src = getattr(g, "source", "") if not isinstance(g, dict) else g.get("source", "")
        if isinstance(src, str) and len(src) > 2:
            keys.add(src.lower())
    idx: dict[str, list[str]] = {}
    for u in ms.all_units():
        if u.doc_id == "@opf":
            continue
        low = u.source_plain().lower()
        for k in keys:
            if k and k in low:
                idx.setdefault(k, []).append(u.unit_id)
    return {k: v[:40] for k, v in idx.items() if v}


def key_units(ms: Manuscript, data: dict[str, Any],
              settings: TranslationSettings) -> list[str]:
    cfg = params(settings)
    out: list[str] = []
    for ch in data.get("chapters", []):
        for uid in ch.get("key_units", []) or []:
            if ms.unit(uid) and uid not in out:
                out.append(uid)
    total = len([u for u in ms.all_units() if u.doc_id != "@opf" and not u.is_blank()])
    want = max(1, int(total * cfg["key_sentence_ratio"]))
    for ch in data.get("chapters", []):
        for p in ch.get("points", []) or []:
            for uid in p.get("unit_ids", []) or []:
                if ms.unit(uid) and uid not in out and len(out) < want:
                    out.append(uid)
    if not out:
        candidates = sorted(
            (u for u in ms.all_units() if u.doc_id != "@opf" and not u.is_blank()),
            key=lambda u: len(u.source_plain()), reverse=True)
        out = [u.unit_id for u in candidates[:want]]
    return out[:max(want, len(out))]


# ---------- editing, versions and opinions ----------

def edit(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = load(book_id) or _empty(book_id, TranslationSettings())
    old_thesis = str(data.get("book", {}).get("thesis", ""))
    if isinstance(payload.get("book"), dict):
        data["book"].update({k: v for k, v in payload["book"].items()
                             if k in {"thesis", "argument_chain", "concept_evolution",
                                      "key_chapters", "conflicts"}})
    if isinstance(payload.get("chapters"), list):
        by_id = {c.get("doc_id"): c for c in data.get("chapters", [])}
        for ch in payload["chapters"]:
            if isinstance(ch, dict) and ch.get("doc_id") in by_id:
                old = by_id[ch["doc_id"]]
                for k in ("points", "steps", "outside_title", "unfulfilled", "title_contract"):
                    if k in ch:
                        old[k] = ch[k]
    data["version"] = int(data.get("version", 0)) + 1
    data["updated_at"] = now()
    data["edited"] = True
    diff = {
        "book_thesis_changed": old_thesis != data["book"].get("thesis"),
        "chapters_touched": [c.get("doc_id") for c in payload.get("chapters", [])
                             if isinstance(c, dict)],
        "reason": str(payload.get("reason", ""))[:300],
    }
    data["history"] = (data.get("history") or [])[-9:] + [
        {"version": data["version"], "at": data["updated_at"], "kind": "edit", "diff": diff}]
    store.save_outline(book_id, data)
    store.append_outline_history(book_id, {
        "version": data["version"], "at": data["updated_at"], "kind": "edit", "diff": diff})
    return {"ok": True, "version": data["version"], "diff": diff, "outline": data}


def opinion(book_id: str, text: str, chapter_id: str, adapter: Any,
            ui_language: str = DEFAULT_UI_LANGUAGE) -> dict[str, Any]:
    """Natural-language feedback on the outline -> reviewable patch suggestions."""
    data = load(book_id) or _empty(book_id, TranslationSettings())
    chapter = next((c for c in data.get("chapters", []) if c.get("doc_id") == chapter_id), None)
    ctx = (f"全书命题：{data.get('book', {}).get('thesis', '')}\n"
           f"本章卡片：{chapter if chapter else '（全书）'}")
    if getattr(adapter, "name", "") == "mock":
        patches = [{"type": "chapter_point" if chapter else "book_thesis",
                    "chapter_id": chapter_id, "target": "（待确认）",
                    "replacement": text.strip()[:200], "reason": "用户意见（离线模拟）",
                    "evidence_unit_ids": [], "confidence": 0.0, "auto": False}]
    else:
        got = _call(adapter, opinion_system(ui_language),
                    f"{ctx}\n\n用户意见：{text[:800]}", "outline_opinion")
        patches = []
        for p in got.get("patches", []) if isinstance(got.get("patches"), list) else []:
            if isinstance(p, dict) and p.get("replacement"):
                patches.append({**{k: p.get(k) for k in
                                   ("type", "chapter_id", "target", "replacement", "reason")},
                                "evidence_unit_ids": p.get("evidence_unit_ids", []),
                                "confidence": float(p.get("confidence", 0) or 0),
                                "auto": False})
    if not patches:
        patches = [{"type": "book_thesis", "chapter_id": chapter_id, "target": "（待确认）",
                    "replacement": text.strip()[:200], "reason": "模型未给出结构化建议，保留原意见",
                    "evidence_unit_ids": [], "confidence": 0.0, "auto": False}]
    return {"ok": True, "patches": patches, "applied": False,
            "note": "建议未自动生效；确认后才会合并为新版本大纲。"}


def apply_patches(book_id: str, patches: list[dict[str, Any]]) -> dict[str, Any]:
    data = load(book_id) or _empty(book_id, TranslationSettings())
    applied = 0
    for p in patches:
        if not isinstance(p, dict) or not p.get("replacement"):
            continue
        kind = p.get("type")
        if kind == "book_thesis":
            data["book"]["thesis"] = str(p["replacement"])[:400]
            applied += 1
        elif kind in {"chapter_point", "chapter_step"}:
            ch = next((c for c in data.get("chapters", [])
                       if c.get("doc_id") == p.get("chapter_id")), None)
            if ch:
                field = "points" if kind == "chapter_point" else "steps"
                ch.setdefault(field, []).append(
                    {"text": str(p["replacement"])[:220], "unit_ids": [],
                     "answers": "用户确认的修订"} if field == "points"
                    else str(p["replacement"])[:180])
                applied += 1
    if applied:
        data["version"] = int(data.get("version", 0)) + 1
        data["updated_at"] = now()
        data["history"] = (data.get("history") or [])[-9:] + [
            {"version": data["version"], "at": data["updated_at"],
             "kind": "opinion", "applied": applied}]
        store.save_outline(book_id, data)
        store.append_outline_history(book_id, {
            "version": data["version"], "at": data["updated_at"],
            "kind": "opinion", "applied": applied})
    return {"ok": True, "applied": applied, "version": data.get("version", 0),
            "affected_units": affected_units(data)}


def affected_units(data: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for ch in data.get("chapters", []):
        for p in ch.get("points", []) or []:
            for uid in p.get("unit_ids", []) or []:
                if uid not in out:
                    out.append(uid)
    return out[:60]


# ---------- outline card and graded recall ----------

def card(ms: Manuscript, unit: Unit, data: dict[str, Any],
         settings: TranslationSettings) -> dict[str, Any]:
    doc = ms.document(unit.doc_id)
    ch = next((c for c in data.get("chapters", []) if c.get("doc_id") == unit.doc_id), {})
    book = data.get("book", {}) or {}
    points = [str(p.get("text", ""))[:110] for p in (ch.get("points") or [])[:6]]
    steps = [str(s)[:90] for s in (ch.get("steps") or [])[:4]]
    section = ""
    if doc:
        for prev in reversed(doc.units[:unit.order]):
            if prev.kind == "heading" and prev.source_plain().strip():
                section = prev.source_plain().strip()[:100]
                break
    prev_zh = ""
    if doc and unit.order > 0:
        prev = doc.units[unit.order - 1]
        if prev.translation:
            prev_zh = prev.translation_plain()[:240]
    return {
        "chapter": (doc.title if doc else unit.chapter) or "",
        "outline_book": f"全书核心命题：{str(book.get('thesis', ''))[:220]}" if book.get("thesis") else "",
        "outline_chapter": (
            ("本章要点：" + "；".join(f"{i + 1}.{t}" for i, t in enumerate(points)) if points else "")
            + ("\n论证步骤：" + " → ".join(steps) if steps else "")
            + ("\n标题外要点：" + "；".join(
                str(x.get("text", x) if isinstance(x, dict) else x)[:80]
                for x in (ch.get("outside_title") or [])[:2]) if ch.get("outside_title") else "")
        ),
        "section": section,
        "argument_position": f"章节：{section or (doc.title if doc else '')}",
        "previous_translation": prev_zh,
        "key_unit": unit.unit_id in set(data.get("key_units") or []),
        "version": data.get("version", 0),
    }


def needs_recall(ms: Manuscript, unit: Unit, data: dict[str, Any],
                 settings: TranslationSettings) -> tuple[bool, list[str]]:
    cfg = params(settings)
    level = cfg["recall_sensitivity"]
    code = getattr(ms, "source_language", "") or settings.source_language
    pat = languages.recall_patterns(code)
    src = unit.source_plain()
    reasons: list[str] = []
    if pat["negation"].search(src) or (
            NUMBER_RE.search(src) and pat["quantifier"].search(src)):
        reasons.append("否定／条件／量化关系")
    if pat["crossref"].search(src):
        reasons.append("引文或跨章引用")
    if unit.unit_id in set(data.get("key_units") or []):
        reasons.append("大纲标记的重点句")
    if unit.kind == "note" or unit.note_refs or unit.linked_notes:
        reasons.append("注释交叉引用")
    if level in {"medium", "high"}:
        if pat["pronoun"].search(src):
            reasons.append("指代或比较对象不明")
        hits = [k for k, ids in (data.get("index") or {}).items()
                if k in src.lower() and unit.unit_id in ids]
        if len(hits) >= 2:
            reasons.append("多概念密集或术语歧义")
    if level == "high":
        reasons.append("高灵敏度：逐段回查")
    if cfg["key_sentence_ratio"] and unit.kind == "heading":
        reasons.append("标题层级定位")
    return bool(reasons), reasons[:5]


def recall_text(ms: Manuscript, unit: Unit, data: dict[str, Any],
                reasons: list[str]) -> str:
    idx = data.get("index") or {}
    src = unit.source_plain().lower()
    related: list[str] = []
    for k, ids in idx.items():
        if k in src:
            related += [i for i in ids if i != unit.unit_id][:2]
    parts: list[str] = []
    doc = ms.document(unit.doc_id)
    if doc and unit.order + 1 < len(doc.units):
        nxt = doc.units[unit.order + 1]
        if not nxt.is_blank():
            parts.append(f"下一段原文｜{nxt.source_plain()[:400]}")
    # No "[label]" prefixes here: bracketed English recall excerpts look
    # exactly like bracketed editorial prose in <SOURCE_MARKED> and made the
    # model treat real source text as reference metadata. Internal unit ids
    # are hidden as well.
    for uid in list(dict.fromkeys(related))[:3]:
        other = ms.unit(uid)
        if other:
            parts.append(f"相关原文｜{other.source_plain()[:400]}")
    for uid in unit.linked_notes[:2]:
        other = ms.unit(uid)
        if other:
            parts.append(f"引用本注释的正文｜{other.source_plain()[:400]}")
    for uid in unit.note_refs[:2]:
        other = ms.unit(uid)
        if other:
            parts.append(f"关联注释｜{other.source_plain()[:400]}")
    return "\n".join(parts)[:1800]
