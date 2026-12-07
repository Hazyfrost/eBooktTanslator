#!/usr/bin/env python3
"""Stage-2 multi-language contract verification (Contract v2).

Covers:
  * rules.system_prompt()            -- target language rendering, no 简体中文 leak
  * rules.untranslated_brackets()    -- Han-script gating per target language
  * rules.untranslated_spans()       -- verbatim source-copy detection
  * integrity.check_length_ratio()   -- per-language expansion windows
  * ai_review.apply_issue()          -- non-Han replacement no longer rejected
  * qa.run_checks()                  -- locale risk words / rhetoric / qa_hints gating
  * epub_io.build_epub()             -- dc:language / xml:lang / dir="rtl"
  * formats.common.marker_payload()  -- real source/target language in marker
  * batching.build_prompt() / build_json_batch_prompt() / images.image_system()

Style follows scripts/verify_languages.py: temp ET_DATA_DIR, ET_LLM_MOCK=1,
plain assert-based checks, no network, no real LLM calls.

Run:  python scripts/verify_multilang_stage2.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import traceback
import zipfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# --- hermetic environment (must be set before importing app modules) ---------
_TMP = tempfile.mkdtemp(prefix="et_verify_stage2_")
os.environ["ET_DATA_DIR"] = _TMP
os.environ["ET_LLM_MOCK"] = "1"
os.environ.setdefault("ET_OFFLINE", "1")

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def check(name: str, fn) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        FAILED.append((name, f"{type(exc).__name__}: {exc}"))
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")
        traceback.print_exc(limit=3)
    else:
        PASSED.append(name)
        print(f"[ok]   {name}")


def _import(name: str):
    import importlib

    return importlib.import_module(name)


def _settings(source_lang: str = "zh-Hans", target_lang: str = "en", **kw):
    """Real TranslationSettings lives in app.schemas (not app.config)."""
    schemas = _import("app.schemas")
    return schemas.TranslationSettings(
        source_language=source_lang, target_language=target_lang, **kw)


def _manuscript(book_id: str, source_lang: str, units: list[tuple[str, str]]):
    """Build a minimal in-memory Manuscript: [(source, translation), ...]."""
    manuscript = _import("app.manuscript")
    ms = manuscript.Manuscript(
        book_id=book_id, title="Test Book", source_epub="", opf_path="OEBPS/content.opf",
        source_language=source_lang,
    )
    doc = manuscript.Document(doc_id="doc1", path="OEBPS/ch1.xhtml", title="Ch1",
                              spine_order=0)
    for i, (src, tr) in enumerate(units, 1):
        doc.units.append(manuscript.Unit(
            unit_id=f"{book_id}-u{i:04d}", doc_id="doc1", kind="para",
            chapter="Ch1", order=i,
            slots=[manuscript.Slot(index=0, original=src)],
            translation=f"⟦0⟧{tr}",
            status="translated",
        ))
    ms.documents.append(doc)
    return ms


# ---------------------------------------------------------------------------
# 1. rules.system_prompt()
# ---------------------------------------------------------------------------
def _build_system_prompt(target_lang: str, source_lang: str = "zh-Hans", **kw) -> str:
    """Build a system prompt via the real ``app.rules.system_prompt``.

    NOTE: this helper must never shadow ``rules.system_prompt`` (the old name
    ``_system_prompt`` collided with the module attribute and produced
    ``TypeError: 'str' object is not callable``).  Only valid
    ``TranslationSettings`` fields are forwarded.
    """
    rules = _import("app.rules")
    settings = _settings(source_lang=source_lang, target_lang=target_lang)
    prompt = rules.system_prompt(settings, "", **kw)
    assert isinstance(prompt, str), f"system_prompt returned {type(prompt)}"
    return prompt


def test_system_prompt_targets() -> None:
    cases = {
        "zh->en": ("zh-Hans", "en", "English"),
        "en->ja": ("en", "ja", "日本語"),
        "fr->de": ("fr", "de", "Deutsch"),
        "en->zh-TW": ("en", "zh-TW", "繁體"),
    }
    for label, (src, target, expect) in cases.items():
        prompt = _build_system_prompt(target, source_lang=src)
        assert "Target output language:" in prompt, f"{label}: missing target header"
        assert expect in prompt, f"{label}: expected {expect!r} in prompt"
        if target == "en":
            # zh-Hans->en: "简体中文" legitimately appears in
            # 【源语言】简体中文（zh-Hans）; only the *target* wording must be absent.
            assert "译为简体中文" not in prompt, f"{label}: 译为简体中文 leaked"
            assert "译成简体中文" not in prompt, f"{label}: 译成简体中文 leaked"
            assert "【目标语言】简体中文" not in prompt, \
                f"{label}: 【目标语言】简体中文 leaked"
        elif target != "zh-Hans":
            assert "简体中文" not in prompt, f"{label}: 简体中文 leaked into prompt"


def test_system_prompt_legacy_syntax_mode() -> None:
    rules = _import("app.rules")
    # ``rules.system_prompt`` must still be the callable function, not a str
    assert callable(rules.system_prompt), \
        f"rules.system_prompt is not callable: {type(rules.system_prompt)}"
    # legacy syntax_mode="chinese" must still be accepted
    p1 = rules.system_prompt(_settings(syntax_mode="chinese"), "")
    assert isinstance(p1, str) and "Target output language:" in p1
    # modern syntax_mode="target_idiomatic" must be accepted too
    p1b = rules.system_prompt(_settings(syntax_mode="target_idiomatic"), "")
    assert isinstance(p1b, str) and "Target output language:" in p1b
    # legacy target_idiomatic flag must still be accepted
    p2 = rules.system_prompt(_settings(target_idiomatic=True), "")
    assert isinstance(p2, str) and "Target output language:" in p2
    p3 = rules.system_prompt(_settings(target_lang="ja", target_idiomatic=False), "")
    assert isinstance(p3, str) and "Target output language:" in p3


# ---------------------------------------------------------------------------
# 2. rules.untranslated_brackets() / untranslated_spans()
# ---------------------------------------------------------------------------
def test_untranslated_brackets() -> None:
    rules = _import("app.rules")
    fn = getattr(rules, "untranslated_brackets", None)
    assert fn is not None, "rules.untranslated_brackets missing"

    # NOTE: untranslated_brackets() only inspects text INSIDE brackets
    # ([...] / (...)), so every positive case must wrap the untranslated
    # phrase in brackets; clean cases stay bracket-free or fully translated.

    # zh->en: pure English output is fine (no Han expected)
    assert not fn("The quick brown fox jumps over the lazy dog.",
                  "The quick brown fox jumps over the lazy dog.",
                  lang="en", target_lang="en")
    # zh->en: clean translated bracket is fine
    assert not fn("前文 [这是一段中文括号内容] 后文",
                  "Before [this is a Chinese bracket passage] after",
                  lang="zh-Hans", target_lang="en")
    # zh->en: leftover Chinese inside brackets must be flagged
    assert fn("前文 [未翻译的中文括号长句内容] 后文",
              "Before [未翻译的中文括号长句内容] after",
              lang="zh-Hans", target_lang="en")

    # fr->de: German without Han accepted
    assert not fn("Der schnelle braune Fuchs springt über den faulen Hund.",
                  "Der schnelle braune Fuchs springt über den faulen Hund.",
                  lang="fr", target_lang="de")
    # fr->de: clean translated bracket accepted
    assert not fn("Der Fuchs (Le renard brun rapide saute par-dessus le chien) "
                  "springt weiter.",
                  "Der Fuchs (Der braune Fuchs springt über den faulen Hund) "
                  "springt weiter.",
                  lang="fr", target_lang="de")
    # fr->de: verbatim French copy inside brackets flagged
    assert fn("Der Fuchs (Le renard brun rapide saute par-dessus le chien "
              "paresseux) springt weiter.",
              "Der Fuchs (Le renard brun rapide saute par-dessus le chien "
              "paresseux) springt weiter.",
              lang="fr", target_lang="de")

    # en->ja: Japanese accepted, long English flagged
    assert not fn("素早い茶色の狐が怠け者の犬を飛び越えます。",
                  "素早い茶色の狐が怠け者の犬を飛び越えます。",
                  lang="en", target_lang="ja")
    # en->ja: clean translated bracket accepted
    assert not fn("The fox [jumps over the lazy dog and keeps running] away.",
                  "狐は［怠け者の犬を飛び越えて走り続ける］遠くへ。",
                  lang="en", target_lang="ja")
    # en->ja: untranslated English clause inside brackets flagged
    assert fn(
        "The fox [jumps over the lazy dog and keeps running far away] today.",
        "狐は［jumps over the lazy dog and keeps running far away］今日。",
        lang="en", target_lang="ja",
    )

    # en->zh-Hans: citation parenthetical rule intact
    assert not fn("参见《论语》（Confucius, Analects 1.1）中的说法。",
                  "参见《论语》（Confucius, Analects 1.1）中的说法。",
                  lang="en", target_lang="zh-Hans")


def test_untranslated_spans() -> None:
    rules = _import("app.rules")
    fn = getattr(rules, "untranslated_spans", None)
    assert fn is not None, "rules.untranslated_spans missing"

    src_zh = "这是一个用于测试的完整中文句子，包含足够多的字符以便被检测到。"
    # zh->en: English translation -> no spans
    spans = fn(src_zh, "This is a complete Chinese sentence used for testing purposes.",
               lang="zh-Hans", target_lang="en")
    assert not spans, f"zh->en false positive: {spans}"
    # zh->en: verbatim copy -> spans
    spans = fn(src_zh, src_zh, lang="zh-Hans", target_lang="en")
    assert spans, "zh->en verbatim copy not flagged"
    # zh->en: a real >=6-char Chinese span left inside English output -> spans
    leaked = "This sentence contains 未翻译的中文长段落内容 here."
    spans = fn(src_zh, leaked, lang="zh-Hans", target_lang="en")
    assert spans, f"zh->en leftover Han span not flagged: {leaked!r}"

    src_fr = "Le renard brun rapide saute par-dessus le chien paresseux dans la forêt."
    spans = fn(src_fr, "Der schnelle braune Fuchs springt über den faulen Hund im Wald.",
               lang="fr", target_lang="de")
    assert not spans, f"fr->de false positive: {spans}"
    spans = fn(src_fr, src_fr, lang="fr", target_lang="de")
    assert spans, "fr->de verbatim copy not flagged"

    src_en = "The quick brown fox jumps over the lazy dog near the river bank."
    spans = fn(src_en, "素早い茶色の狐が川岸で怠け者の犬を飛び越えます。",
               lang="en", target_lang="ja")
    assert not spans, f"en->ja false positive: {spans}"
    spans = fn(src_en, src_en, lang="en", target_lang="ja")
    assert spans, "en->ja verbatim copy not flagged"


# ---------------------------------------------------------------------------
# 3. integrity.check_length_ratio()
# ---------------------------------------------------------------------------
def test_length_ratio() -> None:
    integrity = _import("app.integrity")
    fn = getattr(integrity, "check_length_ratio", None)
    assert fn is not None, "integrity.check_length_ratio missing"

    zh_src = "这是一段中文原文，用来测试长度比例检查是否按目标语言正确放宽。" * 3
    # zh->en: realistic ~2.8x-3.2x English expansion must PASS cleanly.
    # The fixture is sized so its own char ratio lands inside the window
    # (the old "* 3" English body gave 3.90 and tripped the guard below).
    en_out = (
        "This is a Chinese source paragraph used to test whether the length ratio "
        "check is correctly relaxed per target language. " * 2
    ) + "Extra English words appended so the ratio lands in range"
    ratio = len(en_out) / max(1, len(zh_src))
    assert 2.5 <= ratio <= 3.5, f"fixture ratio {ratio:.2f} outside 2.5-3.5"
    ok, reason, details = fn(zh_src, en_out, source_lang="zh-Hans", target_lang="en")
    assert ok is True, f"zh->en expansion rejected: {ok} {reason} {details}"
    assert not reason, f"zh->en expansion warned: {reason!r} {details}"
    assert not details.get("skipped"), f"zh->en fixture skipped: {details}"

    # en->ja: Japanese is typically shorter; must not be rejected
    en_src = "The quick brown fox jumps over the lazy dog near the river bank every morning."
    ja_out = "素早い茶色の狐が毎朝川岸で怠け者の犬を飛び越えます。"
    ok, reason, details = fn(en_src, ja_out, source_lang="en", target_lang="ja")
    assert ok is True, f"en->ja rejected: {ok} {reason} {details}"

    # fr->de: near-parity length
    fr_src = "Le renard brun rapide saute par-dessus le chien paresseux près de la rivière."
    de_out = "Der schnelle braune Fuchs springt über den faulen Hund nahe dem Fluss."
    ok, reason, details = fn(fr_src, de_out, source_lang="fr", target_lang="de")
    assert ok is True, f"fr->de rejected: {ok} {reason} {details}"

    # zh-Hans -> zh-TW: same length, different glyphs
    hans = "这是一个简体中文句子，用于测试繁简转换的长度比例检查。"
    hant = "這是一個簡體中文句子，用於測試繁簡轉換的長度比例檢查。"
    ok, reason, details = fn(hans, hant, source_lang="zh-Hans", target_lang="zh-TW")
    assert ok is True, f"zh-Hans->zh-TW rejected: {ok} {reason} {details}"


# ---------------------------------------------------------------------------
# 4. ai_review.apply_issue()
# ---------------------------------------------------------------------------
def test_apply_issue_non_han() -> None:
    """apply_issue(book_id, issue_id, text, mode, snapshot) on a real project.

    The old Han gate rejected every non-Chinese replacement; Contract v2 §2.5
    accepts any script matching the target language, still rejects an empty
    replacement and still rejects a verbatim long copy of the source.
    """
    ai_review = _import("app.ai_review")
    store = _import("app.store")
    fn = getattr(ai_review, "apply_issue", None)
    assert fn is not None, "ai_review.apply_issue missing"

    src = "这是一段需要���订的中文原文，长度足够触发逐字复制检测逻辑。"
    book_id = "verify-stage2-apply"
    ms = _manuscript(book_id, "zh-Hans", [(src, "这是一段待修订的中文译文。")])
    store.save_manuscript(ms)
    # Persist the project settings so apply_issue() resolves the REAL target
    # language ("en") instead of falling back to languages.DEFAULT_TARGET.
    store.save_settings(book_id, _settings(source_lang="zh-Hans", target_lang="en"))
    _saved = store.load_settings(book_id)
    assert _saved.target_language == "en", \
        f"settings not persisted: {getattr(_saved, 'target_language', None)!r}"
    unit_id = ms.all_units()[0].unit_id

    def _apply(replacement: str) -> str:
        issue_id = f"issue-{abs(hash(replacement)) % 10**8}"
        store.save_json(ai_review._path(book_id), {"issues": [{
            "id": issue_id, "unit_id": unit_id, "type": "translation",
            "severity": "major", "problem": "test", "suggestion": "test",
        }]})
        try:
            fn(book_id, issue_id, replacement, mode="adopt", snapshot=False)
        except ValueError:
            return src  # rejected -> unit keeps its previous translation
        return store.load_manuscript(book_id).unit(unit_id).translation_plain()

    # non-Han replacements must NOT be rejected by the old _HAN gate.
    # Each replacement is checked against its own real target_language, so the
    # project settings must be switched before adopting it.
    for target, repl in (
        ("en", "This is a Chinese source paragraph that needs revision."),
        ("ja", "これは修正が必要な中国語の原文です。"),
        ("de", "Dies ist ein chinesischer Quelltext, der überarbeitet werden muss."),
    ):
        store.save_settings(book_id, _settings(source_lang="zh-Hans",
                                               target_lang=target))
        text = _apply(repl)
        assert text and text != src, f"non-Han replacement rejected: {repl!r} -> {text!r}"
        assert text == repl, f"replacement not applied verbatim: {text!r}"

    # empty replacement rejected
    text = _apply("")
    assert text == src, f"empty replacement accepted: {text!r}"

    # verbatim long source copy rejected
    text = _apply(src)
    assert text == src, f"verbatim copy accepted: {text!r}"


# ---------------------------------------------------------------------------
# 5. qa.run_checks()
# ---------------------------------------------------------------------------
def test_qa_run_checks() -> None:
    qa = _import("app.qa")
    fn = getattr(qa, "run_checks", None)
    assert fn is not None, "qa.run_checks missing"

    src = "The system supports 3 modes and never loses data."
    out = "该系统支持 3 种模式，并且从不丢失数据。"
    ms = _manuscript("verify-stage2-qa", "en", [(src, out)])
    res = fn(ms, [], target_lang="zh-Hans")
    assert isinstance(res, dict) and res, f"run_checks returned {type(res)}"
    assert res.get("units") == 1, f"run_checks saw {res.get('units')} units"
    assert not res.get("missing_units"), f"unexpected missing units: {res.get('missing_units')}"
    assert not res.get("number_mismatch"), f"number mismatch: {res.get('number_mismatch')}"
    assert not res.get("negation_suspects"), f"negation suspects: {res.get('negation_suspects')}"

    # EN->ZH rhetoric false positives must not fire on plain prose
    ms2 = _manuscript("verify-stage2-qa2", "en",
                      [("It was a dark and stormy night.", "那是一个漆黑而暴风雨的夜晚。")])
    res = fn(ms2, [], target_lang="zh-Hans")
    assert isinstance(res, dict) and res
    assert not res.get("rhetoric_hints"), f"rhetoric false positive: {res.get('rhetoric_hints')}"

    # Chinese-script pair: foreign.qa_hints must be skipped
    ms3 = _manuscript("verify-stage2-qa3", "zh-TW",
                      [("這是一個簡體中文句子，用於測試繁簡轉換。", "这是一个简体中文句子，用于测试繁简转换。")])
    res = fn(ms3, [], target_lang="zh-Hans")
    assert isinstance(res, dict) and res
    assert not res.get("foreign_language_hints"), \
        f"qa_hints fired on zh script pair: {res.get('foreign_language_hints')}"


# ---------------------------------------------------------------------------
# 6. epub_io.build_epub() + formats/common.marker_payload()
# ---------------------------------------------------------------------------
_XHTML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<!DOCTYPE html>\n'
    '<html xmlns="http://www.w3.org/1999/xhtml">'
    '<head><title>Chapter 1</title></head>'
    '<body><h1>Chapter 1</h1><p>Hello world.</p></body></html>'
)
_OPF = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="bookid">'
    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
    '<dc:title>Test Book</dc:title>'
    '<dc:language>en</dc:language>'
    '<dc:identifier id="bookid">urn:uuid:verify-stage2</dc:identifier>'
    '</metadata>'
    '<manifest>'
    '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
    '</manifest>'
    '<spine toc="ncx"><itemref idref="ch1"/></spine>'
    '</package>'
)
_NCX = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
    '<head/><docTitle><text>Test Book</text></docTitle>'
    '<navMap><navPoint id="np1" playOrder="1">'
    '<navLabel><text>Chapter 1</text></navLabel>'
    '<content src="ch1.xhtml"/></navPoint></navMap></ncx>'
)
_CONTAINER = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
    '<rootfiles><rootfile full-path="OEBPS/content.opf" '
    'media-type="application/oebps-package+xml"/></rootfiles></container>'
)


def _source_epub(tmp: Path) -> Path:
    path = tmp / "source.epub"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", _CONTAINER)
        zf.writestr("OEBPS/content.opf", _OPF)
        zf.writestr("OEBPS/toc.ncx", _NCX)
        zf.writestr("OEBPS/ch1.xhtml", _XHTML)
    return path


def _build_epub(tmp: Path, target_lang: str, source_lang: str = "en") -> Path:
    """build_epub(ms, out_path, source_epub=None, ..., target_lang=None)."""
    epub_io = _import("app.epub_io")
    fn = getattr(epub_io, "build_epub", None)
    assert fn is not None, "epub_io.build_epub missing"
    src = _source_epub(tmp)
    ms, _report = epub_io.parse_epub(src)
    ms.book_id = f"verify-stage2-epub-{target_lang}"
    ms.source_language = source_lang
    for unit in ms.all_units():
        unit.translation = "⟦0⟧" + unit.source_plain()
        unit.status = "translated"
    out = tmp / f"out_{target_lang.replace('-', '_')}.epub"
    result = fn(ms, out, source_epub=src, target_lang=target_lang)
    assert isinstance(result, tuple) and Path(result[0]) == out, \
        f"build_epub returned {result!r}"
    return out


def _epub_blob(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        return "\n".join(
            zf.read(n).decode("utf-8", "ignore")
            for n in zf.namelist()
            if n.endswith((".opf", ".xhtml", ".html", ".ncx"))
        )


def test_epub_language_metadata() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="et_epub_", dir=_TMP))

    en_epub = _build_epub(tmp, "en")
    assert en_epub.exists(), "epub not written"
    blob = _epub_blob(en_epub)
    assert "<dc:language>en</dc:language>" in blob, "missing dc:language en"
    assert 'xml:lang="en"' in blob, "missing xml:lang=en"

    tw_epub = _build_epub(tmp, "zh-TW", source_lang="en")
    blob = _epub_blob(tw_epub)
    assert "<dc:language>zh-TW</dc:language>" in blob, "missing dc:language zh-TW"

    ar_epub = _build_epub(tmp, "ar", source_lang="en")
    blob = _epub_blob(ar_epub)
    assert 'dir="rtl"' in blob, "missing dir=rtl for ar"


def test_marker_payload() -> None:
    """marker_payload(book_id, ms, fmt, target_language=None)."""
    common = _import("app.formats.common")
    fn = getattr(common, "marker_payload", None)
    assert fn is not None, "formats.common.marker_payload missing"
    ms = _manuscript("verify-stage2-marker", "en", [("Hello world.", "こんにちは世界。")])
    payload = fn("verify-stage2-marker", ms, "epub", target_language="ja")
    assert isinstance(payload, dict), f"marker_payload returned {type(payload)}"
    assert payload.get("source_language") == "en", f"wrong source language: {payload}"
    assert payload.get("target_language") == "ja", f"wrong target language: {payload}"
    assert payload.get("format") == "epub", f"wrong format: {payload}"
    assert payload.get("book_id") == "verify-stage2-marker", f"wrong book id: {payload}"
    assert payload.get("unit_count") == 1, f"wrong unit count: {payload}"


# ---------------------------------------------------------------------------
# 7. batching.build_prompt() / build_json_batch_prompt() / images.image_system()
# ---------------------------------------------------------------------------
def test_batching_prompts_dynamic_target() -> None:
    batching = _import("app.batching")
    settings = _settings(source_lang="fr", target_lang="en")

    # ``build_prompt`` / ``build_json_batch_prompt`` take a *list of Unit*
    # objects (duck-typed here), never a plain ``str``.  ``getattr(batching,
    # "Unit")`` is a str constant in app.batching, so it must never be used as
    # a constructor; build SimpleNamespace stand-ins instead.
    def _make_unit(text: str = "Hello world") -> SimpleNamespace:
        return SimpleNamespace(
            unit_id="u1",
            doc_id="d1",
            chapter="Chapter 1",
            kind="paragraph",
            slots=[SimpleNamespace(index=0, text=text, tag="p", locked=False)],
            source_marked=lambda: "⟦0⟧" + text,
            source_plain=lambda: text,
        )

    unit = _make_unit()
    units = [unit]
    assert getattr(unit, "slots", None), "unit has no slots"

    for target, expect in (("en", "English"), ("ja", "日本語"), ("de", "Deutsch")):
        prompt, offsets = batching.build_prompt(
            units,
            settings,
            book_title="",
            items=None,
            name_hints=None,
            annotated_names=None,
            lang="fr",
            outline_data=None,
            target_lang=target,
        )
        text = prompt[0] if isinstance(prompt, tuple) else prompt
        assert expect in text, f"build_prompt({target}) missing {expect!r}"
        if target != "zh-Hans":
            assert "简体中文" not in text, f"build_prompt({target}) leaked 简体中文"

    for target, expect in (("en", "English"), ("ja", "日本語")):
        prompt, key_map = batching.build_json_batch_prompt(
            units,
            settings,
            book_title="",
            recent=None,
            glossary=None,
            rules_list=None,
            lang="fr",
            outline_data=None,
            target_lang=target,
        )
        assert expect in prompt, f"build_json_batch_prompt({target}) missing {expect!r}"
        assert "简体中文" not in prompt, f"build_json_batch_prompt({target}) leaked 简体中文"
        assert key_map, "key_map empty"


def test_image_system_dynamic_target() -> None:
    images = _import("app.images")
    fn = getattr(images, "image_system", None)
    assert fn is not None, "images.image_system missing"
    for target, expect in (("en", "English"), ("ja", "日本語"), ("de", "Deutsch")):
        text = fn(target_lang=target)
        assert expect in text, f"image_system({target}) missing {expect!r}"
        assert "简体中文" not in text, f"image_system({target}) leaked 简体中文"


# ---------------------------------------------------------------------------
def main() -> int:
    print(f"ET_DATA_DIR={os.environ['ET_DATA_DIR']}")
    print(f"ET_LLM_MOCK={os.environ['ET_LLM_MOCK']}\n")

    check("rules.system_prompt targets", test_system_prompt_targets)
    check("rules.system_prompt legacy syntax_mode/target_idiomatic",
          test_system_prompt_legacy_syntax_mode)
    check("rules.untranslated_brackets", test_untranslated_brackets)
    check("rules.untranslated_spans", test_untranslated_spans)
    check("integrity.check_length_ratio", test_length_ratio)
    check("ai_review.apply_issue non-Han", test_apply_issue_non_han)
    check("qa.run_checks", test_qa_run_checks)
    check("epub_io.build_epub language metadata", test_epub_language_metadata)
    check("formats.common.marker_payload", test_marker_payload)
    check("batching prompts dynamic target", test_batching_prompts_dynamic_target)
    check("images.image_system dynamic target", test_image_system_dynamic_target)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for name, err in FAILED:
            print(f"  FAILED {name}: {err}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
