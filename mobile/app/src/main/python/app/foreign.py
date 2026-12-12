"""Detect language snippets embedded in a source-language manuscript.

The main pipeline has one source language (en/fr/de) and one target language
(zh-Hans). Academic books nevertheless quote short passages in other
languages. This module is deliberately conservative: it only proposes a hint
for the prompt and a report hint, and never rewrites a translation itself.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import languages

LANG_NAMES: dict[str, str] = {
    "en": "英语", "fr": "法语", "de": "德语", "es": "西班牙语",
    "it": "意大利语", "la": "拉丁语", "ru": "俄语", "el": "希腊语",
    "ar": "阿拉伯语", "ja": "日语", "ko": "韩语",
    "zh-Hans": "简体中文", "zh-Hant": "繁体中文",
    "zh-TW": "繁体中文（台湾）", "zh-HK": "繁体中文（香港）",
}


def lang_name(code: str) -> str:
    """Chinese name for *code*; never raises for built-in or custom BCP-47."""
    return LANG_NAMES.get(code) or languages.label(code)

LANG_ALIASES: dict[str, tuple[str, ...]] = {
    "en": ("英语", "英文"), "fr": ("法语", "法文"), "de": ("德语", "德文"),
    "es": ("西班牙语", "西班牙文"), "it": ("意大利语", "意大利文"),
    "la": ("拉丁语", "拉丁文"), "ru": ("俄语", "俄文"),
    "el": ("希腊语", "希腊文"), "ar": ("阿拉伯语", "阿拉伯文"),
    "ja": ("日语", "日文"), "ko": ("韩语", "韩文"),
}

# Common foreign-language loan terms found in English academic prose.  The
# dictionary is intentionally small and conservative: each entry has exactly
# one Chinese rendering, so the program can enforce one-to-one terminology.
COMMON_TERMS: dict[str, tuple[str, str]] = {
    "sans-culotte": ("无套裤汉", "sans-culottes"),
    "sans-culottes": ("无套裤汉", "sans-culottes"),
    "sans-culotterie": ("无套裤汉派", "sans-culotterie"),
    "ancien régime": ("旧制度", "ancien régime"),
    "ancien regime": ("旧制度", "ancien régime"),
    "coup d'état": ("政变", "coup d'état"),
    "coup d'etat": ("政变", "coup d'état"),
    "raison d'état": ("国家理性", "raison d'état"),
    "raison d'etat": ("国家理性", "raison d'état"),
    "laissez-faire": ("自由放任", "laissez-faire"),
    "fait accompli": ("既成事实", "fait accompli"),
    "en masse": ("大批地", "en masse"),
    "noblesse oblige": ("贵族义务", "noblesse oblige"),
    "realpolitik": ("现实政治", "realpolitik"),
    "weltanschauung": ("世界观", "Weltanschauung"),
    "zeitgeist": ("时代精神", "Zeitgeist"),
    "terra nullius": ("无主地", "terra nullius"),
    "casus belli": ("宣战理由", "casus belli"),
    "sine qua non": ("必要条件", "sine qua non"),
    "status quo": ("现状", "status quo"),
    "de facto": ("事实上的", "de facto"),
    "de jure": ("法律上的", "de jure"),
    "ad hoc": ("临时的", "ad hoc"),
    "vice versa": ("反之亦然", "vice versa"),
    "détente": ("缓和", "détente"),
    "glasnost": ("公开性", "glasnost"),
    "perestroika": ("重建", "perestroika"),
    "apartheid": ("种族隔离", "apartheid"),
    "blitzkrieg": ("闪电战", "blitzkrieg"),
    "lebensraum": ("生存空间", "Lebensraum"),
}


def _term_pattern(source: str) -> re.Pattern[str]:
    return re.compile(r"(?<![\w])" + re.escape(source) + r"(?![\w])", re.IGNORECASE)


def term_matches(text: str) -> list[dict[str, str]]:
    """Known foreign terms present in *text*, longest form first, no overlaps."""
    text = str(text or "")
    hits: list[tuple[int, int, str, str, str]] = []
    lower = text.lower()
    for source, (target, display) in sorted(COMMON_TERMS.items(),
                                            key=lambda kv: -len(kv[0])):
        for m in _term_pattern(source).finditer(text):
            hits.append((m.start(), m.end(), source, target, display))
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    out: list[dict[str, str]] = []
    occupied: list[tuple[int, int]] = []
    for start, end, source, target, display in hits:
        if any(not (end <= a or start >= b) for a, b in occupied):
            continue
        occupied.append((start, end))
        if not any(x["display"].lower() == display.lower() for x in out):
            out.append({"source": source, "target": target, "display": display})
    out.sort(key=lambda x: lower.find(x["source"].lower()))
    return out


def _target_name(target_lang: str) -> str:
    """Chinese name of the target language, e.g. 简体中文 / 繁体中文."""
    try:
        return str(languages.target_profile(target_lang)["name_zh"])
    except Exception:
        return "简体中文"


def term_hint(text: str, policy: str = "keep_annotate",
              target_lang: str = "zh-Hans") -> str:
    """Prompt block for known terms; the program owns the first annotation."""
    terms = term_matches(text)
    if not terms:
        return ""
    name = _target_name(target_lang)
    lines = "；".join(f"{t['display']} = {t['target']}" for t in terms)
    if policy == "keep_annotate":
        return ("【常见外语术语固定译法】" + lines +
                f"。这些词必须直接译成{name}，不能保留原文；"
                "全书第一次出现时由程序统一补「语种：原文」括注，模型不要自行括注。")
    return ("【常见外语术语固定译法】" + lines +
            f"。这些词必须直接译成{name}，不得保留原文或改译。")


def _remove_term_annotations(text: str, display: str) -> str:
    esc = re.escape(display)
    return re.sub(r"[（(]\s*(?:(?:法语|德语|拉丁语|意大利语|西班牙语|英语)\s*[:：]\s*)?"
                  + esc + r"\s*[）)]", "", text, flags=re.IGNORECASE)


def annotated_terms(ms: Any) -> set[str]:
    """Terms already annotated in previously saved translations."""
    found: set[str] = set()
    for unit in ms.all_units():
        if unit.translation is None:
            continue
        for _source, (_target, display) in COMMON_TERMS.items():
            if re.search(r"[（(]\s*" + re.escape(display) + r"\s*[）)]",
                         unit.translation, re.IGNORECASE):
                found.add(display.lower())
    return found


def apply_terms(source: str, translation: str, annotated: set[str],
                policy: str = "keep_annotate") -> str:
    """Translate known foreign terms and enforce one first-occurrence gloss."""
    text = str(translation or "")
    matches = term_matches(source)
    if not matches:
        return text
    for term in matches:
        target, display = term["target"], term["display"]
        text = _remove_term_annotations(text, display)
        if target not in text:
            for variant in [term["source"]] + [k for k, (_t, d) in COMMON_TERMS.items()
                                               if d.lower() == display.lower()]:
                pattern = _term_pattern(variant)
                candidate, hits = pattern.subn(target, text)
                if hits:
                    text = candidate
                    break
        if policy != "keep_annotate":
            continue
        if target not in text:
            continue
        if display.lower() not in annotated:
            at = text.find(target)
            if at >= 0:
                text = text[:at + len(target)] + "（" + display + "）" + text[at + len(target):]
                annotated.add(display.lower())
    return text

_EXTRA_LATIN: dict[str, dict[str, Any]] = {
    "fr": {
        "chars": "œ",
        "words": frozenset({
            "c'est", "l'état", "lutte", "travail", "valeur", "marchandise",
            "plus-value", "société", "capitalisme", "ouvrier", "ouvrière",
            "déjà", "très", "toujours", "jamais", "bonjour", "merci",
        }),
        "strong": frozenset({
            "c'est", "lutte", "déjà", "très", "toujours", "jamais",
            "bonjour", "merci", "société", "capitalisme",
        }),
    },
    "es": {
        "chars": "ñáéíóúü¿¡",
        "words": frozenset({
            "el", "los", "las", "una", "unos", "unas", "pero", "porque",
            "para", "como", "cuando", "donde", "quien", "más", "menos",
            "muy", "también", "siempre", "nunca", "estado", "trabajo",
            "clase", "lucha", "sociedad", "capital", "guerra", "pueblo",
        }),
        "strong": frozenset({"buenos", "días", "gracias", "compañeros", "hasta", "siempre"}),
    },
    "it": {
        "chars": "àèéìòù",
        "words": frozenset({
            "gli", "della", "delle", "nelle", "negli", "perché", "quando",
            "dove", "chi", "molto", "anche", "sempre", "mai", "stato",
            "lavoro", "classe", "lotta", "società", "capitale", "guerra",
            "popolo", "però", "sono", "essa", "questo",
        }),
        "strong": frozenset({"grazie", "compagni", "buongiorno", "sempre", "perché"}),
    },
    "la": {
        "chars": "",
        "words": frozenset({
            "sed", "autem", "enim", "ergo", "igitur", "nam", "nec", "neque",
            "tantum", "quidem", "apud", "contra", "inter", "propter", "sine",
            "homo", "civitas", "res", "publica", "bellum", "pax", "lex",
        }),
        "strong": frozenset({"civitas", "respublica", "sine qua non", "status quo"}),
    },
}

# Tiny function words also occur in the main language; they never count as
# evidence on their own. This is what stops English "die" or "a la" from
# turning into a bogus foreign-language hint.
_AMBIGUOUS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "de", "des",
    "die", "du", "el", "en", "et", "for", "from", "had", "has", "have",
    "he", "in", "is", "it", "la", "le", "les", "me", "my", "no", "non",
    "not", "of", "on", "or", "our", "so", "the", "to", "un", "was", "we",
    "were", "will", "with", "you", "your",
})

_WORD_RE = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*", re.UNICODE)
_CHUNK_SPLIT_RE = re.compile(r"([.!?;:\n\r()\[\]{}«»„“”—–]+)")
_SCRIPT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ru", re.compile(r"[ЁёА-Яа-я][ЁёА-Яа-я\s,.!?;:'\"-]*[ЁёА-Яа-я.!?]")),
    ("el", re.compile(r"[Α-Ωα-ω][Α-Ωα-ω\s,.!?;:'\"-]*[Α-Ωα-ω.!?]")),
    ("ar", re.compile(r"[\u0600-\u06FF][\u0600-\u06FF\s,.!?؛؟'-]*[\u0600-\u06FF]")),
    ("ja", re.compile(r"[\u3040-\u30FF]+")),
    ("ko", re.compile(r"[\uAC00-\uD7AF]+")),
)


def _latin_profiles() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for code, p in languages.PROFILES.items():
        out[code] = {
            "chars": p.get("detect_chars", ""),
            "words": frozenset(p.get("stopwords", ())) | frozenset(p.get("detect_words", ())),
            "strong": frozenset(p.get("demo_terms", {}).keys()),
        }
    out.update(_EXTRA_LATIN)
    return out


def _latin_lang(chunk: str, source: str) -> str:
    profiles = _latin_profiles()
    source = languages.normalize_code(source)
    source_stop = languages.stopwords(source)
    words = [m.group(0).lower().strip("-'’") for m in _WORD_RE.finditer(chunk)]
    words = [w for w in words if len(w) > 1]
    if not words:
        return ""
    src_hits = sum(1 for w in words if w in source_stop)
    best = ""
    best_score = 0.0
    for code, prof in profiles.items():
        if code == source:
            continue
        chars = sum(chunk.lower().count(c) for c in prof["chars"]) if prof["chars"] else 0
        hits = sum(1 for w in words
                   if ((w in prof["words"] and w not in _AMBIGUOUS)
                       or w in prof["strong"]))
        single = len(words) == 1 and (chars or words[0] in prof["strong"]) and hits >= 1
        multi = len(words) >= 2 and hits >= 2 and hits > src_hits
        rich = chars >= 1 and (hits >= 1 or len(words) <= 6)
        if not (single or multi or rich):
            continue
        score = hits + chars * 1.5 + (0.5 if rich else 0.0)
        if score > best_score:
            best, best_score = code, score
    if not best:
        return ""
    if src_hits >= max(2, len(words) * 0.6) and best_score < 3:
        return ""
    return best


def _selected_word_indexes(words: list[str], code: str) -> list[int]:
    """Keep the words that actually carry the foreign-language evidence."""
    prof = _latin_profiles()[code]
    out: list[int] = []
    for i, w in enumerate(words):
        char_hit = any(c in w for c in prof["chars"]) if prof["chars"] else False
        if (w in prof["strong"]
                or (w in prof["words"] and w not in _AMBIGUOUS)
                or char_hit):
            out.append(i)
    return out


def detect_spans(text: str, source_lang: str = "en") -> list[dict[str, Any]]:
    """Return conservative foreign-language spans with original offsets."""
    text = str(text or "")
    if not text.strip():
        return []
    # A Chinese source manuscript is not "foreign" to itself: Chinese text in
    # it must never be flagged as an embedded foreign snippet.
    chinese_source = languages.is_chinese_variant(source_lang)
    found: list[dict[str, Any]] = []
    for code, rx in _SCRIPT_PATTERNS:
        if chinese_source and languages.is_chinese_variant(code):
            continue
        for m in rx.finditer(text):
            raw = m.group(0).strip()
            if not raw:
                continue
            if code not in {"ja", "ko"} and len(raw) < 2:
                continue
            found.append({"start": m.start(), "end": m.end(), "text": raw,
                          "lang": lang_name(code), "code": code})
    pos = 0
    for part in _CHUNK_SPLIT_RE.split(text):
        start = pos
        pos += len(part)
        if not part or _CHUNK_SPLIT_RE.fullmatch(part):
            continue
        code = _latin_lang(part, source_lang)
        if not code:
            continue
        matches = list(_WORD_RE.finditer(part))
        lowered = [m.group(0).lower().strip("-'’") for m in matches]
        selected = _selected_word_indexes(lowered, code)
        if not selected:
            continue
        a, b = matches[selected[0]].start(), matches[selected[-1]].end()
        raw = part[a:b].strip()
        if len(raw) < 2:
            continue
        found.append({"start": start + a, "end": start + b, "text": raw,
                      "lang": lang_name(code), "code": code})
    found.sort(key=lambda h: h["start"])
    merged: list[dict[str, Any]] = []
    for hit in found:
        if merged and hit["code"] == merged[-1]["code"] and 0 <= hit["start"] - merged[-1]["end"] <= 2:
            last = merged[-1]
            last["end"] = hit["end"]
            last["text"] = text[last["start"]:last["end"]]
            continue
        merged.append(hit)
    for hit in merged:
        hit["text"] = text[hit["start"]:hit["end"]].strip()
    return [h for h in merged if h["text"]]


def prompt_hint(text: str, source_lang: str = "en", limit: int = 6,
                policy: str = "keep_annotate",
                target_lang: str = "zh-Hans") -> str:
    if policy != "keep_annotate":
        return ""
    spans = detect_spans(text, source_lang)[:max(1, int(limit or 6))]
    if not spans:
        return ""
    name = _target_name(target_lang)
    listed = "；".join(f"「{s['text']}」（{s['lang']}）" for s in spans)
    return (
        "【非主语言片段（重要）】本段检测到与源语言不同的文字：" + listed + "。\n"
        f"这些片段必须直接译成{name}，不能把外文原样留在正文里；"
        "全书第一次出现时，在中文译法后用全角括号注明「语种：原文」，"
        "后续再出现只写中文、不再括注；整句也按同样方式处理。"
        "不要把外文当成源语言整句照抄，不要删除，也不要用 ⟪T:⟫ 标记外语；"
        "若拿不准是否真是外文，就按原文照常翻译，不得臆造语种。"
    )


def qa_hints(source: str, translation: str,
             source_lang: str = "en",
             target_lang: str = "zh-Hans") -> list[dict[str, Any]]:
    """Return report-only hints; never changes the translation."""
    out: list[dict[str, Any]] = []
    # Chinese-to-Chinese work (or same-language work) has no foreign snippets.
    if (languages.is_chinese_script_pair(source_lang, target_lang)
            or languages.normalize_code(source_lang)
            == languages.normalize_code(target_lang)):
        return out
    dst = str(translation or "")
    for span in detect_spans(source, source_lang):
        raw = span["text"]
        aliases = LANG_ALIASES.get(span["code"], (span["lang"],))
        has_raw = raw in dst
        has_label = any(a in dst for a in aliases)
        if not has_raw:
            out.append({"text": raw[:160], "lang": span["lang"],
                        "kind": "foreign_text_missing"})
        elif not has_label:
            out.append({"text": raw[:160], "lang": span["lang"],
                        "kind": "foreign_language_unlabelled"})
    return out


_COMMON_LANG = {
    "sans-culotte": "fr", "sans-culottes": "fr", "sans-culotterie": "fr",
    "ancien régime": "fr", "ancien regime": "fr", "coup d'état": "fr",
    "coup d'etat": "fr", "raison d'état": "fr", "raison d'etat": "fr",
    "laissez-faire": "fr", "fait accompli": "fr", "en masse": "fr",
    "noblesse oblige": "fr", "détente": "fr",
    "realpolitik": "de", "weltanschauung": "de", "zeitgeist": "de",
    "lebensraum": "de", "blitzkrieg": "de",
    "terra nullius": "la", "casus belli": "la", "sine qua non": "la",
    "status quo": "la", "de facto": "la", "de jure": "la", "ad hoc": "la",
    "vice versa": "la", "glasnost": "ru", "perestroika": "ru",
    "apartheid": "af",
}


def _frequent_candidates(text: str, source_lang: str) -> list[dict[str, Any]]:
    out = [dict(x) for x in detect_spans(text, source_lang)]
    lower = text.casefold()
    for code, prof in _latin_profiles().items():
        if code == source_lang:
            continue
        for word in prof.get("strong", ()):
            if not word:
                continue
            for m in re.finditer(r"(?<![\w])" + re.escape(word) + r"(?![\w])",
                                 text, re.IGNORECASE):
                out.append({"start": m.start(), "end": m.end(),
                            "text": m.group(0), "lang": lang_name(code),
                            "code": code})
    for term in COMMON_TERMS:
        for m in re.finditer(r"(?<![\w])" + re.escape(term) + r"(?![\w])",
                             text, re.IGNORECASE):
            code = _COMMON_LANG.get(term.casefold(), "")
            if code:
                out.append({"start": m.start(), "end": m.end(),
                            "text": m.group(0), "lang": lang_name(code),
                            "code": code})
    return out


def collect_frequent(ms: Any, min_count: int = 3, limit: int = 40,
                     max_units: int | None = None) -> list[dict[str, Any]]:
    """Foreign spans that recur across the book, most frequent first.

    ``max_units`` bounds the scan: a 10k-unit book should not spend minutes
    collecting hints before the first translation request on a phone.
    """
    counts: dict[str, dict[str, Any]] = {}
    source_lang = getattr(ms, "source_language", "en")
    units = ms.visible_units()
    if max_units and len(units) > max_units:
        units = units[:max_units]
    for unit in units:
        source = str(unit.source_plain() or "")
        if not source:
            continue
        for span in _frequent_candidates(source, source_lang):
            text = str(span.get("text") or "").strip()
            if len(text) < 2:
                continue
            key = text.casefold()
            row = counts.setdefault(key, {
                "source": text, "lang": span.get("lang") or "",
                "code": span.get("code") or "", "count": 0,
            })
            row["count"] += 1
    rows = [r for r in counts.values() if r["count"] >= max(1, min_count)]
    rows.sort(key=lambda r: (-r["count"], -len(r["source"])))
    return rows[:max(1, limit)]


def translate_frequent(terms: list[dict[str, Any]], adapter: Any,
                       cancel: Any = None,
                       target_lang: str = "zh-Hans") -> list[dict[str, Any]]:
    """Ask the model once for Chinese renderings of recurring foreign spans."""
    if not terms:
        return []
    compact = [{"i": i, "source": t["source"], "language": t["lang"]}
               for i, t in enumerate(terms)]
    system = ("你是术语译者。把用户给出的每个外语词或短语译成自然、准确的"
              + _target_name(target_lang) + "。"
              "只输出 JSON：{\"terms\":[{\"i\":0,\"target\":\"译法\"}]}。"
              "不要解释，不要遗漏条目。")
    user = "请翻译：\n" + json.dumps(compact, ensure_ascii=False)
    rows: list[Any] = []
    try:
        result = adapter.complete(system, user, "translate")
        payload = getattr(result, "payload", None)
        if isinstance(payload, dict):
            rows = payload.get("terms") or []
            if not rows and isinstance(payload.get("text"), str):
                try:
                    rows = json.loads(payload["text"]).get("terms") or []
                except Exception:
                    rows = []
        elif isinstance(payload, list):
            rows = payload
    except Exception:
        rows = []
    by_index = {str(r.get("i")): str(r.get("target") or "").strip()
                for r in rows if isinstance(r, dict)}
    out: list[dict[str, Any]] = []
    for i, term in enumerate(terms):
        target = by_index.get(str(i), "").strip()
        if not target:
            known = COMMON_TERMS.get(str(term["source"]).casefold())
            target = known[0] if known else ""
        if target:
            out.append({**term, "target": target})
    return out


def apply_frequent(translation: str, terms: list[dict[str, Any]],
                   annotated: set[str], annotate: bool = True) -> str:
    """Replace leftover foreign spans everywhere; gloss only the first use."""
    text = str(translation or "")
    for term in terms:
        source = str(term.get("source") or "").strip()
        target = str(term.get("target") or "").strip()
        lang = str(term.get("lang") or "").strip()
        if not source or not target:
            continue
        key = source.casefold()
        pattern = re.compile(r"(?<![\w])" + re.escape(source) + r"(?![\w])",
                             re.IGNORECASE)
        # An older gloss without language, or with a stale one, is replaced.
        old_gloss = re.compile(
            r"[（(]\s*(?:(?:法语|德语|拉丁语|意大利语|西班牙语|英语|俄语|日语|韩语)\s*[:：]\s*)?"
            + re.escape(source) + r"\s*[）)]", re.IGNORECASE)
        text = old_gloss.sub("", text)
        if pattern.search(text):
            text = pattern.sub(target, text)
        if target not in text:
            continue
        if not annotate or key in annotated:
            continue
        at = text.find(target)
        if at >= 0:
            label = (lang + "：" if lang else "") + source
            text = text[:at + len(target)] + "（" + label + "）" + text[at + len(target):]
            annotated.add(key)
    return text
