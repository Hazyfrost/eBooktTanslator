"""Context-aware Chinese script conversion planning (Contract v1 §1.4).

This module resolves *how* a Chinese script pair (simplified <-> traditional)
should be converted:

* ``t2s`` (traditional -> simplified) defaults to 0-token pure-script OpenCC
  while preserving the source wording.
* ``s2t`` (simplified -> traditional) defaults to context-aware LLM
  localization so idioms/poetry are never mechanically mangled.

It is intentionally defensive about language-code normalization so it works
both before and after ``app/languages.py`` gains the full Contract v1 API.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

# ---------------------------------------------------------------------------
# Language normalization (lazy / defensive)
# ---------------------------------------------------------------------------

_CHINESE_ALIASES: dict[str, str] = {
    "zh": "zh-Hans",
    "zh-cn": "zh-Hans",
    "zh_cn": "zh-Hans",
    "zh-sg": "zh-Hans",
    "zh_sg": "zh-Hans",
    "zh-hans": "zh-Hans",
    "zh_hans": "zh-Hans",
    "zh-hant": "zh-Hant",
    "zh_hant": "zh-Hant",
    "zh-tw": "zh-TW",
    "zh_tw": "zh-TW",
    "zh-hk": "zh-HK",
    "zh_hk": "zh-HK",
    "zh-mo": "zh-HK",
    "zh_mo": "zh-HK",
}

_CHINESE_VARIANTS = ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK")

_BCP47_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


def _normalize_lang(lang: str) -> str:
    """Normalize a language code defensively.

    Prefers ``app.languages.normalize_code`` when available; otherwise falls
    back to a local alias table. Returns ``"en"`` for empty/invalid input.
    """
    raw = str(lang or "").strip()
    if not raw:
        return "en"

    try:
        from . import languages as _languages  # type: ignore

        normalizer = getattr(_languages, "normalize_code", None)
        if callable(normalizer):
            try:
                result = normalizer(raw)
                if result:
                    return str(result)
            except Exception:
                pass
    except Exception:
        pass

    key = raw.lower()
    if key in _CHINESE_ALIASES:
        return _CHINESE_ALIASES[key]
    if _BCP47_RE.match(raw):
        # Canonicalize known Chinese variants case-insensitively.
        lowered = raw.lower()
        if lowered in _CHINESE_ALIASES:
            return _CHINESE_ALIASES[lowered]
        return raw
    return "en"


def _is_chinese_variant(lang: str) -> bool:
    return _normalize_lang(lang) in _CHINESE_VARIANTS


def _is_chinese_script_pair(source_lang: str, target_lang: str) -> bool:
    src = _normalize_lang(source_lang)
    tgt = _normalize_lang(target_lang)
    return src in _CHINESE_VARIANTS and tgt in _CHINESE_VARIANTS and src != tgt


# ---------------------------------------------------------------------------
# Plan dataclass
# ---------------------------------------------------------------------------

Direction = Literal["s2t", "t2s", "t2t", "none"]
Engine = Literal["opencc", "llm", "none"]

# Pure-script OpenCC configs only. NEVER s2twp / tw2sp.
_OPENCC_S2T: dict[str, str] = {
    "zh-Hant": "s2t",
    "zh-TW": "s2tw",
    "zh-HK": "s2hk",
}
_OPENCC_T2S: dict[str, str] = {
    "zh-Hant": "t2s",
    "zh-TW": "tw2s",
    "zh-HK": "hk2s",
}
_OPENCC_T2T: dict[str, str] = {
    "zh-TW": "t2tw",
    "zh-HK": "t2hk",
    "zh-Hant": "s2t",
}


@dataclass
class ScriptConvertPlan:
    active: bool
    source_lang: str
    target_lang: str
    direction: Direction
    preserve_source_terms: bool
    engine: Engine
    opencc_char_config: str


def _resolve_direction(src: str, tgt: str) -> Direction:
    if not _is_chinese_script_pair(src, tgt):
        return "none"
    src_simplified = src == "zh-Hans"
    tgt_simplified = tgt == "zh-Hans"
    if src_simplified and not tgt_simplified:
        return "s2t"
    if not src_simplified and tgt_simplified:
        return "t2s"
    return "t2t"


def _opencc_config_for(direction: Direction, src: str, tgt: str) -> str:
    if direction == "s2t":
        return _OPENCC_S2T.get(tgt, "s2t")
    if direction == "t2s":
        return _OPENCC_T2S.get(src, "t2s")
    if direction == "t2t":
        return _OPENCC_T2T.get(tgt, "s2t")
    return ""


def resolve_plan(
    source_lang: str,
    target_lang: str,
    *,
    script_convert_mode: str = "auto",
    preserve_source_terms: bool | None = None,
) -> ScriptConvertPlan:
    """Resolve a conversion plan from languages and user settings."""
    src = _normalize_lang(source_lang)
    tgt = _normalize_lang(target_lang)
    direction = _resolve_direction(src, tgt)
    active = direction != "none"

    mode = str(script_convert_mode or "auto").strip().lower()
    if mode not in ("auto", "llm", "opencc"):
        mode = "auto"

    # Directional default: t2s preserves wording (True); s2t/t2t localize (False).
    if preserve_source_terms is None:
        resolved_preserve = direction == "t2s"
    else:
        resolved_preserve = bool(preserve_source_terms)

    if not active:
        return ScriptConvertPlan(
            active=False,
            source_lang=src,
            target_lang=tgt,
            direction="none",
            preserve_source_terms=resolved_preserve,
            engine="none",
            opencc_char_config="",
        )

    if mode == "opencc":
        engine: Engine = "opencc"
    elif mode == "llm":
        engine = "llm"
    else:  # auto
        if resolved_preserve:
            engine = "opencc"
        else:
            engine = "llm"

    return ScriptConvertPlan(
        active=True,
        source_lang=src,
        target_lang=tgt,
        direction=direction,
        preserve_source_terms=resolved_preserve,
        engine=engine,
        opencc_char_config=_opencc_config_for(direction, src, tgt),
    )


# ---------------------------------------------------------------------------
# OpenCC conversion
# ---------------------------------------------------------------------------

def convert_text_opencc(text: str, plan: ScriptConvertPlan) -> str:
    """Marker-safe pure-script OpenCC conversion according to ``plan``."""
    value = str(text or "")
    if not value or not plan.active or not plan.opencc_char_config:
        return value
    try:
        from . import chinese as _chinese  # type: ignore

        return _chinese.convert_preserving_markers(value, plan.opencc_char_config)
    except Exception:
        return value


# ---------------------------------------------------------------------------
# Prompt builders
# ---------------------------------------------------------------------------

_TARGET_LABEL: dict[str, str] = {
    "zh-Hans": "简体中文 (zh-Hans)",
    "zh-Hant": "繁體中文 (zh-Hant)",
    "zh-TW": "繁體中文・台灣 (zh-TW)",
    "zh-HK": "繁體中文・香港 (zh-HK)",
}


def _target_label(lang: str) -> str:
    return _TARGET_LABEL.get(lang, lang)


def build_system_prompt(
    plan: ScriptConvertPlan,
    *,
    custom_instructions: str = "",
    ui_language: str = "zh-Hans",
) -> str:
    """Compact, prefix-cache-stable system prompt for Chinese script conversion."""
    target = _target_label(plan.target_lang)
    lines: list[str] = [
        "你是一名专业的中文文字转换与本地化编辑。",
        f"目标输出语言：{target}。",
        "任务：在保持作者语气、标点习惯与原文结构的前提下，将输入文本转换为目标字形与用词。",
        "",
        "核心规则：",
        "1. 逐句理解语义后再转换，禁止机械的字符串/子串替换。",
        "2. 成语、古典诗词、文言引文与文学典故必须保留其原义，不得按现代词义强行改写。",
        "3. 同一字词在不同语境下可能有不同处理，必须依据上下文判断。",
        "4. 必须原样保留所有 ⟦数字⟧ 形式的内联标记，不得增删、改写或移动。",
        "5. 保持原文标点风格与段落结构，不添加解释或注释。",
        "6. 只输出转换后的正文，不要输出任何额外说明。",
    ]

    if plan.direction == "s2t":
        lines += [
            "",
            "简→繁 语境示例：",
            "・「海内存知己」应转换为「海內存知己」（保留诗句原义，不得写成「海記憶體知己」）。",
            "・「电脑内存」应转换为「電腦記憶體」（此处为计算机术语，需按目标地区用词本地化）。",
            "・对成语、诗词、典故中的字词，优先保留原义，切勿套用现代地区用词。",
        ]
    elif plan.direction == "t2s":
        lines += [
            "",
            "繁→简 语境示例：",
            "・「記憶體」应转换为「记忆体」（保留原用词，仅做字形简化）。",
            "・「軟體」应转换为「软体」（保留原用词，仅做字形简化）。",
            "・若某词在语境中属于成语、诗词或典故，须保留其原义，不得机械替换。",
        ]
    elif plan.direction == "t2t":
        lines += [
            "",
            "繁→繁 语境示例：",
            "・仅调整字形与地区用词，保留原义；成语、诗词、典故中的字词不得机械替换。",
        ]

    if custom_instructions.strip():
        lines += ["", "附加要求：", custom_instructions.strip()]

    return "\n".join(lines)


def build_user_prompt(
    unit_source_marked: str,
    plan: ScriptConvertPlan,
    *,
    prev_source: str = "",
    extra_instruction: str = "",
) -> str:
    """Build the per-unit user prompt for LLM-based script conversion."""
    parts: list[str] = []
    if prev_source.strip():
        parts.append("【上一段原文（仅供语境参考，不要转换）】")
        parts.append(prev_source.strip())
        parts.append("")
    parts.append("【待转换文本】")
    parts.append(str(unit_source_marked or ""))
    parts.append("")
    parts.append(f"请将以上文本转换为 {_target_label(plan.target_lang)}，并原样保留所有 ⟦数字⟧ 标记。")
    if extra_instruction.strip():
        parts.append("")
        parts.append(f"补充说明：{extra_instruction.strip()}")
    return "\n".join(parts)
