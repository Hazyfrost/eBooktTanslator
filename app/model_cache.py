"""Small, content-addressed cache for template-learning model calls.

The same sample set is frequently seen twice: once when a queue job is
retried, and again when several books share a section or when the user
re-learns a template. Caching the parsed JSON result saves tokens and keeps
repeat runs deterministic.
"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from . import config, store

CACHE_FILE = config.DATA_DIR / "model_cache.json"
_LOCK = threading.RLock()
_MAX_ENTRIES = 400


def key(parts: Any) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load() -> dict[str, Any]:
    data = store.read_json(CACHE_FILE, {})
    return data if isinstance(data, dict) else {}


def get(cache_key: str) -> dict[str, Any] | None:
    with _LOCK:
        data = _load()
        value = data.get(cache_key)
    return value if isinstance(value, dict) else None


def put(cache_key: str, value: dict[str, Any]) -> None:
    with _LOCK:
        data = _load()
        data[cache_key] = value
        while len(data) > _MAX_ENTRIES:
            data.pop(next(iter(data)), None)
        try:
            store.save_json(CACHE_FILE, data)
        except OSError:
            pass
