"""Small online dictionary lookup used by the reading page.

English definitions come from Wiktionary's public REST API; a general Chinese
translation comes from MyMemory. Both are keyless public services. Chinese
selections are rejected before any network request.

Stage 3 (Contract v3 §3.4): ``source_lang`` / ``target_lang`` are
parameterized (default ``"auto"`` / ``"zh-Hans"``). BCP-47 codes are mapped to
MyMemory/dictionary API codes, and CJK result checks use
``languages.detect_script_match`` instead of a hardcoded Han regex.
"""
from __future__ import annotations

import html
import re
from functools import lru_cache
from urllib.parse import quote

import httpx

from . import languages

_UA = "EbookTranslator/0.3 (reading dictionary)"
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA = re.compile(r"[\u3040-\u30ff]")
_HANGUL = re.compile(r"[\uac00-\ud7af]")
_CYRILLIC = re.compile(r"[\u0400-\u04ff]")
_ARABIC = re.compile(r"[\u0600-\u06ff]")
_HEBREW = re.compile(r"[\u0590-\u05ff]")
_THAI = re.compile(r"[\u0e00-\u0e7f]")
_DEVANAGARI = re.compile(r"[\u0900-\u097f]")

_LABELS = {
    "en": "英语", "zh": "中文", "ja": "日语", "ko": "韩语",
    "ru": "俄语", "ar": "阿拉伯语", "he": "希伯来语",
    "th": "泰语", "hi": "印地语", "fr": "法语", "de": "德语",
    "es": "西班牙语", "it": "意大利语", "pt": "葡萄牙语",
    "nl": "荷兰语", "pl": "波兰语", "tr": "土耳其语",
    "vi": "越南语", "id": "印尼语", "uk": "乌克兰语",
    "other": "其他语言",
}
_TARGETS = {
    "en": "en", "ja": "ja", "ko": "ko", "ru": "ru", "ar": "ar",
    "he": "he", "th": "th", "hi": "hi", "other": "en",
}

# BCP-47 -> MyMemory / dictionary API codes.
_API_CODES = {
    "zh-Hans": "zh-CN",
    "zh-Hant": "zh-TW",
    "zh-TW": "zh-TW",
    "zh-HK": "zh-HK",
}


def _norm(lang: str | None, default: str = "zh-Hans") -> str:
    try:
        return languages.normalize_code(lang or default)
    except Exception:
        return default


def _api_code(lang: str) -> str:
    code = _norm(lang)
    if code in _API_CODES:
        return _API_CODES[code]
    try:
        profile = languages.target_profile(code)
        return str(profile.get("wiki_code") or profile.get("bcp47") or code)
    except Exception:
        return code


def _label_for(lang: str) -> str:
    code = _norm(lang)
    base = code.split("-")[0].lower()
    if base in _LABELS:
        return _LABELS[base]
    try:
        profile = languages.target_profile(code)
        name = profile.get("name_zh") or profile.get("label")
        if name:
            return str(name)
    except Exception:
        pass
    return _LABELS.get("other", "其他语言")


def _matches_script(text: str, lang: str) -> bool:
    try:
        return bool(languages.detect_script_match(text, lang))
    except Exception:
        return False


def detect_language(text: str) -> str:
    if _HAN.search(text):
        return "zh"
    if _KANA.search(text):
        return "ja"
    if _HANGUL.search(text):
        return "ko"
    if _CYRILLIC.search(text):
        return "ru"
    if _ARABIC.search(text):
        return "ar"
    if _HEBREW.search(text):
        return "he"
    if _THAI.search(text):
        return "th"
    if _DEVANAGARI.search(text):
        return "hi"
    return "en" if re.search(r"[A-Za-z]", text) else "other"


def _strip_html(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value or "")
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()


def _definitions(word: str) -> list[dict[str, str]]:
    url = ("https://en.wiktionary.org/api/rest_v1/page/definition/"
           + quote(word, safe=""))
    try:
        resp = httpx.get(url, headers={"User-Agent": _UA}, timeout=10,
                         follow_redirects=True)
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []
    out: list[dict[str, str]] = []
    for section in (data.get("en") or []):
        pos = str(section.get("partOfSpeech") or "").strip()
        for item in (section.get("definitions") or []):
            text = _strip_html(str(item.get("definition") or ""))
            if text and len(text) > 1:
                out.append({"pos": pos, "definition": text[:500]})
            if len(out) >= 6:
                return out
    return out


