"""Three-step lookup for words the translation could not explain.

User-approved ladder (no bundled offline bilingual dictionary):

    1. the concordance built from this book;
    2. a word-only query to the model itself, used as a *bilingual dictionary*
       (`英汉/汉英`); only the word is sent, never a paragraph of the book;
    3. a low-confidence candidate in the book's 待补词条 list, which becomes
       an active term only after a human accepts it.

Step 2 is deliberately bounded (settings.lexicon_max) and is only reached for
words that are actually reported as suspicious by the translation QA.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from . import glossary, languages, llm, store, termbook, usage as usage_mod
from .manuscript import Manuscript
from .rules import BRACKET_RE
from .schemas import TranslationSettings

MAX_CANDIDATES = 60

LEX_SYSTEM = """你是一部英汉／汉英双语词典的释义助手。只输出严格 JSON 对象，不要输出 JSON 以外的内容。
用户只会给你一个单独的词条，不会给你书稿正文。

【规则】
1. 只解释这一个词条本身，不要联系上下文，不要虚构它在某本书里的特殊含义。
2. target 给出最常用、最中性的简体中文译法；一个词条只给一个主译法，不要把多个义项塞进 target。
3. 若该词是人名、地名、民族或党派称谓，或你无法确定可靠译法，target 必须留空字符串，并在 note 中说明原因。
4. 不要把普通词当成专有名词，也不要把专有名词当成普通词。
5. note 用一句简体中文说明词性与适用语境；没有把握时明确写「不确定」。

