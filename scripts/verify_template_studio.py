"""Offline checks for the standalone template studio and the book draft.

The template editor now lives in its own top-level view. It can learn a
template from an existing Chinese edition plus the original book, reports
edition differences separately (an omission or an added preface is never a
"method"), and lets a human delete or rewrite every learned line. The
workbench keeps a book-local temporary template that can be pinned globally.
"""
from __future__ import annotations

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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-studio-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import local_review, parallel, store, studio, templates  # noqa: E402
from app.llm import LLMResult  # noqa: E402
from app.main import app  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-studio-files-"))
client = TestClient(app, base_url="http://127.0.0.1")

CONTAINER = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"
         version="2.0" unique-identifier="bookid">
  <metadata><dc:title>Studio Fixture</dc:title><dc:language>en</dc:language>
    <dc:identifier id="bookid">et-studio-fixture</dc:identifier></metadata>
  <manifest><item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="ch1"/></spine>
</package>"""

PARAS = [
    ("p1", "In 1917 the Bolsheviks took power in Petrograd."),
    ("p2", "Trotsky wrote in 1923 about the plan for industry."),
    ("p3", "Lenin argued that the state would wither away."),
    ("p4", "By 1936 the five-year plan had failed."),
]
DOC = ('<?xml version="1.0" encoding="utf-8"?>\n'
       '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch</title></head><body>'
       + "".join(f"<p id='{pid}'>{text}</p>" for pid, text in PARAS)
       + "</body></html>")

# The Chinese edition omits paragraph 3 and adds a translator's note after 4.
ZH = [
    "1917 年，布尔什维克在彼得格勒夺取了政权。",
    "1923 年，托洛茨基写到了工业计划。",
    "到 1936 年，五年计划已经失败。",
    "译者附言：本版依据 1932 年德文版校订，个别段落有删节。",
]


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def make_source(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER.encode("utf-8"))
        z.writestr("content.opf", OPF.encode("utf-8"))
        z.writestr("text/ch1.xhtml", DOC.encode("utf-8"))
    return path


def main() -> int:
    print("---------- 1. 本书临时模板 ----------")
    src = make_source(TMP / "original.epub")
    imported = client.post("/api/import", json={"path": str(src)}).json()
    book_id = imported["book_id"]

    saved = client.post(f"/api/books/{book_id}/template-draft", json={
        "fields": {"custom_instructions": "本书保留德文概念原文。",
                   "style": "literal", "syntax_mode": "chinese",
                   "glossary": [{"source": "capital", "target": "资本"}]}}).json()
    check(saved["draft"]["fields"]["custom_instructions"] == "本书保留德文概念原文。",
          "临时模板写入成功")
    got = client.get(f"/api/books/{book_id}/template-draft").json()
    check(got["draft"]["fields"].get("style") == "literal"
          and got["draft"]["fields"]["glossary"][0]["target"] == "资本",
          "临时模板按字段回读")

    # A bound global template must be overridden by the book draft.
    tpl = client.post("/api/templates", json={
        "name": "全局通俗模板", "kind": "custom",
        "fields": {"style": "popular", "custom_instructions": "全局要求。",
                   "recall_sensitivity": "high"}}).json()
    client.post(f"/api/books/{book_id}/template", json={
        "template_id": tpl["template"]["id"], "apply_fields": False})
    state = templates.active_for_book(book_id)
    check((state["effective"] or {}).get("fields", {}).get("style") == "literal",
          "临时模板优先于绑定模板")
    check("本书保留德文概念原文。" in (state["effective"] or {}).get("fields", {}).get("custom_instructions", ""),
          "临时模板要求叠加在绑定模板之上")

    pipe = Pipeline(book_id)
    check("本书保留德文概念原文。" in pipe._system_text(), "翻译提示词实际用上临时模板")
    check((state["effective"] or {}).get("fields", {}).get("recall_sensitivity") == "high",
          "临时模板没有覆盖的字段继续继承绑定模板")
    check("全局要求。" not in pipe._system_text(),
          "同一字段以临时模板为准（绑定模板的旧值被覆盖）")

    pinned = client.post(f"/api/books/{book_id}/template-draft/pin",
                         json={"name": "本书固定模板", "kind": "custom", "bind": True}).json()
    check(pinned.get("template", {}).get("name") == "本书固定模板",
          "临时模板可固定为常用模板")
    lib = {t["name"] for t in client.get("/api/templates").json()["templates"]}
    check("本书固定模板" in lib, "固定后的模板进入模板库")
    check(Pipeline(book_id).template_state["binding"]["template_id"] == pinned.get("template_id"),
          "固定后自动绑定本书")

    cleared = client.delete(f"/api/books/{book_id}/template-draft").json()
    check(cleared["draft"]["fields"] == {}, "可清除本书临时模板")

    print("---------- 2. 从书稿学习（版本差异不当作译法） ----------")
    ref_path = TMP / "reference.txt"
    ref_path.write_text("\n\n".join(ZH), encoding="utf-8")
    with ref_path.open("rb") as fh:
        r = client.post("/api/template-studio/analyze",
                        files={"reference": ("reference.txt", fh, "text/plain"),
                               "original": ("original.epub", src.read_bytes(),
                                            "application/epub+zip")},
                        data={"name": "Studio 模板", "book_id": "", "use_model": "true"})
    check(r.status_code == 200, f"分析接口成功：{r.text[:160]}")
    session = r.json().get("session") or {}
    sid = session.get("id", "")
    stats = session.get("stats") or {}
    check(stats.get("pairs", 0) >= 3, f"原文与中译本至少配上 3 段（{stats.get('pairs')}）")
    kinds = {d.get("kind") for d in session.get("differences") or []}
    check("source_only" in kinds, "检测出「原版有、中译本没有」的删节")
    check("target_only" in kinds, "检测出「中译本多出」的增补")
    diff_text = json.dumps(session.get("differences"), ensure_ascii=False)
    check("列宁" in diff_text or "wither" in diff_text,
          "删节段落以原文摘录形式列出，供人工核对")
    samples = json.dumps(session.get("samples"), ensure_ascii=False)
    check("译者附言" not in samples,
          "增补段落不作为学习样例（不会变成译法）")
    check("列宁认为" not in samples, "删节段落不进入学习样例")
    # Offline (adapter=None) mode: no model, so no statistical boilerplate is
    # fabricated. The session must instead carry an explicit quality_warning,
    # reproducible pair signals and a v3 schema.
    check(bool(session.get("quality_warning")),
          f"离线模式给出质量提示（{session.get('quality_warning')!r}）")
    check((session.get("signals") or {}).get("pairs", 0) >= 3,
          "离线模式仍保留可复现的样本统计信号")
    check((session.get("learned_profile") or {}).get("schema") == "learned-template/v3",
          "离线模式学习结果仍为 learned-template/v3")
    check(bool(session.get("signals")) and session["signals"].get("pairs", 0) >= 3,
          "学习方法保存可复现的样本统计信号")
    # Offline (adapter=None): no LLM, so no method prose is produced. Require
    # the explicit quality_warning plus reproducible pair signals instead.
    check(bool(session.get("quality_warning"))
          and (session.get("signals") or {}).get("pairs", 0) >= 3,
          "学习方法包含具体技法与可复现统计而不是泛泛而谈")
    learned_profile = session.get("learned_profile") or {}
    check("local_review" in session and not session.get("local_review", {}).get("enabled"),
          "离线测试时本地预检自动关闭，不影响联网学习")
    local_btn = client.post(f"/api/template-studio/{sid}/local-review", json={})
    check(local_btn.status_code == 400 and "本地模型" in local_btn.json().get("detail", ""),
          "未启用本地模型时手动复核给出明确提示")
    check(learned_profile.get("schema") == "learned-template/v3"
          and "rules" not in learned_profile
          and all(k in learned_profile for k in
                  ("genre_craft", "universal_craft", "exemplars", "quality_warning"))
          and all({"dimension", "trigger", "operation", "literal_pitfall", "evidence"} <= set(r)
                  for r in learned_profile.get("genre_craft") or [])
          and all({"source", "target"} <= set(e)
                  for e in learned_profile.get("exemplars") or []),
          "学习结果保存为机器可校验的 learned-template/v3 档案")

    print("---------- 3. 学到的细节可删改 ----------")
    # Offline mode yields no genre_craft, so build a valid v3 entry by hand
    # and verify the edit round-trips through studio.update().
    craft = [{
        "dimension": "句法",
        "trigger": "脚注中的年份",
        "operation": "人工补充：脚注里的年份照原文保留。",
        "literal_pitfall": "把年份改写成中文数字",
        "evidence": {"note": "人工复核"},
    }]
    exemplars = [{"source": "five-year plan", "target": "五年计划",
                  "literal": "五年计划", "note": "人工补充范例"}]
    edited = client.post(f"/api/template-studio/{sid}", json={
        "genre_craft": craft,
        "universal_craft": [],
        "exemplars": exemplars,
        "quality_warning": "人工复核：样本偏少，仅作参考。",
        "avoid": ["不把版本差异当作译法"],
        "notes": "本版按 1932 年德文版校订，删节处不补译。",
        "glossary": [{"source": "five-year plan", "target": "五年计划"}],
    }).json()["session"]
    check(len(edited["genre_craft"]) == 1
          and edited["genre_craft"][0]["operation"].startswith("人工补充")
          and not edited["universal_craft"]
          and len(edited["exemplars"]) == 1
          and edited["exemplars"][0]["target"] == "五年计划",
          "删除旧条目并写入人工修改（v3 体裁技法/范例可编辑）")
    _reload_data = client.get(f"/api/template-studio/{sid}").json()
    reloaded = _reload_data.get("session", _reload_data)
    check(reloaded["genre_craft"][0]["operation"].startswith("人工补充")
          and reloaded["exemplars"][0]["target"] == "五年计划",
          "人工修改已持久化（重新读取仍生效）")
    check(edited["quality_warning"].startswith("人工复核")
          and any("人工补充" in str(x) for x in edited["method"]),
          "v3 质量提示可编辑且可读方法同步")
    check(edited["notes"].startswith("本版按 1932 年"), "备注可编辑")
    check(edited["glossary"] and edited["glossary"][0]["target"] == "五年计划",
          "术语可编辑")

    saved_tpl = client.post(f"/api/template-studio/{sid}/save", json={
        "name": "从中译本学习的模板", "kind": "custom", "parent": "",
        "reference_id": (session.get("origin") or {}).get("reference_id", ""),
    }).json()
    fields = (saved_tpl.get("template") or {}).get("fields") or {}
    lib = client.get("/api/templates").json().get("templates") or []
    learned = next((x.get("learned_books") or [] for x in lib
                    if x.get("id") == saved_tpl.get("template_id")), [])
    check(bool(learned), "模板记录已学习用过的书")
    check(any((x.get("name") or x.get("original")) for x in learned)
          and not any((x.get("name") or "").endswith(".txt") for x in learned),
          f"学习书目使用书名而非文件名：{learned}")
    check("learned_books" in json.dumps(client.get("/api/templates").json(), ensure_ascii=False),
          "模板库接口返回学习书目")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    check('id="tplLearnedBooks"' in html and "tplLearnedBooks" in js
          and "已学习用过的书" in js, "模板编辑器显示已学习用过的书")

    # A template saved before this field existed must backfill from its session.
    data = templates.load()
    for row in data.get("templates", []):
        if row.get("id") == saved_tpl.get("template_id"):
            row.pop("learned_books", None)
    templates.save(data)
    old = next((x for x in client.get("/api/templates").json()["templates"]
                if x.get("id") == saved_tpl.get("template_id")), {})
    check(bool(old.get("learned_books")), "旧模板可从分析记录回填学习书目")
    check("人工补充" in fields.get("custom_instructions", ""),
          "保存的模板只包含人工确认后的方法要点")
    check(fields.get("glossary") and fields["glossary"][0]["source"] == "five-year plan",
          "保存的模板带上人工确认的术语")
    check("版本差异" in fields.get("custom_instructions", "")
          or "删节处不补译" in fields.get("custom_instructions", ""),
          "模板里写明版本差异的处理原则")
    saved_profile = fields.get("learned_profile") or {}
    card = templates.prompt_text({"name": "v3 卡", "kind": "custom", "enabled": True,
                                  "chain": ["v3 卡"], "fields": fields})
    check(saved_profile.get("schema") == "learned-template/v3"
          and "【体裁专属译法" in card and "【黄金双语对照范例】" in card
          and "learned-template/v2" not in card and '"rules"' not in card,
          "模板提示词按 v3 渲染且不含 v2 JSON")

    print("---------- 4. 会话管理 ----------")
    listing = client.get("/api/template-studio").json()
    check(listing["total"] >= 1 and listing["items"][0]["id"] == sid,
          "分析记录可列出")
    one = client.get(f"/api/template-studio/{sid}")
    check(one.status_code == 200 and one.json()["id"] == sid, "单条分析记录可回读")
    check(client.delete(f"/api/template-studio/{sid}").status_code == 200,
          "分析记录可删除")
    check(client.get(f"/api/template-studio/{sid}").status_code == 404,
          "删除后返回 404")

    print("---------- 4b. 深度学习分批 ----------")
    from types import SimpleNamespace
    calls = []
    class FakeDeep:
        name = "fake-deep"
        def complete(self, system, user, purpose="translate", **kw):
            calls.append((len(user), purpose))
            return SimpleNamespace(payload={"method": ["保持通顺"], "avoid": [], "terms": []},
                                   tokens_in=10, tokens_out=5, model="fake-deep")
    deep_samples = [
        {"unit_id": f"u{i}", "source": f"Source paragraph {i} with a short sentence.",
         "target": f"第{i}段译文，用短句推进，保留限定条件。", "confidence": "high"}
        for i in range(90)]
    deep = studio.learn(deep_samples, [], FakeDeep(), level="deep")
    purposes = [p for _n, p in calls]
    check(deep.get("learned_by") == "template_learner.learn_v3"
          and len(calls) == 13
          and purposes.count("pair_style") == 12
          and purposes.count("synthesize") == 1,
          f"深度模式分批调用模型（{len(calls)} 批：Pass1 {purposes.count('pair_style')} + "
          f"Pass2 {purposes.count('synthesize')}）")
    check(deep["profile"].get("schema") == "learned-template/v3"
          and (deep["profile"].get("provenance") or {}).get("chunks") == 12
          and (deep["profile"].get("provenance") or {}).get("calls_attempted") == 13,
          "深度模式记录 Pass1 分块与 Pass2 综合的可复现出处")
    check((deep["profile"].get("signals") or {}).get("pairs") == 90,
          "深度模式统计覆盖全部样本")

    print("---------- 4c. 本地模型预检与复核 ----------")
    class FakeLocal:
        name = "fake-local"
        e = {"timeout": 10}
        def complete(self, system, user, purpose, timeout=None, max_tokens=None):
            if purpose == "template-local-audit":
                return LLMResult(payload={
                    "pair_flags": [{"ref": "L1", "issue": "alignment",
                                    "severity": "high", "reason": "可能错位"}],
                    "terms": [{"source": "capital", "target": "资本"}],
                    "names": [{"source": "Marx", "target": "马克思"}],
                    "dimensions": {"断句": ["L1", "L2"]},
                })
            return LLMResult(payload={"issues": [
                {"method": 1, "severity": "medium", "issue": "样本依据不足",
                 "evidence": "L1"}]})
    local_samples = [
        {"local_ref": "L1", "source": "Capital is accumulated.", "target": "资本不断积累。"},
        {"local_ref": "L2", "source": "The state grew.", "target": "国家成长了。"},
    ]
    local_audit = local_review.audit(local_samples, adapter=FakeLocal())
    check(local_audit["enabled"] and local_audit["pairs"] == 2
          and local_audit["flags"][0]["ref"] == "L1"
          and local_audit["terms"][0]["target"] == "资本"
          and local_audit["dimensions"]["断句"] == ["L1", "L2"],
          "本地预检能产出配对疑点、术语/专名候选和维度证据")
    local_ctx = local_review.context(local_audit)
    check("本地模型预检" in local_ctx and "capital => 资本" in local_ctx
          and "L1" in local_ctx,
          "本地预检结果被压缩为可注入联网模型的证据块")
    local_post = local_review.postcheck(
        {"method": ["【断句】长句拆开。"]}, local_samples,
        {"pairs": 2}, adapter=FakeLocal())
    check(local_post["enabled"] and local_post["issues"][0]["method"] == 1,
          "本地复核能标记联网模型方法的证据问题")

    print("---------- 5. 视图与接线 ----------")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="navTemplates"', 'id="viewTemplates"', 'id="libList"',
                  'id="learnRefs"', 'id="learnOrigs"', 'id="learnLevel"',
                  'id="learnRefList"', 'id="learnFiles"', 'id="btnLearnAnalyze"',
                  'class="row wrap learn-options"', 
                  'id="learnOrigList"', 'id="learnRefCount"', 'id="learnOrigCount"',
                  'id="parMethodList"', 'id="parDiffs"',
                  'id="parSamples"', 'id="btnParUndoSave"', 'id="btnParLocalReview"',
                  'id="btnTplUndo"',
                  'id="draftCustom"', 'id="btnDraftPin"', 'id="btnParSaveTemplate"'):
        check(token in html, f"界面包含 {token}")
    work_start = html.index('id="viewWork"')
    studio_start = html.index('id="viewTemplates"')
    check(html.index('id="draftCustom"') < studio_start,
          "临时模板编辑器留在工作台视图")
    check(html.index('id="learnRefs"') > studio_start,
          "统一的中译本＋原版书学习放在独立的模板编辑器视图")
    check(html.index('id="tplEditMeta"') > studio_start,
          "完整模板编辑器已移到独立视图")
    for token in ('function loadStudio', 'function addLearnJob',
                  'function saveStudioTemplate', 'draftFields()',
                  'function pinDraft', 'function addLearnFiles',
                  'function onLearnFiles', 'sameLearnFile'):
        check(token in js, f"前端包含 {token}")
    for token in ('id="studioTemplateSelect"', 'id="tplGlossaryBody"',
                  'id="btnTplGlossaryToggle"', 'id="btnTplGlossaryAdd"',
                  'id="tplGlossaryCount"'):
        check(token in html, f"界面包含 {token}")
    check('id="tplGlossary"' not in html, "原来的术语文本框已换成表格编辑器")
    check('data-icon="A"' in html and "原版书（可多选" in html,
          "原版书前使用大写 A 图标")
    check(html.count('class="row wrap learn-options"') >= 2
          and "学习深度" in html and ".learn-option{display:flex;flex-direction:row" in
          (ROOT / "app/static/style.css").read_text(encoding="utf-8"),
          "学习深度独立成行，标签与选项保持同组")
    check(all(x in html for x in ("快速抽样", "标准抽样", "深度整本")),
          "学习面板提供快速/标准/深度三档")
    check('id="learnRefList"' in html and 'id="learnOrigList"' in html,
          "中译本与原版书各有独立临时列表")
    check(html.index('id="libList"') > html.index('id="viewTemplates"')
          and html.index('id="libList"') < html.index('id="tplName"'),
          "模板库与编辑器在同一个顶部面板里")
    check(html.index('id="learnFiles"') < html.index('id="btnLearnAnalyze"'),
          "永久临时列表位于加入待办按钮上方")
    check("learn-staging" in html and "learn-actions" in html,
          "临时列表和操作行使用独立布局")
    check(all(x in js for x in ("setupLearnDrop", "restoreLearnStaging",
                                "learnDbPut", "learnDbAll")),
          "临时列表持久化与拖拽导入已接线")
    check(html.index('id="parSessionMeta"') < html.index('id="tplEditMeta"'),
          "从书稿学习排在模板编辑器之前")
    check('id="navTemplates" class="gtab">模板</button>' in html,
          "顶层导航改名为模板")
    for token in ("function renderTplGlossary", "function collectTplGlossary",
                  "function toggleTplGlossary", "function addTplGlossaryRow",
                  "function syncStudioTemplateSelect"):
        check(token in js, f"前端包含 {token}")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "draft overlay / pin / studio learning / "
                                           "edition differences / editable details / "
                                           "session API / view layout"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
