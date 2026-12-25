"""Verify DOCX / HTML / TXT / Markdown same-format translation.

No network access is required: ET_LLM_MOCK=1 uses the deterministic adapter, so
these checks exercise parsing, placeholder write-back, layout fidelity,
re-import of externally edited files, and the API dispatch - not model quality.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_formats.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-formats-"))))

from app import config, formats, store  # noqa: E402
from app.formats import common as fmt_common  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from scripts.make_format_samples import build_all  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def _docx_edit(path: Path, old: str, new: str) -> None:
    """Edit one w:t text inside an exported DOCX without touching other parts."""
    tmp = path.with_suffix(".tmp.docx")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        zout.comment = zin.comment
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "word/document.xml" and old.encode("utf-8") in data:
                data = data.replace(old.encode("utf-8"), new.encode("utf-8"), 1)
            zout.writestr(info, data)
    os.replace(tmp, path)


def structure_checks(fmt: str, source: Path, exported: Path, ms: Any,
                     report: dict[str, Any]) -> None:
    src_bytes = source.read_bytes()
    out_bytes = exported.read_bytes()

    if fmt == "html":
        text = out_bytes.decode("utf-8")
        check("<style> p { color: red; } </style>" in text,
              "HTML 样式块原样保留")
        check("<script>var x = 1 < 2;</script>" in text,
              "HTML 脚本内容原样保留（含裸 <）")
        check('<img src="fig.png" alt="Figure 2: value form">' in text,
              "HTML 图片标签与 alt 原样保留")
        check('<a epub:type="noteref" href="#fn1">' in text,
              "HTML 注释引用链接与锚点保留")
        check(formats.html_io.tag_signature(src_bytes.decode("utf-8")) ==
              formats.html_io.tag_signature(text),
              "HTML 全部标签与属性在导出后不变（仅新增 data-et-unit）")
        check("&amp;" in text, "HTML 实体在译文中重新转义，不破坏标记")
        check(bool(re.search(r"[\u4e00-\u9fff]", text)), "HTML 译文已写入正文")

    elif fmt == "md":
        text = out_bytes.decode("utf-8")
        src = src_bytes.decode("utf-8")
        check('print("do not translate this code")' in text and "```python" in text,
              "Markdown 代码块与代码内容原样保留")
        check("https://example.com/cap" in text and "https://example.org" in text,
              "Markdown 链接 URL 原样保留")
        check("![Figure 2: value form](fig.png)" in text,
              "Markdown 图片语法与 alt 原样保留")
        check("| --- | --- |" in text and text.count("|") == src.count("|"),
              "Markdown 表格竖线数量不变")
        check(len(text.splitlines()) - 1 == len(src.splitlines()),
              "Markdown 行数不变（仅新增一行不可见标记）")
        check(bool(re.search(r"^# ", text, re.M)), "Markdown 标题层级保留")

    elif fmt == "txt":
        check(out_bytes.startswith(b"\xef\xbb\xbf"),
              "TXT 保留原 UTF-8 BOM 与编码")
        body = out_bytes[3:]
        check(b"\r\n" in body and body.replace(b"\r\n", b"").count(b"\n") == 0,
              "TXT 保留原 CRLF 换行，不混入 LF")
        check(len(body.splitlines(keepends=True)) ==
              len(src_bytes[3:].splitlines(keepends=True)),
              "TXT 行数与空行节奏不变")
        check(b"  " in body, "TXT 缩进原样保留")
        check(bool(re.search(r"[\u4e00-\u9fff]", body.decode("utf-8"))),
              "TXT 译文已写入正文")

    elif fmt == "docx":
        with zipfile.ZipFile(source) as zin, zipfile.ZipFile(exported) as zout:
            src_names, out_names = set(zin.namelist()), set(zout.namelist())
            check(src_names == out_names, "DOCX 包内文件清单不变（未新增部件）")
            unchanged = all(zin.read(n) == zout.read(n) for n in src_names
                            if not re.match(r"^word/(document|footnotes|endnotes|header\d*|footer\d*)\.xml$", n, re.I))
            check(unchanged, "DOCX 非正文部件（样式/关系/图片）逐字节不变")
            check(zin.read("word/media/figure2.png") ==
                  zout.read("word/media/figure2.png"), "DOCX 内嵌图片二进制不变")
            doc = zout.read("word/document.xml").decode("utf-8")
            check('w:pStyle w:val="Heading1"' in doc, "DOCX 段落样式保留")
            check("footnoteReference" in doc, "DOCX 脚注引用标记保留")
            check(bool(zout.comment), "DOCX 项目标记写入压缩包注释")

    check(not report["verify"].get("outline_leak"),
          f"{fmt.upper()} 导出物不含大纲 / 疑点数据")
    check(not report["verify"].get("broken_links"),
          f"{fmt.upper()} 导出物内部链接完整")


def note_checks(fmt: str, source: Path, pipe: Any) -> None:
    """Confirmed translator notes must be separate, countable and removable."""
    from app import facts
    print(f"\n---------- {fmt.upper()} 独立译者注 ----------")
    label = formats.info(fmt)["label"]
    ms = pipe.ms
    units = [u for u in ms.all_units() if not u.is_blank()
             and u.kind in ("para", "heading", "list_item")]
    uid = (units or ms.all_units())[0].unit_id
    text = "此处年份差异请核对原书版本。"
    marked = "〔译者注：" + text + "〕"
    facts.save(ms.book_id, {"items": [{
        "id": "f-note-1", "unit_id": uid, "status": "annotated",
        "note_text": text, "basis_unit_ids": [uid], "kind": "internal_conflict",
        "basis": "书内测试依据", "strength": "book_internal",
        "needs_review": False, "origin": "human",
    }], "updated_at": "test"})

    rep = pipe.export("带译者注" + source.suffix)
    path = Path(rep["export_path"])
    v = rep["verify"]
    check(rep["translator_notes"]["confirmed"] == 1
          and rep["translator_notes"]["in_export"] == 1
          and rep["translator_notes"]["match"],
          f"{label}：已确认的 1 条译者注确实写入导出物")
    check(v.get("translator_notes") == 1,
          f"{label}：结构校验统计到 1 条独立译者注")
    check(not rep.get("translator_notes_skipped")
          and "译者注未写入" not in (rep.get("warning") or ""),
          f"{label}：不再出现「译者注未写入」警告")
    check(v.get("structure_preserved") is True
          and v.get("unit_count_matches") is True,
          f"{label}：译者注不改变结构骨架与单元数")
    check(not v.get("outline_leak") and not v.get("broken_links"),
          f"{label}：译者注不泄漏大纲、不破坏链接")

    if fmt == "docx":
        with zipfile.ZipFile(path) as z:
            blob = "\n".join(z.read(n).decode("utf-8", "ignore")
                             for n in z.namelist() if n.endswith(".xml"))
    else:
        blob = path.read_bytes().decode(
            ms.source_encoding.replace("-sig", ""), "replace")
    check(blob.count(marked) == 1,
          f"{label}：译本中可见且仅出现一次带「〔译者注：〕」标记的注文")
    if fmt == "html":
        check('data-et-translator-note="1"' in blob,
              "HTML：译者注是独立标记元素，不冒充原书脚注")
    elif fmt == "md":
        check("<!-- et-note:begin -->" in blob and "<!-- et-note:end -->" in blob,
              "Markdown：译者注用可剥离的哨兵包裹")
    elif fmt == "txt":
        check("=== 译者注（本机翻译台生成） ===" in blob and "<!--" not in blob,
              "TXT：纯文本哨兵，译本中不出现 HTML 注释")
    else:
        check('ETTranslatorNote' in blob, "DOCX：译者注使用独立段落样式")

    data = formats.read_exported_units(path)
    check(len(data["units"]) == len(ms.all_units())
          and all(marked not in t for t in data["units"].values()),
          f"{label}：注文不是译文的一部分，重新读取单元数不变")

    # Both generated blocks at once: the concordance at the end, the note per
    # unit. Stripping either one must restore the original layout exactly.
    from app import termbook
    termbook.set_appendix(ms.book_id, termbook.APPENDIX_KEEP)
    rep3 = pipe.export("术语表与译者注" + source.suffix)
    check(rep3["termbook"]["written"] > 0
          and rep3["verify"].get("translator_notes") == 1
          and rep3["verify"].get("structure_preserved") is True
          and rep3["verify"].get("unit_count_matches") is True
          and len(formats.read_exported_units(Path(rep3["export_path"]))["units"])
          == len(ms.all_units()),
          f"{label}：术语对照表与译者注同时存在时结构仍可完整还原")
    termbook.set_appendix(ms.book_id, termbook.APPENDIX_PENDING)

    # Undo the human decision -> no residue anywhere in the next export.
    facts.save(ms.book_id, {"items": [], "updated_at": "test"})
    rep2 = pipe.export("无译者注" + source.suffix)
    check(rep2["ok"] and rep2["translator_notes"]["confirmed"] == 0
          and rep2["verify"].get("translator_notes") == 0,
          f"{label}：撤销确认后导出物不再含任何译者注")


def one_format(fmt: str, source: Path) -> None:
    print(f"\n---------- {fmt.upper()} ----------")
    label = formats.info(fmt)["label"]
    check(formats.detect(source) == fmt, f"{label}：扩展名被正确识别")
    before = source.read_bytes()

    ms, info = import_book(source)
    check(info.get("format") == fmt and ms.source_format == fmt,
          f"{label}：项目记录源格式")
    check(Path(ms.source_epub).name == "original" + source.suffix.lower(),
          f"{label}：原书以原扩展名只读保存")
    check(source.read_bytes() == before, f"{label}：源文件未被修改")
    check(info.get("units", 0) > 0 and not info.get("unparsed_documents"),
          f"{label}：解析出可翻译单元且无解析失败")
    check(len(store.load_images(ms.book_id)) == 0,
          f"{label}：无内嵌图片时清单为空")
    check(formats.supports_images(fmt), f"{label}：声明支持图片内文字翻译")
    check(formats.supports_translator_notes(fmt),
          f"{label}：明确声明已支持独立译者注")
    if fmt in ("html", "docx"):
        check(info.get("resolved_note_links", 0) >= 1,
              f"{label}：正文与注文建立关联")

    pipe = Pipeline(ms.book_id)
    task = pipe.run_full()
    check(task["state"] == "done" and not task.get("failures"),
          f"{label}：整书翻译正常完成")
    report = pipe.export()
    exported = Path(report["export_path"])
    check(report["ok"] and not report["missing_units"] and not report["marker_failures"],
          f"{label}：导出结构校验通过，占位符完整")
    check(exported.suffix.lower() == source.suffix.lower(),
          f"{label}：输出与输入扩展名一致")
    check(report.get("format") == fmt and report.get("export_extension") == source.suffix.lower(),
          f"{label}：报告标注格式与扩展名")
    v = report["verify"]
    check(v.get("structure_preserved") is True and v.get("unit_count_matches") is True,
          f"{label}：结构骨架与单元数量保持一致")
    structure_checks(fmt, source, exported, ms, report)

    # Re-reading an unchanged export must be a no-op.
    data = formats.read_exported_units(exported)
    check(len(data["units"]) == len(ms.all_units()),
          f"{label}：重新读取能对应全部单元")
    if fmt != "txt":
        check(bool(data.get("book_id")), f"{label}：导出物内含项目标记")
    sync0 = pipe.sync_external(exported)
    check(sync0["external_edit_count"] == 0,
          f"{label}：未改动时不会误判为外部编辑")

    # External edit -> bring back -> re-export keeps layout intact.
    marker = "【外部人工修改】"
    if fmt in ("html", "txt", "md"):
        enc = ms.source_encoding
        raw = exported.read_bytes()
        text, _, bom = fmt_common.decode_bytes(raw, enc)
        text = text.replace("［模拟译文］", marker + " ", 1)
        exported.write_bytes(fmt_common.encode_text(text, enc, bom))
        check(marker in exported.read_bytes().decode(enc.replace("-sig", ""), "replace"),
              f"{label}：模拟外部编辑成功写入")
    else:
        with zipfile.ZipFile(exported) as z:
            doc = z.read("word/document.xml").decode("utf-8")
        hit = re.search(r"<w:t[^>]*>([^<]*［模拟译文］[^<]*)</w:t>", doc)
        check(hit is not None, "DOCX：定位到可编辑的译文文本节点")
        if hit:
            _docx_edit(exported, hit.group(1), marker + hit.group(1))
    sync = pipe.sync_external(exported)
    check(sync["external_edit_count"] >= 1,
          f"{label}：外部编辑被识别并回写项目")
    edited = (sync.get("external_edits") or [""])[0]
    u = ms.unit(edited)
    check(bool(u) and (not u.downgraded or fmt in ("html", "docx")),
          f"{label}：多槽位单元按片段回写，不坍缩为单槽")
    rep2 = pipe.export()
    check(rep2["ok"] and rep2["verify"].get("structure_preserved") is True,
          f"{label}：带回外部编辑后重新导出仍保持结构")
    if fmt != "docx":
        out_text = Path(rep2["export_path"]).read_bytes().decode(
            ms.source_encoding.replace("-sig", ""), "replace")
        check(marker in out_text, f"{label}：外部修改进入最终译本")

    note_checks(fmt, source, pipe)


def api_checks(files: dict[str, Path]) -> None:
    print("\n---------- API ----------")
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app, base_url="http://127.0.0.1")

    status = client.get("/api/status").json()
    keys = [x["key"] for x in status.get("formats", [])]
    check({"epub", "docx", "html", "txt", "md"} <= set(keys)
          and {"pdf", "mobi", "azw3"} <= set(keys),
          "状态接口列出五种原生格式与 PDF/MOBI/AZW3 三类新增角色")

    bad_path = files["md"].with_suffix(".xyz")
    bad_path.write_bytes(b"not a book")
    bad = client.post("/api/import", json={"path": str(bad_path)})
    check(bad.status_code == 400 and "不支持" in bad.json().get("detail", ""),
          "不支持的扩展名被明确拦截")

    for fmt, path in files.items():
        r = client.post("/api/import", json={"path": str(path)})
        check(r.status_code == 200, f"{fmt.upper()}：路径导入接口可用")
        if r.status_code != 200:
            continue
        book_id = r.json()["book_id"]
        b = client.get(f"/api/books/{book_id}").json()
        check(b.get("format") == fmt and b.get("export_extension") == path.suffix.lower(),
              f"{fmt.upper()}：书籍接口回传格式与导出扩展名")

    # Upload accepts each suffix and rejects unknown ones.
    up = client.post("/api/upload", files={"file": ("note.md", b"# hi\n", "text/markdown")})
    check(up.status_code == 200, "上传接口接受 .md")
    pdf_up = client.post("/api/upload", files={"file": ("note.pdf", b"%PDF", "application/pdf")})
    check(pdf_up.status_code == 200, "上传接口接受文字型 .pdf（内容合法性由解析阶段判定）")
    bad_up = client.post("/api/upload", files={"file": ("note.exe", b"MZ", "application/octet-stream")})
    check(bad_up.status_code == 400, "上传接口拒绝未知扩展名")

    # A TXT export has no embedded marker: the UI supplies the open book id.
    ms, _ = import_book(files["txt"])
    pipe = Pipeline(ms.book_id)
    pipe.run_full()
    exported = Path(pipe.export()["export_path"])
    r = client.post("/api/reimport", json={"path": str(exported), "book_id": ms.book_id})
    check(r.status_code == 200 and r.json().get("matched_units", 0) > 0,
          "TXT 重新读取通过界面传入的项目 ID 成功匹配")
    r2 = client.post("/api/reimport", json={"path": str(exported)})
    check(r2.status_code == 400, "TXT 无标记且无项目 ID 时给出明确提示")

    # TXT is a non-EPUB container: a confirmed note is written, not skipped.
    uid = ms.all_units()[0].unit_id
    store.save_facts(ms.book_id, {"items": [{
        "id": "f1", "unit_id": uid, "status": "annotated",
        "note_text": "测试用译者注", "basis_unit_ids": [uid]}]})
    note_report = pipe.export("接口译者注.txt")
    check(note_report.get("translator_notes_skipped", 0) == 0
          and note_report["translator_notes"]["in_export"] == 1
          and note_report["verify"]["translator_notes"] == 1
          and "译者注未写入" not in (note_report.get("warning") or ""),
          "非 EPUB 的已确认译者注被写入导出物，不再跳过或警告")

    dl = client.get(f"/api/books/{ms.book_id}/download")
    check(dl.status_code == 200 and "text/plain" in dl.headers.get("content-type", ""),
          "TXT 下载返回正确的 MIME 类型")


def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="et-format-src-"))
    files = build_all(folder)
    for fmt, path in files.items():
        one_format(fmt, path)
    api_checks(files)
    print("\nresult: " + json.dumps({"ok": not FAILURES, "failures": FAILURES},
                                   ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
