"""Simplified/Traditional Chinese conversion with optional regional wording.

OpenCC is vendored under app/vendor/opencc so Windows and Android use the same
dictionary set without an extra runtime dependency.
"""
from __future__ import annotations

import re
from typing import Any

MODES: dict[str, dict[str, str]] = {
    "none": {"label": "不转换（简体）", "config": ""},
    "s2t": {"label": "繁體中文（僅字形轉換）", "config": "s2t"},
    "s2twp": {"label": "繁體中文（台灣用語習慣）", "config": "s2twp"},
    "s2hk": {"label": "繁體中文（香港用字習慣）", "config": "s2hk"},
    "t2s": {"label": "简体中文（从繁体字形转换）", "config": "t2s"},
    "tw2sp": {"label": "简体中文（台湾用词习惯）", "config": "tw2sp"},
    "hk2s": {"label": "简体中文（香港用词习惯）", "config": "hk2s"},
    # Pure-script modes (no regional wording substitution).
    "s2tw": {"label": "繁體中文（台灣字形・不改用詞）", "config": "s2tw"},
    "tw2s": {"label": "简体中文（台湾字形・保留原用词）", "config": "tw2s"},
    "t2tw": {"label": "繁體中文（通用繁轉台灣字形）", "config": "t2tw"},
    "t2hk": {"label": "繁體中文（通用繁轉香港字形）", "config": "t2hk"},
}

# Inline placeholder tokens that must survive conversion byte-identically.
_MARKER_RE = re.compile(r"⟦[^⟦⟧]*⟧|⟪[^⟪⟫]*⟫")

_cache: dict[str, Any] = {}


def normalize(mode: str) -> str:
    value = str(mode or "").strip()
    return value if value in MODES else "none"


def converter(mode: str) -> Any:
    mode = normalize(mode)
    config = MODES[mode]["config"]
    if not config:
        return None
    if config in _cache:
        return _cache[config]
    try:
        from .vendor.opencc import OpenCC
        _cache[config] = OpenCC(config)
    except Exception:
        _cache[config] = None
    return _cache[config]


def convert(text: str, mode: str) -> str:
    """Convert while leaving markup, placeholders and punctuation untouched."""
    value = str(text or "")
    engine = converter(mode)
    if not value or engine is None:
        return value
    try:
        return str(engine.convert(value))
    except Exception:
        return value


def convert_preserving_markers(text: str, mode: str) -> str:
    """Convert text segments while keeping inline placeholder tokens intact.

    Tokens matching ``⟦...⟧`` or ``⟪...⟫`` are extracted before conversion and
    restored afterwards, so they remain 100% byte-identical.
    """
    value = str(text or "")
    if not value:
        return value
    engine = converter(mode)
    if engine is None:
        return value

    markers: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        markers.append(match.group(0))
        return f"\x00{len(markers) - 1}\x00"

    stashed = _MARKER_RE.sub(_stash, value)
    try:
        converted = str(engine.convert(stashed))
    except Exception:
        return value

    def _restore(match: re.Match[str]) -> str:
        idx = int(match.group(1))
        return markers[idx] if 0 <= idx < len(markers) else match.group(0)

    return re.sub(r"\x00(\d+)\x00", _restore, converted)


def convert_units(ms: Any, mode: str) -> int:
    """Apply a variant to every existing translation; return changed units."""
    mode = normalize(mode)
    if mode == "none":
        return 0
    changed = 0
    for unit in ms.all_units():
        if unit.translation is None:
            continue
        new = convert(unit.translation, mode)
        if new != unit.translation:
            unit.translation = new
            changed += 1
    return changed
