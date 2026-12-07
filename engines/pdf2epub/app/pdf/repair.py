"""PDF 结构修复（阶段 M1）。

原则：原始文件只读。修复只产生新文件；修复失败必须返回可读的原因，
不能把异常直接抛给 GUI。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf as fitz

try:  # pikepdf is a phase-2 dependency; doctor warns when it is missing
    import pikepdf
except ImportError:  # pragma: no cover - exercised only on incomplete installs
    pikepdf = None  # type: ignore[assignment]


@dataclass
class RepairReport:
    source: Path
    output: Path | None
    method: str                 # none | pikepdf | pymupdf | unavailable | failed
    repaired: bool
    pages: int = 0
    failed_pages: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "source": str(self.source),
            "output": str(self.output) if self.output else None,
            "method": self.method, "repaired": self.repaired,
            "pages": self.pages, "failed_pages": self.failed_pages,
            "warnings": self.warnings, "error": self.error,
        }


def _opens(path: Path) -> tuple[bool, int, str]:
    try:
        doc = fitz.open(path)
    except Exception as exc:  # noqa: BLE001
        return False, 0, f"{type(exc).__name__}: {exc}"
    try:
        return True, len(doc), ""
    finally:
        doc.close()


def ensure_readable_pdf(source: str | Path, workdir: str | Path) -> RepairReport:
    """Return a report pointing to either the original or a repaired copy."""
    src = Path(source).expanduser().resolve()
    out_dir = Path(workdir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ok, pages, error = _opens(src)
    if ok and pages > 0:
        return RepairReport(src, src, "none", False, pages=pages)

    report = RepairReport(src, None, "failed", False, error=error)
    target = out_dir / "repaired.pdf"

    if pikepdf is not None:
        try:
            with pikepdf.open(src, attempt_recovery=True) as pdf:
                problems = pdf.check()
                if problems:
                    report.warnings.extend(str(p) for p in problems[:10])
                pdf.save(target, linearize=False)
            ok, pages, error = _opens(target)
            if ok and pages > 0:
                report.output, report.method = target, "pikepdf"
                report.repaired, report.pages = True, pages
                report.error = ""
                return report
            report.warnings.append(f"pikepdf 修复后仍无法打开: {error}")
        except Exception as exc:  # noqa: BLE001
            report.warnings.append(f"pikepdf 修复失败: {type(exc).__name__}: {exc}")

    # Last resort: let MuPDF rewrite the document (drops broken xref entries).
    try:
        with fitz.open(src) as doc:
            doc.save(target, garbage=3, deflate=True)
        ok, pages, error = _opens(target)
        if ok and pages > 0:
            report.output, report.method = target, "pymupdf"
            report.repaired, report.pages = True, pages
            report.error = ""
            return report
        report.warnings.append(f"MuPDF 重写后仍无法打开: {error}")
    except Exception as exc:  # noqa: BLE001
        report.warnings.append(f"MuPDF 重写失败: {type(exc).__name__}: {exc}")

    report.error = report.error or "所有修复方式均失败"
    return report


def copy_original(source: Path, workdir: Path) -> Path:
    """Keep an immutable copy of the imported PDF inside the project."""
    workdir.mkdir(parents=True, exist_ok=True)
    target = workdir / "original.pdf"
    if not target.exists():
        shutil.copy2(source, target)
    return target
