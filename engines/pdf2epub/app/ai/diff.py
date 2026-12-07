"""AI 修改的字符级门控（M5）。

AI 只能“恢复原文”，不能改写、扩写或现代化。这里用可复现的规则拦截可疑修改：
- 相似度 / 改动比例阈值；
- 数字、年代变化（没有图像证据时拒绝）；
- 异常增字、语言切换。
被拒绝的修改不会写入结果，只记录在 revisions 里供复核。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

_DIGITS = re.compile(r"\d+")
_CJK = re.compile(r"[\u3400-\u9fff]")


@dataclass
class DiffVerdict:
    allowed: bool
    reason: str
    similarity: float
    change_ratio: float
    digit_changed: bool
    length_delta: int
    punctuation_only: bool = False

    def to_dict(self) -> dict:
        return {"allowed": self.allowed, "reason": self.reason,
                "similarity": round(self.similarity, 4),
                "change_ratio": round(self.change_ratio, 4),
                "digit_changed": self.digit_changed,
                "length_delta": self.length_delta,
                "punctuation_only": self.punctuation_only}


def _cjk_ratio(text: str) -> float:
    if not text:
        return 0.0
    return len(_CJK.findall(text)) / len(text)


def evaluate(original: str, revised: str, *, max_change_ratio: float = 0.25,
             min_similarity: float = 0.6, allow_number_change: bool = False,
             max_growth: int = 40) -> DiffVerdict:
    original = original or ""
    revised = revised or ""
    if not revised.strip():
        return DiffVerdict(False, "修改结果为空", 0.0, 1.0, False, -len(original), True)

    matcher = SequenceMatcher(None, original, revised)
    similarity = matcher.ratio()
    changed = sum(max(i2 - i1, j2 - j1)
                  for tag, i1, i2, j1, j2 in matcher.get_opcodes()
                  if tag != "equal")
    change_ratio = changed / max(1, max(len(original), len(revised)))
    digit_changed = sorted(_DIGITS.findall(original)) != sorted(_DIGITS.findall(revised))
    length_delta = len(revised) - len(original)
    punctuation_only = _is_punctuation_only(matcher)

    if similarity < min_similarity:
        return DiffVerdict(False, f"相似度过低 {similarity:.2f} < {min_similarity}",
                           similarity, change_ratio, digit_changed, length_delta,
                           punctuation_only)
    if change_ratio > max_change_ratio:
        return DiffVerdict(False, f"改动比例 {change_ratio:.2f} > {max_change_ratio}",
                           similarity, change_ratio, digit_changed, length_delta,
                           punctuation_only)
    if digit_changed and not allow_number_change:
        return DiffVerdict(False, "数字/年代发生变化，需要图像证据", similarity,
                           change_ratio, digit_changed, length_delta,
                           punctuation_only)
    if length_delta > max_growth:
        return DiffVerdict(False, f"新增 {length_delta} 字，疑似扩写", similarity,
                           change_ratio, digit_changed, length_delta,
                           punctuation_only)
    if _cjk_ratio(original) > 0.2 and _cjk_ratio(revised) < 0.1:
        return DiffVerdict(False, "中文段被改成非中文", similarity, change_ratio,
                           digit_changed, length_delta, punctuation_only)
    return DiffVerdict(True, "通过", similarity, change_ratio, digit_changed,
                       length_delta, punctuation_only)

_PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~，。、；：！？…—–“”‘’（）《》【】「」『』·〔〕〈〉〖〗")


def _is_punctuation_only(matcher: "SequenceMatcher") -> bool:
    changed = False
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        changed = True
        for char in (matcher.a[i1:i2] + matcher.b[j1:j2]):
            if not (char.isspace() or char in _PUNCT):
                return False
    return changed