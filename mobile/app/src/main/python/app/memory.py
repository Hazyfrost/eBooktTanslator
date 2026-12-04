"""Global translation memory (exact source -> human/model translation).

Track C: repeated paragraphs across editions, anthologies and reprints should
not be translated from scratch every time. The memory is advisory only: it is
injected as a reference, never written into the manuscript automatically, and
the book glossary always wins. Storage is a single JSON index rebuilt when any
project manuscript changes.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config, store

MEM_FILE = config.DATA_DIR / "translation_memory.json"
MAX_ENTRIES = 40000
MAX_TARGET = 1600


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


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


def refresh(force: bool = False) -> dict[str, Any]:
    sig = _signature()
    data = _read()
    if (not force and data.get("signature") == sig
            and isinstance(data.get("entries"), dict)):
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
        for unit in ms.all_units():
            if not unit.translation:
                continue
            source = unit.source_plain()
            target = unit.translation_plain()
            key = _norm(source)
            if len(key) < 4 or not target.strip() or len(target) > MAX_TARGET:
                continue
            if key in entries:
                continue
            entries[key] = {
                "source": source[:MAX_TARGET], "target": target[:MAX_TARGET],
                "book_id": ms.book_id, "book": title, "unit_id": unit.unit_id,
            }
            if len(entries) >= MAX_ENTRIES:
                break
        if len(entries) >= MAX_ENTRIES:
            break
    data = {"version": int(data.get("version", 0) or 0) + 1,
            "updated_at": _now(), "signature": sig, "entries": entries}
    try:
        store.save_json(MEM_FILE, data)
    except OSError:
        pass
    return data


def lookup(text: str, limit: int = 3) -> list[dict[str, Any]]:
    key = _norm(text)
    if len(key) < 4:
        return []
    data = refresh()
    entries = data.get("entries") or {}
    row = entries.get(key)
    return [row] if isinstance(row, dict) else []


def stats() -> dict[str, Any]:
    data = refresh()
    entries = data.get("entries") or {}
    books = {row.get("book_id") for row in entries.values() if isinstance(row, dict)}
    return {"entries": len(entries), "books": len(books),
            "updated_at": data.get("updated_at", ""), "path": str(MEM_FILE)}


def format_hint(rows: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for row in rows[:3]:
        lines.append(
            f"- 原文：{row.get('source', '')[:300]}\n"
            f"  旧译：{row.get('target', '')[:400]}\n"
            f"  来源：《{row.get('book', '')}》{row.get('unit_id', '')}")
    return "\n".join(lines)
