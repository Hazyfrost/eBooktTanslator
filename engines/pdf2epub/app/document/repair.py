"""M10.2 对已有 document.json 补跑孤立行归类/重绑。

新的 parse 已经会在融合后自动执行；本模块用于修复历史项目，避免重跑 OCR。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .orphans import repeated_orphan_texts, resolve_orphans
from .structure import _book_from_json


def resolve_project_orphans(project_dir: str | Path, *, apply: bool = False) -> dict:
    project = Path(project_dir).expanduser().resolve()
    path = project / "document.json"
    if not path.is_file():
        raise FileNotFoundError(f"缺少 document.json: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    book = _book_from_json(data)
    before = book.stats()["orphan_lines"]
    repeated = repeated_orphan_texts(book.pages)
    reports = [resolve_orphans(page, repeated).to_dict() for page in book.pages]
    after = book.stats()["orphan_lines"]
    summary = {
        "before_orphan_lines": before,
        "after_orphan_lines": after,
        "rebound": sum(item["rebound"] for item in reports),
        "page_numbers": sum(item["page_numbers"] for item in reports),
        "headers": sum(item["headers"] for item in reports),
        "captions": sum(item["captions"] for item in reports),
        "artifacts": sum(item.get("artifacts", 0) for item in reports),
        "unresolved": sum(item["unresolved"] for item in reports),
        "pages_with_orphans": sum(1 for item in reports if item["total"]),
    }
    if apply:
        backup = project / "document_pre_orphans.json"
        if not backup.is_file():
            shutil.copy2(path, backup)
        output = {**data, **book.to_dict(), "orphan_resolution": reports}
        path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
