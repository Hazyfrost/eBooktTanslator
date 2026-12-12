"""Verify outline-driven translation, factual doubts, translator notes and UI rules.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_outline.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-outline-"))))

from app import config, epub_io, facts, outline, rules, store  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402


def check(failures: list[str], ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        failures.append(label)


def _second_sample() -> Path:
    src = Path(tempfile.mkdtemp(prefix="et-ol2-")) / "book.epub"
    build(src)
    return src


def main() -> int:
    failures: list[str] = []
    src = Path(tempfile.mkdtemp(prefix="et-ol-src-")) / "book.epub"
    build(src)
    ms, _ = import_book(src)
    book = ms.book_id
    p = Pipeline(book)

    # ---- 1. three-layer outline ------------------------------------------
    info = p.prepare()
    data = outline.load(book)
    chapters = data.get("chapters", [])
    check(failures, info["chapters"] >= 2 and len(chapters) == info["chapters"],
          "按章节生成章卡，非固定长度切块")
    check(failures, all(c.get("title_contract", {}).get("questions") for c in chapters),
          "每章先生成标题预期卡（承诺要回答的问题）")
    check(failures, all(c.get("points") for c in chapters),
          "按标题预期卡提取了章内重点")
    short_docs = {d.doc_id for d in ms.documents
                  if d.doc_id != "@opf" and d.units
                  and not any(u.kind != "heading" and len(u.source_plain().strip()) > 30
                              for u in d.units)}
    check(failures, all(c.get("points") and c.get("unfulfilled")
                        for c in chapters if c["doc_id"] in short_docs),
          "目录/短文本章节仍生成可溯源要点并标注需人工核查")
    check(failures, all(str(p.get("answers", "")).strip()
                        for c in chapters for p in c["points"]),
          "每条要点标注所回应的标题预期")
    check(failures, all(c.get("steps") for c in chapters), "章卡含论证步骤")
    check(failures, bool(data.get("book", {}).get("thesis")), "章卡综合出全书核心命题")
    check(failures, isinstance(data.get("book", {}).get("argument_chain"), list),
          "全书卡含章间论证主线")
    ids_ok = all(
        all(ms.unit(uid) for uid in (pt.get("unit_ids") or []))
        for c in chapters for pt in c.get("points", []) if pt.get("unit_ids")
    )
    check(failures, ids_ok, "每条要点可溯源到真实 unit_id")
    check(failures, isinstance(data.get("index"), dict) and len(data["index"]) >= 1,
          "建立概念到 unit_id 的倒排索引")
    check(failures, len(data.get("key_units", [])) >= 1, "按参数标记了重点句")
    check(failures, data.get("generated_by") == "fallback",
          "无密钥时使用可解释的降级大纲并标注来源")

    # ---- 2. outline card + graded recall ---------------------------------
    from app import context
    from app.glossary import entries
    settings = store.load_settings(book)
    items = entries(settings, ms)
    target = next(u for u in ms.all_units() if u.doc_id != "@opf" and not u.is_blank())
    bundle = context.context_bundle(ms, target, items, settings)
    check(failures, bool(bundle.get("outline_book")) and bool(bundle.get("outline_chapter")),
          "翻译时注入压缩大纲卡而非整段原文")
    check(failures, "previous" not in bundle and "related" not in bundle and "next" not in bundle,
          "默认不再逐段携带上/下段原文与全书相关段落")
    check(failures, isinstance(bundle.get("recall_hit"), bool), "分级回查判定已启用")
    sys_txt = rules.system_prompt(settings, "")
    check(failures, "不是改写依据" in sys_txt and "以原文为准" in sys_txt,
          "提示词明确大纲只用于消歧、不得据以改写")
    check(failures, "outline_patch" in sys_txt and "fact_issues" in sys_txt,
          "提示词允许重点句提交大纲修订与事实疑点")

    # ---- 3. editing, versions and opinions -------------------------------
    v0 = data["version"]
    edited = outline.edit(book, {"book": {"thesis": "（测试）核心命题已修订"},
                                "chapters": [], "reason": "验证用编辑"})
    check(failures, edited["version"] == v0 + 1 and edited["diff"]["book_thesis_changed"],
          "用户编辑大纲生成新版本与 diff")
    op = outline.opinion(book, "第三章漏了对价值形式的反驳", "", p.adapter)
    check(failures, op["applied"] is False and len(op["patches"]) >= 1,
          "对大纲提意见只生成待确认建议，不自动生效")
    applied = outline.apply_patches(book, op["patches"])
    check(failures, applied["applied"] >= 1 and applied["version"] > edited["version"],
          "用户确认后合并为新版本并列出受影响单元")

    # ---- 4. factual doubts: traceable, no adjudication -------------------
    bad = facts.add_many(book, ms, [
        {"unit_id": target.unit_id, "kind": "external_claim", "basis_unit_ids": [],
         "strength": "book_internal", "suggested_note": "这是模型臆造的注文"},
        {"unit_id": "does-not-exist", "kind": "typo", "basis_unit_ids": [target.unit_id]},
    ], outline.load(book)["version"])
    check(failures, bad["added"] == 0, "无依据／不存在的疑点被过滤")
    good = facts.add_many(book, ms, [{
        "unit_id": target.unit_id, "kind": "internal_conflict",
        "source_excerpt": "1844 and 1967", "basis": "同段年份相隔 123 年",
        "basis_unit_ids": [target.unit_id], "strength": "book_internal",
        "suggested_note": "此处年份可能为排印差异，请核对原书。",
    }], outline.load(book)["version"])
    check(failures, good["added"] == 1, "有书内依据的疑点被保留")
    ext = facts.add_many(book, ms, [{
        "unit_id": target.unit_id, "kind": "external_claim", "basis_unit_ids": [target.unit_id],
        "basis": "涉及版本差异", "strength": "book_internal", "suggested_note": "不该自动生成",
    }], outline.load(book)["version"])
    check(failures, ext["added"] == 1, "外部史实类疑点只作为待人工核查登记")
    all_items = facts.load(book)["items"]
    external = next(x for x in all_items if x["kind"] == "external_claim")
    check(failures, external["needs_review"] and not external["suggested_note"],
          "外部史实类不生成建议注文、不自动裁决")

    # ---- 5. translate, then human decisions -------------------------------
    task = p.run_full(resume=True)
    check(failures, task["state"] == "done", "大纲驱动下整书翻译完成")
    check(failures, int(p.ms.usage.get("recall_hits", 0)) >= 1,
          "分级回查在翻译中确实触发并被统计")
    before = {u.unit_id: u.translation_plain() for u in p.ms.all_units() if u.translation}
    facts.programmatic(ms, book, outline.load(book)["version"])
    st0 = facts.public(book)["stats"]
    internal = next((x for x in facts.load(book)["items"]
                     if x["kind"] == "internal_conflict" and x["status"] == "pending"), None)
    check(failures, internal is not None, "存在待人工决定的书内疑点")
    if internal:
        facts.decide(book, internal["id"], "ignored")
        check(failures, facts.public(book)["stats"]["ignored"] >= 1, "「忽略」不产生译者注")
        facts.decide(book, internal["id"], "annotated", "此处年份差异请核对原书版本。")
        check(failures, facts.public(book)["stats"]["annotated"] == 1, "逐条确认后才加译者注")
        check(failures, all(v == before[k] for k, v in
                            {u.unit_id: u.translation_plain() for u in p.ms.all_units()
                             if u.translation}.items() if k in before),
              "事实疑点处理不改动任何译文")

    # ---- 6. export: notes only when confirmed, outline never exported ----
    notes = facts.annotated_notes(book)
    rep = p.export("大纲验证.epub")
    check(failures, rep["ok"], "导出结构校验通过")
    check(failures, rep["translator_notes"]["confirmed"] == len(notes) and
          rep["translator_notes"]["in_export"] == len(notes) and rep["translator_notes"]["match"],
          "已确认加注数等于导出物中的独立译者注数")
    check(failures, rep["verify"]["note_links"] == rep["verify"]["valid_links"],
          "译者注未破坏正文与注释跳转")
    check(failures, not rep["outline"]["outline_leak"], "导出 EPUB 中不含大纲文件")
    path = Path(rep["export_path"])
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        blob = "\n".join(zf.read(n).decode("utf-8", "ignore")
                         for n in names if n.lower().endswith((".xhtml", ".opf", ".json")))
    check(failures, not any("outline.json" in n or "facts.json" in n for n in names),
          "导出包不含 outline.json / facts.json")
    thesis = outline.load(book)["book"].get("thesis", "")
    check(failures, bool(thesis) and thesis not in blob and "全书卡" not in blob,
          "导出物不含大纲正文")
    check(failures, "〔译者注：" in blob and "data-et-translator-note" in blob,
          "译者注以可识别的独立元素写入")
    read_back = epub_io.read_exported_units(path)
    leaked = [v for v in read_back["units"].values() if "〔译者注：" in v]
    check(failures, not leaked, "重新导入时译者注不会被误当作译文")
    synced = p.sync_external(path)
    check(failures, synced["external_edit_count"] == 0,
          "译者注不触发误判的外部编辑回写")

    # A note whose unit is awaiting retranslation must still be written: all
    # five containers apply the same rule, so QA never reports a mismatch.
    note_uid = next(iter(notes), "")
    u = p.ms.unit(note_uid) if note_uid else None
    if u is not None:
        saved = u.translation
        u.translation = None
        partial = p.export("未译单元加注.epub")
        check(failures, partial["translator_notes"]["match"]
              and partial["translator_notes"]["in_export"] == len(notes),
              "单元待重译时其已确认译者注仍写入，五种格式计数一致")
        u.translation = saved
        store.save_manuscript(p.ms)

    # ---- 7. parameters: change does not rewrite existing translations ----
    p2 = Pipeline(book)
    s = store.load_settings(book)
    s.recall_sensitivity = "high"
    s.points_per_chapter = 8
    store.save_settings(book, s)
    od = outline.load(book)
    new_keys = outline.key_units(ms, od, s)
    od["key_units"] = new_keys
    od["params"] = outline.params(s)
    store.save_outline(book, od)
    after = {u.unit_id: u.translation_plain() for u in p2.ms.all_units() if u.translation}
    check(failures, before == after, "调整参数不自动重译已译单元")
    check(failures, outline.params(s)["recall_sensitivity"] == "high",
          "回查灵敏度可参数化调整")

    # ---- 7b. book-level outline analysis runs in parallel ----------------
    print("\n---------- 书级大纲并行 ----------")
    ms2, _ = import_book(Path(tempfile.mkdtemp(prefix="et-ol2-src-")) / "book.epub"
                         if False else _second_sample())

    class FakeLive:
        name = "fake-live"
        model = "fake-live"

        def __init__(self):
            self.lock = threading.Lock()
            self.active = 0
            self.max_active = 0
            self.calls = 0

        def complete(self, system, user, purpose="translate", timeout=None, max_tokens=None):
            with self.lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                self.calls += 1
            time.sleep(0.12)
            if purpose == "outline_title":
                payload = {"scope": "scope", "questions": ["q"], "expected_claims": ["c"],
                           "concepts": ["value", "capital"], "relation": "r"}
            elif purpose == "outline_extract":
                ids = re.findall(r"\[([A-Za-z0-9_\-]+)\]", user)
                payload = {"points": [{"text": "point", "unit_ids": ids[:1]}],
                           "steps": ["step"], "outside_title": [], "unfulfilled": []}
            else:
                payload = {"thesis": "fake thesis"}
            with self.lock:
                self.active -= 1
            return types.SimpleNamespace(payload=payload)

    fake = FakeLive()
    settings2 = TranslationSettings(source_language="en", concurrency=3)
    data2 = outline.build(ms2, fake, settings2)
    docs2 = [d for d in ms2.documents if d.doc_id != "@opf" and d.units]
    check(failures, len(data2.get("chapters", [])) == len(docs2),
          f"并行分析仍覆盖全部 {len(docs2)} 章")
    check(failures, [c["doc_id"] for c in data2.get("chapters", [])] == [d.doc_id for d in docs2],
          "并行结果保持原章节顺序")
    check(failures, fake.max_active >= 2,
          f"书级大纲确实并行（峰值并发 {fake.max_active}）")
    check(failures, all(c.get("points") for c in data2.get("chapters", [])),
          "每章仍有要点卡片")

    # ---- 8. UI conventions ----------------------------------------------
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    static_hints = re.findall(r'<p class="hint"([^>]*)>', html)
    check(failures, all("data-tip" in h for h in static_hints),
          "静态说明文本均折叠为小字标题加星号悬浮")
    check(failures, "setupTips()" in js and ".tipwrap" in css,
          "说明锚点支持悬浮与键盘聚焦")
    tips = (ROOT / "app" / "static" / "tips.js").read_text(encoding="utf-8")
    check(failures, 'src="/static/tips.js"' in html
          and html.index("tips.js") < html.index("app.js"),
          "悬浮说明先加载视口定位脚本")
    check(failures, "ETTips.bind" in js and "window.ETTips" in tips,
          "每个说明锚点创建时绑定定位逻辑")
    check(failures, "getBoundingClientRect" in tips and 'position = "fixed"' in tips
          and "innerWidth" in tips and "Math.min" in tips and "Math.max" in tips,
          "悬浮说明按窗口范围定位并夹紧到可视区")
    check(failures, "calc(100vw - 16px)" in css, "提示卡宽度不超过窗口")
    check(failures, all(x in html for x in ['id="btnSaveSettings"', 'id="btnSaveConn"'])
          and "saveimg" in js, "按用户要求保留保存按钮")
    check(failures, "function setupAutoSave()" in js and "saveConnection(true, true)" in js,
          "输入自动保存且密钥仅失焦写盘")
    check(failures, "force-open" not in js and "tipImagePolicy" not in js
          and 'data-tip="图片流程"' not in html.split('data-prep-pane="requirements"')[1].split('data-prep-pane="template"')[0],
          "翻译设置里的图片策略悬浮说明已删除")
    check(failures, "阶段 0 + 1" not in html, "标题旁不再显示阶段标签")
    check(failures, 'id="splash"' in html and "splash.png" in html
          and "finishSplash" in js and "splash-pop" in html
          and "#splash.leaving" in html,
          "启动时显示带弹跳与下滑退场的加载图")
    check(failures, "app-icon.png" in html and 'class="applogo"' in html
          and ".applogo" in css and (ROOT / "app" / "static" / "app-icon.png").is_file(),
          "应用图标显示在界面左上角")
    check(failures, (ROOT / "assets" / "app.ico").is_file()
          and (ROOT / "native_window" / "EbookTranslatorWindow.exe").is_file(),
          "启动器与原生窗口使用同一个应用图标")
    launcher = (ROOT / "launcher.py").read_text(encoding="utf-8")
    check(failures, "def open_app_window" in launcher and "--app=" in launcher
          and "user-data-dir" in launcher and "find_app_browser" in launcher,
          "启动器使用无标签页的应用窗口而不是默认浏览器")
    check(failures, "function uidChip" in js and "unit_snippets" in js
          and "reportSnippets" in js and "未译单元编号" in js
          and ".slice(0, 6)" in js and ".slice(0, 4)" in js and "four words" in js,
          "质量报告显示六字原文片段，完整段落进悬浮标题")

    # ---- 9. header / connection-page layout (user request) ----------------
    check(failures, "<h1>电子书翻译台</h1>" in html and "class=\"topcenter\"" in html,
          "标题为居中横排版的电子书翻译台")
    check(failures, "align-items:center" in css and "flex-direction:column" in css
          and ".topcenter" in css, "顶部区域整体居中纵排")
    check(failures, html.index("class=\"brand\"") < html.index("class=\"globaltabs\"")
          < html.index("class=\"topstatus\""), "加长的切换按钮位于标题下方")
    check(failures, ".gtab{flex:1" in css and "width:min(640px,100%)" in css,
          "两个切换按钮放大、等宽拉长并横排")
    check(failures, 'class="gtab-slider"' in html and ".gtab-slider" in css
          and "moveGlobalSlider" in js and "translateX(" in js
          and "cubic-bezier(.22,1,.36,1)" in css,
          "顶部页签有跟随选中项的滑动滑块")
    check(failures, ".gtab:hover" in css and "font-size:16.5px" in css
          and "#0F659C" in css,
          "顶部页签悬浮加深、选中后字号变大并呈高饱和蓝")
    check(failures, "function saveIndicatorHtml" in js and "save-spinner" in js
          and "save-check" in js and "save-burst" in js
          and "@keyframes save-debris" in css and "#E5484D" in css
          and "Math.max(0, 300" in js and ".35s" in css and ".33s" in css
          and "save-mark-slide" in css and "min-width:64px" in css,
          "自动保存指示器含红色转圈、对勾展开与碎屑动画")
    check(failures, 'id="status"' not in html
          and "S.llmModel = l.model" in js and 'id="sbModel"' in html
          and "statusDetailHtml" in js and "renderStatusDetail" in js,
          "顶部模型名已删除，模型只在底部状态栏与连接详情展示")
    check(failures, "<h2>连接详情</h2>" in html
          and 'id="connDetailTip"' in html
          and 'class="conn-detail"' in html
          and "<h2>说明</h2>" not in html
          and 'data-tip="联网与隐私"' not in html
          and "<h2>联网说明</h2>" not in html
          and "<h2>图片翻译说明</h2>" not in html,
          "连接页只保留直接显示的连接详情，其余悬浮小字已删除")
    check(failures, all(x not in html for x in
                        ["connSiteUrl", "connSiteTitle", "OpenRouter 站点 URL", "X-Title（可选）"])
          and all(x not in js for x in ["$(\"connSiteUrl\")", "$(\"connSiteTitle\")",
                                        "$(\"connStatusLine\")"]),
          "站点 URL / X-Title 字段与失效 DOM 引用已删除")

    result = {"ok": not failures, "failures": failures,
              "chapters": len(chapters), "index_terms": len(data.get("index", {})),
              "facts": st0, "translator_notes": len(notes),
              "recall_hits": p.ms.usage.get("recall_hits", 0)}
    print("result:", json.dumps(result, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
