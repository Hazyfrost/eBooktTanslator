"""MOBI / AZW3 input adapter (stage 3C) -- a thin Calibre intermediary.

We deliberately do not write MOBI / KF8 containers ourselves. An input book is
converted to EPUB by the locally installed Calibre, then parsed by the existing
EPUB adapter so every downstream feature (note links, outline, glossary, notes)
behaves identically. Export produces an EPUB primary file plus a Calibre-derived
MOBI/AZW3 copy of the same name; structural degradation is reported honestly.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .. import calibre, config, epub_io
from ..manuscript import Manuscript

EXTENSIONS = (".mobi", ".azw3")
INTERMEDIATE_DIR = config.DATA_DIR / "intermediate"


def fmt_for(path: str | Path) -> str:
    suffix = Path(path).suffix.lower()
    return "mobi" if suffix == ".mobi" else "azw3"


def parse(path: str | Path) -> tuple[Manuscript, dict[str, Any]]:
    source = Path(path)
    fmt = fmt_for(source)
    if calibre.looks_drm(source):
        raise ValueError("该文件带有 DRM 标记。本项目不支持、也不会尝试绕过 DRM；请提供无 DRM 的电子书。")
    state = calibre.require()
    INTERMEDIATE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{source.resolve()}|{source.stat().st_size}".encode()).hexdigest()[:16]
    mid = INTERMEDIATE_DIR / f"{fmt}-{key}.epub"
    if not mid.is_file():
        converted = calibre.convert(source, "epub", mid)
    else:
        converted = {"ok": True, "path": str(mid), "cached": True,
                     "source": state["source"], "warning": ""}
    ms, report = epub_io.parse_epub(mid)
    ms.layout["origin_format"] = fmt
    ms.layout["original_container"] = str(source.resolve())
    ms.layout["intermediate"] = str(mid)
    report.update({
        "format": fmt, "source_format": fmt,
        "intermediate_path": str(mid),
        "calibre": {k: v for k, v in converted.items()
                    if k in ("ok", "path", "cached", "source", "warning", "size")},
        "output_policy": (
            f"{fmt.upper()} 由 Calibre 转为 EPUB 后解析；主导出为 EPUB，"
            f"导出时若本机有 Calibre 会再派生一份 {fmt.upper()}。目录、注释返回链接与"
            "独立译者注在旧容器中可能降级。"
        ),
    })
    return ms, report
