"""Stable, project-local human decisions for footnote matching.

Algorithm confidence is never rewritten by a human decision. A decision is
fingerprinted against the note text/page and the target paragraph id, so a
re-run with changed OCR data marks it stale instead of silently applying it.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

RULE_VERSION = "notes-final-2026-11-29"
DECISION_VERSION = 1


def note_fingerprint(note: dict) -> str:
    value = f"{note.get('page', 0)}|{note.get('marker', '')}|{note.get('text', '')}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def decision_fingerprint(decision: dict, note: dict) -> str:
    candidate = decision.get("original_candidate") or {}
    marker = candidate.get("marker", note.get("marker", ""))
    text = candidate.get("text", note.get("text", ""))
    value = f"{note.get('page', 0)}|{marker}|{text}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def apply_note_decisions(project_dir: str | Path) -> dict:
    """Apply only decisions whose note fingerprint and target still exist."""
    project = Path(project_dir).expanduser().resolve()
    path = project / "note_decisions.json"
    if not path.is_file():
        return {"applied": 0, "invalid": 0, "conflict": 0, "path": ""}
    data = _load(path, {"decisions": []})
    structure_path = project / "structure.json"
    structure = _load(structure_path, None)
    if not structure:
        raise FileNotFoundError(f"缺少 structure.json: {structure_path}")
    notes = {note.get("id"): note for note in structure.get("notes", [])}
    paragraphs = {item.get("id") for item in structure.get("paragraphs", [])}
    project_name = project.name

    grouped: dict[str, list[dict]] = {}
    for decision in data.get("decisions", []):
        grouped.setdefault(str(decision.get("note_id", "")), []).append(decision)
    applied = invalid = conflict = 0
    report = []
    for note_id, decisions in grouped.items():
        decisions.sort(key=lambda item: str(item.get("confirmed_at", "")))
        decision = decisions[-1]
        note = notes.get(note_id)
        status = "applied"
        reason = ""
        if len(decisions) > 1:
            conflict += 1
            status = "conflict"
            reason = "同一脚注存在多条决策，使用最新一条并报告冲突"
        if note is None:
            invalid += 1
            status = "invalid"
            reason = "note_id 不存在"
        elif decision.get("project") not in ("", project_name):
            invalid += 1
            status = "invalid"
            reason = "project 不匹配"
        elif (decision.get("fingerprint") != note_fingerprint(note)
              and decision.get("fingerprint") != decision_fingerprint(decision, note)
              and not (str(note.get("id")) == str(decision.get("note_id"))
                       and (decision.get("original_candidate") or {}).get("text", "").strip()
                       and (decision["original_candidate"]["text"].strip()
                            in str(note.get("original_text", ""))))):
            invalid += 1
            status = "stale"
            reason = "note 文本/页码指纹变化"
        else:
            target = str(decision.get("target_paragraph_id", ""))
            final_status = str(decision.get("final_status", "human_confirmed"))
            if final_status in ("human_confirmed", "human_modified"):
                if target and target not in paragraphs:
                    invalid += 1
                    status = "stale"
                    reason = "target_paragraph_id 不存在"
                else:
                    note["matched"] = True
                    note["paragraph_ids"] = [target] if target else []
                    note["match_status"] = final_status
                    note["decision_id"] = decision.get("decision_id", "")
                    note["review_status"] = "human_confirmed"
                    note["match_confidence"] = float(
                        decision.get("algorithm_confidence", note.get("match_confidence", 0)) or 0)
                    applied += 1
            elif final_status == "human_rejected":
                note["matched"] = False
                note["paragraph_ids"] = []
                note["match_status"] = "human_rejected"
                note["decision_id"] = decision.get("decision_id", "")
                note["review_status"] = "human_rejected"
                note["match_confidence"] = float(
                    decision.get("algorithm_confidence", note.get("match_confidence", 0)) or 0)
                applied += 1
            else:
                invalid += 1
                status = "invalid"
                reason = f"未知 final_status: {final_status}"
        report.append({"note_id": note_id, "decision_id": decision.get("decision_id", ""),
                       "status": status, "reason": reason})
    structure_path.write_text(json.dumps(structure, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    corrected = project / "structure_corrected.json"
    if corrected.is_file():
        target = _load(corrected, None)
        if target:
            by_note = {note.get("id"): note for note in structure.get("notes", [])}
            for note in target.get("notes", []):
                source = by_note.get(note.get("id"))
                if source:
                    for key in ("matched", "paragraph_ids", "match_status",
                                "decision_id", "review_status", "match_confidence"):
                        note[key] = source.get(key)
            corrected.write_text(json.dumps(target, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    summary = {"applied": applied, "invalid": invalid, "conflict": conflict,
               "rule_version": RULE_VERSION, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "entries": report, "path": str(path)}
    (project / "note_decisions_report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
