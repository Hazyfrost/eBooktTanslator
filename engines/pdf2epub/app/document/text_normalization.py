"""保守的中文 OCR 文本规范化。

目标：去掉汉字/中文标点之间由 OCR 插入的空格和换行，但绝不全局删除
ASCII 空格，也不改动英文单词、数字、单位、URL 和公式。

设计原则：
- 只在“两个汉字之间”或“汉字与中文标点之间”删除空白；
- 英文/数字/URL 原样保护；
- 多次运行结果不变（幂等）；
- 不确定的混合文本只记录规则，不删除英文内部空格。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

HAN = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
CJK_PUNCT = "，。、；：！？（）【】《》“”‘’…—·「」『』"
_HAN_HAN_NEWLINE = re.compile(rf"([{HAN}])[\t \u3000]*\n[\t \u3000]*(?=[{HAN}])")
_HAN_HAN = re.compile(rf"([{HAN}])[\t \u3000]+(?=[{HAN}])")
_HAN_LEFT_PUNCT = re.compile(rf"([{HAN}])[\t \u3000]+(?=[{CJK_PUNCT}])")
_PUNCT_LEFT_HAN = re.compile(rf"([{CJK_PUNCT}])[\t \u3000]+(?=[{HAN}])")
_MULTI_SPACE = re.compile(r"[\t \u3000]{2,}")
_URL = re.compile(r"(?:https?://|www\.)[^\s，。；！？）】》]+", re.I)
_FORMULA = re.compile(r"\$[^$]{1,200}\$|\\\([^)]{1,200}\\\)")


@dataclass
class NormalizationResult:
    text: str
    changes: list[dict] = field(default_factory=list)
    review_required: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.changes)


def _protected_spans(text: str) -> tuple[str, list[str]]:
    values: list[str] = []

    def stash(match: re.Match) -> str:
        values.append(match.group(0))
        return f"\x00{len(values) - 1}\x00"

    text = _URL.sub(stash, text)
    text = _FORMULA.sub(stash, text)
    return text, values


def _restore(text: str, values: list[str]) -> str:
    def pop(match: re.Match) -> str:
        index = int(match.group(1))
        return values[index] if 0 <= index < len(values) else ""
    return re.sub(r"\x00(\d+)\x00", pop, text)


def normalize_text(text: str, *, collapse_spaces: bool = True) -> NormalizationResult:
    """Return normalized text and rule counts; never mutates the input."""
    original = text or ""
    protected, values = _protected_spans(original)
    changes: list[dict] = []

    def apply(pattern: re.Pattern, replacement: str, rule: str) -> None:
        nonlocal protected
        new, count = pattern.subn(replacement, protected)
        if count:
            changes.append({"rule": rule, "count": count})
            protected = new

    # 汉字之间：空格、制表符、行内换行都视为 OCR 排版伪影。
    apply(_HAN_HAN_NEWLINE, r"\1", "han_han_newline")
    apply(_HAN_HAN, r"\1", "han_han_space")
    apply(_HAN_LEFT_PUNCT, r"\1", "han_before_cjk_punct")
    apply(_PUNCT_LEFT_HAN, r"\1", "cjk_punct_before_han")
    if collapse_spaces:
        # 只折叠剩余的多空格；英文单词之间的单空格保持不变。
        apply(_MULTI_SPACE, " ", "multiple_spaces")
    result = _restore(protected, values).strip()
    # 英文换行在段落内是 OCR 行断，保留为单空格。
    result = re.sub(r"\s*\n\s*", " ", result)
    # 恢复后可能出现汉字之间由 placeholder 边界留下的空格；再跑一遍。
    second = _HAN_HAN.sub(r"\1", result)
    if second != result:
        changes.append({"rule": "han_han_space_after_protect", "count": 1})
        result = second
    review = bool(re.search(rf"[{HAN}][ \t]+[A-Za-z0-9]", result))
    return NormalizationResult(text=result, changes=changes,
                               review_required=review)
_STRUCTURAL_PREFIX = re.compile(
    r"^(第[一二三四五六七八九十百0-9]+[部篇章节卷]|"
    r"(?:CHAPTER|PART|BOOK|VOLUME)\s+[IVXLCDM0-9]+)\s+",
    re.I)


def normalize_title(text: str) -> NormalizationResult:
    """标题保留编号后的一个空格，例如「第一部 客观逻辑」「第一章 有」。"""
    source = (text or "").strip()
    match = _STRUCTURAL_PREFIX.match(source)
    if not match:
        return normalize_text(source)
    prefix = match.group(1)
    rest = source[match.end():]
    normalized = normalize_text(rest)
    return NormalizationResult(
        text=f"{prefix} {normalized.text}".strip(),
        changes=normalized.changes,
        review_required=normalized.review_required)