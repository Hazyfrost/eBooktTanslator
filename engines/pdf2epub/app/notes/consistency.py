"""Global note-link consistency checks (no automatic destructive fixes)."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from app.notes.systems import apply_profile


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def check(structure: dict, audit: dict | None = None,
          profile: dict | None = None) -> dict:
    if profile is not None:
        structure, _ = apply_profile(structure, profile)
    notes = structure.get("notes", [])
    paragraphs = {str(item.get("id")): item for item in structure.get("paragraphs", [])}
    refs: dict[str, list[str]] = defaultdict(list)
    target_owner: dict[tuple[int, str, str, str], list[str]] = defaultdict(list)
    issues = []
    note_ids = Counter(str(note.get("id")) for note in notes)
    for note_id, count in note_ids.items():
        if count > 1:
            issues.append({"type": "duplicate_note_id", "note_id": note_id,
                           "count": count})
    line_owner: dict[str, str] = {}
    for note in notes:
        note_id = str(note.get("id"))
        sid = str(note.get("note_system_id") or "")
        if not sid:
            issues.append({"type": "missing_note_system", "note_id": note_id})
        elif sid.endswith(":unscoped"):
            issues.append({"type": "unscoped_note_system", "note_id": note_id,
                           "note_system_id": sid})
        if not note.get("chapter_id"):
            issues.append({"type": "missing_chapter", "note_id": note_id})
        for line_id in note.get("line_ids", []):
            if line_id in line_owner and line_owner[line_id] != note_id:
                issues.append({"type": "line_in_multiple_notes",
                               "line_id": line_id,
                               "note_ids": [line_owner[line_id], note_id]})
            line_owner[line_id] = note_id
        para_ids: list[str] = []
        for pid in (list(note.get("paragraph_ids", []) or [])
                    + list(note.get("body_reference", []) or [])):
            pid_str = str(pid)
            if pid_str and pid_str not in para_ids:
                para_ids.append(pid_str)
        if len(para_ids) > 1:
            issues.append({"type": "many_body_one_note", "note_id": note_id,
                           "paragraph_ids": para_ids})
        marker = str(note.get("marker") or "")
        if marker and not re.fullmatch(r"n\d+", marker):
            note_page = int(note.get("page", 0) or 0)
            anchor_id = str(note.get("anchor_id") or "")
            for pid in para_ids:
                target_owner[(note_page, pid, marker, anchor_id)].append(note_id)
        for paragraph_id in para_ids:
            refs[paragraph_id].append(note_id)
            paragraph = paragraphs.get(paragraph_id)
            if paragraph is None:
                issues.append({"type": "missing_paragraph", "note_id": note_id,
                               "paragraph_id": paragraph_id})
                continue
            note_chapter = str(note.get("chapter_id") or "")
            paragraph_chapter = str(paragraph.get("chapter_id") or "")
            if note_chapter and paragraph_chapter and note_chapter != paragraph_chapter:
                issues.append({"type": "chapter_mismatch", "note_id": note_id,
                               "note_chapter": note_chapter,
                               "paragraph_chapter": paragraph_chapter})
            page = int(note.get("page", 0) or 0)
            start = int(paragraph.get("page_start", 0) or 0)
            end = int(paragraph.get("page_end", start) or start)
            if page and not (start <= page <= end):
                issues.append({"type": "cross_page_reference", "note_id": note_id,
                               "paragraph_id": paragraph_id, "note_page": page,
                               "paragraph_pages": [start, end]})
        if note.get("merged_note_ids"):
            issues.append({"type": "merged_note", "note_id": note_id,
                           "children": note["merged_note_ids"]})
    shared = {key: ids for key, ids in target_owner.items() if len(ids) > 1}
    for (pg, pid, marker, aid), ids in shared.items():
        issues.append({"type": "shared_target_conflict",
                       "page": pg, "paragraph_id": pid, "marker": marker,
                       "anchor_id": aid, "note_ids": ids})
    duplicates = {paragraph_id: ids for paragraph_id, ids in refs.items()
                  if len(ids) > 1}
    if duplicates:
        issues.append({"type": "one_paragraph_many_notes", "count": len(duplicates),
                       "examples": dict(list(duplicates.items())[:10])})
    if audit:
        unmatched = [note for note in notes if not note.get("matched")]
        issues.append({"type": "unmatched_notes", "count": len(unmatched),
                       "note_ids": [note.get("id") for note in unmatched[:20]]})
    graph = {
        "one_to_many": [
            {"paragraph_id": pid, "note_ids": ids}
            for pid, ids in duplicates.items()
        ],
        "many_to_one": [
            {"note_id": issue["note_id"], "paragraph_ids": issue["paragraph_ids"]}
            for issue in issues if issue["type"] == "many_body_one_note"
        ],
        "conflicts": [
            {"page": pg, "paragraph_id": pid, "marker": marker,
             "anchor_id": aid, "note_ids": ids}
            for (pg, pid, marker, aid), ids in shared.items()
        ],
    }
    counts = Counter(issue["type"] for issue in issues)
    critical = {"duplicate_note_id", "line_in_multiple_notes",
                "missing_paragraph", "chapter_mismatch",
                "shared_target_conflict"}
    return {
        "ok": not any(issue["type"] in critical for issue in issues),
        "counts": dict(counts),
        "issues": issues,
        "notes": len(notes),
        "matched": sum(1 for note in notes if note.get("matched")),
        "unmatched": sum(1 for note in notes if not note.get("matched")),
        "graph": graph,
    }


def write_report(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    structure = _load(project / "structure.json", {})
    audit = _load(project / "notes_audit.json", None)
    profile = _load(project / "note_system_profile.json", None)
    report = check(structure, audit, profile=profile)
    (project / "note_consistency.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
