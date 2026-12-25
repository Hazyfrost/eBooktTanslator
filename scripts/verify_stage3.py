"""Stage 3 acceptance: en/fr/de, text-PDF quality gate, Calibre, MOBI/AZW3.

Offline by default (ET_LLM_MOCK=1). Real Calibre conversions are opt-out with
ET_STAGE3_CALIBRE=0; they never touch the user's data directory, use a temporary
ET_DATA_DIR and cost nothing but a few seconds of local CPU.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_stage3.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-stage3-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import (calibre, config, formats, glossary, languages, qa, rules,
                 store, termbook)  # noqa: E402
from app.llm import MockAdapter  # noqa: E402
from app.main import app  # noqa: E402
from app.pipeline import import_book  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build as build_epub  # noqa: E402

FAILURES: list[str] = []
SKIPS: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-stage3-files-"))
USE_CALIBRE = os.getenv("ET_STAGE3_CALIBRE", "1") != "0"

FR_TEXT = """# La valeur et la marchandise

La valeur d'usage de la marchandise ne se confond pas avec sa valeur d'échange.
Ce rapport social n'est jamais une propriété naturelle de la chose elle-même.
Le capital et la plus-value présupposent le procès de production (voir chapitre II).
Le travail abstrait est la substance de la valeur (cf. Marx, 1867, p. 42).
La forme-valeur n'épuise pas le rapport social mais en donne la forme d'apparence.
"""

DE_TEXT = """# Der Wert und die Ware

