"""Detection and alignment of misplaced / end-piled / duplicated footnote markers.

Multi-slot units often carry locked footnote reference slots (``[83]``,
``【5】``, ``¹²`` …) interleaved with prose slots. Models frequently either
pile every footnote label at the end of the paragraph or repeat the labels as
plain text inside the prose. This module detects those cases and can realign a
translated text back onto the exact slot boundaries of the source.
"""
from __future__ import annotations

import re
from typing import Any

from . import rules
from .manuscript import MARKER_RE, Slot, Unit

# a) bracketed / parenthesized footnote labels
_BRACKET_LABEL_RE = re.compile(
    r"^[\[\(【〔]\s*(?:\d{1,4}[a-z]?|[*†‡§#]+)\s*[\]\)】〕]$"
)
# b) superscript unicode digits / symbols
_SUPERSCRIPT_RE = re.compile(r"^[¹²³⁴⁵⁶⁷⁸⁹⁰*†‡§]+$")
# c) bare footnote numbers 1..999 (avoids 4-digit years such as 1941)
_BARE_NUMBER_RE = re.compile(r"^\d{1,3}$")

_ORDINAL_RE = re.compile(r"^(?:er|e|ère|st|nd|rd|th)$", re.IGNORECASE)
_URL_RE = re.compile(r"https?://|www\.|\S+@\S+")
_ALNUM_CJK_RE = re.compile(r"[0-9A-Za-z\u3400-\u9fff]")
_MARKER_STRIP_RE = re.compile(r"⟦\s*\d+\s*⟧")

# Fullwidth / CJK bracket variants used when matching labels inside prose.
_BRACKET_PAIRS = {"[": "]", "［": "］", "【": "】", "〔": "〕", "(": ")", "（": "）"}


def is_footnote_slot(slot: Slot) -> bool:
    """True when a locked slot holds nothing but a footnote reference label."""
    if not slot.locked:
        return False
    orig = str(slot.original or "").strip()
    if not orig:
        return False
    if _URL_RE.search(orig):
        return False
    if _ORDINAL_RE.match(orig):
        return False
    if _BRACKET_LABEL_RE.match(orig):
        return True
    if _SUPERSCRIPT_RE.match(orig):
        return True
    if _BARE_NUMBER_RE.match(orig):
        return True
    return False


def _meaningful(text: str) -> bool:
    stripped = (text or "").strip()
    return len(stripped) >= 2 or bool(_ALNUM_CJK_RE.search(stripped))


def has_mid_prose_footnotes(unit: Unit) -> bool:
    """True when a footnote slot is followed by unlocked prose with real text."""
    slots = unit.slots
    for pos, slot in enumerate(slots):
        if not is_footnote_slot(slot):
            continue
        for later in slots[pos + 1:]:
            if not later.locked and _meaningful(later.original):
                return True
    return False


def _label_pattern(label: str) -> re.Pattern[str]:
    """Regex matching a footnote label, tolerating fullwidth bracket variants."""
    label = label.strip()
    if not label:
        return re.compile(r"(?!)")
    if _BARE_NUMBER_RE.match(label):
        num = re.escape(label)
        alts = [rf"[\[［【〔]\s*{num}\s*[\]］】〕]", rf"(?<!\d){num}(?!\d)"]
        return re.compile("|".join(alts))
    if _BRACKET_LABEL_RE.match(label):
        inner = label[1:-1].strip()
        if inner:
            body = re.escape(inner)
            alts = [rf"[\[［【〔(（]\s*{body}\s*[\]］】〕)）]"]
            return re.compile("|".join(alts))
    return re.compile(re.escape(label))


def _find_in_order(clean: str, patterns: list[re.Pattern[str]]) -> list[re.Match[str]] | None:
    """Locate every pattern in ascending order; None if any is missing.

    A model that repeats the same label right after itself (``[83][83]``, as
    produced by ``translation_plain()`` when the label is both a locked slot and
    duplicated in the prose) must not leave the duplicate behind: the run of
    consecutive identical anchors is swallowed together with the first one, so
    no residue leaks into the head of the next chunk.
    """
    found: list[re.Match[str]] = []
    cursor = 0
    for pat in patterns:
        m = pat.search(clean, cursor)
        if not m:
            return None
        end = m.end()
        while True:
            nxt = pat.match(clean, end)
            if not nxt or nxt.end() == end:
                break
            end = nxt.end()
        if end != m.end():
            m = _SpanMatch(m, end)
        found.append(m)
        cursor = end
    return found


