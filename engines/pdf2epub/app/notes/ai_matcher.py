"""AI candidate evaluation for footnote-to-body links.

The deterministic layer builds the candidate set.  The model only chooses among
those candidates and must return structured JSON.  High-confidence decisions
are never applied unless marker and chapter constraints also pass.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "https://api.deepseek.com/v1/chat/completions"
DEFAULT_MODEL = "deepseek-chat"
ALLOWED_DECISIONS = {"matched", "ambiguous", "unmatched", "conflict",
                     "needs_review"}


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def _api_key() -> str:
    return (os.environ.get("DEEPSEEK_API_KEY")
            or os.environ.get("IP2E_API_KEY") or "").strip()


def _call_ai(prompt: str, *, model: str = DEFAULT_MODEL,
             timeout: int = 60) -> str:
    key = _api_key()
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY/IP2E_API_KEY 未设置")
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system",
             "content": "你是脚注结构审核器。只返回严格 JSON，不要 Markdown。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }).encode("utf-8")
    request = urllib.request.Request(
        os.environ.get("DEEPSEEK_API_URL", DEFAULT_URL), data=body,
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def _extract_json(text: str) -> dict:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def build_candidates(project_dir: str | Path, *, max_notes: int = 30) -> list[dict]:
    project = Path(project_dir).expanduser().resolve()
    structure = _load(project / "structure.json", {})
    audit = _load(project / "notes_audit.json", {})
    by_note = {str(entry.get("note_id")): entry for entry in audit.get("entries", [])}
    claimed_anchors = {
        str(entry.get("anchor_id"))
        for entry in audit.get("entries", [])
        if entry.get("decision") == "matched" and entry.get("anchor_id")
    }
    result = []
    for note in structure.get("notes", []):
        entry = by_note.get(str(note.get("id")))
        if not entry or entry.get("decision") == "matched":
            continue
        raw_cands = entry.get("body_candidates", [])
        unclaimed = [c for c in raw_cands if str(c.get("anchor_id", "")) not in claimed_anchors]
        source_cands = unclaimed if unclaimed else raw_cands
        candidates = []
        for candidate in source_cands[:8]:
            candidates.append({
                "anchor_id": candidate.get("anchor_id", ""),
                "paragraph_id": candidate.get("paragraph_id", ""),
                "marker": candidate.get("marker", ""),
                "chapter_id": candidate.get("chapter_id", ""),
                "strong": bool(candidate.get("strong")),
                "virtual": bool(candidate.get("virtual")),
                "text": candidate.get("text", ""),
            })
        if not candidates:
            continue
        raw_marker = str(entry.get("marker") or note.get("marker") or "")
        is_synthetic = (not raw_marker) or bool(re.fullmatch(r"n\d+", raw_marker))
        result.append({
            "note_id": note.get("id"),
            "marker": ("(OCR漏识别/缺失)" if is_synthetic else raw_marker),
            "marker_missing_in_ocr": is_synthetic,
            "system_id": note.get("note_system_id", ""),
            "page": note.get("page", 0),
            "chapter_id": note.get("chapter_id", ""),
            "text": str(note.get("text", ""))[:500],
            "candidates": candidates,
        })
        if len(result) >= max_notes:
            break
    return result


def _prompt(items: list[dict]) -> str:
    return """对每个脚注，在给定候选正文段落中选择最可能的正文引用。
