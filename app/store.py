"""File-based project storage. No database dependency in stage 1."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config
from .manuscript import Manuscript, save_json
from .schemas import TranslationSettings

PROJECT_MARKER = "META-INF/et-project.json"

# Lightweight per-project metadata cache. ``manuscript.json`` can be several
# megabytes; the project list only needs ten small fields. ``summary.json``
# holds exactly those fields plus two internal stamps that tie it to the
# manuscript file, so a stale summary is detected without parsing the book.
_PROJECT_SUMMARY_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
_SUMMARY_LOCK = threading.Lock()
_SUMMARY_INTERNAL_KEYS = ("_ms_mtime_ns", "_ms_size")
_SUMMARY_REQUIRED_KEYS = ("book_id", "units", "translated", "characters")


def new_book_id(source: Path) -> str:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:10]
    stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in source.stem)[:40]
    return f"{stem}-{digest}"


def project_dir(book_id: str) -> Path:
    return config.PROJECTS_DIR / book_id


def delete_project(book_id: str) -> dict[str, Any]:
    """Permanently remove one project directory (never outside PROJECTS_DIR)."""
    raw = str(book_id or "").strip()
    if not raw or raw in (".", "..") or "/" in raw or "\\" in raw:
        raise ValueError("项目编号不合法")
    root = config.PROJECTS_DIR.resolve()
    target = (config.PROJECTS_DIR / raw).resolve()
    if target.parent != root:
        raise ValueError("项目路径不合法")
    if not target.is_dir() or not (target / "manuscript.json").exists():
        raise ValueError("项目不存在")
    title = ""
    try:
        title = str(read_json(target / "manuscript.json", {}).get("title") or "")
    except Exception:
        pass
    shutil.rmtree(target)
    with _SUMMARY_LOCK:
        _PROJECT_SUMMARY_CACHE.pop(raw, None)
    return {"book_id": raw, "title": title, "deleted": True}


def p_original(book_id: str, ext: str = ".epub") -> Path:
    """Original container, stored with its real extension (legacy: original.epub)."""
    suffix = ext if ext.startswith(".") else "." + ext
    return project_dir(book_id) / ("original" + suffix)


def p_manuscript(book_id: str) -> Path:
    return project_dir(book_id) / "manuscript.json"


def p_summary(book_id: str) -> Path:
    """Tiny metadata file mirroring the fields ``list_projects`` needs."""
    return project_dir(book_id) / "summary.json"


def p_wal(book_id: str) -> Path:
    return project_dir(book_id) / "units.wal.jsonl"


def p_settings(book_id: str) -> Path:
    return project_dir(book_id) / "settings.json"


def p_task(book_id: str) -> Path:
    return project_dir(book_id) / "task.json"


def p_trial_task(book_id: str) -> Path:
    """Trial progress lives in its own file.

    A whole-book run polls task.json; if a trial ever wrote a terminal state
    there, a freshly started full run would look "already done" for one poll.
    """
    return project_dir(book_id) / "trial_task.json"


def p_report(book_id: str) -> Path:
    return project_dir(book_id) / "report.json"


def p_revisions(book_id: str) -> Path:
    return project_dir(book_id) / "revisions.json"


def p_images(book_id: str) -> Path:
    return project_dir(book_id) / "images.json"


def p_image_task(book_id: str) -> Path:
    return project_dir(book_id) / "image_task.json"


def p_outline(book_id: str) -> Path:
    return project_dir(book_id) / "outline.json"


def p_facts(book_id: str) -> Path:
    return project_dir(book_id) / "facts.json"


def p_outline_history(book_id: str) -> Path:
    return project_dir(book_id) / "outline_history.json"


def p_termbook(book_id: str) -> Path:
    """Stage-2 term concordance; kept beside the manuscript, never exported."""
    return project_dir(book_id) / "termbook.json"


def p_term_hints(book_id: str) -> Path:
    """Resolved reference renderings for terms outside the glossary.

    Local cache only: each row records where it came from (termbook / manual
    glossary / dictionary / Wikipedia / web) so the prompt can rank them and a
    later run never repeats the same lookup.
    """
    return project_dir(book_id) / "term_hints.json"


def p_pdf_quality(book_id: str) -> Path:
    """Text-PDF quality gate result; consulted before any translation starts."""
    return project_dir(book_id) / "pdf_quality.json"


def p_derived(book_id: str) -> Path:
    """Manifest of Calibre-derived files for this book."""
    return project_dir(book_id) / "derived.json"


def p_template_draft(book_id: str) -> Path:
    """Book-local temporary template (only this book; can be pinned globally)."""
    return project_dir(book_id) / "template_draft.json"


def p_names(book_id: str) -> Path:
    """Per-book cache of person-name Chinese renderings; never exported."""
    return project_dir(book_id) / "names.json"


def load_outline(book_id: str) -> dict[str, Any]:
    data = read_json(p_outline(book_id), {})
    return data if isinstance(data, dict) else {}


def save_outline(book_id: str, data: dict[str, Any]) -> None:
    save_json(p_outline(book_id), data)


def load_facts(book_id: str) -> dict[str, Any]:
    data = read_json(p_facts(book_id), {})
    return data if isinstance(data, dict) and isinstance(data.get("items"), list) else {"items": []}


def save_facts(book_id: str, data: dict[str, Any]) -> None:
    save_json(p_facts(book_id), data)


def append_outline_history(book_id: str, entry: dict[str, Any]) -> None:
    items = read_json(p_outline_history(book_id), [])
    if not isinstance(items, list):
        items = []
    items.append(entry)
    save_json(p_outline_history(book_id), items[-30:])


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    for attempt in range(6):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            # A writer may be mid-replace (Windows) or a fallback write in flight.
            if attempt < 5:
                time.sleep(0.01 * (attempt + 1))
                continue
            return default
    return default


def create_project(source: Path, book_id: str, ext: str = "") -> Path:
    d = project_dir(book_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "history").mkdir(exist_ok=True)
    dest = p_original(book_id, ext or source.suffix.lower() or ".epub")
    if not dest.exists():
        shutil.copy2(source, dest)
    return dest


def clear_wal(book_id: str) -> None:
    try:
        p_wal(book_id).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _wal_record(unit: Any) -> dict[str, Any]:
    """The mutable per-unit state persisted in the write-ahead log."""
    return {
        "unit_id": str(getattr(unit, "unit_id", "")),
        "translation": getattr(unit, "translation", None),
        "status": str(getattr(unit, "status", "pending")),
        "downgraded": bool(getattr(unit, "downgraded", False)),
        "terms_used": list(getattr(unit, "terms_used", []) or []),
        "annotated_names": list(getattr(unit, "annotated_names", []) or []),
        "slots_locked": [bool(getattr(s, "locked", False)) for s in (getattr(unit, "slots", []) or [])],
    }


def append_unit_wal(book_id: str, unit: Any) -> None:
    """Append one translated unit's mutable state as a compact JSON line."""
    path = p_wal(book_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(_wal_record(unit), ensure_ascii=False, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as f:
        f.write(line)
        f.flush()


def append_units_wal(book_id: str, units: list[Any]) -> int:
    """Append many units' mutable state in a single file open + flush.

    Uses exactly the same compact JSONL record format as ``append_unit_wal``
    so ``_replay_wal`` treats both identically. Returns the current WAL file
    size in bytes (0 when nothing was written).
    """
    path = p_wal(book_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(_wal_record(unit), ensure_ascii=False, separators=(",", ":")) + "\n"
             for unit in (units or [])]
    if lines:
        with path.open("a", encoding="utf-8") as f:
            f.write("".join(lines))
            f.flush()
    try:
        return path.stat().st_size
    except OSError:
        return 0


def wal_needs_compaction(book_id: str, max_bytes: int = 512_000) -> bool:
    """True when the WAL has grown past ``max_bytes`` and should be folded in."""
    try:
        return p_wal(book_id).stat().st_size > int(max_bytes)
    except OSError:
        return False


def _replay_wal(ms: Manuscript) -> None:
    path = p_wal(ms.book_id)
    if not path.exists():
        return
    updates: dict[str, dict[str, Any]] = {}
    try:
        with path.open("r", encoding="utf-8") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    # Ignore a truncated trailing line after an unclean kill.
                    continue
                uid = str(rec.get("unit_id") or "")
                if uid:
                    updates[uid] = rec
    except OSError:
        return
    if not updates:
        return
    for unit in ms.all_units():
        rec = updates.get(unit.unit_id)
        if not rec:
            continue
        unit.translation = rec.get("translation")
        unit.status = str(rec.get("status") or unit.status)
        unit.downgraded = bool(rec.get("downgraded", unit.downgraded))
        if "terms_used" in rec:
            unit.terms_used = list(rec["terms_used"] or [])
        if "annotated_names" in rec:
            unit.annotated_names = list(rec["annotated_names"] or [])
        locked = rec.get("slots_locked")
        if isinstance(locked, list) and len(locked) == len(unit.slots):
            for slot, flag in zip(unit.slots, locked):
                slot.locked = bool(flag)


def save_manuscript(ms: Manuscript) -> None:
    ms_dict = ms.to_dict()
    save_json(p_manuscript(ms.book_id), ms_dict, compact=True)
    clear_wal(ms.book_id)
    # Keep the tiny project-list summary in step with the manuscript so the
    # next startup (and every /api/projects) never parses the full book.
    try:
        _write_project_summary(ms.book_id, ms_dict)
    except OSError:
        pass


def load_manuscript(book_id: str) -> Manuscript:
    data = read_json(p_manuscript(book_id), None)
    if not data:
        raise FileNotFoundError(f"No manuscript for project {book_id}")
    ms = Manuscript.from_dict(data)
    _replay_wal(ms)
    # Migration: old EPUB imports marked the tail after <span class=noteref>
    # as locked, so later prose was exported in English even though the model
    # had translated it. Unlock only long prose slots that actually carry a
    # Chinese translation segment; real code/sup/sub slots stay locked.
    for unit in ms.all_units():
        segments = unit.translation_segments()
        for pos, slot in enumerate(unit.slots):
            if not slot.locked:
                continue
            original = str(slot.original or "").strip()
            translated = segments.get(slot.index, "")
            prev = unit.slots[pos - 1] if pos > 0 else None
            after_note = bool(prev is not None and prev.locked
                              and re.fullmatch(r"\[?\s*\d+\s*\]?", str(prev.original or "").strip()))
            if len(original) < 40 or not re.search(r"[A-Za-z]{3,}", original):
                # Short tails such as ", comment becomes superfluous." also
                # stayed locked after [204]. Unlock when a Chinese segment exists.
                if after_note and re.search(r"[\u4e00-\u9fff]", translated):
                    slot.locked = False
                continue
            if re.search(r"[\u4e00-\u9fff]", translated):
                slot.locked = False
                continue
            # The same old import bug also left the long prose *after* a note
            # reference locked, with the model having copied the English source
            # into that slot because it was told the slot was locked. Unlock it
            # and clear the unit so the next resume re-translates the whole unit.
            if after_note:
                slot.locked = False
                unit.translation = None
                unit.status = "pending"
                unit.terms_used = []
    # A packaged project may be moved to another folder or machine. Rebase the
    # stored absolute source path to the copy inside this project directory.
    project = project_dir(book_id)
    try:
        source = Path(ms.source_epub)
        if ms.source_epub and not source.is_file():
            candidate = project / source.name
            if candidate.is_file():
                ms.source_epub = str(candidate)
        original = Path(str((ms.layout or {}).get("original_container", "") or ""))
        if str(original) and not original.is_file():
            candidate = project / original.name
            if candidate.is_file():
                ms.layout["original_container"] = str(candidate)
    except OSError:
        pass
    return ms


def save_settings(book_id: str, settings: TranslationSettings) -> None:
    save_json(p_settings(book_id), settings.dict())


def default_settings() -> TranslationSettings:
    """Code defaults plus an optional release-level defaults file.

    ``data/default_settings.json`` lets a packaged build ship the author's
    preferred translation settings. It must never contain personal file paths,
    API keys or API base URLs.
    """
    raw = read_json(config.DEFAULT_SETTINGS_FILE, {})
    data = TranslationSettings().dict()
    if isinstance(raw, dict):
        data.update({k: v for k, v in raw.items() if k in data})
    return TranslationSettings(**data)


def load_settings(book_id: str) -> TranslationSettings:
    saved = read_json(p_settings(book_id), {})
    base = default_settings().dict()
    if isinstance(saved, dict):
        base.update(saved)
    settings = TranslationSettings(**base)
    # Model choice is global (Connection & models). Legacy per-book overrides
    # must never silently split translation and image work across models.
    settings.model = ""
    settings.vision_model = ""
    return settings


def save_task(book_id: str, task: dict[str, Any]) -> None:
    save_json(p_task(book_id), task)


def load_task(book_id: str) -> dict[str, Any]:
    return read_json(p_task(book_id), {"state": "idle", "done": 0, "total": 0, "message": ""})


def load_images(book_id: str) -> list[dict[str, Any]]:
    data = read_json(p_images(book_id), [])
    return data if isinstance(data, list) else []


def save_images(book_id: str, items: list[dict[str, Any]]) -> None:
    save_json(p_images(book_id), items)


def save_image_task(book_id: str, task: dict[str, Any]) -> None:
    save_json(p_image_task(book_id), task)


def load_image_task(book_id: str) -> dict[str, Any]:
    return read_json(p_image_task(book_id), {"state": "idle", "done": 0, "total": 0, "message": ""})


def snapshot(ms: Manuscript, label: str = "") -> str:
    """Save a rollback point before any user-driven modification.

    A term-rendering change rewrites both translations and the concordance, so
    the termbook travels with the manuscript snapshot: rollback must not leave
    a new rendering pointing at old translations (or vice versa).
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = project_dir(ms.book_id) / "history" / f"{stamp}.json"
    payload: dict[str, Any] = {"label": label, "manuscript": ms.to_dict()}
    tb = read_json(p_termbook(ms.book_id), None)
    if tb is not None:
        payload["termbook"] = tb
    save_json(dest, payload, compact=True)
    _prune_history(ms.book_id)
    return dest.name


def list_history(book_id: str) -> list[str]:
    h = project_dir(book_id) / "history"
    return sorted(p.name for p in h.glob("*.json")) if h.exists() else []


def _prune_history(book_id: str, keep: int = 15) -> int:
    """Keep only the newest ``keep`` history files; unlink the rest.

    History entries are either full snapshots (megabytes) or deltas (kilobytes);
    without pruning a long editing session grows the project folder without
    bound. Returns the number of files removed.
    """
    try:
        keep = max(1, int(keep))
    except (TypeError, ValueError):
        keep = 15
    h = project_dir(book_id) / "history"
    if not h.exists():
        return 0
    try:
        files = sorted((p for p in h.glob("*.json") if p.is_file()),
                       key=lambda p: p.name)
    except OSError:
        return 0
    removed = 0
    for path in files[:-keep] if len(files) > keep else []:
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def snapshot_delta(book_id: str, units_before: dict[str, dict[str, Any]],
                   label: str = "") -> str:
    """Write a compact delta rollback point (~2-20 KB) instead of a full snapshot.

    ``units_before`` maps unit_id -> the mutable fields captured before a
    mutation. ``rollback`` restores exactly those fields onto the current
    manuscript, so a delta is only valid as the *newest* history entry; once
    applied it is unlinked so the next rollback steps further back.
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = project_dir(book_id) / "history" / f"{stamp}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "kind": "delta",
        "label": label,
        "units": units_before or {},
    }
    save_json(dest, payload, compact=True)
    _prune_history(book_id)
    return dest.name


def rollback(book_id: str) -> str:
    items = list_history(book_id)
    if not items:
        raise FileNotFoundError("No rollback point available")
    newest = items[-1]
    path = project_dir(book_id) / "history" / newest
    data = read_json(path, {})
    if isinstance(data, dict) and data.get("kind") == "delta":
        # Delta rollback: restore only the captured mutable fields onto the
        # current manuscript, then drop the applied delta so a second rollback
        # steps further back instead of re-applying the same one.
        ms = load_manuscript(book_id)
        units = data.get("units") or {}
        if isinstance(units, dict):
            for uid, rec in units.items():
                if not isinstance(rec, dict):
                    continue
                unit = ms.unit(str(uid))
                if unit is None:
                    continue
                if "translation" in rec:
                    unit.translation = rec.get("translation")
                if "status" in rec:
                    unit.status = str(rec.get("status") or unit.status)
                if "downgraded" in rec:
                    unit.downgraded = bool(rec.get("downgraded"))
                locked = rec.get("slots_locked")
                if isinstance(locked, list) and len(locked) == len(unit.slots):
                    for slot, flag in zip(unit.slots, locked):
                        slot.locked = bool(flag)
        save_manuscript(ms)
        try:
            path.unlink()
        except OSError:
            pass
        return newest
    # Legacy full snapshot: unchanged behaviour.
    ms = Manuscript.from_dict(data["manuscript"])
    # save_manuscript refreshes summary.json and the in-memory entry.
    save_manuscript(ms)
    if data.get("termbook") is not None:
        save_json(p_termbook(book_id), data["termbook"])
    return newest


def formats_label(fmt: str) -> str:
    from . import formats  # deferred: formats.adapters import the manuscript module
    return formats.info(fmt)["label"]


def text_char_count(text: Any) -> int:
    """Count non-whitespace characters for the UI's 字数 display."""
    # ``str.split()`` splits on exactly the same whitespace set as ``\s+``,
    # so summing the part lengths is identical to stripping whitespace
    # but avoids a regex pass over every slot of every unit.
    return sum(len(part) for part in str(text or "").split())


def manuscript_char_counts(ms_data: dict[str, Any]) -> tuple[int, int]:
    total = 0
    done = 0
    for doc in (ms_data or {}).get("documents", []) or []:
        for unit in doc.get("units", []) or []:
            chars = sum(text_char_count(slot.get("original", ""))
                        for slot in (unit.get("slots") or []) if isinstance(slot, dict))
            total += chars
            if unit.get("translation") is not None or unit.get("status") == "blank":
                done += chars
    return total, done


def _build_project_summary(book_id: str, ms_data: dict[str, Any]) -> dict[str, Any]:
    """The ten fields the project list shows, computed from a manuscript dict."""
    ms_data = ms_data if isinstance(ms_data, dict) else {}
    units = [u for doc in ms_data.get("documents", []) or []
             for u in (doc.get("units", []) or [])]
    done = sum(1 for u in units
               if u.get("translation") is not None or u.get("status") == "blank")
    fmt = ms_data.get("source_format", "epub")
    characters, characters_done = manuscript_char_counts(ms_data)
    return {
        "book_id": book_id,
        "title": ms_data.get("title", book_id),
        "units": len(units),
        "translated": done,
        "characters": characters,
        "characters_done": characters_done,
        "note_links": len(ms_data.get("note_links", []) or []),
        "created_at": ms_data.get("created_at", ""),
        "format": fmt,
        "format_label": formats_label(fmt),
    }


def _write_project_summary(book_id: str, ms_data: dict[str, Any]) -> dict[str, Any]:
    """Persist ``summary.json`` stamped with the manuscript's identity.

    The stamp is ``(st_mtime_ns, st_size)`` of ``manuscript.json``; a summary
    whose stamp no longer matches is ignored, so a crash between the two writes
    can only cost one re-read, never a wrong number.
    """
    st = p_manuscript(book_id).stat()
    stamp = (st.st_mtime_ns, st.st_size)
    summary = _build_project_summary(book_id, ms_data)
    payload = dict(summary)
    payload["_ms_mtime_ns"] = stamp[0]
    payload["_ms_size"] = stamp[1]
    save_json(p_summary(book_id), payload)
    with _SUMMARY_LOCK:
        _PROJECT_SUMMARY_CACHE[book_id] = (stamp, summary)
    return summary


def _cached_summary(book_id: str, stamp: tuple[int, int]) -> dict[str, Any] | None:
    """Return a summary for ``stamp`` from memory or from ``summary.json``."""
    with _SUMMARY_LOCK:
        hit = _PROJECT_SUMMARY_CACHE.get(book_id)
    if hit is not None and hit[0] == stamp:
        return dict(hit[1])
    raw = read_json(p_summary(book_id), None)
    if not isinstance(raw, dict):
        return None
    if raw.get("_ms_mtime_ns") != stamp[0] or raw.get("_ms_size") != stamp[1]:
        return None
    if any(key not in raw for key in _SUMMARY_REQUIRED_KEYS):
        return None
    summary = {k: v for k, v in raw.items() if k not in _SUMMARY_INTERNAL_KEYS}
    with _SUMMARY_LOCK:
        _PROJECT_SUMMARY_CACHE[book_id] = (stamp, summary)
    return dict(summary)


def list_projects() -> list[dict[str, Any]]:
    out = []
    for d in sorted(config.PROJECTS_DIR.glob("*")):
        if not d.is_dir():
            continue
        ms_path = p_manuscript(d.name)
        try:
            st = ms_path.stat()
        except OSError:
            continue
        stamp = (st.st_mtime_ns, st.st_size)
        summary = _cached_summary(d.name, stamp)
        if summary is None:
            # Cold or stale: parse the manuscript once, then leave a summary
            # behind so this cost is paid at most once per save.
            ms_data = read_json(ms_path, {})
            if not isinstance(ms_data, dict):
                ms_data = {}
            try:
                summary = _write_project_summary(d.name, ms_data)
            except OSError:
                summary = _build_project_summary(d.name, ms_data)
        out.append(summary)
    return out