【输出格式】严格 JSON：{"target": "...", "note": "...", "confidence": "high|medium|low"}"""


def lex_system(target_lang: str = "zh-Hans", *,
               ui_language: str = "zh-Hans") -> str:
    """LEX_SYSTEM with the target output language made explicit.

    ``LEX_SYSTEM`` stays untouched for backward compatibility; this builder
    swaps the hardcoded 简体中文 wording for the active target language so the
    word-only dictionary step never answers in the wrong language.
    """
    tp = languages.target_profile(target_lang)
    label = (f"{tp['name_zh']}译法（Target output language: "
             f"{tp['native_name']} ({tp['bcp47']})）")
    return LEX_SYSTEM.replace("简体中文译法", label)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _known_sources(book_id: str, settings: TranslationSettings,
                   ms: Manuscript) -> set[str]:
    keys = {glossary.normalize(e.source).lower()
            for e in termbook.entries(settings, ms, book_id)}
    keys.update(glossary.normalize(str(c.get("source", ""))).lower()
                for c in termbook.doubt_candidates(book_id))
    return {k for k in keys if k}


def _word_candidates(text: str, lang: str, limit: int = 2) -> list[str]:
    """Extract single lexical words for the dictionary step.

    The model dictionary call must contain one word, not a half-sentence such
    as "against its reactionary": a multi-word candidate can only be produced
    by runaway phrase matching and would invite a fabricated translation.
    """
    words: list[str] = []
    for m in re.finditer(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*", text or "", re.UNICODE):
        w = m.group(0).strip("-'’")
        low = w.lower()
        if len(w) < 4 or low in languages.stopwords(lang):
            continue
        if low not in words:
            words.append(w)
    return sorted(words, key=lambda w: (-len(w), w.lower()))[:limit]


def _bracket_text(source: str) -> list[str]:
    out: list[str] = []
    for match in BRACKET_RE.findall(source):
        for group in match:
            if group and group.strip():
                out.append(group.strip())
    return out


def collect(book_id: str, ms: Manuscript, report: dict[str, Any],
            settings: TranslationSettings, limit: int = MAX_CANDIDATES
            ) -> list[dict[str, Any]]:
    """Build candidate rows from this run's QA hints (no model calls)."""
    if not isinstance(report, dict):
        return []
    lang = languages.normalize_code(getattr(ms, "source_language", "en"))
    known = _known_sources(book_id, settings, ms)
    found: dict[str, dict[str, Any]] = {}

    def add(source: str, unit_id: str, kind: str, excerpt: str,
            target: str = "", origin: str = "none", note: str = "") -> None:
        source = re.sub(r"\s+", " ", str(source or "").strip())[:80]
        key = glossary.normalize(source).lower()
        if not key or key in known or key in found:
            return
        found[key] = {
            "id": f"dq-{len(found) + 1:04d}",
            "source": source, "target": target, "unit_id": unit_id,
            "kind": kind, "excerpt": str(excerpt or "")[:300],
            "origin": origin, "note": note, "confidence": "high" if target else "low",
            "status": "pending", "created_at": _now(),
        }

    for row in report.get("untranslated_blocks") or []:
        if not isinstance(row, dict):
            continue
        uid = str(row.get("unit_id", ""))
        excerpt = str(row.get("excerpt", ""))
        unit = ms.unit(uid)
        source = unit.source_plain() if unit else ""
        for word in _word_candidates(excerpt or source, lang, 2):
            add(word, uid, "untranslated", excerpt)
        if not _word_candidates(excerpt or source, lang, 1) and source:
            add(source, uid, "untranslated", excerpt)

    for uid in report.get("bracket_residues") or []:
        unit = ms.unit(str(uid))
        if unit is None:
            continue
        chunks = _bracket_text(unit.source_plain())
        for chunk in chunks[:3]:
            for word in _word_candidates(chunk, lang, 2) or [chunk]:
                add(word, str(uid), "bracket", chunk)

    for key, kind in (("number_mismatch", "number"),
                      ("negation_suspects", "negation"),
                      ("localization_risks", "style"),
                      ("rhetoric_hints", "rhetoric")):
        for row in report.get(key) or []:
            uid = str(row.get("unit_id", "")) if isinstance(row, dict) else str(row)
            unit = ms.unit(uid)
            if unit is None:
                continue
            src, dst = unit.source_plain(), unit.translation_plain()
            for word in _word_candidates(src, lang, 2):
                # A word already visible in the Chinese text is not the one
                # that went missing; prefer genuinely unexplained source words.
                if word.lower() in dst.lower():
                    continue
                add(word, uid, kind, src[:200])

    # Step 1 of the ladder: the book's own concordance always wins, with no
    # network request and no overwrite of a human decision.
    active = {glossary.normalize(str(it.get("source", ""))).lower(): it
              for it in termbook.load(book_id)["items"] if isinstance(it, dict)}
    rows = list(found.values())[:limit]
    for row in rows:
        it = active.get(glossary.normalize(row["source"]).lower())
        if it and str(it.get("target", "")).strip():
            row["target"] = str(it["target"]).strip()
            row["origin"] = "book"
            row["confidence"] = "high" if it.get("status") == "confirmed" else "medium"
            row["note"] = "本书术语表已有译法（" + str(it.get("status", "auto")) + "）"
    return rows


