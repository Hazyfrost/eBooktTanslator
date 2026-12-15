"""Automatic checks. These reduce errors; they are not a publishing-level review."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from . import footnotes, foreign, languages
from .glossary import consistency_report, term_coverage
from .llm import cost_of
from .manuscript import Manuscript
from .rules import (ANNOTATION_RE, STYLE_LEAK_PATTERNS, bracket_shape_issues,
                    marker_indices, untranslated_brackets, untranslated_spans)

# Hints for the "recognise rhetoric, but do not over-localise" requirement.
# Deliberately very short and high-signal: ordinary idioms such as 「一石二鸟」
# are legitimate Chinese and must NOT be reported. These only ever add a hint
# to the report; no translation is rewritten or downgraded because of them.
LOCALE_RISK_WORDS = (
    "yyds", "绝绝子", "栓q", "破防了", "家人们", "卷王", "躺平", "摸鱼",
    "内卷", "咱就是说", "蚌埠住了", "有被冒犯到", "狠狠地", "直接封神",
    "主打一个", "芭比q", "emo了", "社死", "撕逼",
)
SIMILE_SRC_RE = re.compile(r"\b(?:like|as if|as though|as\s+\w+\s+as)\b", re.I)
SIMILE_ZH_RE = re.compile(r"像|如同|好比|仿佛|宛如|好似|正如|恰似")
# High-signal emotion cues. These only add a hint; the source is never changed.
RHETORICAL_Q_RE = re.compile(
    r"\b(?:how|why|what|who|can|could|would|should|shall|must|isn't|aren't|"
    r"doesn't|don't|won't)\b[^?]{0,180}\?", re.I)
QUESTION_ZH_RE = re.compile(r"[?？]")
EXHORTATION_RE = re.compile(
    r"\b(?:we must|let us|comrades|workers of the world|rise|arise|unite|"
    r"down with|long live|at once|now is the time|struggle|fight|never submit)\b", re.I)
EXHORTATION_ZH_RE = re.compile(
    r"必须|应当|让我们|同志们|全世界|起来|联合|打倒|万岁|立刻|现在就|斗争|战斗|绝不")


SNIPPET_KEYS = (
    "missing_units", "marker_failures", "annotation_duplicates_left",
    "bracket_residues", "untranslated_blocks", "bracket_shape_issues",
    "localization_risks", "rhetoric_hints", "emotion_tone_hints",
    "foreign_language_hints", "number_mismatch", "negation_suspects",
    "downgraded_units", "name_issues", "style_leak",
)


def _collect_unit_ids(value: Any, out: set[str]) -> None:
    """Find unit ids in either a list of ids or a list of issue objects."""
    if isinstance(value, str):
        if re.match(r"^[A-Za-z0-9_@-]+-u\d{3,5}$", value):
            out.add(value)
    elif isinstance(value, dict):
        for key in ("unit_id", "from_unit_id", "note_unit_id"):
            uid = value.get(key)
            if isinstance(uid, str) and uid:
                out.add(uid)
        for key in ("unit_ids", "basis_unit_ids"):
            for uid in value.get(key) or []:
                if isinstance(uid, str) and uid:
                    out.add(uid)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_unit_ids(item, out)


def unit_snippets(ms: Manuscript, report: dict[str, Any],
                  limit: int = 500, chars: int = 1200) -> dict[str, str]:
    """Original text for every unit named in a report issue.

    The UI shows only six characters and puts the full paragraph in the hover
    title, so report rows stay scannable while still identifying the passage.
    """
    ids: set[str] = set()
    for key in SNIPPET_KEYS:
        _collect_unit_ids(report.get(key), ids)
    out: dict[str, str] = {}
    for uid in list(ids)[:limit]:
        unit = ms.unit(uid)
        if unit is None:
            continue
        text = unit.source_plain().strip()
        if text:
            out[uid] = text[:chars]
    return out


def _resolve_target_lang(ms: Manuscript, target_lang: str | None) -> str:
    """Resolve the target language: arg -> ms -> stored settings -> zh-Hans."""
    if target_lang:
        return languages.normalize_code(target_lang)
    attr = getattr(ms, "target_language", None)
    if attr:
        return languages.normalize_code(attr)
    try:
        from . import store
        settings = store.load_settings(ms.book_id)
        stored = getattr(settings, "target_language", None)
        if stored:
            return languages.normalize_code(stored)
    except Exception:
        pass
    return "zh-Hans"


def _negation_pattern(lang: str, target_lang: str):
    """Pick the negation regex appropriate for the target language."""
    if languages.is_chinese_variant(target_lang):
        return languages.negation_zh_pattern(lang)
    return languages.negation_pattern(target_lang)


def run_checks(ms: Manuscript, items: list[Any],
               build_report: dict[str, Any] | None = None,
               verify_report: dict[str, Any] | None = None,
               parse_report: dict[str, Any] | None = None,
               images: list[dict[str, Any]] | None = None,
               outline_data: dict[str, Any] | None = None,
               facts_data: dict[str, Any] | None = None,
               translator_notes: dict[str, str] | None = None,
               target_lang: str | None = None) -> dict[str, Any]:
    build_report = build_report or {}
    verify_report = verify_report or {}
    if images is None:
        try:
            from . import store
            images = store.load_images(ms.book_id)
        except Exception:
            images = []
    lang = languages.normalize_code(getattr(ms, "source_language", "en"))
    tgt_lang = _resolve_target_lang(ms, target_lang)
    tgt_is_chinese = languages.is_chinese_variant(tgt_lang)
    neg_src = languages.negation_pattern(lang)
    neg_tgt = _negation_pattern(lang, tgt_lang)
    units = ms.all_units()
    ids = [u.unit_id for u in units]
    missing = [u.unit_id for u in units
               if u.translation is None and not u.is_blank()]
    duplicates = sorted(i for i, n in Counter(ids).items() if n > 1)

    marker_failures: list[str] = []
    annotation_leftovers: list[str] = []
    number_mismatch: list[str] = []
    negation_suspects: list[str] = []
    bracket_residues: list[str] = []
    untranslated_blocks: list[dict[str, Any]] = []
    bracket_shape: list[dict[str, Any]] = []
    style_leaks: list[str] = []
    locale_risks: list[dict[str, Any]] = []
    rhetoric_hints: list[dict[str, Any]] = []
    emotion_tone_hints: list[dict[str, Any]] = []
    foreign_language_hints: list[dict[str, Any]] = []
    misplaced_footnotes: list[dict[str, Any]] = []
    allowed_global = [getattr(i, "source", "") for i in items]
    for u in units:
        if u.translation is None:
            continue
        if marker_indices(u.translation) != {s.index for s in u.slots}:
            marker_failures.append(u.unit_id)
        # Render each unit's source/translation plain text ONCE per unit.
        src_plain = u.source_plain()
        plain = u.translation_plain()
        # Template cards and reference-translation samples are prompt-only.
        # If one of their headers ever lands in a translation, fail loudly.
        if any(p in plain for p in STYLE_LEAK_PATTERNS):
            style_leaks.append(u.unit_id)
        seen: set[str] = set()
        for m in ANNOTATION_RE.finditer(plain):
            key = m.group(1).strip().lower()
            if key in seen:
                annotation_leftovers.append(u.unit_id)
                break
            seen.add(key)
        src_nums = languages.numbers(src_plain, lang)
        dst_nums = languages.numbers(plain, tgt_lang)
        if src_nums and not src_nums.issubset(dst_nums):
            number_mismatch.append(u.unit_id)
        if neg_src.search(src_plain) and not neg_tgt.search(plain):
            negation_suspects.append(u.unit_id)
        allowed = allowed_global + list(u.annotated_names or []) + [
            str(t.get("source", "")) for t in (u.terms_used or []) if isinstance(t, dict)]
        if untranslated_brackets(src_plain, plain,
                                 [a for a in allowed if a], lang,
                                 target_lang=tgt_lang):
            bracket_residues.append(u.unit_id)
        spans = untranslated_spans(src_plain, plain,
                                  [a for a in allowed if a], lang,
                                  target_lang=tgt_lang)
        if spans:
            untranslated_blocks.append({"unit_id": u.unit_id, "excerpt": spans[0]})
        shapes = bracket_shape_issues(src_plain, plain)
        if shapes:
            bracket_shape.append({"unit_id": u.unit_id, "issues": shapes})
        if tgt_is_chinese:
            risk_words = [w for w in LOCALE_RISK_WORDS if w in plain.lower()]
            if risk_words:
                locale_risks.append({"unit_id": u.unit_id, "words": risk_words[:5]})
        if lang == "en" and tgt_is_chinese:
            if (SIMILE_SRC_RE.search(src_plain)
                    and not SIMILE_ZH_RE.search(plain)):
                rhetoric_hints.append({"unit_id": u.unit_id,
                                       "kind": "simile_marker_missing"})
            if RHETORICAL_Q_RE.search(src_plain) and not QUESTION_ZH_RE.search(plain):
                emotion_tone_hints.append({"unit_id": u.unit_id,
                                           "kind": "rhetorical_question_flattened"})
            if EXHORTATION_RE.search(src_plain) and not EXHORTATION_ZH_RE.search(plain):
                emotion_tone_hints.append({"unit_id": u.unit_id,
                                           "kind": "exhortation_softened"})
        if not languages.is_chinese_script_pair(lang, tgt_lang):
            for hint in foreign.qa_hints(src_plain, plain, lang,
                                         target_lang=tgt_lang):
                foreign_language_hints.append({"unit_id": u.unit_id, **hint})
        # Collect misplaced-footnote hints in the same pass (no second walk).
        info = footnotes.detect_misplaced_footnotes(u)
        if info:
            misplaced_footnotes.append(info)

    terms = consistency_report(ms, items, lang)
    coverage = term_coverage(ms, items, lang)
    # Person-name confusions are *hints*, not structural failures: a human must
    # decide, and the source text is never changed by the audit.
    try:
        from . import names as names_mod
        name_issues = names_mod.audit(ms, ms.book_id)
    except Exception:
        name_issues = []
    broken = verify_report.get("broken_links", [])
    broken_backlinks = verify_report.get("broken_backlinks", [])
    outline_leak = bool(verify_report.get("outline_leak"))
    expected_notes = len(translator_notes or {})
    actual_notes = int(verify_report.get("translator_notes",
                                       build_report.get("translator_notes", 0)) or 0)
    note_mismatch = expected_notes != actual_notes
    fact_stats = (facts_data.get("stats") if facts_data and facts_data.get("stats")
                  else None)
    if fact_stats is None and facts_data is not None:
        from . import facts as facts_mod
        fact_stats = facts_mod.stats(facts_data)
    untraceable = int((fact_stats or {}).get("untraceable", 0))
    structural_failures = (
        bool(missing) or bool(duplicates) or bool(broken) or bool(broken_backlinks) or bool(marker_failures)
        or bool(build_report.get("unparsed")) or bool(parse_report.get("unparsed_documents") if parse_report else None)
        or outline_leak or note_mismatch or bool(untraceable) or bool(style_leaks)
    )
    cost = cost_of(ms.usage.get("tokens_in", 0), ms.usage.get("tokens_out", 0))
    ol = outline_data or {}
    done_units = max(1, len(units) - len(missing))
    recall_hits = int(ms.usage.get("recall_hits", 0))
    report = {
        "ok": not structural_failures,
        "units": len(units),
        "translated": len(units) - len(missing),
        "missing_units": missing[:50],
        "missing_total": len(missing),
        "duplicate_unit_ids": duplicates[:20],
        "marker_failures": marker_failures[:50],
        "annotation_duplicates_left": annotation_leftovers[:50],
        "bracket_residues": bracket_residues[:50],
        # Hints, not structural failures: they point at units a human should
        # re-read, and never rewrite the translation behind the user's back.
        "untranslated_blocks": untranslated_blocks[:50],
        "bracket_shape_issues": bracket_shape[:50],
        "localization_risks": locale_risks[:50],
        "rhetoric_hints": rhetoric_hints[:50],
        "emotion_tone_hints": emotion_tone_hints[:50],
        "foreign_language_hints": foreign_language_hints[:50],
        "toc_labels": int(build_report.get("toc_labels", 0) or 0),
        "toc_labels_total": int(build_report.get("toc_labels_total", 0) or 0),
        "number_mismatch": number_mismatch[:50],
        "negation_suspects": negation_suspects[:50],
        "downgraded_units": build_report.get("downgraded", [])[:50],
        # Hint only: paragraphs whose footnote labels are piled at the end or
        # duplicated inline. Never rewrites a translation by itself.
        "misplaced_footnotes": misplaced_footnotes[:50],
        "unparsed_documents": build_report.get("unparsed", []),
        "note_links": verify_report.get("note_links", 0),
        "valid_links": verify_report.get("valid_links", 0),
        "broken_links": broken,
        "backlinks": verify_report.get("backlinks", 0),
        "broken_backlinks": broken_backlinks,
        "terminology": terms,
        "term_coverage": coverage,
        "name_issues": name_issues,
        "images": {
            "total": len(images),
            "translated": sum(1 for r in images if r.get("status") == "translated"),
            "failed": [r.get("image_id") for r in images if r.get("status") == "failed"][:50],
            "unsupported": [r.get("image_id") for r in images if r.get("status") == "unsupported"][:50],
            "appendix_written": bool(verify_report.get("image_appendix") or build_report.get("image_appendix")),
        },
        "usage": {**ms.usage,
                  "tokens_total": ms.usage.get("tokens_in", 0) + ms.usage.get("tokens_out", 0),
                  "cost_usd_estimate": round(cost, 6)},
        "outline": {
            "version": ol.get("version", 0),
            "chapters": len(ol.get("chapters", [])),
            "generated_by": ol.get("generated_by", "none"),
            "key_units": len(ol.get("key_units", [])),
            "index_terms": len(ol.get("index", {})),
            "recall_hits": recall_hits,
            "recall_rate": round(recall_hits / done_units, 3),
            "outline_leak": outline_leak,
            "version_mismatch": bool(ol.get("version")) and
                                int(ol.get("version", 0)) != int(ms.usage.get("outline_version", 0) or 0),
        },
        "facts": fact_stats or {"total": 0, "pending": 0, "annotated": 0, "untraceable": 0},
        # "in_epub" is kept as an alias for reports produced by earlier builds;
        # stage 2 writes confirmed notes into every supported container.
        "translator_notes": {"confirmed": expected_notes, "in_export": actual_notes,
                             "in_epub": actual_notes, "match": not note_mismatch},
        "style_leak": {"units": style_leaks[:50], "count": len(style_leaks)},
        "disclaimer": "自动校验不保证全文无误；个人使用，未做人工审校或出版级审核。图片内文字由视觉模型识别，需人工核对。大纲、翻译模板与参考译本样例都不随导出物分发，只在翻译时进入提示词。",
    }
    report["unit_snippets"] = unit_snippets(ms, report)
    return report
