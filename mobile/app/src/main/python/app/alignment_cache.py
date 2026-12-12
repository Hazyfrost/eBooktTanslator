"""Disk cache for paragraph alignment results.

Alignment is deterministic for the same reference/source text, sampling limit
and locked terminology. Caching the result lets a failed queue job retry
without re-running the expensive candidate/DP pass.
"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from . import config, store, languages

CACHE_DIR = config.DATA_DIR / "alignment_cache"
CACHE_VERSION = "align-v4"
_LOCK = threading.RLock()
_MAX_FILES = 24


def _norm_lang(lang: str) -> str:
    if not lang:
        return ""
    try:
        return languages.normalize_code(lang)
    except Exception:
        return lang


def key(reference_text: str, source_text: str, terms: dict[str, str] | None,
        limit: int, source_lang: str = "", target_lang: str = "") -> str:
    raw = json.dumps({
        "version": CACHE_VERSION, "limit": limit,
        "source_lang": _norm_lang(source_lang),
        "target_lang": _norm_lang(target_lang),
        "terms": sorted((terms or {}).items()),
        "reference": reference_text, "source": source_text,
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get(cache_key: str) -> dict[str, Any] | None:
    path = CACHE_DIR / f"{cache_key}.json"
    with _LOCK:
        data = store.read_json(path, {})
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return None
    return data.get("result") if isinstance(data.get("result"), dict) else None


def put(cache_key: str, result: dict[str, Any]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{cache_key}.json"
    payload = {"version": CACHE_VERSION, "result": result}
    try:
        store.save_json(path, payload)
    except OSError:
        return
    with _LOCK:
        files = sorted(CACHE_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for old in files[:-_MAX_FILES]:
            try:
                old.unlink()
            except OSError:
                pass
