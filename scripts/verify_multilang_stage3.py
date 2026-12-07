"""Hermetic verification of Multi-Language Stage 3 (Contract v3).

Run:  python scripts/verify_multilang_stage3.py

No live network, no real project data: a throw-away ``ET_DATA_DIR`` is created
before ``app`` is imported and ``ET_LLM_MOCK=1`` keeps every model call mocked.
Covers §3.1 memory, §3.2 core_terms, §3.3 termref, §3.4 dictionary, §3.5
lexicon, §3.6 names and §3.7 outline.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# --- hermetic environment (must precede any ``app`` import) -----------------
_TMP = Path(tempfile.mkdtemp(prefix="et_verify_stage3_"))
os.environ["ET_DATA_DIR"] = str(_TMP)
os.environ["ET_LLM_MOCK"] = "1"
os.environ.pop("OPENAI_API_KEY", None)

from app import (  # noqa: E402
    config, core_terms, dictionary, languages, lexicon, memory, names, outline,
    rules, store, termref,
)
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

FAILS: list[str] = []
CHECKS = 0


def check(cond: Any, label: str, detail: str = "") -> bool:
    global CHECKS
    CHECKS += 1
    if cond:
        print(f"  ok   {label}")
        return True
    FAILS.append(f"{label}{(' :: ' + detail) if detail else ''}")
    print(f"  FAIL {label}{(' :: ' + detail) if detail else ''}")
    return False


def section(title: str) -> None:
    print(f"\n== {title} ==")


def make_project(book_id: str, target_lang: str, source: str,
                 translation: str) -> None:
    """Write a minimal project (manuscript + settings) into the temp data dir."""
    unit = Unit(unit_id=f"{book_id}-u0001", doc_id="d001", kind="para",
                chapter="ch1", order=0, slots=[Slot(index=0, original=source)],
                translation=f"⟦0⟧{translation}", status="translated")
    ms = Manuscript(book_id=book_id, title=book_id, source_epub="",
                    opf_path="", documents=[Document(doc_id="d001", path="c1.xhtml",
                                                     title="ch1", spine_order=0,
                                                     units=[unit])])
    store.save_manuscript(ms)
    store.save_settings(book_id, TranslationSettings(source_language="en",
                                                     target_language=target_lang))


# ---------------------------------------------------------------- §3.1 memory
def test_memory() -> None:
    section("3.1 memory.py — strict target-language TM isolation")
    src = "The proletariat must seize the means of production."
    make_project("p_zhhans", "zh-Hans", src, "无产阶级必须夺取生产资料。")
    make_project("p_en", "en", src, "The proletariat must seize the means of production.")
    make_project("p_zhtw", "zh-TW", src, "無產階級必須奪取生產資料。")
    memory.refresh(force=True)

    en = memory.lookup(src, target_lang="en")
    check(len(en) == 1, "lookup(en) returns exactly one entry", str(en))
    check(all(r.get("target_lang") == "en" for r in en),
          "lookup(en) entries are tagged en", str(en))
    check(all("无产阶级" not in str(r.get("target")) for r in en),
          "lookup(en) never returns the zh-Hans translation", str(en))

    tw = memory.lookup(src, target_lang="zh-TW")
    check(len(tw) == 1 and tw[0].get("target_lang") == "zh-TW",
          "lookup(zh-TW) returns only the zh-TW entry", str(tw))
    check(all("无产阶级" not in str(r.get("target")) for r in tw),
          "lookup(zh-TW) never returns the zh-Hans translation", str(tw))

    check(memory.lookup(src, target_lang="ja") == [],
          "lookup(ja) returns empty", str(memory.lookup(src, target_lang="ja")))

    hans = memory.lookup(src, target_lang="zh-Hans")
    check(len(hans) == 1 and hans[0].get("target_lang") == "zh-Hans",
          "lookup(zh-Hans) returns the zh-Hans entry", str(hans))

    # legacy v1 index: no version tag, entry without "target_lang"
    legacy = {"version": 1, "signature": memory._signature(), "updated_at": "",
              "entries": {memory._norm(src): {
                  "source": src, "target": "无产阶级必须夺取生产资料。",
                  "book_id": "legacy", "book": "legacy", "unit_id": "u1"}}}
    memory.MEM_FILE.write_text(json.dumps(legacy, ensure_ascii=False),
                               encoding="utf-8")
    memory.refresh(force=True)  # v1 index must rebuild, not be trusted
    data = json.loads(memory.MEM_FILE.read_text(encoding="utf-8"))
    check(int(data.get("version", 0)) >= 2, "v1 index rebuilt to schema v2",
          str(data.get("version")))
    check(all("target_lang" in row for row in (data.get("entries") or {}).values()),
          "rebuilt entries all carry target_lang")

    # a legacy *entry* (dict) missing target_lang must read as zh-Hans only
    legacy_entry = {"source": src, "target": "无产阶级必须夺取生产资料。",
                    "book_id": "legacy", "book": "legacy", "unit_id": "u1"}
    check(memory._entry_target_lang(legacy_entry) == "zh-Hans",
          "legacy entry without target_lang resolves to zh-Hans")
    data["entries"][memory._entry_key(src, "zh-Hans")] = legacy_entry
    memory.MEM_FILE.write_text(json.dumps(data, ensure_ascii=False),
                               encoding="utf-8")
    memory._MEMORY_CLEAR = None  # noqa: F841  (no cache in memory.py)
    got = memory.lookup(src, target_lang="zh-Hans")
    check(len(got) == 1 and got[0].get("target") == "无产阶级必须夺取生产资料。",
          "legacy entry matched by target_lang=zh-Hans", str(got))
    for other in ("en", "zh-TW", "ja"):
        check(memory.lookup(src, target_lang=other) == [] or
              all(r.get("target_lang") == other
                  for r in memory.lookup(src, target_lang=other)),
              f"legacy entry not leaked into {other}",
              str(memory.lookup(src, target_lang=other)))


# ------------------------------------------------------------ §3.2 core_terms
def test_core_terms() -> None:
    section("3.2 core_terms.py — language-pair gated glossary")
    hans = core_terms.terms_for_pair("en", "zh-Hans")
    check(bool(hans), "terms_for_pair(en, zh-Hans) non-empty", str(len(hans)))
    check(hans.get("proletariat") == "无产阶级", "en->zh-Hans keeps simplified value",
          str(hans.get("proletariat")))

    tw = core_terms.terms_for_pair("en", "zh-TW")
    check(bool(tw), "terms_for_pair(en, zh-TW) non-empty", str(len(tw)))
    check(tw.get("proletariat") == "無產階級",
          "en->zh-TW returns Traditional value 無產階級", str(tw.get("proletariat")))
    check(any("無產階級" in v for v in tw.values()),
          "en->zh-TW values are Traditional", str(list(tw.values())[:3]))

    for pair in (("zh-Hans", "en"), ("fr", "de"), ("en", "ja")):
        check(core_terms.terms_for_pair(*pair) == {},
              f"terms_for_pair{pair} == {{}}", str(core_terms.terms_for_pair(*pair)))
        check(core_terms.glossary_text_for_pair(*pair) == "",
              f"glossary_text_for_pair{pair} == ''")
    check(core_terms.glossary_text_for_pair("en", "zh-Hans") != "",
          "glossary_text_for_pair(en, zh-Hans) non-empty")


# ----------------------------------------------------------------- §3.3 rules
def test_rules() -> None:
    section("3.3 rules.system_prompt — no hardcoded 基础英汉词典 off-pair")
    for src, tgt in (("zh-Hans", "en"), ("fr", "de")):
        prompt = rules.system_prompt(
            TranslationSettings(source_language=src, target_language=tgt), "")
        check("基础英汉词典" not in prompt,
              f"system_prompt({src}->{tgt}) has no 基础英汉词典")
    prompt = rules.system_prompt(
        TranslationSettings(source_language="en", target_language="zh-Hans"), "")
    check("基础英汉词典" in prompt, "system_prompt(en->zh-Hans) still injects glossary")


# ------------------------------------------------------------ §3.4 dictionary
def test_dictionary() -> None:
    section("3.4 dictionary.py — dynamic langpair mapping")
    expect = {"zh-Hans": "zh-CN", "zh-TW": "zh-TW", "en": "en", "ja": "ja",
              "fr": "fr"}
    for lang, code in expect.items():
        got = dictionary._api_code(lang)
        check(got == code, f"_api_code({lang}) == {code}", got)
    check(dictionary._api_code("zh-Hant") == "zh-TW", "_api_code(zh-Hant) == zh-TW",
          dictionary._api_code("zh-Hant"))

    seen: list[dict[str, Any]] = []

    class _Resp:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {"responseData": {"translatedText": "無產階級",
                                     "detectedLanguage": "en"}}

    def fake_get(url: str, **kwargs: Any) -> _Resp:
        seen.append({"url": url, **kwargs})
        return _Resp()

    real_get = dictionary.httpx.get
    dictionary.httpx.get = fake_get  # type: ignore[assignment]
    try:
        dictionary._translate("proletariat", "en", "zh-TW")
        dictionary._translate("proletariat", "en", "zh-Hans")
        dictionary._translate("proletariat", "en", "ja")
    finally:
        dictionary.httpx.get = real_get  # type: ignore[assignment]

    pairs = [str(s.get("params", {}).get("langpair", "")) for s in seen]
    check(pairs[:3] == ["Autodetect|zh-TW", "Autodetect|zh-CN", "Autodetect|ja"],
          "langpair follows target_lang (zh-TW / zh-CN / ja)", str(pairs))
    check(all("api.mymemory.translated.net" in str(s.get("url")) for s in seen),
          "dictionary calls the MyMemory endpoint (mocked, no live network)")
    check(dictionary._matches_script("無產階級", "zh-TW"),
          "detect_script_match accepts Traditional for zh-TW")
    check(not dictionary._matches_script("proletariat", "zh-TW"),
          "detect_script_match rejects Latin text for zh-TW")


# -------------------------------------------------------------- §3.5 lexicon
def test_lexicon() -> None:
    section("3.5 lexicon.lex_system — target language made explicit")
    en = lexicon.lex_system("en")
    check("简体中文译法" not in en, "lex_system(en) drops 简体中文译法")
    check("en" in en or "English" in en, "lex_system(en) names the target language")
    ja = lexicon.lex_system("ja")
    check("简体中文译法" not in ja, "lex_system(ja) drops 简体中文译法")
    check("ja" in ja or "日本語" in ja, "lex_system(ja) names the target language")
    hans = lexicon.lex_system("zh-Hans")
    check("简体中文" in hans, "lex_system(zh-Hans) still says 简体中文")
    check(lexicon.LEX_SYSTEM == lexicon.LEX_SYSTEM, "LEX_SYSTEM kept for back-compat")


# ---------------------------------------------------------------- §3.6 names
def test_names() -> None:
    section("3.6 names.wiki_api / termref._wiki — dynamic wiki_code + lllang")
    check(names.wiki_api("ja") == "https://ja.wikipedia.org/w/api.php",
          "wiki_api(ja)", names.wiki_api("ja"))
    check(names.wiki_api("fr") == "https://fr.wikipedia.org/w/api.php",
          "wiki_api(fr)", names.wiki_api("fr"))
    check(names.wiki_api("zh") == "https://zh.wikipedia.org/w/api.php",
          "wiki_api(zh)", names.wiki_api("zh"))
    check(languages.target_profile("ja")["wiki_code"] == "ja",
          "target_profile(ja).wiki_code == ja")
    check(languages.target_profile("fr")["wiki_code"] == "fr",
          "target_profile(fr).wiki_code == fr")

    calls: list[dict[str, Any]] = []

    class _Resp:
        status_code = 200

        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    class _Client:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def __enter__(self) -> "_Client":
            return self

        def __exit__(self, *a: Any) -> bool:
            return False

        def get(self, url: str, params: dict[str, Any] | None = None,
                timeout: float | None = None) -> _Resp:
            calls.append({"url": url, "params": dict(params or {})})
            if "langlinks" in (params or {}):
                return _Resp({"query": {"pages": {"1": {"langlinks": [
                    {"lang": "ja", "*": "プロレタリアート"}]}}}})
            return _Resp({"query": {"search": [{"title": "プロレタリアート"}]}})

    real_client = termref.httpx.Client
    termref.httpx.Client = _Client  # type: ignore[assignment]
    try:
        got = termref._wiki("proletariat", 1.0, "ja")
    finally:
        termref.httpx.Client = real_client  # type: ignore[assignment]

    check(bool(calls), "termref._wiki issued mocked HTTP calls", str(len(calls)))
    first = calls[0] if calls else {"url": "", "params": {}}
    check(first["params"].get("lllang") == "ja",
          "enwiki langlinks query uses lllang=ja", str(first["params"]))
    check(any("ja.wikipedia.org" in str(c["url"]) for c in calls),
          "termref._wiki queries ja.wikipedia.org", str([c["url"] for c in calls]))
    check(bool(got) and got.get("target") == "プロレタリアート",
          "termref._wiki returns the ja langlink", str(got))


# -------------------------------------------------------------- §3.7 outline
def test_outline() -> None:
    section("3.7 outline.py — ui_language + recall/indexing without KeyError")
    for tag in ("zh-Hans", "zh-Hant", "ko", "pt-BR"):
        try:
            text = outline.extract_system(tag)
            ok = bool(text)
        except Exception as exc:  # pragma: no cover
            ok, text = False, repr(exc)
        check(ok, f"extract_system({tag}) accepts ui_language", str(text)[:80])
        try:
            ok = bool(outline.book_system(tag)) and bool(outline.opinion_system(tag))
        except Exception as exc:  # pragma: no cover
            ok = False
        check(ok, f"book_system/opinion_system({tag}) accept ui_language")
        try:
            ok = bool(outline.title_system("en", tag))
        except Exception:  # pragma: no cover
            ok = False
        check(ok, f"title_system(en, ui_language={tag}) works")

    unit = Unit(unit_id="d001-u0001", doc_id="d001", kind="para", chapter="ch1",
                order=0, slots=[Slot(index=0, original=(
                    "The proletariat did not seize the means of production, "
                    "and it never will."))])
    unit2 = Unit(unit_id="d001-u0002", doc_id="d001", kind="para", chapter="ch1",
                 order=1, slots=[Slot(index=0, original=(
                     "The proletariat must seize the means of production."))])
    ms = Manuscript(book_id="outline_probe", title="probe", source_epub="",
                    opf_path="", documents=[Document(doc_id="d001", path="c1.xhtml",
                                                     title="ch1", spine_order=0,
                                                     units=[unit, unit2])])
    data = {"chapters": [{"doc_id": "d001", "title_contract": {
        "concepts": ["proletariat", "means of production"]},
        "points": [{"unit_ids": ["d001-u0001"]}], "key_units": ["d001-u0001"]}],
        "index": {}}
    for tag in ("zh-Hans", "zh-Hant", "ko", "pt-BR"):
        settings = TranslationSettings(source_language="en", target_language=tag)
        try:
            idx = outline.build_index(ms, data, settings)
            data["index"] = idx
            keys = outline.key_units(ms, data, settings)
            need, reasons = outline.needs_recall(ms, unit, data, settings)
            recall = outline.recall_text(ms, unit, data, reasons)
            ok = isinstance(idx, dict) and isinstance(keys, list) and isinstance(recall, str)
            detail = f"idx={len(idx)} keys={len(keys)} recall={len(recall)}"
        except Exception:
            ok, detail = False, traceback.format_exc(limit=2)
        check(ok, f"outline recall/indexing works for target_language={tag}", detail)


def main() -> int:
    print(f"ET_DATA_DIR={config.DATA_DIR}")
    print(f"ET_LLM_MOCK={os.environ.get('ET_LLM_MOCK')}")
    for fn in (test_memory, test_core_terms, test_rules, test_dictionary,
               test_lexicon, test_names, test_outline):
        try:
            fn()
        except Exception:
            FAILS.append(f"{fn.__name__} raised")
            print(f"  FAIL {fn.__name__} raised:\n{traceback.format_exc(limit=3)}")
    print(f"\n{CHECKS - len(FAILS)}/{CHECKS} checks passed")
    if FAILS:
        print("FAILURES:")
        for item in FAILS:
            print(f" - {item}")
        return 1
    print("Contract v3 stage-3 verification: ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
