"""Factual doubts and human-approved translator notes.

A doubt never changes the translation: the source is rendered as written.
Only a doubt explicitly set to ``annotated`` produces a visible translator
note in the exported book. In every supported container it is a separate,
clearly marked element (EPUB ``<aside>``, HTML ``<span>``, a dedicated DOCX
paragraph, a plain-text block), so slots, noteref anchors and back-links stay
untouched.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from . import store
from .manuscript import Manuscript

KINDS = {"internal_conflict", "number_mismatch", "citation_mismatch", "typo", "external_claim"}
STRENGTHS = {"book_internal", "needs_review"}
STATUSES = {"pending", "ignored", "recorded", "annotated"}
YEAR_RE = re.compile(r"\b(1[5-9]\d{2}|20\d{2})\b")

NOTE_PREFIX = "〔译者注："
NOTE_SUFFIX = "〕"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load(book_id: str) -> dict[str, Any]:
    return store.load_facts(book_id)


def save(book_id: str, data: dict[str, Any]) -> None:
    store.save_facts(book_id, data)


def sanitize(ms: Manuscript, unit_id: str, raw: Any,
             outline_version: int = 0) -> dict[str, Any] | None:
    """Drop anything without a traceable in-book basis. Never adjudicate facts."""
    if not isinstance(raw, dict) or not ms.unit(unit_id):
        return None
    kind = str(raw.get("kind", "")).strip()
    if kind not in KINDS:
        return None
    # Evidence is mandatory: the model must point at real in-book units.
    basis_ids = [str(x) for x in (raw.get("basis_unit_ids") or [])
                 if isinstance(x, str) and ms.unit(str(x))]
    if not basis_ids:
        return None
    strength = str(raw.get("strength", "needs_review"))
    if strength not in STRENGTHS:
        strength = "needs_review"
    if kind == "external_claim":
        strength = "needs_review"
    suggested = str(raw.get("suggested_note", ""))[:300]
    needs_review = strength == "needs_review" or kind == "external_claim"
    if needs_review:
        suggested = ""
    unit = ms.unit(unit_id)
    return {
        "id": f"f-{unit_id}-{len(basis_ids)}-{abs(hash(suggested + kind)) % 100000}",
        "unit_id": unit_id,
        "source_excerpt": str(raw.get("source_excerpt", ""))[:240] or unit.source_plain()[:240],
        "translation_excerpt": unit.translation_plain()[:240] if unit.translation else "",
        "kind": kind,
        "basis": str(raw.get("basis", ""))[:300],
        "basis_unit_ids": basis_ids[:6],
        "strength": strength,
        "needs_review": needs_review,
        "suggested_note": suggested,
        "status": "pending",
        "note_text": "",
        "created_at": now(),
        "outline_version": outline_version,
        "origin": str(raw.get("origin", "model")),
    }


def add_many(book_id: str, ms: Manuscript, issues: Any,
             outline_version: int = 0) -> dict[str, Any]:
    data = load(book_id)
    items: list[dict[str, Any]] = data.get("items", [])
    seen = {(x.get("unit_id"), x.get("kind"), x.get("source_excerpt", "")[:60]) for x in items}
    added = 0
    if isinstance(issues, list):
        for raw in issues[:8]:
            uid = raw.get("unit_id", "") if isinstance(raw, dict) else ""
            item = sanitize(ms, str(uid), raw, outline_version)
            if not item:
                continue
            key = (item["unit_id"], item["kind"], item["source_excerpt"][:60])
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
            added += 1
    data["items"] = items[-500:]
    data["updated_at"] = now()
    save(book_id, data)
    return {"added": added, "total": len(items)}


def programmatic(ms: Manuscript, book_id: str, outline_version: int = 0) -> dict[str, Any]:
    """Conservative, deterministic checks; every item points at real units."""
    found: list[dict[str, Any]] = []
    for u in ms.all_units():
        if u.doc_id == "@opf" or u.is_blank():
            continue
        src = u.source_plain()
        years = sorted({int(y) for y in YEAR_RE.findall(src)})
        if len(years) >= 2 and years[-1] - years[0] > 80:
            found.append({
                "unit_id": u.unit_id, "kind": "internal_conflict",
                "source_excerpt": src[:200], "basis_unit_ids": [u.unit_id],
                "basis": f"同一段出现相隔 {years[-1] - years[0]} 年的年份：{years[:4]}",
                "strength": "book_internal", "origin": "program",
                "suggested_note": "原文此处年份相隔较大，可能为排印或版本差异，请核对原书。",
            })
        if "[sic]" in src.lower():
            found.append({
                "unit_id": u.unit_id, "kind": "typo",
                "source_excerpt": src[:200], "basis_unit_ids": [u.unit_id],
                "basis": "原文含 [sic] 标记", "strength": "needs_review",
                "origin": "program", "suggested_note": "",
            })
    return add_many(book_id, ms, found, outline_version)


def decide(book_id: str, fact_id: str, status: str, note_text: str = "") -> dict[str, Any]:
    if status not in STATUSES:
        raise ValueError(f"不支持的状态：{status}")
    data = load(book_id)
    target = next((x for x in data.get("items", []) if x.get("id") == fact_id), None)
    if target is None:
        raise ValueError("找不到该事实疑点")
    if status == "annotated":
        text = (note_text or target.get("suggested_note") or "").strip()
        if not text:
            raise ValueError("加译者注需要填写注文，或先填写建议注文")
        target["note_text"] = text[:300]
    else:
        target["note_text"] = ""
    target["status"] = status
    target["decided_at"] = now()
    save(book_id, data)
    return {"ok": True, "fact_id": fact_id, "status": status, "stats": stats(data)}


def annotated_notes(book_id: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for x in load(book_id).get("items", []):
        if x.get("status") == "annotated" and x.get("note_text"):
            out[x["unit_id"]] = f"{NOTE_PREFIX}{x['note_text']}{NOTE_SUFFIX}"
    return out


def stats(data: dict[str, Any] | None = None) -> dict[str, Any]:
    items = (data or {}).get("items", [])
    return {
        "total": len(items),
        "pending": sum(1 for x in items if x.get("status") == "pending"),
        "ignored": sum(1 for x in items if x.get("status") == "ignored"),
        "recorded": sum(1 for x in items if x.get("status") == "recorded"),
        "annotated": sum(1 for x in items if x.get("status") == "annotated"),
        "needs_review": sum(1 for x in items if x.get("needs_review")),
        "untraceable": sum(1 for x in items if not x.get("basis_unit_ids")),
    }


def public(book_id: str) -> dict[str, Any]:
    data = load(book_id)
    return {"items": data.get("items", []), "stats": stats(data),
            "updated_at": data.get("updated_at", "")}
