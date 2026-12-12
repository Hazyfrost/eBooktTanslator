"""Global translation memory (exact source -> human/model translation).

Track C: repeated paragraphs across editions, anthologies and reprints should
not be translated from scratch every time. The memory is advisory only: it is
injected as a reference, never written into the manuscript automatically, and
the book glossary always wins. Storage is a single JSON index rebuilt when any
project manuscript changes.

Stage 3 (Contract v3 §3.1): the index is strictly isolated per target
language. Keys are compound ``f"{norm_tgt}\x1f{_norm(source)}"`` and every
entry stores its ``target_lang``. Legacy v1 indexes (or entries missing
``target_lang``) are treated as ``zh-Hans`` and rebuilt automatically.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config, store
from .languages import normalize_code

MEM_FILE = config.DATA_DIR / "translation_memory.json"
MAX_ENTRIES = 40000
MAX_TARGET = 1600
SCHEMA_VERSION = 2
_SEP = "\x1f"
_DEFAULT_TARGET = "zh-Hans"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _norm_tgt(target_lang: str | None) -> str:
    try:
        return normalize_code(target_lang or _DEFAULT_TARGET)
    except Exception:
        return _DEFAULT_TARGET


def _entry_key(source: str, target_lang: str = _DEFAULT_TARGET) -> str:
    return f"{_norm_tgt(target_lang)}{_SEP}{_norm(source)}"


def _signature() -> str:
    parts: list[str] = []
    try:
        for path in sorted((config.DATA_DIR / "projects").glob("*/manuscript.json")):
            try:
                stat = path.stat()
            except OSError:
                continue
            parts.append(f"{path.parent.name}:{stat.st_mtime_ns}:{stat.st_size}")
    except OSError:
        pass
    return "|".join(parts)


def _read() -> dict[str, Any]:
    try:
        data = json.loads(MEM_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _project_target_lang(project_name: str, ms: Any) -> str:
    """Resolve a project's target language, defaulting to zh-Hans."""
    value = getattr(ms, "target_language", None)
    if value:
        return _norm_tgt(value)
    try:
        settings = store.load_settings(project_name)
        value = getattr(settings, "target_language", None)
        if value:
            return _norm_tgt(value)
    except Exception:
        pass
    return _DEFAULT_TARGET


def _is_current(data: dict[str, Any], sig: str) -> bool:
    if data.get("signature") != sig:
        return False
    if int(data.get("version", 0) or 0) < SCHEMA_VERSION:
        return False
    return isinstance(data.get("entries"), dict)


def refresh(force: bool = False) -> dict[str, Any]:
    sig = _signature()
    data = _read()
    if not force and _is_current(data, sig):
        return data
    entries: dict[str, dict[str, Any]] = {}
    projects = config.DATA_DIR / "projects"
    try:
        dirs = sorted(p for p in projects.iterdir() if p.is_dir())
    except OSError:
        dirs = []
    for project in dirs:
        try:
            ms = store.load_manuscript(project.name)
        except Exception:
            continue
        title = ms.title or project.name
        target_lang = _project_target_lang(project.name, ms)
        for unit in ms.all_units():
            if not unit.translation:
                continue
            source = unit.source_plain()
            target = unit.translation_plain()
            key = _entry_key(source, target_lang)
            if len(_norm(source)) < 4 or not target.strip() or len(target) > MAX_TARGET:
                continue
            if key in entries:
                continue
            entries[key] = {
                "source": source[:MAX_TARGET], "target": target[:MAX_TARGET],
                "target_lang": target_lang,
                "book_id": ms.book_id, "book": title, "unit_id": unit.unit_id,
            }
            if len(entries) >= MAX_ENTRIES:
                break
        if len(entries) >= MAX_ENTRIES:
            break
    data = {"version": SCHEMA_VERSION,
            "updated_at": _now(), "signature": sig, "entries": entries}
    try:
        store.save_json(MEM_FILE, data)
    except OSError:
        pass
    return data


def _entry_target_lang(row: dict[str, Any]) -> str:
    value = row.get("target_lang")
    return _norm_tgt(value) if value else _DEFAULT_TARGET


def lookup(text: str, limit: int = 3,
           target_lang: str = _DEFAULT_TARGET) -> list[dict[str, Any]]:
    key = _norm(text)
    if len(key) < 4:
        return []
    want = _norm_tgt(target_lang)
    data = refresh()
    entries = data.get("entries") or {}
    row = entries.get(f"{want}{_SEP}{key}")
    if not isinstance(row, dict):
        return []
    if _entry_target_lang(row) != want:
        return []
    return [row]


def query(text: str, limit: int = 3,
          target_lang: str = _DEFAULT_TARGET) -> list[dict[str, Any]]:
    return lookup(text, limit=limit, target_lang=target_lang)


def match(text: str, limit: int = 3,
          target_lang: str = _DEFAULT_TARGET) -> list[dict[str, Any]]:
    return lookup(text, limit=limit, target_lang=target_lang)


def suggest(text: str, limit: int = 3,
            target_lang: str = _DEFAULT_TARGET) -> list[dict[str, Any]]:
    return lookup(text, limit=limit, target_lang=target_lang)


def stats(target_lang: str | None = None) -> dict[str, Any]:
    data = refresh()
    entries = data.get("entries") or {}
    want = _norm_tgt(target_lang) if target_lang else None
    rows = [row for row in entries.values()
            if isinstance(row, dict)
            and (want is None or _entry_target_lang(row) == want)]
    books = {row.get("book_id") for row in rows}
    return {"entries": len(rows), "books": len(books),
            "updated_at": data.get("updated_at", ""), "path": str(MEM_FILE)}


def format_hint(rows: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for row in rows[:3]:
        lines.append(
            f"- 原文：{row.get('source', '')[:300]}\n"
            f"  旧译：{row.get('target', '')[:400]}\n"
            f"  来源：《{row.get('book', '')}》{row.get('unit_id', '')}")
    return "\n".join(lines)
