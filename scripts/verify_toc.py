"""Offline checks for translated EPUB navigation labels (toc.ncx / nav.xhtml).

The export must reuse confirmed unit translations. It must not send navigation
labels to the model again, and it must leave labels with no confirmed match
untouched instead of guessing.
"""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-toc-"))))
os.environ.setdefault("ET_LLM_MOCK", "1")

from app import epub_io  # noqa: E402
from app.epub_io import local  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


CONTAINER = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"
         version="2.0" unique-identifier="bookid">
  <metadata><dc:title>Book</dc:title><dc:language>en</dc:language>
    <dc:identifier id="bookid">et-toc-fixture</dc:identifier></metadata>
  <manifest>
    <item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="ch1"/></spine>
</package>"""

DOC = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch</title></head><body>
  <h1>Introduction</h1><p>Body text.</p><h2>Chapter 1</h2><p>More text.</p>
</body></html>"""

NCX = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head/><docTitle><text>Book</text></docTitle><navMap>
    <navPoint id="n1" playOrder="1"><navLabel><text>Introduction</text></navLabel><content src="text/ch1.xhtml#intro"/></navPoint>
    <navPoint id="n2" playOrder="2"><navLabel><text>Chapter 1</text></navLabel><content src="text/ch1.xhtml#ch1"/></navPoint>
    <navPoint id="n3" playOrder="3"><navLabel><text>Qwerty Notes</text></navLabel><content src="text/ch1.xhtml#appendix"/></navPoint>
    <navPoint id="n4" playOrder="4"><navLabel><text>Title page</text></navLabel><content src="text/ch1.xhtml#title"/></navPoint>
  </navMap>
</ncx>"""

NAV_XHTML = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Nav</title></head><body><nav epub:type="toc"><ol>
  <li><a href="text/ch1.xhtml#intro">Introduction</a></li>
  <li><a href="text/ch1.xhtml#ch1">Chapter 1</a></li>
</ol></nav></body></html>"""


def make_source(path: Path, nav: bool = False) -> Path:
    entries = {
        "mimetype": b"application/epub+zip",
        "META-INF/container.xml": CONTAINER.encode("utf-8"),
        "content.opf": OPF.encode("utf-8"),
        "text/ch1.xhtml": DOC.encode("utf-8"),
        "toc.ncx": NCX.encode("utf-8"),
    }
    if nav:
        entries["nav.xhtml"] = NAV_XHTML.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", entries.pop("mimetype"), compress_type=zipfile.ZIP_STORED)
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def nav_texts(path: Path, name: str = "toc.ncx") -> list[str]:
    data = epub_io.read_entries(path)[name]
    root, _ = epub_io.parse_xml(data)
    out: list[str] = []
    if name.endswith(".ncx"):
        for nl in root.iter():
            if local(nl) != "navlabel":
                continue
            label = next((c for c in nl if local(c) == "text"), None)
            if label is not None:
                out.append("".join(label.itertext()).strip())
    else:
        for a in root.iter():
            if local(a) == "a" and epub_io.attr(a, "href"):
                out.append("".join(a.itertext()).strip())
    return out


def main() -> int:
    src = make_source(Path(tempfile.mkdtemp(prefix="et-toc-src-")) / "source.epub")
    ms, _ctx = epub_io.parse_epub(src)
    check(len(ms.toc) == 4 and any(x["label"] == "Chapter 1" for x in ms.toc),
          "EPUB2 NCX 目录标签被读入 manuscript.toc")

    translations = {"Introduction": "引言", "Chapter 1": "第1章", "Book": "中文书名"}
    for unit in ms.all_units():
        zh = translations.get(unit.source_plain().strip())
        if zh:
            unit.translation = f"⟦0⟧{zh}"
    out = epub_io.build_epub(ms, src.with_name("translated.epub"),
                             source_epub=src, include_image_appendix=False)[0]
    labels = nav_texts(out)
    check(labels[:2] == ["引言", "第1章"],
          f"NCX 目录标签复用已确认译文，实际={labels}")
    check(labels[2] == "Qwerty Notes",
          "没有确认译文且不是通用标签的目录项保持原状，不猜测也不清空")
    check(labels[3] == "标题页",
          "无对应单元的通用前置页标签按固定词典译出")
    verify = epub_io.verify_epub(out, ms)
    check(verify["toc_labels"] == 3 and verify["toc_labels_total"] == 4,
          f"导出复核统计目录标签：{verify['toc_labels']}/{verify['toc_labels_total']}")
    check(verify["mimetype_ok"] and not verify["broken_links"],
          "目录回填不破坏 EPUB 结构与注释链接")

    nav_src = make_source(Path(tempfile.mkdtemp(prefix="et-toc-nav-")) / "source.epub", nav=True)
    ms2, _ = epub_io.parse_epub(nav_src)
    for unit in ms2.all_units():
        zh = translations.get(unit.source_plain().strip())
        if zh:
            unit.translation = f"⟦0⟧{zh}"
    out2 = epub_io.build_epub(ms2, nav_src.with_name("translated.epub"),
                              source_epub=nav_src, include_image_appendix=False)[0]
    check(nav_texts(out2, "nav.xhtml") == ["引言", "第1章"],
          "EPUB3 nav.xhtml 目录标签同样复用正文译文")

    print(("PASS" if not FAILURES else "FAIL") + f" verify_toc: {len(FAILURES)} failure(s)")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
