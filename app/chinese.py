"""Simplified/Traditional Chinese conversion with optional regional wording.

OpenCC is vendored under app/vendor/opencc so Windows and Android use the same
dictionary set without an extra runtime dependency.
"""
from __future__ import annotations

from typing import Any

MODES: dict[str, dict[str, str]] = {
    "none": {"label": "不转换（简体）", "config": ""},
    "s2t": {"label": "繁體中文（僅字形轉換）", "config": "s2t"},
    "s2twp": {"label": "繁體中文（台灣用語習慣）", "config": "s2twp"},
    "s2hk": {"label": "繁體中文（香港用字習慣）", "config": "s2hk"},
    "t2s": {"label": "简体中文（从繁体字形转换）", "config": "t2s"},
    "tw2sp": {"label": "简体中文（台湾用词习惯）", "config": "tw2sp"},
    "hk2s": {"label": "简体中文（香港用词习惯）", "config": "hk2s"},
}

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
