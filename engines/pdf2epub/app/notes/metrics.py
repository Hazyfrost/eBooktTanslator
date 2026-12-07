"""Line-level footnote annotation schema and quality metrics."""

from __future__ import annotations

from dataclasses import dataclass

REGION_TYPES = {"body", "footnote", "endnote", "margin_note", "header",
                "footer", "page_number", "unknown"}
LINE_ROLES = {"note_marker", "note_start", "note_continuation", "note_end",
              "note_separator", "non_note"}
MATCH_STATUSES = {"matched", "unmatched", "review_required", "stale",
                  "human_confirmed", "human_rejected"}


@dataclass
class NoteMetrics:
    boundary_precision: float
    boundary_recall: float
    grouping_accuracy: float
    marker_accuracy: float
    link_precision: float
    link_recall: float
    false_merge_rate: float
    false_split_rate: float
    cross_page_accuracy: float
    chapter_scope_accuracy: float
    predicted_notes: int
    gold_notes: int

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _line_sets(annotation: dict) -> dict[str, list[str]]:
    return {str(note.get("note_id")): list(note.get("line_ids", []))
            for note in annotation.get("notes", [])}


def _body_sets(annotation: dict) -> dict[str, set[str]]:
    result = {}
    for note in annotation.get("notes", []):
        refs = note.get("body_reference") or {}
        ids = refs.get("paragraph_ids") or refs.get("paragraph_id") or []
        if isinstance(ids, str):
            ids = [ids]
        result[str(note.get("note_id"))] = set(ids)
    return result


def _markers(annotation: dict) -> dict[str, str]:
    return {str(note.get("note_id")): str(note.get("marker", ""))
            for note in annotation.get("notes", [])}


def _overlap(a: set[str], b: set[str]) -> int:
    return len(a & b)


def evaluate(predicted: dict, gold: dict) -> NoteMetrics:
    """Compare two annotations by line overlap, not by note_id identity."""
    p_notes = _line_sets(predicted)
    g_notes = _line_sets(gold)
    p_sets = {key: set(value) for key, value in p_notes.items()}
    g_sets = {key: set(value) for key, value in g_notes.items()}

    # A line is a correct boundary if it is the first line of a gold note and
    # also the first line of some predicted note (order in line_ids is meaningful).
    def starts(notes: dict[str, list[str]]) -> set[str]:
        return {values[0] for values in notes.values() if values}

    p_start, g_start = starts(p_notes), starts(g_notes)
    boundary_tp = len(p_start & g_start)
    boundary_precision = boundary_tp / len(p_start) if p_start else 0.0
    boundary_recall = boundary_tp / len(g_start) if g_start else 0.0

    # Grouping: exact line-set matches.
    exact = sum(1 for lines in g_sets.values() if lines in p_sets.values())
    grouping_accuracy = exact / len(g_notes) if g_notes else 0.0

    p_marker, g_marker = _markers(predicted), _markers(gold)
    marker_ok = sum(1 for note_id, marker in g_marker.items()
                    if p_marker.get(note_id) == marker)
    marker_accuracy = marker_ok / len(g_marker) if g_marker else 0.0

    p_refs, g_refs = _body_sets(predicted), _body_sets(gold)
    link_tp = sum(1 for note_id, refs in g_refs.items()
                  if refs and refs & p_refs.get(note_id, set()))
    link_precision = link_tp / max(1, sum(1 for refs in p_refs.values() if refs))
    link_recall = link_tp / max(1, sum(1 for refs in g_refs.values() if refs))

    # A false merge: one predicted note covers lines from >1 gold note.
    false_merges = 0
    for p_lines_set in p_sets.values():
        covered = [gid for gid, gset in g_sets.items() if p_lines_set & gset]
        if len(covered) > 1:
            false_merges += 1
    false_merge_rate = false_merges / max(1, len(g_notes))

    # A false split: one gold note is covered by >1 predicted note.
    false_splits = 0
    for g_lines_set in g_sets.values():
        covered = [pid for pid, pset in p_sets.items() if g_lines_set & pset]
        if len(covered) > 1:
            false_splits += 1
    false_split_rate = false_splits / max(1, len(g_notes))

    cross_total = sum(1 for note in gold.get("notes", [])
                      if note.get("cross_page"))
    cross_ok = sum(1 for note in gold.get("notes", [])
                   if note.get("cross_page")
                   and note.get("match_status") == "matched")
    cross_page_accuracy = cross_ok / cross_total if cross_total else 1.0

    chapter_total = sum(1 for note in gold.get("notes", [])
                        if note.get("chapter_id"))
    chapter_ok = sum(1 for note in gold.get("notes", [])
                     if note.get("chapter_id") and note.get("match_status") == "matched")
    chapter_scope_accuracy = chapter_ok / chapter_total if chapter_total else 1.0

    return NoteMetrics(
        boundary_precision=round(boundary_precision, 4),
        boundary_recall=round(boundary_recall, 4),
        grouping_accuracy=round(grouping_accuracy, 4),
        marker_accuracy=round(marker_accuracy, 4),
        link_precision=round(link_precision, 4),
        link_recall=round(link_recall, 4),
        false_merge_rate=round(false_merge_rate, 4),
        false_split_rate=round(false_split_rate, 4),
        cross_page_accuracy=round(cross_page_accuracy, 4),
        chapter_scope_accuracy=round(chapter_scope_accuracy, 4),
        predicted_notes=len(p_notes), gold_notes=len(g_notes),
    )
