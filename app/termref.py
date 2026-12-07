"""Reference ladder for terms the book glossary does not cover.

User's required priority when a term is needed:

    1. this book's 术语对照表 (termbook; confirmed rows first)
    2. the manual/book glossary and the bound template glossary
    3. a bilingual dictionary (the word-only model dictionary used by 疑难词)
    4. web lookup, Wikipedia first, then a conservative general web search

Only terms that are actually candidates are looked up; every result is cached
in the project (`term_hints.json`) with its origin, so later runs repeat no
network call. A hint is *not* a locked term: the prompt ranks locked/termbook
renderings above it and tells the model to prefer the glossary on conflict.
"""
from __future__ import annotations

import json
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait as wait_futures
from datetime import datetime
from typing import Any, Callable

import httpx

from . import glossary, languages, names, store, termbook
from .manuscript import Manuscript
from .schemas import GlossaryEntry, TranslationSettings

MAX_CANDIDATES = 18
CJK = r"[\u3400-\u9fff]"
CJK_RE = re.compile(CJK)
ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+", re.I)
PHRASE_RE = re.compile(
    r"\b[A-Z][A-Za-z'’\-]+(?:\s+(?:[A-Z][A-Za-z'’\-]+|of|the|and|for|"
    r"de|du|des|la|le|der|die|das)){1,3}\b")
STOP_PHRASES = {"the", "this", "that", "these", "those", "chapter", "part",
                "section", "contents", "index", "notes"}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _norm(text: str) -> str:
    return glossary.normalize(str(text or ""))


# ---------- cache ----------

_MEMORY: dict[str, tuple[float, dict[str, Any]]] = {}


def _cache_path(book_id: str):
    return store.p_term_hints(book_id)


def load_cache(book_id: str) -> dict[str, Any]:
    path = _cache_path(book_id)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    hit = _MEMORY.get(book_id)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("terms"), dict):
        return {}
    _MEMORY[book_id] = (mtime, data)
    return data


def save_cache(book_id: str, data: dict[str, Any]) -> None:
    data["updated_at"] = _now()
    store.save_json(_cache_path(book_id), data)
    try:
        _MEMORY[book_id] = (_cache_path(book_id).stat().st_mtime, data)
    except OSError:
        pass


# ---------- candidates ----------

def candidates(ms: Manuscript, settings: TranslationSettings,
               limit: int = MAX_CANDIDATES) -> list[str]:
    """Capitalised phrases plus the termbook's frequent-word fallback.

    This is deliberately conservative: a natural-language book has far more
    capitalised sentence starts than terms, so phrases must contain at least
    two words and occur at least twice.
    """
    text = "\n".join(u.source_plain() for u in ms.all_units()
                     if u.kind not in ("metadata", "blank"))
    counts: Counter[str] = Counter()
    for match in PHRASE_RE.finditer(text):
        phrase = re.sub(r"\s+", " ", match.group(0)).strip()
        phrase = ARTICLE_RE.sub("", phrase)
        if len(phrase) < 6 or phrase.lower() in STOP_PHRASES:
            continue
        if len(phrase.split()) < 2:
            continue
        counts[phrase] += 1
    try:
        for word in termbook._fallback_candidates(ms, lang=settings.source_language):
            if word and len(word) >= 4:
                counts[word] += 1
    except Exception:
        pass
    known = {_norm(e.source) for e in termbook.entries(settings, ms, ms.book_id)}
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    out: list[str] = []
    for phrase, count in ranked:
        if count < 2 or _norm(phrase) in known:
            continue
        if phrase not in out:
            out.append(phrase)
        if len(out) >= max(1, min(limit, MAX_CANDIDATES)):
            break
    return out


# ---------- ladder ----------

def _glossary_target(term: str, settings: TranslationSettings,
                     ms: Manuscript | None) -> tuple[str, str]:
    key = _norm(term)
    if ms is not None:
        for item in ms.glossary or []:
            try:
                entry = GlossaryEntry(**item)
            except Exception:
                continue
            if _norm(entry.source) == key and entry.target.strip():
                return entry.target.strip(), "manual"
    for entry in glossary.entries(settings, ms):
        if _norm(entry.source) == key and entry.target.strip():
            return entry.target.strip(), "glossary"
    return "", ""


def _termbook_target(term: str, book_id: str) -> tuple[str, str]:
    key = _norm(term)
    for item in termbook.active(termbook.load(book_id)):
        if _norm(item.get("source", "")) == key:
            return str(item.get("target", "")).strip(), str(item.get("status", "auto"))
    return "", ""


