"""Cheap, stamp-based QA report refresh.

The report used to be a pure disk cache: anything that changed after a run
(term decisions, fact notes, manually corrected image text, a re-import) left
the report page showing yesterday's numbers until a fresh translation happened.
Refreshing here is deliberately *not* a model call: it only re-runs the local
checks over the current manuscript and working data.

Two guards prevent a refresh storm / write race:

* a signature of the source files is checked before any work is done;
* a per-book lock serialises the read → recompute → write sequence.

Data produced by an actual run (``last_run``, ``speed_diagnostics``,
``export_path``, ``build``, ``verify``, ``format``) is preserved verbatim: a
local refresh must not erase the explanation of the preceding translate.
"""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from . import facts, glossary, outline, qa, store, termbook
from .manuscript import Manuscript

_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()

SOURCE_PATHS = (
    store.p_manuscript, store.p_termbook, store.p_outline, store.p_facts,
    store.p_images, store.p_settings, store.p_names,
)
PRESERVE_KEYS = ("last_run", "speed_diagnostics", "export_path", "build",
                 "verify", "format", "output_format", "output_extension",
                 "language_detection", "pdf_quality")


def _lock(book_id: str) -> threading.Lock:
    with _GUARD:
        return _LOCKS.setdefault(book_id, threading.Lock())


def signature(book_id: str) -> str:
    parts: list[str] = []
    for fn in SOURCE_PATHS:
        path: Path = fn(book_id)
        try:
            st = path.stat()
            parts.append(f"{path.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(f"{path.name}:-")
    return "|".join(parts)


def _notes(book_id: str) -> dict[str, str]:
    try:
        return facts.annotated_notes(book_id)
    except Exception:
        return {}


def compute(book_id: str, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Recompute local QA checks from disk. Never calls a model."""
    ms: Manuscript = store.load_manuscript(book_id)
    settings = store.load_settings(book_id)
    items = termbook.entries(settings, ms, book_id)
    result = qa.run_checks(
        ms, items or glossary.entries(settings, ms),
        build_report=(previous or {}).get("build") or {},
        verify_report=(previous or {}).get("verify") or {},
        images=store.load_images(book_id),
        outline_data=outline.load(book_id),
        facts_data=facts.load(book_id),
        translator_notes=_notes(book_id),
    )
    for key in PRESERVE_KEYS:
        if previous and key in previous:
            result[key] = previous[key]
    return result


def refresh(book_id: str, force: bool = False) -> dict[str, Any]:
    """Return the freshest report, recomputing only when a source changed."""
    if not store.p_manuscript(book_id).exists():
        return {"ok": False, "error": "尚无报告"}
    stamp = signature(book_id)
    cached = store.read_json(store.p_report(book_id), {})
    if (not force and isinstance(cached, dict)
            and cached.get("source_signature") == stamp
            and "ok" in cached and "unit_snippets" in cached
            and "missing_total" in cached):
        return cached
    with _lock(book_id):
        stamp = signature(book_id)  # re-read inside the lock
        cached = store.read_json(store.p_report(book_id), {})
        if (not force and isinstance(cached, dict)
                and cached.get("source_signature") == stamp
                and "ok" in cached and "unit_snippets" in cached
            and "missing_total" in cached):
            return cached
        previous = cached if isinstance(cached, dict) else {}
        result = compute(book_id, previous)
        result["source_signature"] = stamp
        result["refreshed_at"] = datetime.now().isoformat(timespec="seconds")
        store.save_json(store.p_report(book_id), result)
        return result
