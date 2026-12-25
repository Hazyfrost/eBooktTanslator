#!/usr/bin/env python3
"""Regression checks for silent content loss (no network, no real model).

* two-column pages are read column by column;
* illustrations survive PDF recognition, from the text layer and from scans;
* damaged pages and pages the model returned nothing for are reported;
* a paragraph a batch returned untranslated is requested again.

Run: ``python scripts/verify_content_loss.py`` (exit 0 on pass).
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="et-content-loss-"))
os.environ.setdefault("ET_DATA_DIR", str(TMP / "data"))

import pymupdf as fitz  # noqa: E402

from app import batch_runner, llm, pdf_vision_ocr as V, rules  # noqa: E402

W, H = 595, 842
TEXT = ("The committee considered the evidence at length before it reached any conclusion. "
        "Several members argued that the older records were unreliable, while others held "
        "that they were sufficient. In the end a compromise was adopted and printed. ")
CSS = "p{font-family:serif;font-size:10pt;text-align:justify;margin:0 0 5pt 0} td{border:1px solid black;padding:3pt}"
failures: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        failures.append(label)


def paras(first: int, n: int) -> str:
    # The opening words differ: identical first lines would count as a page header.
    words = "amber birch cedar delta ember fjord grove heron ivory jasper karst larch".split()
    return "".join(f"<p>MARK{i:02d} " + " ".join(words[(i * 5 + k * (1 + i // 12)) % 12] for k in range(18))
                   + f". {TEXT}</p>" for i in range(first, first + n))


def picture(w: int = 300, h: int = 200) -> fitz.Pixmap:
    doc = fitz.open()
    page = doc.new_page(width=w, height=h)
    page.draw_rect(page.rect, fill=(0.35, 0.45, 0.6))
    for k in range(6):
        page.draw_circle(fitz.Point(40 + k * 44, 100), 18, fill=(0.9, 0.15 * k, 0.2))
    return page.get_pixmap()


def banded_picture() -> fitz.Pixmap:
    doc = fitz.open()
    page = doc.new_page(width=300, height=200)
    for k in range(5):
        page.draw_rect(fitz.Rect(0, k * 40, 300, k * 40 + 34), fill=(0.3, 0.2 + 0.1 * k, 0.4), color=None)
    return page.get_pixmap()


def recognise(name: str, adapter=None, **kw):
    job = TMP / f"job-{name}"
    job.mkdir()
    V.llm.get_adapter = (lambda **_k: adapter) if adapter else None
    info = V.run_vision_ocr(TMP / f"{name}.pdf", job, job / "o.epub", text_only=adapter is None, **kw)
    with zipfile.ZipFile(job / "o.epub") as z:
        names = z.namelist()
        html = "\n".join(z.read(n).decode() for n in names if re.search(r"/ch\d+\.xhtml$", n))
        manifest = z.read("OEBPS/content.opf").decode()
    images = [n for n in names if "/images/" in n]
    check(all(Path(n).name in manifest and Path(n).name in html for n in images),
          f"{name}: every picture is in the manifest and shown in the text")
    return info, html, images


class FakeVision:
    """Returns prepared page texts; ``None`` stands for an empty answer."""

    def __init__(self, texts: dict[int, str | None]):
        self.texts, self.calls = texts, []

    def complete_vision(self, _system, user, _img, _mime, purpose):
        pages = [int(x) for x in re.findall(r"第(\d+)页", user)]
        self.calls.append(pages)
        payload = {f"p{i}": self.texts.get(p) or "" for i, p in enumerate(pages, 1)}
        return llm.LLMResult(payload=payload, raw="", tokens_in=1, tokens_out=1,
                             model="fake", purpose=purpose)


def two_columns() -> None:
    for name, gutter, shift in (("cols", 20, 0), ("cols-shift", 26, 4)):
        doc = fitz.open()
        for pg in range(2):
            page = doc.new_page(width=W, height=H)
            for c, (x0, x1) in enumerate(((50, W / 2 - gutter / 2), (W / 2 + gutter / 2, 545))):
                # Clear of the header zone: these lines repeat from page to page.
                page.insert_htmlbox(fitz.Rect(x0, 110 + shift * c, x1, 735), paras(pg * 12 + c * 5, 5), css=CSS)
            if pg == 0:  # a picture inside the right column
                page.insert_image(fitz.Rect(340, 690, 500, 740), pixmap=picture())
        doc.save(TMP / f"{name}.pdf")
        _info, html, images = recognise(name)
        marks = re.findall(r"MARK(\d\d)", html)
        whole = len(re.findall("before it reached any conclusion", html))
        check(marks == sorted(marks) and len(marks) == 20 and whole == 20,
              f"{name}: columns read in order ({len(marks)} paragraphs, {whole} intact)")
        at = html.find("<figure>")
        check(len(images) == 1 and html.find("MARK09") < at < html.find("MARK12"),
              f"{name}: picture stays in the right column")


def born_digital() -> None:
    doc = fitz.open()
    logo = picture(60, 60)
    page = doc.new_page(width=W, height=H)
    page.insert_htmlbox(fitz.Rect(72, 80, 523, 400), paras(0, 3), css=CSS)
    page.insert_image(fitz.Rect(150, 420, 450, 620), pixmap=picture())
    page.insert_htmlbox(fitz.Rect(72, 640, 523, 800), paras(3, 1) + "<p>MARK04 This sentence runs on</p>", css=CSS)
    page = doc.new_page(width=W, height=H)
    page.insert_image(fitz.Rect(150, 80, 450, 280), pixmap=banded_picture())
    page.insert_htmlbox(fitz.Rect(72, 300, 523, 600), "<p>to the following page here.</p>" + paras(5, 2), css=CSS)
    page = doc.new_page(width=W, height=H)  # vector chart
    page.insert_htmlbox(fitz.Rect(72, 80, 523, 300), paras(7, 2), css=CSS)
    page.draw_line((120, 600), (480, 600)); page.draw_line((120, 350), (120, 600))
    page.draw_polyline([fitz.Point(120 + 36 * k, 600 - (k * 37) % 220) for k in range(11)], color=(0.8, 0, 0))
    page = doc.new_page(width=W, height=H)  # ruled table and a framed paragraph
    page.insert_htmlbox(fitz.Rect(72, 80, 523, 300),
                        "<table>" + "".join(f"<tr><td>190{k}</td><td>4,21{k}</td><td>1{k}%</td></tr>" for k in range(6)) + "</table>", css=CSS)
    page.draw_rect(fitz.Rect(70, 396, 526, 520))
    page.insert_htmlbox(fitz.Rect(76, 400, 520, 516), paras(9, 1), css=CSS)
    page = doc.new_page(width=W, height=H)
    page.insert_htmlbox(fitz.Rect(72, 80, 523, 300), paras(10, 2), css=CSS)
    for p in doc:
        p.insert_image(fitz.Rect(500, 20, 550, 70), pixmap=logo)
    doc[2].set_rotation(90)
    doc.save(TMP / "digital.pdf")
    info, html, images = recognise("digital")
    names = [Path(n).name for n in images]
    check(names == ["p0001_1.jpg", "p0002_1.jpg", "p0003_1.jpg", "p0004_1.jpg"],
          f"digital: two photos, a chart and a table kept; logo and frame ignored: {names}")
    check("This sentence runs on to the following page here." in re.sub(r"\s+", " ", html),
          "digital: a figure at the page top does not split a running sentence")
    check(html.find("MARK02") < html.find("p0001_1") < html.find("MARK03"), "digital: photo keeps its place")
    check(info["failed_pages"] == [] and info["damaged_pages"] == [], "digital: nothing reported as lost")
    crop = fitz.Pixmap(zipfile.ZipFile(info["epub_path"]).read("OEBPS/images/p0003_1.jpg"))
    check(crop.height > crop.width, "digital: figure on a rotated page is cut from the right place")


def scanned() -> None:
    src = fitz.open(TMP / "digital.pdf")
    doc = fitz.open()
    for i in (0, 1, 4):
        pix = src[i].get_pixmap(dpi=150)
        doc.new_page(width=W, height=H).insert_image(fitz.Rect(0, 0, W, H), pixmap=pix)
    doc.new_page(width=W, height=H)
    doc.save(TMP / "scan.pdf")
    vision = FakeVision({1: f"MARK00 {TEXT}\nMARK02 {TEXT}\n[[图]]\nMARK03 {TEXT}",
                         2: f"MARK04 {TEXT}\n\nMARK05 {TEXT}", 3: f"[[图]]\nMARK10 {TEXT}"})
    info, html, images = recognise("scan", vision)
    check([Path(n).name for n in images] == ["p0001_1.jpg", "p0002_1.jpg"],
          f"scan: pictures cut out, text pages have none: {images}")
    check(html.find("MARK02") < html.find("p0001_1") < html.find("MARK03"), "scan: the model's mark decides the place")
    size = fitz.Pixmap(zipfile.ZipFile(info["epub_path"]).read("OEBPS/images/p0002_1.jpg"))
    check(size.width / size.height < 1.7, f"scan: a picture with light bands stays whole ({size.width}x{size.height})")
    check("[[图]]" not in html, "scan: no stray figure marks in the book")
    check(info["missed_figure_pages"] == [3], "scan: a figure that could not be cut out is reported")
    check(info["failed_pages"] == [], "scan: the blank page is not a failure")


def lost_pages() -> None:
    vision = FakeVision({1: TEXT, 2: None, 3: TEXT})
    src = fitz.open()
    for i in range(3):
        page = fitz.open()
        q = page.new_page(width=W, height=H)
        q.insert_htmlbox(fitz.Rect(72, 80, 523, 700), paras(i, 4), css=CSS)
        src.new_page(width=W, height=H).insert_image(fitz.Rect(0, 0, W, H), pixmap=q.get_pixmap(dpi=110))
    src.save(TMP / "silent.pdf")
    info, _html, _images = recognise("silent", vision)
    check(info["failed_pages"] == [2], f"empty answer is reported as a lost page: {info['failed_pages']}")
    check([2] in vision.calls and sum(2 in c for c in vision.calls) == 2, "the empty page was asked for once more, alone")

    raw = (TMP / "digital.pdf").read_bytes()
    (TMP / "cut.pdf").write_bytes(raw[: len(raw) // 2])
    pages = fitz.open(TMP / "cut.pdf").page_count
    info, _html, _images = recognise("cut")
    check(bool(info["damaged_pages"]), f"truncated file: damaged pages reported {info['damaged_pages']} of {pages}")


def untranslated() -> None:
    en = "Several members argued that the older records were unreliable."
    zh = "几名成员认为较早的记录并不可靠。"
    yes = [(en, en, "en", "zh-Hans"), (en, "译文：" + en, "en", "zh-Hans"), (en, en, "en", "fr"),
           ("委员会经过长时间审议后得出结论。", "委员会经过长时间审议后得出结论。", "zh-Hans", "en")]
    no = [(en, zh, "en", "zh-Hans"), ("John Smith", "John Smith", "en", "zh-Hans"),
          ("Smith, John. A History of Records. Oxford University Press, 1998, pp. 4-9.",) * 2 + ("en", "zh-Hans"),
          (en, "Hume（休谟）认为 older records 并不可靠，几名成员也持有同样的看法。", "en", "zh-Hans"),
          (en, "Plusieurs membres ont soutenu que les anciens documents étaient peu fiables.", "en", "fr"),
          ("委员会经过长时间审议后得出结论。",) * 2 + ("zh-Hans", "zh-TW")]
    check(all(rules.is_untranslated_copy(*a) for a in yes), "untranslated paragraphs are recognised")
    check(not any(rules.is_untranslated_copy(*a) for a in no), "names, citations and real translations are left alone")

    units = [SimpleNamespace(unit_id=f"u{i}") for i in range(3)]
    singles: list[str] = []
    done: dict[str, dict] = {}
    batch_runner_prompt = batch_runner.batching.build_json_batch_prompt
    batch_runner_expected = batch_runner._expected_items
    batch_runner.batching.build_json_batch_prompt = lambda *_a, **_k: ("prompt", {})
    batch_runner._expected_items = lambda us: {str(i): "x" for i in range(len(us))}
    parse, cap = batch_runner.batching.parse_json_batch_response, batch_runner.batching.batch_output_max_tokens
    batch_runner.batching.parse_json_batch_response = lambda *_a, **_k: ({"0": zh, "1": en, "2": zh}, "")
    batch_runner.batching.batch_output_max_tokens = lambda *_a, **_k: 100
    try:
        res = batch_runner.execute_dynamic_batch(
            units, complete_fn=lambda *_a, **_k: SimpleNamespace(raw="{}", payload={}, finish_reason="stop"),
            single_fetch_fn=lambda u: singles.append(u.unit_id) or {"text": zh},
            on_commit_unit=lambda u, p: done.__setitem__(u.unit_id, p), book_title="", settings=None,
            recent=[], glossary=[], rules_list=[], target_lang="zh-Hans", redo_fn=lambda _u, t: t == en)
    finally:
        batch_runner.batching.build_json_batch_prompt = batch_runner_prompt
        batch_runner._expected_items = batch_runner_expected
        batch_runner.batching.parse_json_batch_response = parse
        batch_runner.batching.batch_output_max_tokens = cap
    check(singles == ["u1"] and set(done) == {"u0", "u1", "u2"} and len(res["committed_ids"]) == 3,
          "only the untranslated paragraph is requested again")


def main() -> int:
    for step in (two_columns, born_digital, scanned, lost_pages, untranslated):
        print(f"--- {step.__name__}")
        step()
    print(f"\n{'FAILED: ' + '; '.join(failures) if failures else 'all checks passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
