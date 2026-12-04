"""Reproducible speed benchmark for the translation pipeline (offline).

Track A of the speed plan: measure the stages separately instead of guessing
from one real run. Everything uses the deterministic mock adapter, so this
never spends money and can run anywhere:

    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/benchmark_speed.py
    ... benchmark_speed.py --chapters 12 --paras 20 --json out.json

Recorded metrics: import / outline preparation / termbook / full translation /
export seconds, model requests, packed-request savings, tokens, and per-stage
request counts. Run it before and after a pipeline change to compare.
"""
from __future__ import annotations

import argparse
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-bench-"))))

from app import epub_io  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402

CONTENT_OPF = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">urn:uuid:et-benchmark</dc:identifier>
    <dc:title>Benchmark Book</dc:title>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
{items}
  </manifest>
  <spine>
    <itemref idref="nav"/>
{spine}
  </spine>
</package>"""

NAV = """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Contents</title></head><body>
<nav epub:type="toc"><ol>{links}</ol></nav>
</body></html>"""

CHAPTER = """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Chapter {num}</title><link rel="stylesheet" href="style.css"/></head>
<body>
<h1>Chapter {num}: The Argument</h1>
{body}
</body></html>"""


def build_book(path: Path, chapters: int, paras: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    items, spine, links, files = [], [], [], {}
    for n in range(1, chapters + 1):
        body = "\n".join(
            f"<p>Paragraph {n}.{i}: the value-form is a social relation, not a thing. "
            f"Use-value and exchange must be distinguished, and capital reproduces "
            f"this relation across the whole chapter.</p>" for i in range(1, paras + 1))
        files[f"chapter{n}.xhtml"] = CHAPTER.format(num=n, body=body)
        items.append(f'    <item id="c{n}" href="chapter{n}.xhtml" '
                     f'media-type="application/xhtml+xml"/>')
        spine.append(f'    <itemref idref="c{n}"/>')
        links.append(f'<li><a href="chapter{n}.xhtml">Chapter {n}</a></li>')
    files["nav.xhtml"] = NAV.format(links="".join(links))
    files["content.opf"] = CONTENT_OPF.format(items="\n".join(items), spine="\n".join(spine))
    files["style.css"] = "p{margin:0 0 1em}"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                   'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="OEBPS/content.opf" '
                   'media-type="application/oebps-package+xml"/></rootfiles></container>')
        for name, text in files.items():
            z.writestr(f"OEBPS/{name}", text)
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chapters", type=int, default=8)
    ap.add_argument("--paras", type=int, default=15)
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="et-bench-src-"))
    source = build_book(work / "benchmark.epub", args.chapters, args.paras)
    result: dict[str, Any] = {"chapters": args.chapters, "paras": args.paras}

    t0 = time.monotonic()
    ms, report = import_book(source)
    result["import_sec"] = round(time.monotonic() - t0, 3)
    result["units"] = sum(len(d.units) for d in ms.documents)
    result["documents"] = len(ms.documents)

    pipe = Pipeline(ms.book_id)
    t0 = time.monotonic()
    prep = pipe.prepare()
    result["prepare_sec"] = round(time.monotonic() - t0, 3)
    result["prepare_cached"] = bool(prep.get("cached"))
    t0 = time.monotonic()
    pipe.ensure_termbook()
    result["termbook_sec"] = round(time.monotonic() - t0, 3)

    t0 = time.monotonic()
    task = pipe.run_full()
    result["translate_sec"] = round(time.monotonic() - t0, 3)
    result["translated"] = int(task.get("done", 0) or 0)
    result["failed"] = len(task.get("failures", []) or [])
    usage = pipe.ms.usage
    result["requests"] = int(usage.get("requests", 0) or 0)
    result["tokens_in"] = int(usage.get("tokens_in", 0) or 0)
    result["tokens_out"] = int(usage.get("tokens_out", 0) or 0)
    diag = pipe.speed.diagnostics(result["translate_sec"], result["tokens_in"],
                                  result["tokens_out"], config=pipe.speed_config())
    result["packed_units"] = int(diag.get("packed_units", 0) or 0)
    result["pack_saved_requests"] = int(diag.get("pack_saved_requests", 0) or 0)
    result["breakdown"] = diag.get("breakdown")
    result["requests_per_unit"] = round(result["requests"] / max(1, result["translated"]), 3)
    result["tokens_per_unit"] = round(
        (result["tokens_in"] + result["tokens_out"]) / max(1, result["translated"]), 1)

    t0 = time.monotonic()
    exported = pipe.export("benchmark.epub")
    result["export_sec"] = round(time.monotonic() - t0, 3)
    result["export_bytes"] = Path(exported["export_path"]).stat().st_size
    parsed, _ = epub_io.parse_epub(Path(exported["export_path"]))
    result["export_documents"] = len(parsed.documents)
    result["export_units"] = sum(len(d.units) for d in parsed.documents)

    print(json.dumps(result, ensure_ascii=False, indent=1))
    if args.json:
        Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