def _translate(word: str, language: str,
               target_lang: str = "zh-Hans") -> tuple[str, str]:
    """Return (translation, detected language)."""
    target = _api_code(target_lang)
    try:
        resp = httpx.get(
            "https://api.mymemory.translated.net/get",
            params={"q": word, "langpair": "Autodetect|" + target},
            headers={"User-Agent": _UA},
            timeout=10,
        )
        if resp.status_code != 200:
            return "", language
        data = resp.json()
        payload = data.get("responseData") or {}
        text = str(payload.get("translatedText") or "")
        text = html.unescape(text).strip()
        detected = str(payload.get("detectedLanguage") or language).lower()
        if not text or "MYMEMORY WARNING" in text.upper():
            return "", detected or language
        return text[:500], (detected or language)
    except Exception:
        return "", language


def _translate_to(word: str, target: str) -> tuple[str, str]:
    try:
        resp = httpx.get(
            "https://api.mymemory.translated.net/get",
            params={"q": word, "langpair": "Autodetect|" + target},
            headers={"User-Agent": _UA}, timeout=10,
        )
        if resp.status_code != 200:
            return "", ""
        payload = resp.json().get("responseData") or {}
        text = html.unescape(str(payload.get("translatedText") or "")).strip()
        detected = str(payload.get("detectedLanguage") or "").lower()
        if not text or "MYMEMORY WARNING" in text.upper():
            return "", detected
        return text[:500], detected
    except Exception:
        return "", ""


_SHORT = {
    "en": "英", "fr": "法", "de": "德", "es": "西", "it": "意",
    "pt": "葡", "ru": "俄", "ja": "日", "ko": "韩", "ar": "阿",
    "he": "希", "th": "泰", "hi": "印", "nl": "荷", "pl": "波",
    "tr": "土", "vi": "越", "id": "印尼", "uk": "乌",
}


def _dict_labels(language: str, target_lang: str = "zh-Hans") -> tuple[str, str]:
    short = _SHORT.get(language, "外")
    tgt_short = _SHORT.get(_norm(target_lang).split("-")[0].lower(), "汉")
    if language == "en":
        return "英文词典", f"英{tgt_short}词典"
    return short + "英词典", short + tgt_short + "词典"


@lru_cache(maxsize=256)
def _lookup_cached(word: str, mode: str, source_lang: str,
                   target_lang: str) -> dict:
    word = (word or "").strip()
    if not word:
        raise ValueError("没有选中词语")
    if len(word) > 80 or "\n" in word:
        raise ValueError("一次只能查询一个词或短语")
    mode = "chinese" if (mode or "").lower() == "chinese" else "definition"
    language = detect_language(word)
    if language == "zh":
        raise ValueError("中文不需要查询")

    target = _norm(target_lang)

    if mode == "definition":
        # 英文词典；非英语先走“法语→英语”等双语路径，再查英文释义。
        english, detected = _translate_to(word, "en")
        if detected in _LABELS and detected != "other":
            language = detected
        headword = word if language == "en" else english
        definitions = _definitions((headword or word).lower()) or _definitions(headword or word)
        if not definitions:
            raise RuntimeError("没有找到这个词的英文释义，请检查拼写")
        definition_label, chinese_label = _dict_labels(language, target)
        return {
            "word": word,
            "language": language,
            "language_label": _label_for(language),
            "mode": "definition",
            "definition_label": definition_label,
            "chinese_label": chinese_label,
            "translation": "" if language == "en" else english,
            "definitions": definitions,
            "source": "Wiktionary" + ("" if language == "en" else " · MyMemory"),
        }

    # 英汉/法汉/德汉等：直接给出目标语言释义。
    translation, detected = _translate_to(word, _api_code(target))
    if detected in _LABELS and detected != "other":
        language = detected
    if not translation:
        raise RuntimeError("没有查到释义，请检查网络后重试")
    if not _matches_script(translation, target):
        # 结果脚本与目标语言不符（例如 API 回退到英文），视为未命中。
        raise RuntimeError("没有查到目标语言释义，请检查网络后重试")
    definition_label, chinese_label = _dict_labels(language, target)
    return {
        "word": word,
        "language": language,
        "language_label": _label_for(language),
        "mode": "chinese",
        "definition_label": definition_label,
        "chinese_label": chinese_label,
        "translation": translation,
        "definitions": [],
        "source": "MyMemory",
    }


def lookup(word: str, mode: str = "definition",
           source_lang: str = "auto",
           target_lang: str = "zh-Hans") -> dict:
    src = "auto" if not source_lang or str(source_lang).lower() == "auto" else _norm(source_lang)
    tgt = _norm(target_lang)
    return _lookup_cached((word or "").strip(), mode or "definition", src, tgt)