def _dictionary(term: str, adapter: Any, timeout: float,
                target_lang: str = "zh-Hans") -> dict[str, Any] | None:
    """Step 3: one word-only query, exactly like the 疑难词 dictionary step."""
    if adapter is None or getattr(adapter, "name", "") == "mock":
        return None
    if len(term.split()) != 1:
        return None  # the dictionary prompt is for a single lexical word
    try:
        from .lexicon import lex_system
        result = adapter.complete(
            lex_system(target_lang), f"<WORD>{term}</WORD>\n只输出 JSON。", "termref",
            timeout=timeout, max_tokens=300)
        payload = result.payload if isinstance(result.payload, dict) else {}
    except Exception:
        return None
    target = str(payload.get("target") or "").strip()
    if not target:
        return None
    return {"target": target, "origin": "dictionary",
            "confidence": str(payload.get("confidence") or "medium"),
            "evidence": str(payload.get("note") or "")[:200]}


def _wiki(term: str, timeout: float,
          target_lang: str = "zh-Hans") -> dict[str, Any] | None:
    """Step 4a: enwiki langlink -> target-wiki search. Wikipedia before web."""
    if not term:
        return None
    tp = languages.target_profile(target_lang)
    wiki_code = str(tp.get("wiki_code") or "en")
    lllang = wiki_code
    try:
        with httpx.Client(trust_env=True, follow_redirects=True, timeout=timeout,
                          headers={"User-Agent": names.WIKI_UA}) as client:
            r = client.get(names.ENWIKI, params={
                "action": "query", "titles": term, "prop": "langlinks",
                "lllang": lllang, "redirects": 1, "format": "json"}, timeout=timeout)
            pages = ((r.json() or {}).get("query") or {}).get("pages") or {}
            for page in pages.values():
                for link in page.get("langlinks") or []:
                    zh = str(link.get("*") or link.get("title") or "").strip()
                    if zh and languages.detect_script_match(zh, target_lang):
                        return {"target": zh, "origin": "wikipedia",
                                "confidence": "medium",
                                "evidence": f"enwiki langlink ← {term}"}
            r = client.get(names.wiki_api(wiki_code), params={
                "action": "query", "list": "search", "srsearch": term,
                "srlimit": 1, "format": "json"}, timeout=timeout)
            hits = ((r.json() or {}).get("query") or {}).get("search") or []
            if hits:
                title = str(hits[0].get("title") or "").strip()
                if title and languages.detect_script_match(title, target_lang):
                    return {"target": title, "origin": "wikipedia",
                            "confidence": "low",
                            "evidence": f"{wiki_code}wiki search ← {term}"}
    except Exception:
        return None
    return None


def _web(term: str, timeout: float) -> dict[str, Any] | None:
    """Step 4b: conservative general web search, only explicit renderings."""
    try:
        with httpx.Client(trust_env=True, follow_redirects=True, timeout=timeout,
                          headers={"User-Agent": names.WIKI_UA}) as client:
            got = names._try_web(client, term, timeout)
    except Exception:
        got = None
    if not got:
        return None
    zh, _status, evidence = got
    return {"target": zh, "origin": "web", "confidence": "low",
            "evidence": str(evidence)[:200]}


_RUN_FLAGS = threading.local()


def resolve(term: str, book_id: str, settings: TranslationSettings,
            ms: Manuscript | None = None, adapter: Any = None,
            timeout: float = 4.0,
            target_lang: str = "zh-Hans") -> dict[str, Any]:
    """Resolve one term through the required ladder; never raises."""
    source = str(term or "").strip()
    row: dict[str, Any] = {"source": source, "target": "", "origin": "none",
                           "confidence": "", "evidence": "", "at": _now()}
    if not source:
        return row
    target, status = _termbook_target(source, book_id)
    if target:
        row.update({"target": target, "origin": "termbook",
                    "confidence": "high", "evidence": f"术语对照表（{status}）"})
        return row
    target, origin = _glossary_target(source, settings, ms)
    if target:
        row.update({"target": target, "origin": origin, "confidence": "high",
                    "evidence": "书稿/模板术语表"})
        return row
    cached = (load_cache(book_id).get("terms") or {}).get(_norm(source))
    if isinstance(cached, dict):
        return {**cached, "source": cached.get("source") or source}
    wiki_ok = bool(getattr(_RUN_FLAGS, "wiki_ok", True))
    web_ok = bool(getattr(_RUN_FLAGS, "web_ok", True))
    checks: list[tuple[Any, str]] = [(_dictionary, "dictionary")]
    if wiki_ok:
        checks.append((_wiki, "wikipedia"))
    if web_ok:
        checks.append((_web, "web"))
    for fn, _label in checks:
        if fn is _dictionary:
            found = fn(source, adapter, timeout, target_lang)
        elif fn is _wiki:
            found = fn(source, timeout, target_lang)
        else:
            found = fn(source, timeout)
        if found and str(found.get("target") or "").strip():
            row.update(found)
            row["at"] = _now()
            return row
    row["at"] = _now()
    return row


