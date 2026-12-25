"""Offline checks for importing a book from a website.

A local HTTP server publishes a tiny "web book": an index page linking a
preface, two chapters, an appendix and an external site, with footnotes on the
chapter pages. The tests pin discovery order, chapter-kind classification,
footnote conversion, EPUB validity and the import path.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-web-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import epub_io, web_book  # noqa: E402
from app.main import app  # noqa: E402

FAILURES: list[str] = []
SITE = Path(tempfile.mkdtemp(prefix="et-web-site-"))
TMP = Path(tempfile.mkdtemp(prefix="et-web-out-"))
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def page(title: str, body: str, next_href: str = "") -> str:
    nxt = f'<p><a href="{next_href}">next</a></p>' if next_href else ""
    return (f'<?xml version="1.0" encoding="utf-8"?><html><head><title>{title}</title></head>'
            f'<body><div id="content"><h1>{title}</h1>{body}{nxt}</div></body></html>')


def build_site() -> None:
    (SITE / "index.html").write_text(
        "<html><head><title>Web Book</title></head><body>"
        "<nav><a href='/'>home</a><a href='https://example.com/other'>external</a></nav>"
        "<h1>Contents</h1><ul>"
        "<li><a href='preface.html'>Preface</a></li>"
        "<li><a href='ch1.html'>Chapter 1. The State</a></li>"
        "<li><a href='ch2.html'>Chapter 2. The Party</a></li>"
        "<li><a href='appendix.html'>Appendix: Chronology</a></li>"
        "<li><a href='notes.html'>Notes</a></li>"
        "</ul></body></html>", encoding="utf-8")
    (SITE / "preface.html").write_text(page(
        "Preface", "<p>The author explains why this book exists.</p>"), encoding="utf-8")
    (SITE / "ch1.html").write_text(page(
        "Chapter 1. The State",
        "<p>The state is a product of society<a href='#fn1'>1</a>.</p>"
        "<p><img src='pic.png' alt='diagram'/>A second paragraph with an image.</p>"
        "<div class='footnotes'><p id='fn1'>1. Translator's note about this term.</p></div>",
        "ch2.html"), encoding="utf-8")
    (SITE / "ch2.html").write_text(page(
        "Chapter 2. The Party",
        "<p>The party is the vanguard<a href='#fn1'>1</a>.</p>"
        "<div class='footnotes'><p id='fn1'>1. A note in the second chapter.</p></div>",
        "appendix.html"), encoding="utf-8")
    (SITE / "appendix.html").write_text(page(
        "Appendix: Chronology", "<p>1917. Revolution in Petrograd.</p>"), encoding="utf-8")
    (SITE / "notes.html").write_text(page(
        "Notes", "<p>Editorial notes for the whole book.</p>"), encoding="utf-8")
    (SITE / "pic.png").write_bytes(PNG)
    (SITE / "index.html").exists()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE), **kwargs)

    def log_message(self, *args):  # keep the test output clean
        pass


def main() -> int:
    build_site()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    index_url = f"http://127.0.0.1:{port}/index.html"
    try:
        print("---------- 1. 识别章节与顺序 ----------")
        found = web_book.discover(index_url, use_model=False, delay=0)
        items = found["items"]
        titles = [item["title"] for item in items]
        check(titles == ["Preface", "Chapter 1. The State", "Chapter 2. The Party",
                         "Appendix: Chronology", "Notes"],
              f"按索引页顺序识别章节：{titles}")
        kinds = [item["kind"] for item in items]
        check(kinds == ["preface", "body", "body", "appendix", "notes"],
              f"序言／正文／附录／注释分类正确：{kinds}")
        check(all("example.com" not in item["url"] for item in items),
              "外站链接没有被抓取")
        check(any(item["url"].endswith("preface.html") for item in items),
              "相对链接已解析为绝对网址")

        found_model = web_book.discover(index_url, use_model=True, delay=0,
                                        adapter=__import__("app.llm", fromlist=["MockAdapter"]).MockAdapter())
        check([i["kind"] for i in found_model["items"]] == kinds,
              "模型辅助分类与规则分类一致（离线模拟）")

        print("---------- 2. 合成 EPUB（注释与图片） ----------")
        result = web_book.import_web_book(index_url, items=[
            {**item, "include": item["title"] != "Notes"} for item in items])
        check(result["documents"] >= 4, f"生成的 EPUB 至少四章（{result['documents']}）")
        check(result["units"] >= 8, f"导入单元数合理（{result['units']}）")
        check(result["note_links"] == 2, f"两条脚注链接被识别（{result['note_links']}）")
        epub = Path(result["epub_path"])
        check(epub.is_file() and epub.stat().st_size > 1000, "EPUB 文件已生成")
        ms, report = epub_io.parse_epub(epub)
        check(len(ms.documents) >= 4, f"EPUB 可被解析为多章（{len(ms.documents)}）")
        check(report.get("note_links") == 2, "解析出的注释链接数量正确")
        check(report.get("resolved_note_links") == 2,
              f"注释链接都能解析到注文（{report.get('resolved_note_links')}）")
        first_text = " ".join(u.source_plain() for u in ms.documents[0].units)
        check("Preface" in first_text, f"第一章仍是序言（{first_text[:40]}）")
        all_text = " ".join(u.source_plain() for doc in ms.documents for u in doc.units)
        check("footnote" in all_text.lower() or "note" in all_text.lower(),
              "注释文本进入书稿")
        check("diagram" in all_text or "image" in all_text, "图片段落保留")

        print("---------- 3. 接口与界面 ----------")
        client = TestClient(app, base_url="http://127.0.0.1")
        r = client.post("/api/web-book/discover", json={"url": index_url, "use_model": False})
        check(r.status_code == 200 and len(r.json().get("items") or []) == 5,
              f"识别接口返回五个页面：{r.text[:120]}")
        chosen = [item for item in r.json()["items"] if item["title"] != "Notes"]
        imp = client.post("/api/web-book/import", json={
            "url": index_url, "items": chosen, "title": "Web Book", "use_model": False})
        check(imp.status_code == 200, f"导入接口成功：{imp.text[:140]}")
        book_id = (imp.json() or {}).get("book_id", "")
        check(bool(book_id) and client.get(f"/api/books/{book_id}").status_code == 200,
              "导入后项目可打开")
        bad = client.post("/api/web-book/discover", json={"url": "notaurl", "use_model": False})
        check(bad.status_code == 400, "非法网址明确报错")

        print("---------- 4. 导出 EPUB 到指定位置 ----------")
        projects_before = len(client.get("/api/projects").json())
        only_epub = client.post("/api/web-book/import", json={
            "url": index_url, "items": chosen, "title": "Only EPUB",
            "use_model": False, "import_project": False})
        check(only_epub.status_code == 200 and only_epub.json().get("imported") is False,
              f"可以只生成 EPUB 而不导入工作台：{only_epub.text[:120]}")
        check(len(client.get("/api/projects").json()) == projects_before,
              "只生成 EPUB 时不会新增工作台项目")
        epub_path = only_epub.json().get("epub_path", "")
        check(bool(epub_path) and Path(epub_path).is_file(), "生成的 EPUB 文件存在")

        listing = client.get("/api/web-book/books").json()
        check(listing["total"] >= 1 and any(x["path"] == epub_path for x in listing["items"]),
              "最近生成的网页书可被列出")
        check(bool(listing.get("default_dir")), "列表带默认保存目录")

        target_dir = TMP / "export-dir"
        saved = client.post("/api/web-book/export",
                            json={"source": epub_path, "target": str(target_dir)})
        check(saved.status_code == 200, f"可保存到指定目录：{saved.text[:140]}")
        exported = Path(saved.json().get("path", ""))
        check(exported.is_file() and exported.suffix == ".epub"
              and exported.parent == target_dir, "目录目标下生成 .epub 文件")
        check(exported.stat().st_size > 1000, "导出的 EPUB 非空")

        again = client.post("/api/web-book/export",
                            json={"source": epub_path, "target": str(target_dir)})
        check(again.status_code == 400, "同名文件默认拒绝覆盖")
        overwritten = client.post("/api/web-book/export",
                                  json={"source": epub_path, "target": str(target_dir),
                                        "overwrite": True})
        check(overwritten.status_code == 200, "勾选覆盖后可以覆盖")

        explicit = TMP / "explicit-name.epub"
        explicit_saved = client.post("/api/web-book/export", json={
            "source": epub_path, "target": str(explicit), "overwrite": True})
        check(explicit_saved.status_code == 200 and explicit.is_file(),
              "也可以直接指定 .epub 文件路径")

        outside = client.post("/api/web-book/export", json={
            "source": str(ROOT / "app" / "main.py"), "target": str(TMP / "x.epub")})
        check(outside.status_code == 400, "拒绝导出非网页书生成的文件")

        print("---------- 5. 打开所在文件夹 ----------")
        launched = []
        original_launch = web_book._launch_explorer

        def fake_launch(target, select):
            launched.append((str(target), bool(select)))

        web_book._launch_explorer = fake_launch
        try:
            reveal_file = client.post("/api/web-book/reveal", json={"path": str(exported)})
            check(reveal_file.status_code == 200
                  and reveal_file.json().get("opened") is True
                  and reveal_file.json().get("folder") == str(exported.parent),
                  "对文件打开其所在文件夹")
            check(launched and launched[-1][0] == str(exported.parent.resolve()),
                  f"传给文件管理器的是文件夹：{launched[-1] if launched else None}")
            reveal_dir = client.post("/api/web-book/reveal", json={"path": str(target_dir)})
            check(reveal_dir.status_code == 200
                  and reveal_dir.json().get("folder") == str(target_dir.resolve()),
                  "对目录直接打开该目录")
            missing_path = client.post("/api/web-book/reveal",
                                       json={"path": str(TMP / "no-such-file.epub")})
            check(missing_path.status_code == 400, "不存在的路径明确报错")
            empty_path = client.post("/api/web-book/reveal", json={"path": ""})
            check(empty_path.status_code == 400, "空路径明确报错")

            def denied(folder, select=False):
                raise PermissionError("拒绝访问")

            web_book._launch_explorer = denied
            denied_resp = client.post("/api/web-book/reveal", json={"path": str(exported)})
            check(denied_resp.status_code == 200
                  and denied_resp.json().get("opened") is False
                  and denied_resp.json().get("folder") == str(exported.parent),
                  "环境不允许打开文件管理器时返回文件夹路径而不是失败")
        finally:
            web_book._launch_explorer = original_launch

        # A limited account cannot write into Documents/Desktop. The error must
        # point at the browser picker instead of a bare WinError 5.
        original_copy = web_book.shutil.copy2

        def denied_copy(src, dst, *a, **k):
            raise PermissionError("[WinError 5] 拒绝访问")

        web_book.shutil.copy2 = denied_copy
        try:
            denied_export = client.post("/api/web-book/export", json={
                "source": epub_path, "target": str(TMP / "denied.epub"), "overwrite": True})
            check(denied_export.status_code == 400
                  and "选择位置保存" in denied_export.text,
                  f"无写入权限时提示改用浏览器选择位置：{denied_export.text[:100]}")
        finally:
            web_book.shutil.copy2 = original_copy

        download = client.get("/api/web-book/download", params={"source": epub_path})
        check(download.status_code == 200 and download.content[:2] == b"PK",
              "浏览器下载返回 EPUB 内容")
        check("epub" in (download.headers.get("content-type") or ""),
              "下载响应类型为 EPUB")
        blocked = client.get("/api/web-book/download", params={"source": str(ROOT / "run.py")})
        check(blocked.status_code == 400, "下载同样限制在生成的网页书目录内")

        html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
        js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
        for token in ('id="webUrl"', 'id="btnWebScan"', 'id="btnWebImport"',
                      'id="webChapters"', 'id="webUseModel"', 'id="webTitle"',
                      'id="navWeb"', 'id="viewWeb"', 'id="webExportSource"',
                      'id="webExportPath"', 'id="btnWebExportSave"',
                      'id="btnWebExportDownload"', 'id="btnWebExportOpen"',
                      'id="btnWebExportPicker"', 'id="btnWebExportCopyPath"',
                      'id="webImportProject"'):
            check(token in html, f"界面包含 {token}")
        check(html.index('id="navTemplates"') < html.index('id="navWeb"')
              and html.index('id="navWeb"') < html.index('id="navConnect"'),
              "网页书导入按钮位于模板编辑器与连接与模型之间")
        check(html.index('id="webUrl"') > html.index('id="viewWeb"')
              and html.index('id="webUrl"') < html.index('id="viewConnect"'),
              "网页书导入界面位于独立视图，不再占用工作台侧栏")
        for token in ("function scanWebBook", "function importWebBook",
                      "function loadWebBooks", "function saveWebExport",
                      "function downloadWebExport", "function openWebExportFolder",
                      "function saveWebExportPicker", "function copyWebExportFolder",
                      "showSaveFilePicker", "/api/web-book/reveal", "/api/web-book/discover",
                      "/api/web-book/import", "/api/web-book/export",
                      "/api/web-book/download", "/api/web-book/books"):
            check(token in js, f"前端包含 {token}")
        check("父模板" not in html and "父模板" not in js,
              "旧表述「父模板」已从界面移除")
        check("母模板" in html and "母模板" in js, "界面统一改用「母模板」")
    finally:
        server.shutdown()

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "web discovery / order / kinds / notes / "
                                           "epub / import / export / api / ui / rename"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
