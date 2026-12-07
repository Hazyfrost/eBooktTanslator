"""B2 缓存维护：为历史 layout.json 补内容 hash/cache_key，并写入 SQLite。"""

from __future__ import annotations

import json
from pathlib import Path

from ..config import Config
from ..database import record_cache_entries
from .stage import _layout_cache_key, _layout_path, _sha256_file


def backfill_layout_cache(project_dir: str | Path, cfg: Config) -> dict:
    project = Path(project_dir).expanduser().resolve()
    manifest = json.loads((project / "logical_pages.json").read_text(encoding="utf-8"))
    updated = 0
    entries = []
    for item in manifest.get("pages", []):
        image = Path(item.get("image_path", ""))
        layout_path = _layout_path(image)
        if not layout_path.is_file():
            continue
        try:
            data = json.loads(layout_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        image_sha = _sha256_file(image)
        cache_key = _layout_cache_key(image, image_sha, cfg)
        data["source_sha256"] = image_sha
        data["cache_key"] = cache_key
        layout_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        updated += 1
        entries.append({"stage": "parse_page", "key": cache_key,
                        "path": str(layout_path)})
    if entries:
        record_cache_entries(project, entries)
    return {"updated": updated, "cache_entries": len(entries)}
