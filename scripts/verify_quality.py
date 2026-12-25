"""Acceptance for scoped trial + live progress, name lookup and speed diagnostics.

Offline by default (ET_LLM_MOCK=1): no API key, no network, no cost. Uses a
temporary ET_DATA_DIR so it never touches the user's real projects.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_quality.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-quality-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import (config, names, qa, rules, speed, store,  # noqa: E402
                 termbook)
from app.llm import LLMResult  # noqa: E402
from app.main import app, _translated_book_title  # noqa: E402
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app import pipeline as pipeline_mod  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build as build_epub  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-quality-files-"))
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def fake_ms(text: str, translation: str | None = None) -> Manuscript:
    u = Unit(unit_id="d000-u0000", doc_id="d000", kind="paragraph", chapter="Ch",
             order=0, slots=[Slot(0, text, False)], translation=translation)
    d = Document(doc_id="d000", path="d000.xhtml", title="Ch",
                 spine_order=0, units=[u])
    return Manuscript(book_id="names-test", title="T", source_epub="",
                      opf_path="", documents=[d])


def main() -> int:
    src = build_epub(TMP / "book.epub")
    r = client.post("/api/import", json={"path": str(src)})
    check(r.status_code == 200, "样例书导入成功")
    book = r.json()["book_id"]
    settings = store.load_settings(book)
    settings.image_confirmed = True
    store.save_settings(book, settings)

    # ---------------------------------------------------------------- 1. chapters
    print("\n-- 1. 章节范围 --")
    cr = client.get(f"/api/books/{book}/chapters")
    check(cr.status_code == 200, "章节列表端点可用")
    cdata = cr.json()
    chapters = cdata.get("chapters", [])
    doc_ids = [c["doc_id"] for c in chapters]
    check(len(chapters) >= 2 and "@opf" not in doc_ids, "章节列表排除 OPF 元数据单元")
    check(all({"pending", "translated", "units"} <= set(c) for c in chapters),
          "每章给出待译／已译／总数")
    check(cdata.get("current_doc_id") in doc_ids, "默认章节是待译起点而不是第一章硬编码")
    check(cdata.get("total_pending") == sum(c["pending"] for c in chapters),
          "全书待译数与章节求和一致")
    check(cdata.get("has_pending") is True, "新书有待译单元")

    p = Pipeline(book)
    first, second = doc_ids[0], doc_ids[1]
    progress_rows: list[dict[str, Any]] = []
    r1 = p.trial(2, progress=lambda u: progress_rows.append(dict(u)), doc_id=second)
    check(r1["scope"] == "chapter" and r1["doc_id"] == second,
          "试译可按 doc_id 限定到指定章节")
    check(bool(r1["samples"]) and all(s["doc_id"] == second for s in r1["samples"]),
          "试译样本全部来自指定章节")
    check(r1["selected"] == len(r1["samples"]), "返回本次实际选取的单元数")
    check(r1["total_pending"] >= len(r1["samples"]), "返回范围内待译总数而非本次上限")
    ms_after = store.load_manuscript(book)
    check(all(u.translation is None for u in ms_after.all_units()
              if u.doc_id == first and u.doc_id != "@opf"),
          "指定章节试译不会动其他章节")
    check(any(row.get("total") == len(r1["samples"]) for row in progress_rows),
          "试译开始时报告总数")
    check(progress_rows[-1].get("done") == len(r1["samples"]),
          "试译逐段报告已完成数")

    p2 = Pipeline(book)
    r2 = p2.trial(2, doc_id=second)
    done_ids = {s["unit_id"] for s in r1["samples"]}
    next_ids = {s["unit_id"] for s in r2["samples"]}
    check(not (done_ids & next_ids), "第二次试译不重译已完成单元")
    check(all(s["doc_id"] == second for s in r2["samples"]),
          "续译仍限定在同一章节")
    p3 = Pipeline(book)
    r3 = p3.trial(1, doc_id="")
    check(r3["scope"] == "book", "空 doc_id 表示全书范围")
    check(bool(r3["samples"]) and r3["samples"][0]["doc_id"] == first,
          "全书范围从第一个待译单元开始，而非文件开头")

    # ------------------------------------------------- 2. real-time trial progress
    print("\n-- 2. 试译实时进度 --")
    original_translate = pipeline_mod.Pipeline.translate_unit

    def slowed(self: Pipeline, unit: Any, extra_instruction: str = "") -> str:
        time.sleep(0.09)
        return original_translate(self, unit, extra_instruction)

    snapshots: list[dict[str, Any]] = []
    stop = threading.Event()

    def poller() -> None:
        while not stop.is_set():
            try:
                snapshots.append(dict(store.read_json(store.p_trial_task(book), {})))
            except Exception:
                pass
            time.sleep(0.01)

    pipeline_mod.Pipeline.translate_unit = slowed
    poll_thread = threading.Thread(target=poller, daemon=True)
    poll_thread.start()
    try:
        resp = client.post(f"/api/books/{book}/trial",
                           json={"limit": 3, "doc_id": first})
    finally:
        pipeline_mod.Pipeline.translate_unit = original_translate
        stop.set()
        poll_thread.join(timeout=2)
    check(resp.status_code == 200, "带 doc_id 的试译端点返回 200")
    check(resp.json().get("scope") == "chapter", "端点透传章节范围")
    check(any(s.get("kind") == "trial" and s.get("state") == "running"
              for s in snapshots), "试译期间 task.json 常显 running 状态")
    check(any(s.get("done", 0) > 0 and s.get("state") == "running"
              for s in snapshots), "试译期间实时更新已完成段数")
    check(any(s.get("elapsed_sec") for s in snapshots), "试译期间实时更新已耗时")
    final_task = store.read_json(store.p_trial_task(book), {})
    check(final_task.get("state") == "done" and final_task.get("kind") == "trial",
          "试译结束后任务标记为完成")
    check(bool(final_task.get("speed_bottleneck")), "试译任务带出速度瓶颈摘要")
    check(client.get(f"/api/books/{book}/trial/task").json().get("trial_running") is False,
          "试译进度端点回传是否仍在运行")
    check(store.load_task(book).get("kind") != "trial",
          "试译不写整书 task.json，避免新任务被误判为已完成")

    # ------------------------------------------------------------- 3. name lookups
    print("\n-- 3. 人名中文译名 --")
    cands = names.extract_candidates(
        "Stakhanov and Ricardo discussed the value-form with Hegel.", "en")
    check("Stakhanov" in cands, "能抽出 Stakhanov 这类拉丁人名")
    check("the" not in cands and "value-form" not in cands, "虚词与术语不会误判为人名")
    check("斯大林" in names.system_block() and "Stakhanov" in names.system_block(),
          "本地硬规则点名禁止 Stakhanov → 斯大林")
    off = TranslationSettings(names_lookup=False)
    offrow = names.lookup("Stakhanov", off, 0.1)
    check(offrow["status"] == names.STATUS_KEEP
          and offrow["origin"] == "disabled" and not offrow["target"],
          "关闭查证时一律保留拉丁原名")
    check(names.shape_rendering("Hegel", "格奥尔格·威廉·弗里德里希·黑格尔") == "黑格尔"
          and names.shape_rendering("Adam Smith", "亚当·斯密") == "亚当·斯密",
          "原文只写姓时不擅自补出名字，全名则保持全名")
    check(names.canonical_rendering("Ricardo") == "李嘉图"
          and names.canonical_rendering("Zzzqqxx") == "",
          "经典著作通行译法只覆盖已知人物，未知姓名不猜测")
    fixed = names._finalize({"source": "Ricardo", "target": "列卡度",
                             "status": names.STATUS_LOCKED, "origin": "enwiki",
                             "evidence": "英文维基跨语言链接"}, "Ricardo")
    check(fixed["target"] == "李嘉图" and "列卡度" in fixed["evidence"],
          "维基地区变体被校正为简体中文通行译法且保留依据")
    canonical_offline = names._finalize({"source": "Quesnay", "target": "",
                                         "status": names.STATUS_KEEP,
                                         "origin": "not_found", "evidence": ""},
                                        "Quesnay")
    check(canonical_offline["target"] == "魁奈"
          and canonical_offline["origin"] == "canonical",
          "断网时经典人物仍可用本机标准译法，未知姓名仍保留原文")
    unknown = names._finalize({"source": "Zzzqqxx", "target": "",
                               "status": names.STATUS_KEEP,
                               "origin": "not_found", "evidence": ""}, "Zzzqqxx")
    check(unknown["target"] == "" and unknown["status"] == names.STATUS_KEEP,
          "查不到的未知姓名一律保留拉丁原名")
    check("User-Agent" in (ROOT / "app" / "names.py").read_text(encoding="utf-8")
          and "WIKI_UA" in (ROOT / "app" / "names.py").read_text(encoding="utf-8"),
          "维基请求带合规 User-Agent（否则会被 403 拦截）")

    probe_calls: list[int] = []
    original_probe, original_mock = names.probe_wiki, names.connections.is_mock
    names.probe_wiki = lambda *a, **k: probe_calls.append(1) or True
    try:
        names.prepare("off-test", fake_ms("Stakhanov"),
                      list(fake_ms("Stakhanov").all_units()), off)
    finally:
        names.probe_wiki = original_probe
    check(not probe_calls, "关闭查证时不发出任何维基探测")

    msx = fake_ms("Stakhanov introduced a new method.", "⟦0⟧斯大林推广了新方法。")
    issues = names.audit(msx, "names-audit")
    check(any(i["kind"] == "wrong_person" and "斯大林" in i["detail"] for i in issues),
          "QA 能把 Stakhanov→斯大林 标为疑似张冠李戴")
    msy = fake_ms("Stalin met Stakhanov in 1935.", "⟦0⟧斯大林在 1935 年会见了斯达汉诺夫。")
    check(not any(i["kind"] == "wrong_person" for i in names.audit(msy, "names-audit")),
          "原文确有 Stalin 时不误报")
    check("name_issues" in qa.run_checks(msx, []), "报告包含人名疑似问题字段")
    check(qa.run_checks(msx, [])["ok"] is True,
          "人名疑似问题只作提示，不判为结构性失败")

    sp = rules.system_prompt(TranslationSettings(), "",
                             name_guard=names.system_block())
    check("Stakhanov" in sp and "不得凭印象" in sp, "硬规则注入 system_prompt")
    up = rules.user_prompt(msx.all_units()[0], {"chapter": "Ch"},
                           TranslationSettings(), "T", None, None,
                           name_hints=names.hints_text([
                               {"source": "Stakhanov", "target": "",
                                "status": names.STATUS_KEEP}]))
    check("必须原样保留拉丁原名" in up and "斯大林" not in up,
          "逐单元提示要求未核实人名保留原文")
    locked_hint = names.hints_text([
        {"source": "Stakhanov", "target": "斯达汉诺夫", "status": names.STATUS_LOCKED}])
    check("已核实" in locked_hint and "斯达汉诺夫" in locked_hint,
          "已核实译法以「必须采用」注入提示词")

    names.set_items("human-test", [{"source": "Stakhanov",
                                    "target": "斯达汉诺夫", "status": "locked"}])
    pub = names.public("human-test")
    row = next((x for x in pub["items"] if x["source"] == "Stakhanov"), {})
    check(row.get("status") == "locked" and row.get("origin") == "human"
          and row.get("target") == "斯达汉诺夫" and pub["locked"] == 1,
          "人工改写优先于联网结果并写入按书缓存")
    cleared = names.set_items("human-test", [{"source": "Stakhanov", "target": ""}])
    check(cleared["keep_original"] == 1, "清空译法即恢复保留原文，不删除正文里的词")
    refreshed = names.set_items("human-test", [{"source": "Stakhanov"}], refresh=True)
    check(not any(x["source"] == "Stakhanov" for x in refreshed["items"]),
          "重新查证会清除缓存条目而不是伪造译法")

    # Hard phase budget: unreachable sources must never make translation slower.
    original_lookup = names.lookup
    names.connections.is_mock = lambda: False
    names.probe_wiki = lambda *a, **k: False

    def stalled(name: str, settings: Any, timeout: float = 4.0,
                wiki_ok: bool = True) -> dict[str, Any]:
        time.sleep(1.2)
        return names._fallback_row(name, "", "test")

    names.lookup = stalled
    budget_ms = fake_ms("Stakhanov and Ricardo met Hegel in Berlin.")
    t0 = time.monotonic()
    try:
        _, bstats = names.prepare("budget-test", budget_ms,
                                  list(budget_ms.all_units()),
                                  TranslationSettings(names_lookup=True), timeout=1.0)
    finally:
        elapsed = time.monotonic() - t0
        names.lookup = original_lookup
        names.probe_wiki = original_probe
        names.connections.is_mock = original_mock
    check(elapsed <= bstats["budget_sec"] + 1.5,
          "整个人名查询阶段有硬超时，不会无限拖慢翻译")
    check(bstats["budget_sec"] >= names.MIN_PHASE_SEC and bstats["sec"] > 0,
          "速度统计记录本轮查询预算与真实耗时")
    budget_items = names.public("budget-test")["items"]
    check(len(budget_items) >= 1,
          "超时未查完的人名也落缓存，下一轮不会重复等待")

    # ---------------------------------------------------------- 4. speed breakdown
    print("\n-- 4. 翻译速度原因 --")
    rec = speed.Recorder()
    rec.add_request(LLMResult(payload={"text": "x"}, model="openai/gpt-x",
                              purpose="translate", elapsed_sec=4.0, attempts=3,
                              retry_wait_sec=3.0, rate_limited=True,
                              http_status=429, tokens_in=100, tokens_out=50))
    rec.add_unit("d000-u0000", 4.2, 4.0, 300)
    rec.add_prep("names", 0.4)
    rec.name_stats = {"sec": 0.4, "queried": 2, "found": 1, "keep_original": 1}
    diag = rec.diagnostics(5.0, 100, 50)
    check(diag["bottleneck"] == "限流／重试退避", "429 限流被判为主要瓶颈")
    check(diag["retries"] == 2 and diag["http_429"] == 1
          and diag["retry_wait_sec"] == 3.0, "重试次数与退避等待被记录")
    keys = {b["key"] for b in diag["breakdown"]}
    check(len(diag["breakdown"]) == 5
          and keys == {"llm_units", "llm_book", "names", "failures", "local"}
          and "names" in keys,
          "耗时拆成逐段模型／书级准备／人名查询／失败请求／本地处理五块")
    check(any("429" in x for x in diag["reasons"]) and bool(diag["suggestions"]),
          "给出可读原因与可执行的改进建议")
    check(diag["concurrency"] == 4 and diag["p95_sec_per_unit"] > 0,
          "报告注明默认并发档位与单段 p95 耗时")
    rec2 = speed.Recorder()
    rec2.add_request(LLMResult(payload={}, model="mock", purpose="translate"))
    check("离线模拟" in rec2.diagnostics(0.2)["bottleneck"],
          "离线模拟明确标注没有真实网络耗时")

    report = store.read_json(store.p_report(book), {})
    check("speed_diagnostics" in report and bool(report["speed_diagnostics"]["breakdown"]),
          "试译把速度诊断写入 report.json")
    speed_api = client.get(f"/api/books/{book}/speed")
    check(speed_api.status_code == 200 and speed_api.json().get("ok")
          and speed_api.json()["diagnostics"].get("bottleneck"),
          "速度报告端点返回可读诊断")

    # ------------------------------------------------------------- 5. REST + state
    print("\n-- 5. 接口与设置 --")
    nm = client.get(f"/api/books/{book}/names")
    check(nm.status_code == 200 and "items" in nm.json()
          and "settings" in nm.json(), "人名表端点返回条目与开关状态")
    ed = client.post(f"/api/books/{book}/names", json={"items": [
        {"source": "Stakhanov", "target": "斯达汉诺夫", "status": "locked"}]})
    check(ed.status_code == 200 and ed.json()["locked"] >= 1,
          "人工改写译法可经接口保存")
    sc = client.post(f"/api/books/{book}/names/scan", json={})
    check(sc.status_code == 200 and "stats" in sc.json(),
          "可显式扫描全书人名而不翻译正文")
    rf = client.post(f"/api/books/{book}/names", json={
        "items": [{"source": "Stakhanov"}], "refresh": True})
    check(rf.status_code == 200, "重新查证接口可用")
    cfg = client.get(f"/api/books/{book}/settings").json()["settings"]
    cfg.update({"names_lookup": False, "names_web_fallback": False,
                "names_timeout": 2.5})
    saved = client.post(f"/api/books/{book}/settings", json=cfg)
    check(saved.status_code == 200
          and saved.json()["settings"]["names_lookup"] is False
          and saved.json()["settings"]["names_timeout"] == 2.5,
          "自动保存负载不会把人名开关重置为默认值")
    st = client.get("/api/status").json()
    check(st.get("names_enabled") and st.get("speed_enabled")
          and st.get("trial_scopes_enabled"), "状态端点声明三项新能力")
    check("人名字符串" in st.get("scope", ""), "状态说明明确只发送人名字符串")
    # Restore the default so the whole-book run below exercises the cache path.
    cfg.update({"names_lookup": True, "names_web_fallback": True,
                "names_timeout": 4.0})
    client.post(f"/api/books/{book}/settings", json=cfg)

    # --------------------------------------------------- 6. whole-book + export
    print("\n-- 6. 整书翻译与导出后的速度报告 --")
    pf = Pipeline(book)
    pf.run_full(resume=True)
    rep2 = store.read_json(store.p_report(book), {})
    check("speed_diagnostics" in rep2 and bool(rep2["speed_diagnostics"]["bottleneck"]),
          "整书翻译把速度诊断写入报告")
    check((rep2.get("last_run") or {}).get("speed_bottleneck"),
          "上次任务摘要同时带上瓶颈结论")
    check("name_issues" in rep2, "整书报告保留人名疑似问题")
    try:
        pf.export()
        rep3 = store.read_json(store.p_report(book), {})
        check("speed_diagnostics" in rep3,
              "重新导出 QA 报告不会抹掉速度诊断")
    except Exception as exc:  # pragma: no cover - export is not the contract here
        check(False, f"导出不应因新增字段失败：{exc}")

    # --------------------------------------------------------------- 7. UI / DOM
    print("\n-- 7. 界面与 DOM --")
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    tips = (ROOT / "app" / "static" / "tips.js").read_text(encoding="utf-8")
    for token in ('id="trialDoc"', 'id="trialScope"', 'id="speedOut"',
                  'id="speedTag"', 'id="btnSpeedRefresh"', 'id="btnReportSpeed"',
                  'data-terms-page="names"', 'id="namePrivacy"', 'id="nameBody"',
                  'id="btnNamesScan"', 'id="btnNamesRefresh"', 'id="btnNamesSave"',
                  'id="namesLookup"', 'id="namesWebFallback"', 'id="namesTimeout"',
                  'data-prep="trial"', 'id="readProgress"',
                  'id="readExportFooter"', 'id="btnQuickExport"',
                  'id="readActivity"', 'id="readActivityModel"',
                  'id="readResumeRow"', 'id="btnReadResume"',
                  'id="readProgressEta"', 'id="btnExpandPreview"',
                  'id="btnPreviewMinimize"', 'id="btnFeedbackToggle"',
                  'id="readFontControls"', 'id="readSpeedLevel"'):
        check(token in html, f"界面包含 {token}")
    for token in ("function pollTrial", "function loadChapters", "function renderSpeed",
                  "function loadNames", "function saveNamesAll", "function scanNames",
                  "doc_id: docId", "names_lookup:", "loadSpeed(true)"):
        check(token in js or token in html, f"前端逻辑包含 {token}")
    check('["source", "settings", "read", "images", "export", "terms"]' in js,
          "书稿页签整合为原文/准备/阅读/术语/图片/导出")
    check(all(token in html for token in ('id="prepSubnav"', 'id="prepSlider"',
          'data-prep="requirements"', 'data-prep="template"', 'data-prep="trial"',
          'class="prepare-footer"', 'id="readProgress"', 'id="readProgressBar"'))
          and "function switchPrep" in js and "function updateReadProgress" in js,
          "准备页三栏滑块切换、固定开始按钮与阅读进度条已就位")
    check("t.stage" in js and "t.model_role" in js and "provider_label" in js,
          "翻译进度显示当前阶段、处理内容和所用模型")
    check("saveReadPosition" in js and "restoreSavedReadPosition" in js
          and "readPositionKey" in js and "scrollToUnitDelta" in js
          and "localStorage" in js,
          "预览悬浮窗即时保存并以段落为锚点恢复浏览位置，切换原文不丢位置")
    check("COMMON_TERMS" in (ROOT / "app/foreign.py").read_text(encoding="utf-8")
          and "def apply_terms" in (ROOT / "app/foreign.py").read_text(encoding="utf-8")
          and "术语一一对应" in (ROOT / "app/rules.py").read_text(encoding="utf-8")
          and "同一中文译名不能对应不同原文术语" in (ROOT / "app/main.py").read_text(encoding="utf-8"),
          "常见外语术语固定译名首次括注，并校验术语一一对应")
    check("session-del" in js and "template-studio/" in js
          and "max-height:402px" in css and "overflow-y:auto" in css,
          "分析记录可删除，本地项目只显示五条并可滚轮滚动")
    check('id="exportDir"' in html and 'id="btnExportDirOpen"' in html
          and 'id="btnExportDirSave"' in html and 'id="btnExportDirBrowse"' in html
          and "导出说明" not in html and "loadExportLocation" in js
          and "/api/export-location" in (ROOT / "app/main.py").read_text(encoding="utf-8"),
          "导出可直接写入默认位置，可保存/选择/打开文件夹，且已移除导出说明")
    check('id="connKeyList"' in html and "renderConnectionKeys" in js
          and "activateConnectionKey" in js and "deleteConnectionKey" in js
          and "/api/connection/keys/" in js,
          "多枚 API Key 可切换并单独删除")
    check("renderDerived()" not in js,
          "选择项目不再调用已移除的 renderDerived")
    check("searchResultsWrap" in html and "search-block" in html
          and "position:absolute" in css and "search-collapse" in css
          and "box-shadow:inset 0 0 0 1px #b6d4e8" in css,
          "搜索结果悬浮在正文上/蓝边框/动画/正文蓝边框")
    check("SCROLL_CHAIN_DELAY" not in js and "scrollChainWheel" in js
          and "page._chainTarget" in js and "requestAnimationFrame(step)" in js
          and "cancelScrollChain" in js and "mouseleave" in js,
          "列表边缘平滑接管整页，鼠标移出后恢复正常滚动")
    check(".projects{" in css and "overscroll-behavior:auto" in css
          and "overscroll-behavior:contain" not in css.split(".projects{", 1)[1][:220],
          "本地项目列表滚到底后把滚轮交给整页")
    check("btnMobileMenuClose" in html and "top:8px" in css
          and "rgba(235,246,253,.72)" in css
          and "btnMobileMenuClose" in js,
          "手机预览箭头下移并有收起菜单备用按钮")
    check("btnMobileFeedbackClose" in html and "btnMobileFeedbackClose" in js
          and "mobile-feedback-close" in css,
          "手机放大修改意见有独立收起按钮")
    check("calibrePanel" in html and "isMobileLayout()" in js
          and "#calibrePanel" in css and "MOBI／AZW3 与 Calibre" in js,
          "手机端隐藏 Calibre 检测与相关导出/格式")
    check("mobile-preview-menu" in html and "setMobilePreviewMenu" in js
          and "preview-controls" in html and "connDetailsPanel" in html
          and "#viewConnect > .main{order:-1}" in css,
          "手机放大预览菜单与连接页移动端顺序/隐藏")
    check("@media(max-width:700px)" in css and ".applogo{display:none}" in css
          and "#importPathLabel" in css and "scrollIntoView" in js,
          "手机窄屏布局与项目选择自动进入工作区")
    check("focusReadSearch" in js and "ctrlKey" in js
          and "tab-read" in js,
          "预览中 Ctrl+F 聚焦自定义译文搜索")
    check("applySearchHighlight" in js and "mark.search-match" in css
          and "highlightedSnippet" in js,
          "点击搜索结果后预览命中片段粉红高亮")
    check('id="btnSearchClose"' in html and "loadSearchPage" in js
          and "maybeLoadSearchMore" in js and "offset: String(offset)" in js,
          "全文搜索结果可收起并双向懒加载")
    check('id="previewChapter"' in html and "maybePrependPreview" in js
          and "prependUnitsHtml" in js and "start_offset" in
          (ROOT / "app/main.py").read_text(encoding="utf-8")
          and "revision-updated" in css,
          "放大预览支持向上补载、章节跳转并在修订后即时更新")
    check('id="usageTip"' in html and "usage-bar" in js and "showUsageTip" in js
          and "pointerenter" in js,
          "Token 统计图柱形悬浮显示时间与数值")
    check('id="draftCustom"' in html and '<h2>图片处理</h2>' in html
          and 'id="model"' not in html and 'id="visionModel"' not in html
          and "本书模型" not in html,
          "临时模板与图片处理换位，移除本书模型选项")
    check("changeSpeedLevel" in js and "speed-level" in js
          and "/api/books/{book_id}/speed-level" in (ROOT / "app/main.py").read_text(encoding="utf-8")
          and "def set_speed_level" in (ROOT / "app/pipeline.py").read_text(encoding="utf-8"),
          "翻译中可切换精确/均衡/极速档位")
    check("function refreshReadResumeState" in js and "selectedProjectProgress" in js
          and "上次翻译已中断" in js and "S.projects = list" in js,
          "中断的书在阅读页保留进度并显示继续翻译")
    check("预计剩余" in js and "tokens_total" in js and "task.running !== false" in js
          and "t.running === false" in js,
          "进度条显示预计剩余/token，强制关闭后按失联任务恢复")
    check("btnExpandPreview" in js and ".readgrid.expanded" in css
          and 'id="readFeedbackPanel"' in html and "feedback-open" in css
          and "setPreviewExpanded" in js,
          "阅读预览可悬浮铺满工作台，折叠意见面板可圆形箭头开合")
    check("preview-anim-in" in css and "preview-anim-out" in css
          and "transformOrigin" in js and "previewAnimTimer" in js
          and "preview-restoring" in css and "previewRestoreTimer" in js,
          "预览从放大按钮位置放大并从同一点缩回，恢复分栏时渐显")
    check("feedback-panel-in" in css and "feedback-panel-out" in css
          and "feedback-closing" in js and "transform-origin:top right" in css,
          "修改意见面板从右上角按钮左侧放大、关闭缩回该点")
    check("maybeAppendPreview" in js and "previewNextOffset" in js
          and "applyReadFont" in js and "font-large" in css
          and 'data-font="large"' in html and "#btnExpandPreview{font-size:14px" in css,
          "放大预览自动大字、可切大中小，滚到底自动追加下一页")
    check("def backfill_person_names" in (ROOT / "app/pipeline.py").read_text(encoding="utf-8")
          and "def resolved" in (ROOT / "app/names.py").read_text(encoding="utf-8"),
          "人名查证完成后回填先前已译的人名")
    check("overall_done" in (ROOT / "app/pipeline.py").read_text(encoding="utf-8")
          and "overall_total" in js and "usage.cumulative" in js
          and "累计已用" in js,
          "续译进度显示全书累计完成度与累计 token")
    check("function refreshLivePreview" in js and "live-char" in css
          and "switchTab(\"read\")" in js,
          "开始翻译后转入阅读页并支持逐字浮现预览")
    check('id="budget"' not in html and 'id="maxUnits"' not in html
          and "budget_usd:" not in js and "max_units:" not in js,
          "准备页不再显示预算/单元上限设置")
    check(all(token in html for token in ('id="draftStyle"', 'id="draftRhetoric"',
              'id="draftSyntax"', 'id="draftAnnot"', 'id="draftNames"'))
          and all(token not in html for token in ('id="style"', 'id="rhetoric"',
              'id="syntaxMode"', 'id="annotation"', 'id="annotateNames"'))
          and 'id="draftAnnot" type="checkbox"' in html
          and 'id="draftNames" type="checkbox"' in html,
          "临时模板已并入翻译要求，文风/修辞使用临时模板，括注改为开关")
    check("图片处理方式尚未确认" in js and "无法开始翻译" in js
          and 'id="startError"' in html and "start-error" in css,
          "开始翻译会确认图片处理方式并显示启动错误")
    check("function quickExportCurrent" in js and "function quickExportFilename" in js
          and "quick-export-up" in css and "quick-export-down" in css,
          "翻译完成后的立即导出按钮有向上出现/向下消失动画")
    class _TUnit:
        kind = "heading"
        def translation_plain(self):
            return "中文书名"
    class _TMs:
        title_unit_id = ""
        def all_units(self):
            return [_TUnit()]
    check(_translated_book_title(_TMs()) == "中文书名",
          "导出文件名可取得译本书名")
    ids = set(re.findall(r'id="([^"]+)"', html))
    refs = set(re.findall(r'\$\("([^"]+)"\)', js))
    dynamic = {"btnApplyPatches", "btnFixBatchModel", "btnOutlineOpinion",
               "olChapter", "olOpinion", "olThesis", "param-points",
               "param-ratio", "param-recall", "btnMergeConfirm", "btnMergeCancel",
               "formatScopeHint"}
    check(not (refs - ids - dynamic), "新增 DOM 引用均有对应元素（仅已知动态 ID 除外）")
    check("data-tip" not in html and "tipsrc" not in html and "tipwrap" not in html,
          "悬浮星号提示已全部移除")
    check(".panel{content-visibility" not in css
          and "Math.min(460" in tips and "z-index:9999" in css,
          "悬浮说明不会被面板裁切，宽度与显示范围足够")
    base_pos = html.find('id="connBaseUrl"')
    key_pos = html.find('id="connKey"')
    quick_pos = html.find('id="btnSaveConnQuick"')
    check(base_pos >= 0 and key_pos > base_pos and quick_pos > key_pos
          and 'id="connModelSelect"' not in html
          and 'class="conn-models"' in html and 'id="modelsList"' in html,
          "API Key 位于保存按钮上方，可用模型列表已移入连接设置")
    check("function saveApiAndRefreshModels" in js
          and '$("btnSaveConnQuick").onclick' in js,
          "保存按钮会立即保存连接并刷新模型列表")
    check(re.search(r'id="workConn".*?<h2>概览</h2>', html, re.S) is not None
          and "<h2>连接详情</h2>" in html,
          "工作台侧栏标题改为概览，连接页仍保留连接详情")
    check('class="local-model-block"' in html
          and all(token in html for token in ('id="connLocalEnabled"', 'id="connLocalAutoReview"',
              'id="connLocalBaseUrl"', 'id="connLocalModel"',
              'id="connLocalModelSelect"', 'id="btnFetchLocalModels"'))
          and "function loadLocalModels" in js,
          "本地模型独立成区，可与联网模型同时保存和选择")
    check('class="cap local-duty-note"' in html
          and "按本机速度、排队长度和联网负载动态让出" in html,
          "本地模型开关有常显说明，并明确按负载动态分工")
    check("本功能会把人名字符串发送到外部网站" in html,
          "隐私影响常显，不藏进悬浮层")
    check("residueNav" in html and "loadResidues" in js and "residue-unit" in css,
          "预览标红残留并支持上一处/下一处跳转")
    check("CORE_GLOSSARY_TEXT" in (ROOT / "app" / "rules.py").read_text(encoding="utf-8")
          and "CORE_TERMS" in (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8"),
          "内置基础英汉词典进入提示词并用于译文回填")
    check("feedbackSyncGlossary" in html and "sync_glossary" in js
          and "glossary_sync" in js,
          "修改意见可同步更新术语表/人名表")
    check("btnReadSpeedReport" in html and "readSpeedReportOut" in js
          and "翻译速度原因" not in html and "翻译速度报告" in html,
          "阅读进度下方有可收起的翻译速度报告")
    check('id="btnNamesSave"' in html and 'id="btnSaveSettings"' in html,
          "按用户要求保留保存按钮")

    result = {"ok": not FAILURES, "failures": FAILURES,
              "checks": "scoped trial / live progress / names / speed",
              "data_dir": str(config.DATA_DIR), "book": book}
    print("result:", json.dumps(result, ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
