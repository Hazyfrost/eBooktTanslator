"""EPUB 阶段编排：构建 + 自检 + EPUBCheck + 报告。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..config import Config
from .builder import build_epub
from .validator import run_epubcheck, validate_epub


def _java(cfg: Config) -> str:
    if cfg.epub.java:
        candidate = cfg.resolve(cfg.epub.java)
        if candidate.is_file():
            return str(candidate)
    java_name = "java.exe" if os.name == "nt" else "java"
    for candidate in (cfg.resolve(Path("tools/jre"))).glob(f"*/bin/{java_name}"):
        return str(candidate)
    return "java"


def build_project_epub(project_dir: str | Path, cfg: Config,
                       output: str | Path | None = None) -> dict:
    project = Path(project_dir).expanduser().resolve()
    built = build_epub(
        project, output,
        preserve_pdf_layout=bool(getattr(cfg.epub, "preserve_pdf_layout", False)),
    )
    validation = validate_epub(built["path"])
    epubcheck = None
    if cfg.epub.run_epubcheck:
        jar = cfg.resolve(cfg.epub.epubcheck)
        epubcheck = run_epubcheck(jar, built["path"], java=_java(cfg))
    assets = {}
    manifest = project / "assets_manifest.json"
    if manifest.is_file():
        try:
            assets = json.loads(manifest.read_text(encoding="utf-8")).get("counts", {})
        except (json.JSONDecodeError, OSError):
            assets = {}
    report = {**built, "assets": assets, "validation": validation, "epubcheck": epubcheck}
    report_path = project / "epub_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    report["report_path"] = str(report_path)
    return report