class _SpanMatch:
    """Minimal ``re.Match`` stand-in whose span covers a merged anchor run."""

    __slots__ = ("_m", "_end")

    def __init__(self, m: "re.Match[str]", end: int) -> None:
        self._m = m
        self._end = end

    def start(self, *args: Any) -> int:
        return self._m.start(*args)

    def end(self, *args: Any) -> int:
        return self._end if not args else self._m.end(*args)

    def span(self, *args: Any) -> tuple[int, int]:
        return (self.start(), self.end())

    def group(self, *args: Any) -> str:
        return self._m.group(*args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._m, name)


def _trim_trailing_pile(clean: str, patterns: list[re.Pattern[str]]) -> str:
    """Drop a duplicated trailing pile-up of labels when they also appear earlier."""
    if not patterns:
        return clean
    # Build a suffix regex: optional dots/spaces, then each label in order.
    pieces = [r"[\s.。·]*" for _ in patterns]
    body = "".join(p + pat.pattern for p, pat in zip(pieces, patterns))
    suffix_re = re.compile(r"[\s.。·]*" + body + r"[\s.。·]*$")
    m = suffix_re.search(clean)
    if not m:
        return clean
    prefix = clean[: m.start()]
    if _find_in_order(prefix, patterns) is None:
        return clean
    return prefix.rstrip(" .\u200b·")


def align_text_by_footnote_anchors(unit: Unit, text: str) -> tuple[str, bool]:
    """Split ``text`` at inline footnote anchors and map chunks onto slots."""
    fn_slots = [s for s in unit.slots if is_footnote_slot(s)]
    if not fn_slots:
        return (text, False)
    clean = _MARKER_STRIP_RE.sub("", text or "").strip()
    if not clean:
        return (text, False)

    patterns = [_label_pattern(s.original) for s in fn_slots]
    clean = _trim_trailing_pile(clean, patterns)

    matches = _find_in_order(clean, patterns)
    if matches is None:
        return (text, False)

    chunks: list[str] = []
    prev_end = 0
    for m in matches:
        chunks.append(clean[prev_end:m.start()])
        prev_end = m.end()
    chunks.append(clean[prev_end:])

    # Guard: if every anchor sits at the very end of the text, the labels were
    # piled at the paragraph end (``[81][82]``) instead of being inline anchors.
    # Splitting there would stuff the whole paragraph into slot 0, so refuse.
    if has_mid_prose_footnotes(unit) and all(not c.strip() for c in chunks[1:]):
        return (text, False)

    # Partition slots into len(fn_slots)+1 groups split by footnote positions.
    fn_indices = {s.index for s in fn_slots}
    groups: list[list[Slot]] = [[]]
    for slot in unit.slots:
        if slot.index in fn_indices:
            groups.append([])
        else:
            groups[-1].append(slot)

    unlocked_all = [s for s in unit.slots if not s.locked]
    seg_map: dict[int, str] = {}
    for g_idx, group in enumerate(groups):
        chunk = chunks[g_idx] if g_idx < len(chunks) else ""
        group_unlocked = [s for s in group if not s.locked]
        if group_unlocked:
            seg_map[group_unlocked[0].index] = chunk
            for extra in group_unlocked[1:]:
                seg_map[extra.index] = ""
        elif chunk.strip() and unlocked_all:
            # Attach orphan prose to the nearest adjacent unlocked slot.
            target = None
            if g_idx == 0:
                target = unlocked_all[0]
            else:
                target = unlocked_all[-1]
            if target is not None:
                seg_map[target.index] = seg_map.get(target.index, "") + chunk

    # Scrub any leftover duplicate label residue from the unlocked chunks so the
    # realigned text never trips ``detect_misplaced_footnotes``.
    residue_pats = [_label_pattern(s.original) for s in fn_slots
                    if _is_nontrivial_label(s.original)]
    if residue_pats:
        for key, chunk in list(seg_map.items()):
            for pat in residue_pats:
                chunk = pat.sub("", chunk)
            seg_map[key] = chunk

    rebuilt = "".join(
        f"⟦{s.index}⟧" + (s.original if s.locked else seg_map.get(s.index, ""))
        for s in unit.slots
    )
    if not rules.validate_markers(unit, rebuilt):
        return (text, False)
    if clean and not any(
        seg_map.get(s.index, "").strip() for s in unit.slots if not s.locked
    ):
        return (text, False)
    return (rebuilt, True)