Der Gebrauchswert der Ware ist nicht mit ihrem Tauschwert zu verwechseln.
Dieses gesellschaftliche Verhältnis ist keine natürliche Eigenschaft der Sache.
Das Kapital und der Mehrwert setzen den Produktionsprozess voraus (siehe Kapitel II).
Die abstrakte Arbeit ist die Substanz des Werts (vgl. Marx, 1867, S. 42).
Die Wertform erschöpft das gesellschaftliche Verhältnis nicht, sondern gibt ihm
eine Erscheinungsform, die weder zufällig noch beliebig ist.
"""


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def skip(label: str) -> None:
    print("SKIP  " + label)
    SKIPS.append(label)


# --------------------------------------------------------------------------
# 1. language profiles
# --------------------------------------------------------------------------
def language_checks() -> None:
    check(tuple(languages.SUPPORTED) == ("en", "fr", "de", "ru", "ja", "it", "es"),
          "源语言为七种语言，目标语言固定简体中文")
    check("ne … pas" in languages.system_block("fr")
          and "Satzklammer" in languages.system_block("de")
          and "否定范围" in languages.system_block("en"),
          "三种语言的直译要点分别注入提示词")
    check("专业法语著作" in languages.term_system("fr")
          and "专业德语著作" not in languages.term_system("fr")
          and "最多 100 条" in languages.term_system("de"),
          "术语整理提示词随源语言切换，上限仍为 100 条")
    check("英文" not in rules.system_prompt(TranslationSettings(source_language="fr"), "")
          and "法语源文" in rules.system_prompt(TranslationSettings(source_language="fr"), ""),
          "翻译提示词不再把原文写死为英文")
    check("【源语言】德语" in rules.system_prompt(TranslationSettings(source_language="de"), ""),
          "德语书提示词声明源语言")

    fr = languages.term_pattern("cheval", "fr")
    check(bool(fr.search("les chevaux")), "法语 -al → -aux 形态可命中")
    de = languages.term_pattern("Wertform", "de")
    check(bool(de.search("Wertformen")) and bool(de.search("Wertform")),
          "德语变格词尾可命中")
    check(bool(languages.term_pattern("Straße", "de").search("Strasse")),
          "德语 ß / ss 正字法变体可命中")
    check(bool(languages.term_pattern("valeur d'usage", "fr")
               .search("valeur d'usage")) , "法语省音多词术语可命中")
    check(languages.numbers("1 000,5", "fr") == languages.numbers("1000.5", "en"),
          "法语空格千分位与英语小数点数值等价")
    check(languages.numbers("1.000,5", "de") == languages.numbers("1000.5", "en"),
          "德语句点千分位与英语小数点数值等价")
    check(languages.detect("La valeur de la marchandise est dans le rapport social que le capital")["suggested"] == "fr",
          "法语样本探测建议为 fr")
    check(languages.detect("Der Wert der Ware und das Kapital sind nicht mit dem")["suggested"] == "de",
          "德语样本探测建议为 de")
    check(MockAdapter("fr").DEMO_TERMS.get("valeur") == "价值"
          and MockAdapter("de").DEMO_TERMS.get("wert") == "价值"
          and MockAdapter("en").DEMO_TERMS.get("commodity") == "商品",
          "离线模拟术语按源语言切换")

    # Language-aware residual checks and recall triggers.
    check(bool(rules.untranslated_brackets("(dont la valeur)", "(dont la valeur)", [], "fr")),
          "法语括号内原文残留可被识别")
    check(not rules.untranslated_brackets("(dont la valeur)", "（其价值）", [], "fr"),
          "已翻译的法语括号不误报")
    check(bool(languages.recall_patterns("fr")["negation"].search("ne se confond pas"))
          and bool(languages.recall_patterns("de")["negation"].search("ist nicht mit")),
          "法语／德语否定触发分级回查")
    check(bool(languages.recall_patterns("de")["word"].findall("Wertformen")),
          "德语词索引正则覆盖变元音与复合词")

    # QA must not reference removed English-only constants.
    from app.manuscript import Manuscript, Document, Slot, Unit
    demo = Manuscript(book_id="qa-lang", title="t", source_epub="", opf_path="",
                      source_language="fr", documents=[Document(
                          doc_id="d000", path="x.md", units=[Unit(
                              unit_id="d000-u0000", doc_id="d000", kind="para",
                              chapter="x", order=0,
                              slots=[Slot(0, "La valeur 1 000,5 n'est pas le capital.")],
                              translation="⟦0⟧价值 1000.5 不是资本。")])])
    rep = qa.run_checks(demo, [])
    check(rep["ok"] and not rep["number_mismatch"],
          "语言感知 QA 可运行，法语数字格式不被误判为不一致")


# --------------------------------------------------------------------------
# 2. end-to-end French / German books
# --------------------------------------------------------------------------
def language_books(client: TestClient) -> None:
    for code, text, needle in (("fr", FR_TEXT, "法语源文"), ("de", DE_TEXT, "德语源文")):
        src = TMP / f"book_{code}.md"
        src.write_text(text, encoding="utf-8")
        r = client.post("/api/import", json={"path": str(src)})
        check(r.status_code == 200, f"{code.upper()}：Markdown 导入成功")
        if r.status_code != 200:
            continue
        bid = r.json()["book_id"]
        s = store.load_settings(bid)
        s.source_language = code
        s.image_confirmed = True
        store.save_settings(bid, s)
        from app.pipeline import Pipeline
        p = Pipeline(bid)
        check(p.ms.source_language == code, f"{code.upper()}：语言同步到 manuscript")
        p.ensure_termbook()
        tb = store.read_json(store.p_termbook(bid), {})
        check(tb.get("source_language") == code, f"{code.upper()}：术语表记录源语言")
        check(any("valeur" in str(it["source"]) or "wert" in str(it["source"])
                  for it in tb.get("items", [])),
              f"{code.upper()}：术语表条目来自该语言原文且真实命中")
        sys_prompt = rules.system_prompt(p.settings, "")
        check(needle in sys_prompt, f"{code.upper()}：提示词注入该语言直译要点")
        p.run_full(resume=True)
        report = store.read_json(store.p_report(bid), {})
        check(report.get("ok") is True, f"{code.upper()}：整书翻译与 QA 通过")
        exp = p.export(f"book_{code}_zh")
        check(exp.get("ok") is True and Path(exp["export_path"]).is_file(),
              f"{code.upper()}：同格式导出并校验通过")


# --------------------------------------------------------------------------
# 3. text-PDF quality gate
# --------------------------------------------------------------------------
def make_pdf(path: Path, kind: str) -> bool:
    try:
        import fitz
    except ImportError:
        return False
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    def line(y: float, text: str, size: float = 11.0) -> None:
        page.insert_text((60, y), text, fontsize=size, fontname="helv")

    if kind == "good":
        line(70, "Chapter One The Method", 20)  # heading: no punctuation, larger font
        body = [
            "The value form of the commodity is a social relation that must be",
            "understood as the expression of abstract labour in its historical",
            "determination and the capital relation cannot be reduced to a",
            "natural property of things, as the classical economists often",
            "assumed when they discussed exchange and the substance of value.",
            "This second paragraph does not end with terminal punctuation here",
            "and continues on the following line with a lowercase word again",
            "so that the repaired sentence is one single prose unit at the end.",
        ]
        y = 110.0
        for text in body:
            line(y, text)
            y += 17
        line(y + 8, "Table 1 | 1867 | 42 | 1913 | 42")  # table: legitimate no-punctuation break
        line(y + 30, "- First item without punctuation")
        line(y + 50, "A short verse line")
        line(y + 68, "Another short verse")
        line(y + 86, "One more short line")
        line(700, "1 See Marx, Capital, vol. I, p. 42.", 8)  # footnote
    elif kind == "gibberish":
        row = "xkq vztp mnlr bcdf ghjk qwrt zxpl kmnv bcdf strp"
        y = 80.0
        for _ in range(12):
            line(y, row)
            y += 20
    # "scan": no text layer at all
    doc.save(str(path))
    doc.close()
    return True


def pdf_checks(client: TestClient) -> None:
    from app.formats import pdf_io, pdf_quality as Q
    good, bad, scan = (TMP / f"pdf_{k}.pdf" for k in ("good", "gibberish", "scan"))
    if not all(make_pdf(p, k) for p, k in
               ((good, "good"), (bad, "gibberish"), (scan, "scan"))):
        skip("PyMuPDF 未安装，跳过文字型 PDF 质量门禁检查")
        return
    try:
        import fitz
    except ImportError:
        skip("PyMuPDF 未安装")
        return

    with fitz.open(str(good)) as doc:
        g = Q.analyze(doc)
    paras = [p.text for p in g["paragraphs"]]
    check(not g["blocked"], "正常文字型 PDF 通过质量门禁")
    check(g["repaired_breaks"] >= 2, "句末无标点且下一行小写的错误换行被修复")
    check(g["special_breaks_kept"] >= 3, "标题／表格／列表／诗歌／脚注等合法换行被保留")
    check(any("must be understood as the expression" in t for t in paras),
          "错误换行被合并成完整句子")
    check(any("Chapter One The Method" in t and "social relation" not in t for t in paras),
          "标题没有与正文误合并")
    check(any("Table 1 |" in t and "social relation" not in t for t in paras),
          "表格行没有与正文误合并")
    check(g["layout_counts"]["footnote"] >= 1 and g["layout_counts"]["heading"] >= 1,
          "版面分类识别出页脚小字与大字号标题")
    with fitz.open(str(bad)) as doc:
        b = Q.analyze(doc)
    check(b["blocked"] and "OCR" in b["reason"],
          "大量无意义词句被判定为 OCR 识别错误并阻断")
    with fitz.open(str(scan)) as doc:
        s = Q.analyze(doc)
    check(s["blocked"] and "扫描件" in s["reason"],
          "没有文字层的扫描件被阻断（不做 OCR）")

    # Import + API gate.
    r = client.post("/api/import", json={"path": str(good)})
    check(r.status_code == 200 and r.json().get("output_extension") == ".md",
          "文字型 PDF 作为输入，主导出切换为 Markdown")
    if r.status_code == 200:
        gbid = r.json()["book_id"]
        quality = store.read_json(store.p_pdf_quality(gbid), {})
        check(quality.get("pages") == 1 and not quality.get("blocked"),
              "质量报告写入项目并可在界面常显")
        check(store.load_manuscript(gbid).layout.get("input_format") == "pdf",
              "原输入格式记录在 manuscript.layout")
        settings = store.load_settings(gbid)
        settings.image_confirmed = True
        store.save_settings(gbid, settings)
        trial_ok = client.post(f"/api/books/{gbid}/trial", json={"limit": 1})
        check(trial_ok.status_code == 200, "质量合格的 PDF 可以正常试译")

    rb = client.post("/api/import", json={"path": str(bad)})
    check(rb.status_code == 200 and rb.json().get("pdf_quality", {}).get("blocked"),
          "乱码 PDF 导入时即明确告知用户")
    if rb.status_code == 200:
        bbid = rb.json()["book_id"]
        st = store.load_settings(bbid)
        st.image_confirmed = True
        store.save_settings(bbid, st)
        blocked = client.post(f"/api/books/{bbid}/trial", json={"limit": 1})
        detail = str(blocked.json().get("detail", ""))
        check(blocked.status_code == 400
              and ("OCR" in detail or "已停止翻译" in detail),
              "乱码 PDF 在翻译入口被明确拦截")
        override = client.post(f"/api/books/{bbid}/pdf-quality",
                               json={"block": False, "gibberish_threshold": 0.28,
                                     "repair_breaks": True})
        check(override.status_code == 200 and override.json()["settings"]["pdf_quality_block"] is False,
              "用户可显式关闭阻断并自行承担风险")
        allowed = client.post(f"/api/books/{bbid}/trial", json={"limit": 1})
        check(allowed.status_code == 200, "显式关闭阻断后才允许翻译")
        loosen = client.post(f"/api/books/{bbid}/pdf-quality",
                             json={"block": True, "gibberish_threshold": 0.9,
                                   "repair_breaks": True})
        check(loosen.status_code == 200
              and loosen.json()["quality"]["gibberish"]["threshold"] == 0.9,
              "阈值可调整并写入质量报告")
        tighten = client.post(f"/api/books/{bbid}/pdf-quality",
                              json={"block": True, "gibberish_threshold": 0.28,
                                    "repair_breaks": True})
        check(tighten.status_code == 200 and tighten.json()["quality"]["blocked"] is True,
              "调回原阈值后重新判定为阻断")
        again = client.post(f"/api/books/{bbid}/trial", json={"limit": 1})
        check(again.status_code == 400, "重新开启阻断后再次拦截")

    parsed, rep = pdf_io.parse(good)
    check(parsed.source_format == "md" and len(parsed.all_units()) >= 5
          and "pdf_quality" in rep and "paragraphs" not in rep["pdf_quality"],
          "PDF 解析生成规范化 Markdown 中间稿且报告可 JSON 序列化")


# --------------------------------------------------------------------------
# 4. Calibre / MOBI / AZW3
# --------------------------------------------------------------------------
def calibre_checks(client: TestClient) -> None:
    state = calibre.probe()
    r = client.get("/api/calibre")
    check(r.status_code == 200 and "status" in r.json(), "Calibre 全局配置端点可用")
    manual = client.post("/api/calibre", json={"path": str(TMP / "no-such-calibre")})
    check(manual.status_code == 200 and manual.json()["manual"] is True,
          "可手动填写 Calibre 安装目录")
    client.delete("/api/calibre")
    check(calibre.target_suffix("azw3") == ".azw3", "目标格式后缀映射正确")
    try:
        calibre.target_suffix("docx-not-real")
        good = False
    except Exception:
        good = True
    check(good, "未知转换目标被明确拒绝")
    drm = TMP / "drm.mobi"
    drm.write_bytes(b"TPZ\x00\x01" + b"protected mobi" * 10)
    check(calibre.looks_drm(drm), "DRM 标记被识别")
    try:
        from app.formats import mobi_io
        mobi_io.parse(drm)
        refused = False
    except ValueError:
        refused = True
    check(refused, "DRM 文件在解析前就被拒绝，不做任何绕过")

    st = client.get("/api/status").json()
    keys = {x["key"] for x in st["formats"]}
    check({"pdf", "mobi", "azw3"} <= keys and len(st["source_languages"]) == 7
          and "calibre" in st, "状态接口声明新格式、七种源语言与 Calibre 状态")
    check(formats.role("pdf") == "input-only" and formats.role("mobi") == "via-calibre"
          and formats.role("epub") == "native", "三种格式角色注册正确")

    if not state["installed"]:
        skip("本机没有 Calibre，跳过真实转换与 MOBI 导入导出")
        return
    if not USE_CALIBRE:
        skip("ET_STAGE3_CALIBRE=0，跳过真实转换")
        return
    src = TMP / "calibre_src.epub"
    build_epub(src)
    target = TMP / "calibre_src.mobi"
    conv = calibre.convert(src, "mobi", target)
    check(conv["ok"] and target.is_file() and target.stat().st_size > 0,
          "Calibre 真实生成 MOBI 派生文件")
    check("MOBI" in conv["warning"] or "目录" in conv["warning"],
          "转换结果带诚实的降级说明")
    check(conv["path"] != str(src), "派生文件不覆盖主文件")

    rr = client.post("/api/import", json={"path": str(target)})
    check(rr.status_code == 200 and rr.json().get("output_extension") == ".epub",
          "MOBI 经 Calibre 转 EPUB 后解析，主导出为 EPUB")
    if rr.status_code == 200:
        bid = rr.json()["book_id"]
        ms = store.load_manuscript(bid)
        check(ms.layout.get("input_format") == "mobi"
              and Path(ms.source_epub).name == "source.epub",
              "中间 EPUB 保存在项目内，导出重扫同一文件")
        from app.pipeline import Pipeline
        p = Pipeline(bid)
        p.settings.image_confirmed = True
        store.save_settings(bid, p.settings)
        p.run_full(resume=True)
        exp = p.export("mobi_book_zh")
        derived = exp.get("derived") or []
        check(exp.get("ok") is True and any(x["target"] == "mobi" for x in derived),
              "MOBI 输入导出后自动派生回同格式文件")
        main_dl = client.get(f"/api/books/{bid}/download")
        disp = str(main_dl.headers.get("content-disposition", ""))
        check(main_dl.status_code == 200 and ".epub" in disp and ".mobi" not in disp,
              "主下载按钮只给主导出文件，不会误取同目录的 Calibre 派生文件")
        listing = client.get(f"/api/books/{bid}/derived")
        check(listing.status_code == 200 and len(listing.json()["items"]) >= 1,
              "派生文件清单端点可用")
        if listing.json()["items"]:
            name = listing.json()["items"][0]["filename"]
            dl = client.get(f"/api/books/{bid}/derived/download?filename={name}")
            check(dl.status_code == 200 and len(dl.content) > 0,
                  "派生文件可下载")
            bad_dl = client.get(f"/api/books/{bid}/derived/download?filename=..%2Fsecret.txt")
            check(bad_dl.status_code == 404, "派生文件下载拒绝清单外路径")


# --------------------------------------------------------------------------
# 5. static UI / API conventions
# --------------------------------------------------------------------------
def ui_checks() -> None:
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    needed = ["sourceLanguage", "langNotice", "pdfQualityCard", "pdfQualityMsg",
              "pdfQualityBlock", "pdfThreshold", "pdfRepairBreaks", "calibreState",
              "calibrePath", "btnCalibreSave", "btnCalibreDetect",
              "exportFormat", "exportName", "btnExport", "importNotice"]
    check(all(f'id="{x}"' in html for x in needed), "阶段三界面控件齐全")
    check(all(f'$("{x}")' in js for x in
              ["sourceLanguage", "pdfQualityCard", "calibrePath", "exportFormat"]),
          "新增控件在前端逻辑中被引用")
    check("source_language: $(" in js and "pdf_quality_block: $(" in js
          and "renderExportFormats" in js and "target_format" in js,
          "自动保存负载包含语言／PDF，导出可选择目标格式")
    check('accept=".epub,.docx' in html and ".pdf,.mobi,.azw3" in html,
          "上传控件接受 PDF / MOBI / AZW3")
    check("<h2>连接详情</h2>" in html and 'id="connDetailTip"' in html
          and "<h2>说明</h2>" not in html,
          "连接页只保留直接显示的连接详情")
    check(".notice.warnbox" in css and "exportFormat" in html,
          "阻断提示与导出格式选择有可见样式")
    static_hints = re.findall(r'<p class="hint"([^>]*)>', html)
    check(all("data-tip" in h for h in static_hints),
          "所有静态说明仍折叠为小字标题加星号悬浮")
    check("function savePdfQuality" in js and "function loadCalibre" in js
          and "function renderPdfQuality" in js, "质量门禁与 Calibre 前端逻辑齐备")
    check("pymupdf" in (ROOT / "requirements.txt").read_text(encoding="utf-8").lower(),
          "PyMuPDF 已登记为项目依赖")


def main() -> int:
    client = TestClient(app, base_url="http://127.0.0.1")
    language_checks()
    language_books(client)
    pdf_checks(client)
    calibre_checks(client)
    ui_checks()
    print("\n========== 汇总 ==========")
    print("FAILURES:", len(FAILURES))
    if SKIPS:
        print("SKIPS:", len(SKIPS), "->", "; ".join(SKIPS))
    result = {"ok": not FAILURES, "failed": len(FAILURES),
              "items": FAILURES, "skipped": SKIPS, "data_dir": str(config.DATA_DIR)}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