def ensure(book_id: str, ms: Manuscript, settings: TranslationSettings,
           adapter: Any = None, progress: Callable[[str], None] | None = None,
           cancel: Callable[[], bool] | None = None,
           limit: int = MAX_CANDIDATES,
           budget_sec: float = 10.0,
           target_lang: str = "zh-Hans") -> dict[str, Any]:
    """Resolve new candidates for this book and persist the cache."""
    target_lang = str(target_lang or getattr(settings, "target_language", "zh-Hans")
                      or "zh-Hans")
    data = load_cache(book_id)
    terms = data.setdefault("terms", {})
    todo = [c for c in candidates(ms, settings, limit=limit)
            if _norm(c) not in terms]
    stats = {"candidates": len(todo), "resolved": 0, "dictionary": 0,
             "wikipedia": 0, "web": 0, "none": 0, "skipped": False}
    if not todo:
        return stats
    if adapter is None or getattr(adapter, "name", "") == "mock":
        stats["skipped"] = True
        return stats
    web_ok = bool(getattr(settings, "names_web_fallback", False))
    wiki_ok = names.probe_wiki(1.2)

    def _run_one(term: str) -> dict[str, Any]:
        _RUN_FLAGS.wiki_ok = wiki_ok
        _RUN_FLAGS.web_ok = web_ok
        try:
            return resolve(term, book_id, settings, ms, adapter,
                           target_lang=target_lang)
        finally:
            _RUN_FLAGS.wiki_ok = True
            _RUN_FLAGS.web_ok = True

    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="termref")
    futures = {pool.submit(_run_one, term): term for term in todo}
    done, not_done = wait_futures(futures, timeout=max(2.0, float(budget_sec or 10.0)))
    for future in done:
        term = futures[future]
        try:
            row = future.result()
        except Exception:
            continue
        terms[_norm(term)] = row
        origin = str(row.get("origin") or "none")
        if origin in stats:
            stats[origin] += 1
        if row.get("target"):
            stats["resolved"] += 1
        if progress:
            progress(f"术语参考：{term} → {row.get('target') or '未找到'}")
        if cancel and cancel():
            break
    for future in not_done:
        future.cancel()
        term = futures[future]
        terms.setdefault(_norm(term), {"source": term, "target": "", "origin": "none",
                                       "confidence": "", "evidence": "", "at": _now()})
        stats["none"] += 1
    pool.shutdown(wait=False, cancel_futures=True)
    data["version"] = int(data.get("version", 0) or 0) + 1
    save_cache(book_id, data)
    return stats


# ---------- prompt injection ----------

def hints_for(book_id: str, text: str, limit: int = 6) -> list[dict[str, Any]]:
    data = load_cache(book_id)
    terms = data.get("terms") if isinstance(data.get("terms"), dict) else {}
    out: list[dict[str, Any]] = []
    lowered = (text or "").lower()
    for row in terms.values():
        if not isinstance(row, dict) or not str(row.get("target") or "").strip():
            continue
        source = str(row.get("source") or "")
        if not source or source.lower() not in lowered:
            continue
        out.append(row)
        if len(out) >= max(1, min(limit, 8)):
            break
    return out


def format_for_prompt(rows: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    labels = {"termbook": "术语对照表", "manual": "书稿术语表",
              "glossary": "模板术语表", "dictionary": "词典",
              "wikipedia": "维基百科", "web": "网络搜索"}
    for row in rows:
        origin = labels.get(str(row.get("origin")), str(row.get("origin") or ""))
        lines.append(f"- {row.get('source')} → {row.get('target')}（{origin}，未经人工确认）")
    return "\n".join(lines)


def format_for_unit(book_id: str, text: str) -> str:
    return format_for_prompt(hints_for(book_id, text))