def _is_nontrivial_label(label: str) -> bool:
    """Bracketed / symbol labels are safe to search for; bare digits are not."""
    label = label.strip()
    if not label:
        return False
    if _BARE_NUMBER_RE.match(label):
        return False
    return bool(_BRACKET_LABEL_RE.match(label) or _SUPERSCRIPT_RE.match(label))


def detect_misplaced_footnotes(unit: Unit) -> dict[str, Any] | None:
    """Report why a unit's footnote markers look misplaced, or None."""
    if not unit.translation:
        return None
    fn_slots = [s for s in unit.slots if is_footnote_slot(s)]
    if not fn_slots:
        return None
    segs = unit.translation_segments()
    reasons: list[str] = []

    # a) duplicate_inline_label
    for fn in fn_slots:
        label = fn.original.strip()
        if not _is_nontrivial_label(label):
            continue
        pat = _label_pattern(label)
        for slot in unit.slots:
            if slot.locked:
                continue
            if pat.search(segs.get(slot.index, "") or ""):
                reasons.append("duplicate_inline_label")
                break
        if "duplicate_inline_label" in reasons:
            break

    # b) end_piled_footnotes
    for fn in fn_slots:
        after = [s for s in unit.slots if s.index > fn.index and not s.locked]
        before = [s for s in unit.slots if s.index < fn.index and not s.locked]
        if not any(len(re.sub(r"\s+", "", s.original)) >= 3 for s in after):
            continue
        if not all(not segs.get(s.index, "").replace("\u200b", "").strip() for s in after):
            continue
        if any(len(segs.get(s.index, "").strip()) >= 10 for s in before):
            reasons.append("end_piled_footnotes")
            break

    # c) downgraded_with_footnotes
    if bool(getattr(unit, "downgraded", False)) and has_mid_prose_footnotes(unit):
        reasons.append("downgraded_with_footnotes")

    if not reasons:
        return None
    return {
        "unit_id": unit.unit_id,
        "reasons": sorted(set(reasons)),
        "footnotes": [s.original.strip() for s in fn_slots],
    }


_NOTE_NOUN_RE = re.compile(r"注释|脚注|尾注|注码|footnote|noteref", re.IGNORECASE)
_PLACEMENT_CUE_RE = re.compile(
    r"段末|段尾|末尾|结尾|错位|位置|移回|放回|还原|对应|原文|重复|修复|修正|调整|对齐|pile|end",
    re.IGNORECASE,
)
_EXPLICIT_PHRASES = ("注释标记", "脚注标记", "注释位置", "脚注位置", "尾注位置", "注码位置")


def is_footnote_alignment_feedback(comment: str) -> bool:
    """True when a user comment asks to fix footnote marker placement."""
    text = comment or ""
    if not text.strip():
        return False
    if any(p in text for p in _EXPLICIT_PHRASES):
        return True
    return bool(_NOTE_NOUN_RE.search(text) and _PLACEMENT_CUE_RE.search(text))


def build_footnote_realign_instruction(unit: Unit, user_comment: str) -> str:
    """Concise Chinese instruction for re-translating a footnote-heavy unit."""
    labels = [s.original.strip() for s in unit.slots if is_footnote_slot(s)]
    label_text = "、".join(labels) if labels else "（无）"
    return (
        "【脚注标记对齐（重要）】\n"
        "1. 必须原样保留全部 ⟦数字⟧ 占位符，顺序与数量不得改变，严格对应原文各片段。\n"
        f"2. 锁定脚注片段（{label_text}）必须放在与原文相同的分句／句子边界处，"
        "绝不能把它们集中堆到段落末尾。\n"
        f"3. 不得在可译正文片段里重复写出 {label_text} 等脚注标记的纯文本形式。\n"
        f"4. 用户原始意见：{user_comment.strip()}"
    )
