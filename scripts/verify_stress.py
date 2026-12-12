"""Stage-2 quantitative acceptance: Python 3.11 syntax, large-book stress, metrics.

All translation uses the deterministic offline adapter, so this suite never
spends money. It checks that parsing, translation, export, verification and
re-reading stay linear enough on a book with hundreds of units in *each* of the
five supported containers, and that the stage-2 quantitative guarantees hold.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_stress.py
      ET_STRESS_UNITS=400 ...   (optional, larger book)
"""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-stress-"))))
N = max(50, int(os.getenv("ET_STRESS_UNITS", "250")))

from app import formats, glossary, termbook  # noqa: E402
from app.formats import common as fmt_common  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from scripts.make_sample_epub import CONTAINER  # noqa: E402

FAILURES: list[str] = []
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MINI_OPF = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">urn:uuid:et-stress</dc:identifier>
    <dc:title>Large Book</dc:title><dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="c1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
    <item id="css" href="style.css" media-type="text/css"/>
  </manifest>
  <spine><itemref idref="nav"/><itemref idref="c1"/></spine>
</package>"""


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def prose(i: int) -> str:
    return (f"Paragraph {i}: the value-form is a social relation, not a thing. "
            f"Use-value and exchange must be distinguished (see the classical discussion). "
            f"Marx treats commodities and capital consistently across this chapter.")


# ---------- 1. Python 3.11 syntax compatibility ---------------------------
def compat_checks() -> None:
    print("\n---------- Python 3.11 兼容性 ----------")
    files = sorted((ROOT / "app").rglob("*.py")) + sorted((ROOT / "scripts").rglob("*.py"))
    files += [ROOT / "run.py"]
    bad: list[str] = []
    for f in files:
        if "__pycache__" in f.parts:
            continue
        try:
            ast.parse(f.read_text(encoding="utf-8"), filename=str(f),
                      feature_version=(3, 11))
        except SyntaxError as exc:
            bad.append(f"{f.name}: {exc.msg}")
    check(not bad, f"全部 {len(files)} 个 Python 源文件符合 3.11 语法（不含 3.12+ 专有语法）")
    if bad:
        print("  " + "; ".join(bad[:6]))
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    check(">=3.11" in pyproject or "3.11" in pyproject,
          "项目元数据声明 Python 3.11 基线")


# ---------- 2. large book builders ----------------------------------------
def build_big(folder: Path, n: int) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    body = "\n\n".join(prose(i) for i in range(n))

    p = folder / "big.md"
    p.write_text("# Large Book: Method\n\n" + body + "\n", encoding="utf-8")
    out["md"] = p

    p = folder / "big.txt"
    p.write_bytes(b"\xef\xbb\xbf" + ("Chapter One\r\n\r\n" + body.replace("\n", "\r\n")
                                    + "\r\n").encode("utf-8"))
    out["txt"] = p

    p = folder / "big.html"
    html = ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<title>Large Book</title><style>p{color:red}</style></head><body>\n"
            "<h1>Large Book: Method</h1>\n"
            + "".join(f"<p>{prose(i)}</p>\n" for i in range(n))
            + "</body></html>\n")
    p.write_text(html, encoding="utf-8")
    out["html"] = p

    p = folder / "big.docx"
    paras = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{prose(i)}</w:t></w:r></w:p>'
        for i in range(n))
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           f'<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>'
           '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
           '<w:r><w:t>Large Book</w:t></w:r></w:p>'
           + paras + "</w:body></w:document>")
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/word/document.xml" '
          'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
          "</Types>")
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/>'
            "</Relationships>")
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (("[Content_Types].xml", ct), ("_rels/.rels", rels),
                           ("word/document.xml", doc)):
            z.writestr(name, data.encode("utf-8"))
    out["docx"] = p

    p = folder / "big.epub"
    paras_x = "".join(f"<p>{prose(i)}</p>\n" for i in range(n))
    xhtml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en">'
             '<head><title>Chapter One</title><link rel="stylesheet" href="style.css"/></head>'
             '<body><section id="ch1"><h1>Chapter One: Method</h1>\n'
             + paras_x + "</section></body></html>")
    nav = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<html xmlns="http://www.w3.org/1999/xhtml" '
           'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Contents</title></head>'
           '<body><nav epub:type="toc" id="toc"><h1>Contents</h1></nav></body></html>')
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), b"application/epub+zip",
                   compress_type=zipfile.ZIP_STORED)
        for name, data in (("META-INF/container.xml", CONTAINER),
                           ("OEBPS/content.opf", MINI_OPF),
                           ("OEBPS/nav.xhtml", nav),
                           ("OEBPS/chapter1.xhtml", xhtml),
                           ("OEBPS/style.css", "body{font-family:serif}")):
            z.writestr(name, data.encode("utf-8"))
    out["epub"] = p
    return out


# ---------- 3. per-format stress ------------------------------------------
def stress_format(fmt: str, source: Path) -> dict[str, Any]:
    print(f"\n---------- {fmt.upper()} × {N} 段 ----------")
    t0 = time.monotonic()
    ms, info = import_book(source)
    t_import = time.monotonic() - t0
    units = len(ms.all_units())
    label = formats.info(fmt)["label"]
    check(info.get("format") == fmt and units >= N * 0.8,
          f"{label}：解析出 {units} 个单元（目标不少于 {int(N * 0.8)}）")

    pipe = Pipeline(ms.book_id)
    t1 = time.monotonic()
    task = pipe.run_full()
    t_translate = time.monotonic() - t1
    check(task.get("state") == "done" and not task.get("failures"),
          f"{label}：整本 {units} 单元翻译完成（{t_translate:.1f}s）")
    check(all(u.translation is not None for u in pipe.ms.all_units()),
          f"{label}：没有静默漏译的单元")

    t2 = time.monotonic()
    rep = pipe.export("压力测试" + source.suffix)
    t_export = time.monotonic() - t2
    v = rep["verify"]
    check(bool(rep["ok"]) and not rep["missing_units"]
          and not rep["marker_failures"], f"{label}：大书导出 QA 全绿")
    if fmt == "epub":
        # epub_io reports links/package integrity rather than the text-level
        # skeleton keys used by the four non-EPUB adapters.
        check(v.get("mimetype_ok") is True and not v.get("broken_links")
              and not v.get("broken_backlinks")
              and v.get("translated_markers", 0) >= N,
              f"{label}：大书 EPUB 包结构与链接完整（导出 {t_export:.1f}s）")
    else:
        check(v.get("structure_preserved") is True
              and v.get("unit_count_matches") is True,
              f"{label}：大书结构与单元数保持一致（导出 {t_export:.1f}s）")

    # The @opf metadata unit lives in the OPF, never in an XHTML document.
    expected = (len([u for u in ms.all_units() if u.doc_id != "@opf"])
                if fmt == "epub" else units)
    t3 = time.monotonic()
    data = formats.read_exported_units(Path(rep["export_path"]))
    t_read = time.monotonic() - t3
    check(len(data["units"]) == expected,
          f"{label}：重新读取能对应全部 {expected} 个正文单元（{t_read:.1f}s）")
    sync = pipe.sync_external(Path(rep["export_path"]))
    check(sync["external_edit_count"] == 0,
          f"{label}：大书未改动时不误判为外部编辑")

    cov = glossary.term_coverage(pipe.ms, pipe.items)
    check(0.0 <= cov.get("ratio", -1) <= 1.0
          and cov.get("checked_units", 0) >= 0,
          f"{label}：全书术语译法覆盖率可量化（{cov.get('ratio')}）")
    check(len(termbook.load(ms.book_id).get("items", [])) <= termbook.MAX_TERMS,
          f"{label}：术语表不超过 {termbook.MAX_TERMS} 条")
    return {"fmt": fmt, "units": units, "import_sec": round(t_import, 2),
            "translate_sec": round(t_translate, 2),
            "export_sec": round(t_export, 2), "read_sec": round(t_read, 2),
            "ratio": cov.get("ratio"), "ok": bool(rep["ok"])}


def main() -> int:
    compat_checks()
    print(f"\n---------- 量化验收（每格式 {N} 段，离线模拟） ----------")
    check(termbook.MAX_TERMS == 100 and termbook.SAMPLE_LIMIT > 0,
          "术语表上限固定为 100 条，全书抽样上限已参数化")
    folder = Path(tempfile.mkdtemp(prefix="et-big-src-"))
    files = build_big(folder, N)
    timings = [stress_format(fmt, path) for fmt, path in files.items()]
    total = sum(x["translate_sec"] + x["export_sec"] for x in timings)
    check(all(x["ok"] for x in timings) and total < 600,
          f"五种格式合计 {sum(x['units'] for x in timings)} 单元在 {total:.1f}s 内完成翻译与导出")
    result = {"ok": not FAILURES, "failures": FAILURES,
              "units_per_format": N, "formats": timings}
    print("result: " + json.dumps(result, ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
