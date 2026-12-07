"""稳定 ID 迁移：把旧 structure 的顺序 ID 映射到新的 provenance ID。

匹配顺序：
1. (source_pdf_page, 规范化文本) 精确且唯一；
2. 旧段文本是新段文本前缀且唯一（跨页合并）；
3. 无法唯一匹配 → 不迁移，保留旧记录并标记 stale（由 apply 保护）。

不修改正文，只写 ID 迁移表和 revisions/review_queue 的引用。
"""

from __future__ import annotations

import json
import time
from pathlib import Path


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def _norm(text: str) -> str:
    return "".join((text or "").split())


def migrate_ids(project_dir: str | Path, old_structure_path: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    old = _load(Path(old_structure_path), {})
    new = _load(project / "structure.json", {})
    old_paragraphs = old.get("paragraphs", [])
    new_paragraphs = new.get("paragraphs", [])
    new_by_exact: dict[tuple[int, str], list[dict]] = {}
    for paragraph in new_paragraphs:
        key = (int(paragraph.get("source_pdf_page", 0) or 0),
               _norm(paragraph.get("text", "")))
        new_by_exact.setdefault(key, []).append(paragraph)
    mapping: dict[str, dict] = {}
    ambiguous = 0
    for paragraph in old_paragraphs:
        old_id = paragraph.get("id", "")
        text = _norm(paragraph.get("text", ""))
        page = int(paragraph.get("source_pdf_page", 0) or 0)
        candidates = new_by_exact.get((page, text), [])
        if len(candidates) == 1:
            mapping[old_id] = {"new_id": candidates[0].get("id"),
                               "method": "exact_text_page"}
            continue
        if len(candidates) > 1:
            ambiguous += 1
            continue
        prefix = [item for item in new_paragraphs
                  if int(item.get("source_pdf_page", 0) or 0) == page
                  and _norm(item.get("text", "")).startswith(text) and text]
        if len(prefix) == 1:
            mapping[old_id] = {"new_id": prefix[0].get("id"),
                               "method": "merged_prefix"}
        else:
            ambiguous += 1

    revisions_path = project / "revisions.json"
    revisions = _load(revisions_path, {"revisions": []})
    updated_revisions = 0
    for revision in revisions.get("revisions", []):
        old_id = revision.get("paragraph_id", "")
        target = mapping.get(old_id)
        if target:
            revision["legacy_paragraph_id"] = old_id
            revision["paragraph_id"] = target["new_id"]
            revision["id_migration"] = target["method"]
            updated_revisions += 1
    if updated_revisions:
        revisions_path.write_text(json.dumps(revisions, ensure_ascii=False, indent=2),
                                  encoding="utf-8")

    queue_path = project / "review_queue.json"
    queue = _load(queue_path, [])
    updated_queue = 0
    current_ids = {item.get("id") for item in new_paragraphs}
    for item in queue:
        if item.get("id") in current_ids:
            item.pop("id_migration_status", None)
            item.pop("needs_regeneration", None)
            continue
        target = mapping.get(item.get("id", ""))
        if target:
            item["legacy_id"] = item.get("id")
            item["id"] = target["new_id"]
            item["id_migration"] = target["method"]
            updated_queue += 1
        else:
            item["id_migration_status"] = "unmapped"
            item["needs_regeneration"] = True
    queue_path.write_text(json.dumps(queue, ensure_ascii=False, indent=2),
                          encoding="utf-8")

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "old_paragraphs": len(old_paragraphs),
        "new_paragraphs": len(new_paragraphs),
        "mapped": len(mapping),
        "ambiguous": ambiguous,
        "revisions_updated": updated_revisions,
        "queue_updated": updated_queue,
        "mapping": mapping,
    }
    (project / "id_migrations.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return {key: report[key] for key in (
        "old_paragraphs", "new_paragraphs", "mapped", "ambiguous",
        "revisions_updated", "queue_updated")}