每个候选的 text 字段展示标记前后局部上下文窗口：【marker】为 OCR 检测到的真实标记，【?marker】为正文上标被 OCR 漏掉时的虚拟句末锚点。
必须遵守：
1. 若脚注 marker 为 "(OCR漏识别/缺失)"（marker_missing_in_ocr=true），表示页底注释开头的符号（如 * 或 ①）被 OCR 漏掉，这【不是】标记冲突！此时若候选中有唯一未被占用的真实符号锚点（如【*】）或语义高度吻合的【?marker】虚拟锚点，应选择该候选（decision="matched" 或 "needs_review"）；但若注释内容明显是全书编者说明/页首说明且正文中无对应引用，则选 decision="unmatched"。
2. 只有在脚注拥有明确真实标记（如 ①）而候选也是另一个不同真实标记（如 ②）时，才算标记冲突；
3. 章节范围冲突时不能选；
4. 同页存在多个相同标记候选且语义无法唯一定位时，选最可能的一个并将 decision 设为 "ambiguous"；
5. 不要编造 paragraph_id 或 anchor_id。
返回 JSON：
{"decisions":[
 {"note_id":"...","body_reference_id":"","anchor_id":"","candidate_note_ids":[],
  "selected_note_id":"","evidence":[],"conflicts":[],
  "alternative_candidates":[],"matching_confidence":0.0,
  "decision":"matched|ambiguous|unmatched|conflict|needs_review",
  "requires_review":true}
]}
输入：
""" + json.dumps(items, ensure_ascii=False)


def evaluate(project_dir: str | Path, *, max_notes: int = 30,
             model: str = DEFAULT_MODEL) -> dict:
    project = Path(project_dir).expanduser().resolve()
    items = build_candidates(project, max_notes=max_notes)
    if not items:
        result = {"decisions": [], "model": model,
                  "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                  "error": "没有可评估候选"}
    else:
        raw = _call_ai(_prompt(items), model=model)
        parsed = _extract_json(raw)
        decisions = []
        for decision in parsed.get("decisions", []):
            note_id = str(decision.get("note_id", ""))
            if note_id not in {str(item["note_id"]) for item in items}:
                continue
            value = str(decision.get("decision", "needs_review"))
            if value not in ALLOWED_DECISIONS:
                value = "needs_review"
            decisions.append({
                "note_id": note_id,
                "body_reference_id": str(decision.get("body_reference_id", "")),
                "anchor_id": str(decision.get("anchor_id", "")),
                "candidate_note_ids": decision.get("candidate_note_ids", []),
                "selected_note_id": str(decision.get("selected_note_id", "")),
                "evidence": decision.get("evidence", []),
                "conflicts": decision.get("conflicts", []),
                "alternative_candidates": decision.get("alternative_candidates", []),
                "matching_confidence": float(decision.get("matching_confidence", 0) or 0),
                "decision": value,
                "requires_review": bool(decision.get("requires_review", True)),
            })
        result = {"decisions": decisions, "model": model,
                  "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (project / "note_ai_decisions.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def apply_high_confidence(project_dir: str | Path, *,
                          min_confidence: float = 0.95) -> dict:
    """Apply only decisions that also satisfy marker/chapter constraints."""
    project = Path(project_dir).expanduser().resolve()
    structure = _load(project / "structure.json", {})
    ai = _load(project / "note_ai_decisions.json", {})
    by_id = {str(note.get("id")): note for note in structure.get("notes", [])}
    paragraphs = {str(p.get("id")): p for p in structure.get("paragraphs", [])}
    target_owner: dict[tuple[int, str, str, str], list[str]] = {}
    for note in structure.get("notes", []):
        if not note.get("matched"):
            continue
        marker = str(note.get("marker") or "")
        if not marker or re.fullmatch(r"n\d+", marker):
            continue
        note_page = int(note.get("page", 0) or 0)
        anchor_id = str(note.get("anchor_id") or "")
        for pid in note.get("paragraph_ids", []) or []:
            target_owner.setdefault((note_page, str(pid), marker, anchor_id), []).append(
                str(note.get("id")))
    applied = []
    blocked = []
    claimed: dict[tuple[int, str, str, str], str] = {}
    for decision in ai.get("decisions", []):
        note_id = str(decision.get("note_id"))
        note = by_id.get(note_id)
        paragraph = paragraphs.get(str(decision.get("body_reference_id")))
        if (decision.get("decision") != "matched" or not note or not paragraph
                or float(decision.get("matching_confidence", 0) or 0) < min_confidence
                or decision.get("requires_review")):
            blocked.append(note_id)
            continue
        if decision.get("conflicts"):
            blocked.append(note_id)
            continue
        if (note.get("human_confirmed") or note.get("human_modified")
                or note.get("review_status") in {
                    "human_confirmed", "human_modified", "human_no_body_reference"}):
            blocked.append(note_id)
            continue
        marker = str(note.get("marker") or "")
        note_page = int(note.get("page", 0) or 0)
        anchor_id = str(decision.get("anchor_id") or note.get("anchor_id") or "")
        key = (note_page, str(paragraph.get("id")), marker, anchor_id) if (
            marker and not re.fullmatch(r"n\d+", marker)) else None
        if key is not None and (target_owner.get(key) or key in claimed):
            blocked.append(note_id)
            continue
        if note.get("marker") and paragraph.get("text") and note["marker"] not in paragraph["text"]:
            # A generated marker may be absent from OCR text; do not override
            # an explicit marker conflict.
            if not str(note.get("marker", "")).startswith("n"):
                blocked.append(note_id)
                continue
        note["matched"] = True
        note["paragraph_ids"] = [paragraph["id"]]
        note["body_reference"] = [paragraph["id"]]
        if anchor_id:
            note["anchor_id"] = anchor_id
        note["matching_confidence"] = float(decision["matching_confidence"])
        note["review_status"] = "matched_confirmed"
        note["match_method"] = "ai"
        if key is not None:
            claimed[key] = note_id
        applied.append(note["id"])
    (project / "structure.json").write_text(
        json.dumps(structure, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"applied": applied, "blocked": blocked,
            "applied_count": len(applied)}