def enrich(book_id: str, candidates: list[dict[str, Any]],
           adapter: Any, settings: TranslationSettings,
           ms: Manuscript, progress: Any = None,
           cancel: Any = None,
           target_lang: str = "zh-Hans") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Step 2: one word-only dictionary query per still-unknown candidate."""
    usage = {"requests": 0, "tokens_in": 0, "tokens_out": 0}
    if not candidates or not settings.lexicon_lookup or adapter is None:
        return candidates, usage
    budget = max(0, min(int(settings.lexicon_max or 0), 40))
    if not budget:
        return candidates, usage
    conn = None
    try:
        from . import connections
        conn = connections.effective()
    except Exception:
        pass
    for row in candidates:
        if budget <= 0:
            break
        if cancel and cancel():
            break
        if row.get("target") or row.get("status") != "pending":
            continue
        budget -= 1
        try:
            result = adapter.complete(
                lex_system(target_lang),
                "<WORD>" + str(row["source"]) + "</WORD>\n只输出 JSON。",
                "lexicon")
            payload = result.payload if isinstance(result.payload, dict) else {}
            if not payload and getattr(result, "raw", ""):
                try:
                    payload = json.loads(result.raw)
                except Exception:
                    payload = {}
            target = str(payload.get("target", "") or "").strip()
            row["target"] = target[:120]
            row["note"] = str(payload.get("note", "") or "")[:240]
            row["confidence"] = str(payload.get("confidence", "low") or "low")
            row["origin"] = "dictionary" if target else "not_found"
            usage["requests"] += 1
            usage["tokens_in"] += int(getattr(result, "tokens_in", 0) or 0)
            usage["tokens_out"] += int(getattr(result, "tokens_out", 0) or 0)
        except Exception as exc:
            row["origin"] = "error"
            row["note"] = str(exc)[:200]
        if progress:
            progress({"done": usage["requests"], "source": row.get("source", "")})
    if usage["requests"]:
        ms.usage["requests"] = ms.usage.get("requests", 0) + usage["requests"]
        ms.usage["tokens_in"] = ms.usage.get("tokens_in", 0) + usage["tokens_in"]
        ms.usage["tokens_out"] = ms.usage.get("tokens_out", 0) + usage["tokens_out"]
        ms.usage["cost_usd"] = round(llm.cost_of(ms.usage.get("tokens_in", 0),
                                                ms.usage.get("tokens_out", 0)), 6)
        usage_mod.record(int(usage["tokens_in"]), int(usage["tokens_out"]),
                     model=str(getattr(adapter, "model", "") or ""),
                     purpose="lexicon", book_id=str(getattr(ms, "book_id", "") or ""))
        store.save_manuscript(ms)
    return candidates, usage


def scan(book_id: str, report: dict[str, Any] | None = None,
         adapter: Any = None, use_model: bool = True,
         progress: Any = None, cancel: Any = None,
         target_lang: str = "zh-Hans") -> dict[str, Any]:
    """Collect → book lookup → bounded model dictionary → persist candidates."""
    ms = store.load_manuscript(book_id)
    settings = store.load_settings(book_id)
    if report is None:
        report = store.read_json(store.p_report(book_id), {})
    fresh = collect(book_id, ms, report, settings)
    old = termbook.doubt_candidates(book_id)
    # Keep human decisions and edits; replace only untouched pending rows.
    stale = {glossary.normalize(str(c.get("source", ""))).lower(): c for c in old
             if c.get("status") != "pending"}
    merged = [r for r in fresh if r["source"].lower() not in stale]
    existing = {glossary.normalize(str(c.get("source", ""))).lower(): c
                for c in old if c.get("status") == "pending"}
    for row in merged:
        prev = existing.get(glossary.normalize(row["source"]).lower())
        if prev and prev.get("target") and prev.get("origin") in ("human", "dictionary"):
            row.update({k: prev[k] for k in ("target", "note", "origin", "confidence", "status")
                        if k in prev})
    lookup_settings = settings.model_copy(update={"lexicon_lookup": bool(use_model)
                                                  and settings.lexicon_lookup})
    usage = {"requests": 0, "tokens_in": 0, "tokens_out": 0}
    if use_model:
        merged, usage = enrich(book_id, merged, adapter, lookup_settings, ms,
                               progress=progress, cancel=cancel,
                               target_lang=target_lang)
    final = [c for c in stale.values()] + merged
    final.sort(key=lambda c: (c.get("status") != "pending", c.get("source", "").lower()))
    for i, row in enumerate(final, 1):
        row["id"] = row.get("id") or f"dq-{i:04d}"
    termbook.set_doubt_candidates(book_id, final)
    return {"candidates": public(book_id), "usage": usage,
            "note": ("共 " + str(len(final)) + " 个待补词条候选；"
                     + ("本书术语表命中优先，其余只做了词条级词典查询。"
                        if use_model and settings.lexicon_lookup else "本次未做模型词典查询。"))}


def public(book_id: str) -> list[dict[str, Any]]:
    rows = []
    for c in termbook.doubt_candidates(book_id):
        rows.append({k: c.get(k, "") for k in (
            "id", "source", "target", "unit_id", "kind", "excerpt", "origin",
            "note", "confidence", "status", "created_at")})
    return rows
