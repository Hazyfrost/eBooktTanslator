"""Full-book note-system profiling.

The profile is evidence based. It never invents a numbering scope when the
available notes do not distinguish page/chapter/book systems.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

_UNSCOPED_SUFFIX = ":unscoped"
_HUMAN_STATUSES = {"human_modified", "human_confirmed"}


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def marker_family(marker: str) -> str:
    value = str(marker or "")
    if value in {"*", "**", "***", "†", "‡", "§", "¶", "°", "※", '"', "'", "′", "⁂"}:
        return "symbol"
    if value and all("①" <= char <= "⑳" for char in value):
        return "circled"
    if value.isdigit():
        return "numeric"
    if value and all(char in "ivxlcdmIVXLCDM" for char in value):
        return "roman"
    if value and all(char.isalpha() for char in value):
        return "alpha"
    return "unknown"


def marker_value(marker: str) -> int | None:
    value = str(marker or "")
    if value.isascii() and value.isdigit():
        return int(value)
    if value and all("①" <= char <= "⑳" for char in value):
        return ord(value[0]) - ord("①") + 1
    return None


def _symbol_sequence_stats(members: list[dict],
                           chapters: list[dict]) -> dict:
    """Compute per-page, per-chapter, and book-level symbol sequence stats.

    Symbols (``*``, ``†``, ``‡``, ...) carry no numeric value, so we record
    concrete order and reset behaviour without inventing a definitive scope.
    """
    ordered_members = sorted(members, key=lambda n: int(n.get("page", 0) or 0))
    chapter_page = {str(c.get("id")): int(c.get("page", 0) or 0)
                    for c in chapters}
    by_page: dict[int, list[str]] = defaultdict(list)
    by_chapter: dict[str, list[str]] = defaultdict(list)
    book_order: list[str] = []
    for note in ordered_members:
        marker = str(note.get("marker", ""))
        page = int(note.get("page", 0) or 0)
        chapter = str(note.get("chapter_id") or "")
        by_page[page].append(marker)
        if chapter:
            by_chapter[chapter].append(marker)
        book_order.append(marker)

    first_symbol = book_order[0] if book_order else ""
    page_sequences = {page: seq for page, seq in sorted(by_page.items())}
    page_resets = sum(1 for seq in page_sequences.values()
                      if seq and seq[0] == first_symbol)
    page_continuations = sum(1 for seq in page_sequences.values()
                             if seq and seq[0] != first_symbol)

    ordered_chapters = sorted(by_chapter.items(),
                              key=lambda kv: chapter_page.get(kv[0], 0))
    chapter_sequences = {cid: seq for cid, seq in ordered_chapters}
    chapter_resets = sum(1 for seq in chapter_sequences.values()
                         if seq and seq[0] == first_symbol)
    chapter_continuations = sum(1 for seq in chapter_sequences.values()
                                if seq and seq[0] != first_symbol)

    distinct = list(dict.fromkeys(book_order))
    reused = len(book_order) - len(distinct)

    return {
        "first_symbol": first_symbol,
        "page_sequences": page_sequences,
        "chapter_sequences": chapter_sequences,
        "book_sequence": book_order,
        "book_distinct_order": distinct,
        "book_reuse_count": reused,
        "page_resets": page_resets,
        "page_continuations": page_continuations,
        "chapter_resets": chapter_resets,
        "chapter_continuations": chapter_continuations,
    }


def _scope_for(values: list[tuple[int, int | None, str]], pages: list[int],
               chapters: list[str], *, family: str = "",
               members: list[dict] | None = None,
               chapter_objs: list[dict] | None = None
               ) -> tuple[str, str, float, list[str], dict]:
    evidence: list[str] = []
    extra: dict = {}
    if family == "symbol":
        stats = _symbol_sequence_stats(members or [], chapter_objs or [])
        extra["symbol_stats"] = stats
        evidence.append(
            f"symbol order={stats['book_distinct_order']} "
            f"reuse={stats['book_reuse_count']}")
        evidence.append(
            f"page resets={stats['page_resets']} "
            f"continuations={stats['page_continuations']}")
        evidence.append(
            f"chapter resets={stats['chapter_resets']} "
            f"continuations={stats['chapter_continuations']}")
        evidence.append("symbol evidence insufficient to distinguish scope")
        return "unknown", "unknown", 0.30, evidence, extra

    numeric = [(page, value, chapter) for page, value, chapter in values
               if value is not None]
    if len(numeric) < 2:
        return "unknown", "unknown", 0.25, ["no numeric sequence"], extra
    numeric.sort()
    sequence = [value for _, value, _ in numeric]
    chapter_sequence = [chapter for _, _, chapter in numeric]
    reset_pages = []
    reset_chapters = []
    for index in range(1, len(numeric)):
        previous = numeric[index - 1]
        current = numeric[index]
        if current[0] != previous[0] and current[1] is not None and current[1] <= previous[1]:
            if current[1] == 1:
                reset_pages.append(current[0])
            if current[2] and previous[2] and current[2] != previous[2]:
                reset_chapters.append(current[2])
    if not reset_pages and sequence == sorted(sequence) and len(set(sequence)) == len(sequence):
        evidence.append("numeric sequence increases without reset")
        return "book", "never", 0.85, evidence, extra
    if reset_chapters or (len(set(chapter_sequence)) > 1 and len(reset_pages) > 0):
        evidence.append(f"numeric reset at chapter/page boundaries: {reset_pages[:5]}")
        return "chapter", "when chapter changes", 0.75, evidence, extra
    if reset_pages:
        evidence.append(f"numeric resets on pages: {reset_pages[:5]}")
        return "page", "when page changes", 0.70, evidence, extra
    evidence.append("numeric values repeat without a clean reset")
    return "pending", "unknown", 0.45, evidence, extra


def build_profile(structure: dict) -> dict:
    notes = structure.get("notes", [])
    chapters = sorted(structure.get("chapters", []),
                      key=lambda item: int(item.get("page", 1)))
    chapter_by_id = {str(item.get("id")): item for item in chapters}
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for note in notes:
        groups[(str(note.get("region_type") or "footnote"),
                marker_family(note.get("marker", "")))].append(note)
    systems = []
    for (note_type, family), members in sorted(groups.items()):
        digits = [(int(note.get("page", 0) or 0),
                   marker_value(note.get("marker", "")),
                   str(note.get("chapter_id") or "")) for note in members]
        scope, reset_rule, confidence, evidence, extra = _scope_for(
            digits,
            sorted({page for page, _, _ in digits}),
            sorted({chapter for _, _, chapter in digits if chapter}),
            family=family,
            members=members,
            chapter_objs=chapters,
        )
        pages = sorted({int(note.get("page", 0) or 0) for note in members})
        chapter_ids = sorted({str(note.get("chapter_id")) for note in members
                              if note.get("chapter_id")})
        marker_count = Counter(str(note.get("marker", "")) for note in members)
        family_style = "mixed" if len(marker_count) > 1 else next(iter(marker_count), "")
        raw = f"{note_type}|{family}|{scope}|{reset_rule}|{pages[:3]}"
        system_id = "sys-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        status = ("identified" if scope != "unknown" and confidence >= 0.70
                  else "pending")
        system_entry = {
            "system_id": system_id,
            "note_type": note_type,
            "marker_style": family,
            "marker_examples": [item[0] for item in marker_count.most_common(8)],
            "numbering_scope": scope,
            "reset_rule": reset_rule,
            "chapter_scope": chapter_ids,
            "page_scope": {"first": pages[0] if pages else 0,
                           "last": pages[-1] if pages else 0,
                           "count": len(pages)},
            "location": "page_bottom" if note_type == "footnote" else "book_back",
            "evidence": evidence + [
                f"{len(members)} notes",
                f"{len(pages)} pages",
                f"markers={dict(marker_count)}",
            ],
            "confidence": round(confidence, 3),
            "status": status,
            "note_ids": [str(note.get("id")) for note in members],
        }
        if "symbol_stats" in extra:
            system_entry["symbol_stats"] = extra["symbol_stats"]
        systems.append(system_entry)
    return {
        "schema_version": 1,
        "book": structure.get("stats", {}),
        "chapters": [{"id": item.get("id"), "title": item.get("title"),
                      "page": item.get("page")} for item in chapters],
        "systems": systems,
        "summary": {
            "notes": len(notes),
            "systems": len(systems),
            "identified": sum(1 for item in systems if item["status"] == "identified"),
            "pending": sum(1 for item in systems if item["status"] == "pending"),
        },
    }


def write_profile(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    structure = _load(project / "structure.json", {})
    profile = build_profile(structure)
    (project / "note_system_profile.json").write_text(
        json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    return profile


def _is_human_locked(note: dict) -> bool:
    """Return True when a note's note_system_id was set/confirmed by a human."""
    if str(note.get("review_status") or "") not in _HUMAN_STATUSES:
        return False
    current = str(note.get("note_system_id") or "")
    return bool(current) and not current.endswith(_UNSCOPED_SUFFIX)


def apply_profile(structure: dict, profile: dict) -> tuple[dict, int]:
    """Purely attach profiled system IDs (identified and pending) to notes.

    Human-confirmed/modified ``note_system_id`` values are never overwritten.
    """
    updated = copy.deepcopy(structure)
    by_note: dict[str, str] = {}
    for system in profile.get("systems", []):
        system_id = system.get("system_id")
        if not system_id:
            continue
        for note_id in system.get("note_ids", []):
            by_note[str(note_id)] = system_id
    changed = 0
    for note in updated.get("notes", []):
        if _is_human_locked(note):
            continue
        system_id = by_note.get(str(note.get("id")))
        if system_id and note.get("note_system_id") != system_id:
            note["note_system_id"] = system_id
            changed += 1
    return updated, changed


def apply_profile_to_notes(project_dir: str | Path) -> dict:
    """Attach profiled system IDs to notes without changing match status."""
    project = Path(project_dir).expanduser().resolve()
    structure = _load(project / "structure.json", {})
    profile = _load(project / "note_system_profile.json", {})
    updated, changed = apply_profile(structure, profile)
    (project / "structure.json").write_text(
        json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"changed": changed, "systems": len(profile.get("systems", []))}
