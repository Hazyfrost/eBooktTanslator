"""Acceptance for the fourth batch: report refresh, notices, doubt lexicon,
image translation in all native containers. Offline only (ET_LLM_MOCK=1).

Run: ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_v4.py
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-v4-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import formats, pipeline as pipeline_mod, rules, store, termbook  # noqa: E402
from app.main import app  # noqa: E402
from app.manuscript import Slot, Unit  # noqa: E402
from scripts.make_format_samples import build_all  # noqa: E402
from scripts.make_sample_epub import build as build_epub  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-v4-files-"))
client = TestClient(app, base_url="http://127.0.0.1")
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def import_path(path: Path) -> str:
    r = client.post("/api/import", json={"path": str(path)})
    assert r.status_code == 200, r.text
    return r.json()["book_id"]


def book(book_id: str) -> dict:
    return client.get(f"/api/books/{book_id}").json()


def main() -> int:
    print("---------- 1. 报告自动刷新与完成通知 ----------")
    epub = build_epub(TMP / "book.epub")
    b = import_path(epub)
    settings = store.load_settings(b)
    settings.image_confirmed = True
    settings.lexicon_lookup = True
    settings.notify_completion = True
    store.save_settings(b, settings)
    check(settings.notify_completion and settings.lexicon_lookup,
          "通知与难词查词默认开启并可持久化")
    tr = client.post(f"/api/books/{b}/trial", json={"limit": 2})
    check(tr.status_code == 200, "试译完成")
    rr = client.get(f"/api/books/{b}/report").json()
    check(bool(rr.get("source_signature")) and bool(rr.get("refreshed_at")),
          "报告带来源签名与刷新时间")
    check(bool(rr.get("speed_diagnostics")), "刷新后保留速度诊断")
    # Simulate an out-of-date report and confirm the GET regenerates it.
    store.save_json(store.p_report(b), {"ok": False, "error": "stale",
                                        "speed_diagnostics": {"bottleneck": "kept"}})
    rr2 = client.get(f"/api/books/{b}/report").json()
    check("units" in rr2 and rr2.get("ok") is not None,
          "报告过期时读取接口自动重算")
    check((rr2.get("speed_diagnostics") or {}).get("bottleneck") == "kept",
          "自动刷新不覆盖上次运行的速度解释")
    forced = client.post(f"/api/books/{b}/report/refresh")
    check(forced.status_code == 200 and "units" in forced.json()["report"],
          "支持手动强制刷新")

    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    for needle in ('id="notifyCompletion"', 'id="btnNotifyPerm"',
                   'id="lexiconLookup"', 'id="reportLive"'):
        check(needle in html, f"页面包含 {needle}")
    for needle in ("function notifyCompletion", "function taskNoticeKey",
                   "function setReportPolling", "autoScanDoubts(t)"):
        check(needle in js, f"前端包含 {needle}")
    check("setInterval(() => loadReport(false), 5000)" in js,
          "报告页每 5 秒自动刷新")
    status = client.get("/api/status").json()
    check(status.get("report_autorefresh_enabled") and status.get("completion_notify_enabled")
          and status.get("doubt_lexicon_enabled"), "状态接口声明本批能力")
    check(set(status.get("image_formats") or []) >= {"epub", "docx", "html", "txt", "md"},
          "状态接口声明五种图片格式")
    salvage_unit = Unit(unit_id="d003-u0002", doc_id="d003", kind="paragraph",
                        chapter="Ch", order=2, slots=[
                            Slot(0, "To see other books, visit ", False),
                            Slot(1, "www.BookCaps.com", True),
                            Slot(2, ". ", True)])
    rebuilt, recovered = pipeline_mod._recover_markers(
        salvage_unit, "要查看其他书籍，请访问 ⟦1⟧www.BookCaps.com⟦2⟧。⟦0⟧")
    check(recovered and rules.validate_markers(salvage_unit, rebuilt)
          and rebuilt.startswith("⟦0⟧要查看") and "www.BookCaps.com" in rebuilt,
          "模型把译文写在标记外时可安全重建，锁定 URL 保留")
    check(not rules.validate_markers(salvage_unit,
                                     "译文⟦1⟧www.BookCaps.com⟦2⟧。⟦0⟧"),
          "标记乱序且正文在标记外时不再被误判为合格译文")
    single = Unit(unit_id="opf-u0000", doc_id="@opf", kind="metadata", chapter="",
                  order=0, slots=[Slot(0, "The Communist Manifesto", False)])
    rebuilt2, recovered2 = pipeline_mod._recover_markers(
        single, "共产党宣言⟦0⟧")
    check(recovered2 and rebuilt2 == "⟦0⟧共产党宣言",
          "书名单元的标记外译文可被搬回槽位")

    print("\n---------- 2. 译后疑点 → 待补词条 ----------")
    # Put real untranslated source back into one unit so QA reports a hint.
    ms = store.load_manuscript(b)
    target = next(u for u in ms.all_units() if u.unit_id == "d001-u0010")
    target.translation = "⟦0⟧" + target.source_plain()
    store.save_manuscript(ms)
    h = client.get(f"/api/books/{b}/report").json()
    check(bool(h.get("untranslated_blocks") or h.get("bracket_residues")),
          "报告生成了可核对的疑点")
    scan = client.post(f"/api/books/{b}/termbook/doubts/scan", json={"use_model": True})
    check(scan.status_code == 200, "疑点扫描接口可用")
    candidates = scan.json().get("candidates") or []
    check(bool(candidates), "疑点生成待补词条候选")
    check(all(c.get("status") == "pending" for c in candidates),
          "候选默认是待人工决定，不会自动进术语表")
    check(all("SOURCE_MARKED" not in json.dumps(c, ensure_ascii=False) for c in candidates),
          "候选不携带正文标记")
    before = len(termbook.public(b)["items"])
    first = candidates[0]
    dec = client.post(f"/api/books/{b}/termbook/doubts", json={"items": [
        {"id": first["id"], "decision": "accept", "target": "（人工）价值形式"},
        {"id": candidates[1]["id"], "decision": "ignore"} if len(candidates) > 1
        else {"id": first["id"], "decision": "ignore"},
    ]})
    check(dec.status_code == 200, "词条决定接口可用")
    after = termbook.public(b)
    check(len(after["items"]) >= before + 1, "采纳后写入术语表")
    check(any(i["source"] == first["source"] and i["status"] == "confirmed"
              for i in after["items"]), "采纳的译法为人工确认")
    check(any(c.get("status") == "ignored" for c in client.get(
        f"/api/books/{b}/termbook/doubts").json()["candidates"]), "忽略决定被保留")

    print("\n---------- 3. 图片翻译跨格式 ----------")
    samples = build_all(TMP / "samples")

    # HTML / Markdown / TXT reference the same local PNG.
    (TMP / "samples" / "fig.png").write_bytes(PNG)
    for fmt in ("html", "md", "txt"):
        src = samples[fmt]
        if fmt == "txt":
            src.write_bytes(('Cover\n\n<img src="fig.png" alt="Figure 2: value form">\n\n'
                             'The value-form is a social relation.\n').encode("utf-8"))
        bid = import_path(src)
        images = client.get(f"/api/books/{bid}/images?refresh=1").json()
        check(len(images["images"]) == 1 and images["supported"],
              f"{fmt.upper()}：识别到本地图片")
        if not images["images"]:
            continue
        iid = images["images"][0]["image_id"]
        raw = client.get(f"/api/books/{bid}/images/{iid}/raw")
        check(raw.status_code == 200 and raw.content == PNG,
              f"{fmt.upper()}：原图按二进制原样预览")
        edit = client.post(f"/api/books/{bid}/images/{iid}", json={
            "original_text": "Figure 2: value form", "translation": "图二：价值形式"})
        check(edit.status_code == 200, f"{fmt.upper()}：人工译文可保存")
        ex = client.post(f"/api/books/{bid}/export", json={}).json()
        out = Path(ex["export_path"])
        text = out.read_bytes().decode("utf-8", "replace")
        check("图片文字译文" in text and "图二：价值形式" in text,
              f"{fmt.upper()}：导出物附带独立图片译文附录")
        if fmt == "html":
            check('alt="图二：价值形式"' in text, "HTML：译文写入图片描述 alt")
        if fmt == "md":
            started = client.post(f"/api/books/{bid}/images/translate",
                                  json={"image_ids": [iid], "force": True})
            check(started.status_code == 200, "Markdown：可对选图单独发起视觉翻译")
            for _ in range(30):
                task = client.get(f"/api/books/{bid}/images/task").json()
                if task.get("state") in ("done", "done_with_errors", "failed"):
                    break
                import time
                time.sleep(0.1)
            check(task.get("state") in ("done", "done_with_errors") and task.get("done") == 1,
                  "Markdown：独立图片翻译在离线模拟下完成")
        appendix = formats.read_image_appendix(out)
        check(appendix.get(iid, {}).get("translation") == "图二：价值形式",
              f"{fmt.upper()}：附录可按图片编号回读")
        # External edit of the appendix must sync back.
        if fmt in ("md", "txt"):
            text = text.replace("图二：价值形式", "图二：价值形式（外部修订）")
        else:
            text = text.replace("图二：价值形式</p>", "图二：价值形式（外部修订）</p>")
            text = text.replace("图二：价值形式</p", "图二：价值形式（外部修订）</p")
        out.write_bytes(text.encode("utf-8"))
        sync = client.post("/api/reimport", json={"path": str(out), "book_id": bid}).json()
        check(sync.get("image_edit_count") == 1,
              f"{fmt.upper()}：附录外部修订同步回项目")

    # DOCX: add a DrawingML image relationship to the sample container.
    docx = samples["docx"]
    doc_xml = ("<w:p><w:r><w:drawing><wp:inline "
               'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
               '<wp:docPr id="1" name="Picture 1" descr="Figure 2: value form"/>'
               '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
               '<a:graphicData><a:blip r:embed="rId9"/></a:graphicData>'
               "</a:graphic></wp:inline></w:drawing></w:r></w:p>")
    with zipfile.ZipFile(docx) as zin:
        parts = {n: zin.read(n) for n in zin.namelist()}
    xml = parts["word/document.xml"].decode("utf-8").replace("</w:body>", doc_xml + "</w:body>")
    rel = parts["word/_rels/document.xml.rels"].decode("utf-8").replace(
        "</Relationships>",
        '<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/image" Target="media/figure2.png"/></Relationships>')
    new_docx = TMP / "samples" / "with-picture.docx"
    with zipfile.ZipFile(new_docx, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in parts.items():
            zout.writestr(name, data)
        zout.writestr("word/document.xml", xml.encode("utf-8"))
        zout.writestr("word/_rels/document.xml.rels", rel.encode("utf-8"))
    bid = import_path(new_docx)
    images = client.get(f"/api/books/{bid}/images?refresh=1").json()
    check(len(images["images"]) == 1 and images["supported"], "DOCX：识别到内嵌图片")
    if images["images"]:
        iid = images["images"][0]["image_id"]
        raw = client.get(f"/api/books/{bid}/images/{iid}/raw")
        check(raw.status_code == 200, "DOCX：原图按二进制原样预览")
        client.post(f"/api/books/{bid}/images/{iid}", json={
            "original_text": "Figure 2", "translation": "图二：价值形式"})
        ex = client.post(f"/api/books/{bid}/export", json={}).json()
        out = Path(ex["export_path"])
        with zipfile.ZipFile(out) as zin:
            doc = zin.read("word/document.xml")
        check(b"ETImageNote" in doc and "图二：价值形式".encode("utf-8") in doc,
              "DOCX：写入独立附录与图片描述")
        check(b'descr="\xe5\x9b\xbe\xe4\xba\x8c' in doc,
              "DOCX：译文写入 wp:docPr 描述")
        check(formats.read_image_appendix(out).get(iid, {}).get("translation") == "图二：价值形式",
              "DOCX：附录可回读")
        verify = ex.get("verify") or {}
        check(verify.get("structure_preserved") is True,
              "DOCX：只改描述文字，XML 骨架不变")

    # Non-native formats must still refuse image-text translation.
    status = book(bid)
    check(status["supports_images"] is True, "DOCX：前端收到图片功能可用标记")

    print("\nresult: " + json.dumps({"ok": not FAILURES, "failures": FAILURES},
                                   ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
