"""Acceptance for first-tier speed work: default concurrency, 429 step-down,
short-unit packing, prompt reduction and book-level preparation reuse.

Offline by default (ET_LLM_MOCK=1): no API key, no network, no cost.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_packing.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-packing-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import batching, context, foreign, glossary, outline, rules, store  # noqa: E402
from app import pipeline as pipeline_mod  # noqa: E402
from app.llm import LLMResult, MockAdapter  # noqa: E402
from app.main import app  # noqa: E402
from app.manuscript import MARKER_RE, Slot, Unit  # noqa: E402
from app.schemas import GlossaryEntry, TranslationSettings  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-packing-files-"))
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def unit(i: int, text: str, doc: str = "d000", kind: str = "para",
         slots: int | list[Slot] = 1, **kwargs: Any) -> Unit:
    if isinstance(slots, list):
        made = slots
    else:
        parts = ([text] if slots == 1 else
                 [text[:max(1, len(text) // 2)], text[max(1, len(text) // 2):]])
        made = [Slot(index=n, original=p) for n, p in enumerate(parts)]
    return Unit(unit_id=f"u{i:04d}", doc_id=doc, kind=kind, chapter="Chapter One",
                order=i, slots=made, **kwargs)


def txt_book(name: str) -> str:
    """A text book made mostly of packable short paragraphs."""
    lines = [f"Short paragraph number {i} about method." for i in range(1, 13)]
    lines.append("This is a deliberately long paragraph that must never be packed, "
                 "because it carries a full argument with several clauses, examples and "
                 "a conclusion that a short-unit batch should not have to carry.")
    lines.append("[Editorial insertion in square brackets] stays on the single-unit path.")
    lines.append("A final short paragraph.")
    src = TMP / f"{name}.txt"
    src.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
    r = client.post("/api/import", json={"path": str(src)})
    assert r.status_code == 200, r.text
    book = r.json()["book_id"]
    s = store.load_settings(book)
    s.image_confirmed = True
    s.names_lookup = False
    s.names_web_fallback = False
    s.concurrency = 1
    store.save_settings(book, s)
    return book


def main() -> int:
    print("\n-- 1. 默认值 --")
    d = TranslationSettings()
    check(d.concurrency == 4, "并发默认开启（4）")
    check(d.pack_short_units is True and d.pack_max_units == 6
          and d.pack_short_chars == 120 and d.reuse_preparation is True,
          "短段打包与书级准备复用默认开启")

    print("\n-- 2. 哪些单元可以打包 --")
    s = TranslationSettings()
    good = unit(0, "A short heading about method.")
    check(batching.is_packable(good, s), "普通短段可打包")
    check(not batching.is_packable(unit(1, "x" * 200), s), "长段不打包")
    check(not batching.is_packable(unit(2, "[editorial note]"), s), "含方括号不打包")
    check(not batching.is_packable(unit(3, "  "), s), "空白段不打包")
    check(not batching.is_packable(unit(4, "Figure 1", kind="caption"), s), "图注不打包")
    check(not batching.is_packable(unit(5, "A linked note", note_refs=["n1"]), s),
          "带关联注释的单元不打包（正文↔注释承诺）")
    check(not batching.is_packable(
        unit(6, "Locked", slots=[Slot(index=0, original="Locked", locked=True)]), s),
        "含 locked 片段不打包")
    check(not batching.is_packable(good, TranslationSettings(pack_short_units=False)),
          "关闭开关后一律不打包")

    print("\n-- 3. 分组不重排、不跨章节 --")
    targets = [unit(i, f"Short line {i}.") for i in range(10)]
    targets.append(unit(10, "L" * 200))
    targets += [unit(11, "Short A.", doc="d001"), unit(12, "Short B.", doc="d001")]
    targets.append(unit(13, "[bracketed text]"))
    groups = batching.plan(targets, s)
    flat = [u for g in groups for u in g["units"]]
    check([u.unit_id for u in flat] == [u.unit_id for u in targets], "分组后顺序与原书完全一致")
    batches = [g for g in groups if g["kind"] == "batch"]
    check(len(batches) >= 2 and all(2 <= len(g["units"]) <= 6 for g in batches),
          f"连续短段被切成 2–6 段一组（{len(batches)} 组）")
    check(all(g["units"][0].doc_id == g["units"][-1].doc_id for g in batches),
          "同一组不跨章节文件")
    singles = {u.unit_id for g in groups if g["kind"] == "single" for u in g["units"]}
    check("u0010" in singles and "u0013" in singles, "长段与方括号段保持单段流程")
    check(not [g for g in batching.plan(targets, TranslationSettings(pack_short_units=False))
               if g["kind"] == "batch"], "关闭开关后全部是单段流程")

    print("\n-- 4. 合并提示词与标记校验 --")
    pack = [unit(0, "First short line."), unit(1, "Second short line.", slots=2),
            unit(2, "Third short line.")]
    up, offs = batching.build_prompt(pack, s, "A Book", [], {}, [], "en")
    check(up.count("<SOURCE_MARKED>") == 1 and up.count("</SOURCE_MARKED>") == 1,
          "提示词里只有一对真实原文标记（说明文字不伪造第二区块）")
    check(offs == [0, 1, 3], "每段槽位标记偏移全局唯一")
    head = up.split("<SOURCE_MARKED>")[0]
    check("<SOURCE_MARKED>" not in head and "只读参考" in head
          and "待译范围" in head, "只读参考与唯一待译范围写清")
    check(head.count(batching.SEG) == 1 and "必须原样保留" in head,
          "说明文字明确要求保留分隔符，且只在原文区块外出现一次")
    body = up.split("<SOURCE_MARKED>")[1].split("</SOURCE_MARKED>")[0]
    check(body.count(batching.SEG) == 2, "原文区块里恰有 2 个段间分隔符")
    check([int(m.group(1)) for m in MARKER_RE.finditer(body)] == [0, 1, 2, 3],
          "原文区块里的标记全局递增、不重复")
    card_data = {"book": {"thesis": "价值形式是一种社会关系。"},
                 "chapters": [{"doc_id": "d000", "points": [{"text": "方法与价值形式"}]}]}
    up_card, _ = batching.build_prompt(pack, s, "A Book", [], {}, [], "en",
                                       outline_data=card_data)
    check(up_card.count("【本章卡") == 1 and "价值形式是一种社会关系" in up_card,
          "整组共用一份精简章卡，不随段数复制 N 份")

    # A well-formed packed answer: same markers, Chinese text, separators kept.
    answer = (batching.SEG.join(["⟦0⟧第一段译文。",
                                 "⟦1⟧第二⟦2⟧段译文。",
                                 "⟦3⟧第三段译文。"]))
    parts = batching.split_output(answer, pack, offs)
    check(parts is not None and len(parts) == 3, "合法打包结果被拆成 3 段")
    if parts:
        check(all(rules.validate_markers(u, p) for u, p in zip(pack, parts)),
              "拆分后每段还原成自己的 ⟦n⟧ 编号并通过结构校验")
        check(parts[1].startswith("⟦0⟧") and "⟦1⟧" in parts[1],
              "第二段的两个槽位偏移已还原为 0/1")
    bad = [
        "⟦0⟧一段⟦1⟧二段⟦2⟧三段⟦3⟧",          # separators removed
        "⟦0⟧a" + batching.SEG + "⟦1⟧b",        # wrong segment count
        "⟦1⟧a" + batching.SEG + "⟦0⟧b" + batching.SEG + "⟦3⟧c",  # reordered
        "⟦0⟧a⟦0⟧" + batching.SEG + "⟦1⟧b" + batching.SEG + "⟦3⟧c",  # duplicate
    ]
    check(all(batching.split_output(x, pack, offs) is None for x in bad),
          "分隔符缺失／段数不符／标记乱序／重复标记一律拒绝")

    print("\n-- 5. 整书翻译真的省下请求（离线模拟） --")
    book = txt_book("packed")
    p = pipeline_mod.Pipeline(book)
    total = len([u for u in p.ms.all_units() if u.translation is None])
    task = p.run_full(resume=True)
    check(task["state"] in ("done", "done_with_errors"),
          f"默认打包＋并发下整书任务正常结束：{task['state']}")
    check(task["done"] == task["total"] == total and total > 0,
          f"完成全部 {total} 个单元")
    diag = p._speed_report(0.0)
    check(diag["packed_units"] >= 8 and diag["pack_saved_requests"] >= 4,
          f"打包 {diag['packed_units']} 段、省下 {diag['pack_saved_requests']} 次请求")
    check(len(p.speed.requests) < total,
          f"模型请求数 {len(p.speed.requests)} 少于单元数 {total}")
    ms = store.load_manuscript(book)
    check(all(u.translation is not None for u in ms.all_units() if not u.is_blank()),
          "打包后的每个段落都有译文")
    check(all(rules.validate_markers(u, u.translation or "")
              for u in ms.all_units() if u.translation is not None),
          "所有落盘译文的占位符数量与编号完整")
    check(diag["system_prompt_cache_hits"] > 0 and diag["outline_loads_saved"] > 0,
          "系统提示词与大纲在整轮中复用，不再每段重建")
    rep = p.export("packing_export")
    check(bool(rep.get("ok")) and bool(rep.get("unit_count_matches", True)),
          "TXT 同格式导出与重新读取的结构检查通过")

    print("\n-- 6. 打包结果不合格时安全回退 --")
    original_adapter = pipeline_mod.get_adapter
    try:
        class BadBatchAdapter(MockAdapter):
            def complete(self, system: str, user: str,
                         purpose: str = "translate") -> LLMResult:
                if "【短段合并翻译】" in user:
                    return LLMResult(payload={"text": "⟦0⟧坏答案"},
                                     model="mock", purpose=purpose)
                return super().complete(system, user, purpose)

        bad_book = txt_book("fallback")
        pipeline_mod.get_adapter = lambda *a, _x=BadBatchAdapter(), **k: _x
        p2 = pipeline_mod.Pipeline(bad_book)
        t2 = p2.run_full(resume=True)
        check(t2["state"] in ("done", "done_with_errors") and t2["done"] == t2["total"],
              "回退后整书仍然全部完成")
        check(p2._pack_fallbacks >= 1, "不合格打包被记录为安全回退")
        ms2 = store.load_manuscript(bad_book)
        check(all(rules.validate_markers(u, u.translation or "")
                  for u in ms2.all_units() if u.translation is not None),
              "回退后的逐段译文结构完整")
    finally:
        pipeline_mod.get_adapter = original_adapter

    print("\n-- 7. 429 自动降档 --")
    try:
        class PressuredAdapter(MockAdapter):
            def __init__(self) -> None:
                super().__init__("en")
                self.pressure = 0

            def rate_limit_count(self) -> int:
                return self.pressure

            def complete(self, system: str, user: str,
                         purpose: str = "translate") -> LLMResult:
                result = super().complete(system, user, purpose)
                if purpose == "translate" and self.pressure < 2:
                    self.pressure += 1
                return result

        limit_book = txt_book("ratelimit")
        st = store.load_settings(limit_book)
        st.concurrency = 3
        store.save_settings(limit_book, st)
        adapter = PressuredAdapter()
        pipeline_mod.get_adapter = lambda *a, _x=adapter, **k: _x
        p3 = pipeline_mod.Pipeline(limit_book)
        t3 = p3.run_full(resume=True)
        d3 = p3._speed_report(0.0)
        check(t3["state"] in ("done", "done_with_errors") and t3["done"] == t3["total"],
              "出现限流信号后任务不中断、不丢译文")
        check(d3["concurrency_configured"] == 3 and d3["concurrency_drops"] >= 1
              and d3["concurrency"] == 2,
              f"并发从 3 自动降到 {d3['concurrency']}（降档 {d3['concurrency_drops']} 次）")
        check(any("限流" in n.get("message", "")
                  for n in t3.get("notices", [])), "降档写入了任务提示")
    finally:
        pipeline_mod.get_adapter = original_adapter

    print("\n-- 7b. 整书翻译不再受预算/单元数上限 --")
    p_nocap = pipeline_mod.Pipeline(txt_book("nocap"))
    p_nocap.settings.budget_usd = 0.000001
    p_nocap.settings.max_units = 1
    check(not p_nocap._budget_reached(9999),
          "整书翻译忽略预算与单元数上限，只由取消或额度耗尽停止")

    print("\n-- 8. 提示词减负与书级准备复用 --")
    print("\n-- 7b. 空白单元不再发给模型 --")
    blank_book = txt_book("blank-units")
    blank_ms = store.load_manuscript(blank_book)
    blank_unit = Unit(unit_id="u9999", doc_id=blank_ms.documents[0].doc_id,
                      kind="para", chapter="Chapter One", order=9999, slots=[])
    blank_ms.documents[0].units.append(blank_unit)
    store.save_manuscript(blank_ms)
    p_blank = pipeline_mod.Pipeline(blank_book)
    blank_task = p_blank.run_full(resume=True)
    saved_blank = store.load_manuscript(blank_book).unit("u9999")
    check(saved_blank is not None and saved_blank.translation is None
          and saved_blank.status == "blank",
          "空白单元直接标记完成，不发送模型请求")
    check(not (blank_task.get("failures") or []),
          "整书翻译不再为空白单元记录请求失败")
    check(int(blank_task.get("overall_total") or 0) > 0
          and int(blank_task.get("overall_done") or 0) >= int(blank_task.get("total") or 0),
          "整书任务记录包含历史译文的总体进度")

    print("\n-- 7e. 常见外语术语固定译名与首次括注 --")
    annotated: set[str] = set()
    first = foreign.apply_terms("The sans-culottes marched on the Convention.",
                                "无套裤汉向国民公会进军。", annotated, "keep_annotate")
    second = foreign.apply_terms("The sans-culottes were armed.",
                                 "无套裤汉武装起来。", annotated, "keep_annotate")
    check("无套裤汉（sans-culottes）" in first and "（sans-culottes）" not in second,
          "san-culottes 首次译成中文并括注原文，后续不再重复")
    hint_text = foreign.term_hint("The sans-culottes marched.", "keep_annotate")
    check("无套裤汉" in hint_text and "不要自行括注" in hint_text,
          "提示词要求固定译名并由程序统一首次括注")

    print("\n-- 7d. 查证后回填先前未译人名 --")
    back_book = txt_book("name-backfill")
    back_ms = store.load_manuscript(back_book)
    target_unit = back_ms.all_units()[0]
    target_unit.slots[0].original = "Karl Marx wrote Das Kapital."
    target_unit.translation = "⟦0⟧Karl Marx wrote Das Kapital."
    target_unit.status = "translated"
    store.save_manuscript(back_ms)
    store.save_json(store.p_names(back_book), {"version": 1, "items": {
        "Karl Marx": {"source": "Karl Marx", "target": "卡尔·马克思",
                      "status": "locked", "origin": "test"}},
        "updated_at": "2026-01-01T00:00:00"})
    p_back = pipeline_mod.Pipeline(back_book)
    fixed = p_back.backfill_person_names()
    got = store.load_manuscript(back_book).unit(target_unit.unit_id)
    check(fixed >= 1 and "卡尔·马克思" in (got.translation or "")
          and "Karl Marx" not in (got.translation or ""),
          "查证完成后自动回填之前译文中的拉丁人名")

    print("\n-- 7c. 大纲模型调用计入书级准备而非本地耗时 --")
    p_audit = pipeline_mod.Pipeline(txt_book("outline-accounting"))
    p_audit.adapter.name = "fake-live"  # force outline's model path while offline
    p_audit.prepare(force=True)
    outline_calls = [r for r in p_audit.speed.requests
                     if str(r.get("purpose", "")).startswith("outline")]
    check(bool(outline_calls),
          "大纲的模型调用被记录为书级模型请求，不再算作本地处理")
    audit_report = p_audit._speed_report(p_audit.speed.started)
    book_row = next((x for x in audit_report["breakdown"] if x["key"] == "llm_book"), {})
    check(book_row.get("count", 0) > 0,
          "速度报告把大纲调用计入书级准备模型调用")

    p4 = pipeline_mod.Pipeline(txt_book("reuse"))
    first = p4._system_text()
    second = p4._system_text()
    check(first == second and p4._system_hits == 1, "系统提示词每次运行只构造一次")
    check("【术语表（用户锁定项优先）】" in first
          and "方括号特别规则" in first, "缓存后的系统提示词仍保留术语表与方括号红线")
    demo = [GlossaryEntry(source="capital", target="资本", domain="政治经济学",
                          note="不要译成资金", forbidden=["资金"])]
    compact = glossary.compact_for_prompt(demo)
    full = glossary.format_for_prompt(demo)
    check(len(compact) < len(full) and "capital → 资本" in compact,
          "系统提示词里的术语表改为紧凑映射，完整细节仍按段命中发送")
    check(p4.prepare().get("cached") is False, "首次运行生成三层大纲")
    check(p4.prepare().get("cached") is True, "已有大纲时默认复用（不重复书级模型调用）")
    p4.settings.reuse_preparation = False
    check(p4.prepare().get("cached") is False, "显式关闭复用时重新分析全书大纲")
    p4.settings.reuse_preparation = True
    p4.settings.context_mode = "fast"
    loaded = {"n": 0}
    real_load = outline.load
    outline.load = lambda bid: (loaded.__setitem__("n", loaded["n"] + 1), real_load(bid))[1]
    try:
        u = next(x for x in p4.ms.all_units() if not x.is_blank())
        context.context_bundle(p4.ms, u, p4.items, p4.settings,
                               outline_data=p4._outline())
        check(loaded["n"] == 0, "传入内存大纲后，单段上下文不再重复读盘")
    finally:
        outline.load = real_load

    print("\n-- 9. 设置、接口与界面 --")
    bid = txt_book("api")
    r = client.post(f"/api/books/{bid}/settings", json={
        "concurrency": 5, "pack_short_units": False, "pack_short_chars": 120,
        "pack_max_units": 3, "reuse_preparation": False,
        "checkpoint_units": 16, "context_mode": "fast"})
    got = store.load_settings(bid)
    check(r.status_code == 200 and got.concurrency == 5
          and got.pack_short_units is False and got.pack_short_chars == 120
          and got.pack_max_units == 3 and got.reuse_preparation is False,
          "新设置字段可持久化并回读")
    st = client.get("/api/status").json()
    check(st.get("packing_enabled") is True
          and st.get("adaptive_concurrency_enabled") is True
          and st.get("preparation_reuse_enabled") is True
          and st.get("concurrency_default") == 4,
          "状态端点声明打包／自适应并发／复用能力与默认并发")
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    ids = ["packShortUnits", "packShortChars", "reusePreparation", "concurrency"]
    check(all(f'id="{x}"' in html and f'$("{x}")' in js for x in ids),
          "新控件在页面与前端读写函数中成对存在")

    print("\n-- summary --")
    print(f'result: {{"ok": {not bool(FAILURES)}, "failures": {FAILURES}, '
          f'"checks": "default concurrency / 429 step-down / short-unit packing / '
          f'prompt reduction / preparation reuse"}}')
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
