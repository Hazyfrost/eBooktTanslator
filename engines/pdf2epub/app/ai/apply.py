"""把 AI 的 auto revisions 应用到结构层（不覆盖 OCR 原文）。

生成 `structure_corrected.json`；EPUB 构建优先使用它。
rejected / review 的修改不应用。
"""

from __future__ import annotations

import json
from pathlib import Path


def apply_auto_revisions(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    structure_path = project / "structure.json"
    revisions_path = project / "revisions.json"
    if not structure_path.is_file():
        raise FileNotFoundError(f"缺少 structure.json: {structure_path}")
    structure = json.loads(structure_path.read_text(encoding="utf-8"))
    if not revisions_path.is_file():
        # 一键流水线在未配置/未运行 AI 时也要能继续生成 EPUB。
        target = project / "structure_corrected.json"
        target.write_text(json.dumps(structure, ensure_ascii=False, indent=2),
                          encoding="utf-8")
        return {"applied": 0, "stale": 0, "path": str(target),
                "total_revisions": 0, "skipped": "no_revisions"}
    revisions = json.loads(revisions_path.read_text(encoding="utf-8"))["revisions"]
    applied = 0
    stale = 0
    by_id = {p.get("id"): p for p in structure.get("paragraphs", [])}
    # Any revision whose original no longer matches the current paragraph is stale,
    # even if it was never auto-applied (e.g. review items after structure rebuild).
    for revision in revisions:
        paragraph = by_id.get(revision.get("paragraph_id"))
        original = str(revision.get("original", "")).strip()
        proposed = str(revision.get("proposed", "")).strip()
        if paragraph is None:
            revision["status"] = "stale"
            revision["applied"] = False
            revision["stale_reason"] = "段落不存在"
            stale += 1
            continue
        current = str(paragraph.get("text", "")).strip()
        if original and current not in (original, proposed):
            revision["status"] = "stale"
            revision["applied"] = False
            revision["stale_reason"] = "原文已变化（结构重建后 ID 复用）"
            stale += 1
    for revision in revisions:
        if (revision.get("status") not in ("auto", "accepted")
                or not revision.get("applied")):
            continue
        paragraph = by_id.get(revision.get("paragraph_id"))
        if paragraph is None:
            continue
        original = str(revision.get("original", "")).strip()
        current = str(paragraph.get("text", "")).strip()
        if original and current not in (original, str(revision.get("proposed", "")).strip()):
            revision["status"] = "stale"
            revision["applied"] = False
            revision["stale_reason"] = "原文已变化（结构重建后 ID 复用）"
            stale += 1
            continue
        paragraph["text"] = revision["proposed"]
        paragraph["applied_revision"] = revision.get("paragraph_id")
        paragraph["corrected"] = True
        applied += 1
    revisions_path.write_text(json.dumps({"stats": {"stale": stale}, "revisions": revisions},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    target = project / "structure_corrected.json"
    target.write_text(json.dumps(structure, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    return {"applied": applied, "stale": stale, "path": str(target),
            "total_revisions": len(revisions)}
