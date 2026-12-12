"""Reference ladder: 术语对照表 → 书稿/模板术语表 → 词典 → 维基 → 联网.

Runs offline: the network steps are monkeypatched, so the test pins the order
and the cache, not Wikipedia availability.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-termref-"))))

from app import context, outline, rules, store, termbook, termref  # noqa: E402
from app.pipeline import import_book  # noqa: E402
from app.schemas import GlossaryEntry, TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    src = Path(tempfile.mkdtemp(prefix="et-termref-src-")) / "book.epub"
    build(src)
    ms, _ = import_book(src)
    bid = ms.book_id
    settings = TranslationSettings(source_language="en")

    print("---------- 1. 术语表优先级 ----------")
    termbook.save(bid, {"version": 1, "items": [
        {"id": "tb-1", "source": "Modern Industry", "target": "现代工业",
         "status": "confirmed", "note": "", "origin": "auto"},
        {"id": "tb-2", "source": "Old Industry", "target": "旧工业",
         "status": "auto", "note": "", "origin": "auto"},
    ]})
    template_terms = [
        GlossaryEntry(source="Modern Industry", target="模板译法"),
        GlossaryEntry(source="Working Men", target="工人"),
    ]
    merged = {e.source: e for e in termbook.entries(
        settings, ms, bid, template_entries=template_terms)}
    check(merged["Modern Industry"].target == "现代工业",
          "术语对照表（人工确认）优先于模板术语表")
    check(merged["Working Men"].target == "工人", "模板术语表补足术语对照表未覆盖的词")
    manual = TranslationSettings(source_language="en", glossary=[
        {"source": "Modern Industry", "target": "书稿手工译法"}])
    merged2 = {e.source: e for e in termbook.entries(manual, ms, bid)}
    check(merged2["Modern Industry"].target == "书稿手工译法",
          "书稿手工术语表仍优先于术语对照表")

    print("---------- 2. 查询阶梯（打桩） ----------")
    calls: list[str] = []
    original = (termref._dictionary, termref._wiki, termref._web,
                termbook.load, termref.load_cache)

    def fake_dict(term, adapter, timeout):
        calls.append("dictionary")
        return {"target": "词典译法", "origin": "dictionary",
                "confidence": "medium", "evidence": ""} if "Dictionary" in term else None

    def fake_wiki(term, timeout):
        calls.append("wikipedia")
        return {"target": "维基译法", "origin": "wikipedia",
                "confidence": "medium", "evidence": ""}

    def fake_web(term, timeout):
        calls.append("web")
        return {"target": "网页译法", "origin": "web",
                "confidence": "low", "evidence": ""}

    termref._dictionary, termref._wiki, termref._web = fake_dict, fake_wiki, fake_web
    try:
        hits = termref.resolve("Modern Industry", bid, settings, ms, adapter=None)
        check(hits["origin"] == "termbook" and not calls,
              "术语对照表命中时不再查词典/网络")
        hits = termref.resolve("Working Men", bid, TranslationSettings(
            source_language="en", glossary=[{"source": "Working Men", "target": "工人"}]),
            ms, adapter=None)
        check(hits["origin"] == "glossary" and hits["target"] == "工人" and not calls,
              "书稿/模板术语表命中时不再查词典/网络")
        hits = termref.resolve("Dictionary Word", bid, settings, ms, adapter=object())
        check(calls == ["dictionary"] and hits["origin"] == "dictionary",
              f"术语表都没有时先查词典（{calls}）")
        calls.clear()
        hits = termref.resolve("Some Unknown Term", bid, settings, ms, adapter=object())
        check(calls == ["dictionary", "wikipedia"] and hits["origin"] == "wikipedia",
              f"词典无结果再查维基（{calls}）")
        calls.clear()
        termref._wiki = lambda term, timeout: None
        hits = termref.resolve("Another Unknown", bid, settings, ms, adapter=object())
        check(calls[-2:] == ["dictionary", "web"] and hits["origin"] == "web",
              f"维基无结果最后才联网搜索（{calls}）")
    finally:
        (termref._dictionary, termref._wiki, termref._web) = original[:3]

    print("---------- 3. 缓存与提示注入 ----------")
    termref.save_cache(bid, {"version": 1, "terms": {
        "modern industry": {"source": "Modern Industry", "target": "现代工业",
                            "origin": "termbook", "confidence": "high",
                            "evidence": "", "at": ""},
        "working men": {"source": "Working Men", "target": "工人",
                        "origin": "wikipedia", "confidence": "medium",
                        "evidence": "", "at": ""},
    }})
    text = "Modern Industry and Working Men are discussed here."
    hints = termref.format_for_unit(bid, text)
    check("Modern Industry → 现代工业" in hints and "Working Men → 工人" in hints,
          "命中缓存术语时生成参考译名")

    unit = next(u for u in ms.all_units() if u.source_plain().strip())
    word = next((w for w in __import__("re").findall(r"[A-Za-z]{5,}", unit.source_plain())), "")
    termref.save_cache(bid, {"version": 1, "terms": {
        word.lower(): {"source": word, "target": "测试参考", "origin": "wikipedia",
                       "confidence": "medium", "evidence": "", "at": ""}}})
    bundle = context.context_bundle(ms, unit, [], settings,
                                    mode="steady", outline_data={})
    check("term_hints" in bundle and "测试参考" in bundle["term_hints"],
          "上下文包携带参考译名")
    prompt = rules.user_prompt(unit, bundle, settings)
    check("参考译名" in prompt and "Wiki 优先" in prompt,
          "提示词按优先级说明参考译名")

    print("---------- 4. 批量补齐缓存 ----------")
    termref.save_cache(bid, {"version": 0, "terms": {}})
    seen: list[str] = []

    def fake_candidates(ms_, settings_, limit=18):
        return ["Aaa Term", "Bbb Term"]

    def fake_resolve(term, book_id, settings_, ms_=None, adapter=None, timeout=6.0):
        seen.append(term)
        return {"source": term, "target": "测试译法", "origin": "dictionary",
                "confidence": "medium", "evidence": "", "at": ""}

    old_candidates, old_resolve = termref.candidates, termref.resolve
    termref.candidates, termref.resolve = fake_candidates, fake_resolve
    try:
        stats = termref.ensure(bid, ms, settings, adapter=object(), limit=2)
        check(stats["resolved"] == 2 and sorted(seen) == ["Aaa Term", "Bbb Term"],
              "批量补齐两个候选")
        first_calls = len(seen)
        stats2 = termref.ensure(bid, ms, settings, adapter=object(), limit=2)
        check(stats2["candidates"] == 0 and len(seen) == first_calls,
              "缓存命中后不重复查询")
    finally:
        termref.candidates, termref.resolve = old_candidates, old_resolve
        termbook.save(bid, {"version": 1, "items": []})

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "precedence / ladder order / cache / prompt"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
