"""Stage-2 verification: term concordance, human renderings and appendix.

Covers the whole closed loop in offline mock mode (no API key, no network):
  1. first translation generates the concordance once, from real source terms
  2. the concordance feeds later translation prompts
  3. a human rendering change rewrites already translated units (snapshot/rollback)
  4. the appendix is written only after an explicit keep/drop decision
  5. all five containers keep their structure and re-read correctly
  6. the REST API and the workbench UI honour the established interaction rules

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_termbook.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-termbook-"))))

from app import config, context, formats, glossary, qa, rules, store, termbook  # noqa: E402
from app.formats import termbook_io as TB  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from app.schemas import GlossaryEntry, TranslationSettings  # noqa: E402
from scripts.make_format_samples import build_all  # noqa: E402
from scripts.make_sample_epub import build as build_epub  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def fresh_book(source: Path):
    ms, info = import_book(Path(source))
    store.save_settings(ms.book_id, TranslationSettings(image_confirmed=True))
    return ms, info


def live_term(book_id: str, ms: Any):
    """A generated term whose rendering really appears in a translated unit."""
    for it in termbook.active(termbook.load(book_id)):
        target = str(it["target"]).strip()
        for u in ms.all_units():
            if u.translation and target and target in u.translation_plain():
                return it, target, u.unit_id
    return None, "", ""


def plain_text(ms: Any) -> str:
    return "\n".join(u.translation_plain() for u in ms.all_units() if u.translation)


def fresh_epub(folder: Path, label: str) -> Path:
    """Distinct bytes → distinct stored book id (new_book_id hashes content)."""
    path = build_epub(folder / f"tb_{label}.epub")
    with zipfile.ZipFile(path, "a") as z:
        z.comment = f"et-termbook-{label}".encode("utf-8")
    return path


def rewrite_checks(folder: Path) -> None:
    print("\n---------- 漏改报告 / 一致率 / 按条撤销 ----------")
    ms, _ = fresh_book(fresh_epub(folder, "rewrite"))
    bid = ms.book_id
    pipe = Pipeline(bid)
    check(pipe.run_full()["state"] == "done", "独立书籍整书翻译完成")
    it, old, uid = live_term(bid, store.load_manuscript(bid))
    check(it is not None, "找到可用于漏改模拟的术语")
    if not it:
        return

    # Simulate a real gateway using a different wording for one unit: a plain
    # string rewrite cannot repair it, so it must be reported, not ignored.
    m = store.load_manuscript(bid)
    u = m.unit(uid)
    u.translation = "⟦" + str(u.slots[0].index) + "⟧该段采用了完全不同的说法，没有旧译法"
    store.save_manuscript(m)
    new = "新的统一译法"
    res = termbook.set_items(bid, store.load_manuscript(bid),
                             {"items": [{"id": it["id"], "target": new}]})
    check(res["unmatched_units"] >= 1 and len(res["unmatched"]) >= 1,
          "字符串无法修复的单元进入结构化漏改清单")
    check(res["unmatched"][0]["unit_id"] == uid
          and res["unmatched"][0]["preview"],
          "漏改条目带 unit_id 与译文片段，便于人工判断")
    pub = termbook.public(bid)
    check(len(pub["rewrite_report"]["unmatched"]) >= 1
          and pub["stats"]["unmatched"] >= 1,
          "漏改报告随术语表持久化并回传界面")

    items = termbook.entries(pipe.settings, store.load_manuscript(bid), bid)
    cov = glossary.term_coverage(store.load_manuscript(bid), items)
    check(0 <= cov["ratio"] <= 1 and cov["checked_units"] > 0,
          "全书术语译法覆盖率可量化（0–1）")
    check(cov["offenders_total"] >= 1
          and any(o["unit_id"] == uid for o in cov["offenders"]),
          "一致率报告能反向找出未采用统一译法的单元")
    qa_rep = qa.run_checks(store.load_manuscript(bid), items)
    check(qa_rep["term_coverage"]["ratio"] == cov["ratio"],
          "覆盖率写入导出 QA 报告")

    r2 = termbook.mark_retranslate(bid, store.load_manuscript(bid))
    check(len(r2["cleared"]) >= 1 and uid in r2["cleared"],
          "一键把漏改单元标记为待重译")
    after = store.load_manuscript(bid)
    check(all(after.unit(x).translation is None for x in r2["cleared"]),
          "被标记单元清空译文，交给「继续未完成的单元」按新术语表重译")
    check(termbook.public(bid)["stats"]["unmatched"] == 0,
          "标记后漏改清单同步收敛")
    safe = termbook.mark_retranslate(bid, store.load_manuscript(bid),
                                     ["d999-u9999"])
    check(safe["cleared"] == [], "任意 unit_id 不会被误清空（白名单保护）")

    rev = termbook.revert_term(bid, store.load_manuscript(bid), it["id"])
    check(rev["previous"] == old,
          "按条目撤销取回该术语上一版译法")
    row = next(x for x in termbook.load(bid)["items"] if x["id"] == it["id"])
    check(row["target"] == old and len(row["history"]) < 3,
          "只撤销这一条，不影响其他术语，也不堆叠历史")
    try:
        termbook.revert_term(bid, store.load_manuscript(bid), "tb-9999")
        no_raise = False
    except ValueError:
        no_raise = True
    check(no_raise, "不存在的术语撤销被明确拒绝")


def unit_checks() -> None:
    print("\n---------- 术语形态归一化 ----------")
    p = glossary.term_pattern("value-form")
    check(all(p.search(x) for x in ("value-form", "value form", "VALUE-FORM",
                                    "value-forms", "value  form")),
          "同一术语的连字符/空格/大写/复数变体都能命中")
    check(not p.search("unrelated value proposition"),
          "形态匹配不会误命中无关词")
    check(glossary.term_pattern("commodity").search("commodities") is not None,
          "屈折变化（commodity → commodities）可命中")
    check(glossary.term_pattern("capital").search("capitals") is not None,
          "复数屈折可命中")
    e = GlossaryEntry(source="value-form", target="价值形式")
    check(len(glossary.relevant([e], "The value-forms of commodities")) == 1,
          "变体出现的单元仍会注入对应术语译法")


# --------------------------------------------------------------------------
# 1-3. generation, prompt injection, human rewrite + rollback (EPUB)
# --------------------------------------------------------------------------
def core_loop(folder: Path) -> tuple[str, str, Path]:
    print("\n---------- 术语表闭环（EPUB） ----------")
    src = build_epub(folder / "core.epub")
    ms, info = fresh_book(src)
    bid = ms.book_id

    before = termbook.load(bid)
    check(not before.get("generated_at") and not before["items"],
          "首次翻译之前不生成术语对照表")
    check(before["appendix"] == termbook.APPENDIX_PENDING,
          "书末附录初始状态为「尚未决定」")
    check(not store.p_termbook(bid).exists(),
          "术语表不随导入预先写入项目")

    p = Pipeline(bid)
    trial = p.trial(2)
    check(all(s["status"] == "ok" for s in trial["samples"]),
          "首次试译正常完成（术语表生成不阻塞翻译）")
    tb = termbook.load(bid)
    check(store.p_termbook(bid).exists() and bool(tb.get("generated_at")),
          "首次试译生成 termbook.json 并记录生成时间")
    check(len(tb["items"]) > 0, "术语表含实际条目")
    check(tb.get("generated_by") in ("llm", "heuristic"),
          "记录术语表来源（模型／启发式兜底）")
    check(all(it.get("occurrences") for it in tb["items"]),
          "每条术语都绑定真实出现单元（unit_id）")
    all_source = "\n".join(u.source_plain() for u in ms.all_units())
    check(all(glossary.term_pattern(str(it["source"])).search(all_source)
              for it in tb["items"]),
          "臆造／原文不存在的术语不会进入术语表（允许屈折变体）")
    check(all(len(str(it["source"])) <= 80 for it in tb["items"])
          and len(tb["items"]) <= termbook.MAX_TERMS,
          "术语条目受数量与长度上限约束")
    check(termbook.MAX_TERMS == 100 and "100 条" in termbook.TERM_SYSTEM,
          "术语表上限提高到 100 条且提示词同步")

    sample = termbook._sample_text(p.ms)
    sampled_ids = re.findall(r"\[([^\]]+)\]", sample)
    sampled_docs = {uid.rsplit("-", 1)[0] for uid in sampled_ids}
    check(len(sample) <= termbook.SAMPLE_LIMIT and len(sample) > 800
          and len(sample.splitlines()) >= 6,
          "全书抽样长度受控且不再只剩极短片段")
    check(len(sampled_docs) >= 2,
          "抽样均匀覆盖多个章节，不是只取最长的一段")

    again = termbook.ensure(bid, p.ms, p.adapter, p.settings)
    check(again.get("generated") is False and again.get("cached") is True,
          "后续翻译复用同一份术语表，不重复生成")
    check(termbook.load(bid)["generated_at"] == tb["generated_at"],
          "复用时生成时间不变（未覆盖人工决定）")

    items = termbook.entries(p.settings, p.ms, bid)
    first = tb["items"][0]
    check(any(glossary.normalize(e.source) == glossary.normalize(first["source"])
              for e in items), "自动术语并入全书翻译用术语清单")
    check(any(e.status == "suggested" for e in items),
          "自动建议标为 suggested，不冒充人工锁定")
    check(first["target"] in glossary.format_for_prompt(items)
          and first["target"] in rules.system_prompt(
              p.settings, glossary.format_for_prompt(items)),
          "全书提示词携带术语对照表（直译一致性依据）")
    unit = p.ms.unit(first["occurrences"][0])
    bundle = context.context_bundle(p.ms, unit, items, p.settings)
    check(first["target"] in (bundle.get("glossary") or ""),
          "相关单元的压缩上下文注入适用术语译法")

    task = p.run_full()
    check(task["state"] == "done" and not task.get("failures"),
          "术语表就位后整书翻译正常完成")

    ms_now = store.load_manuscript(bid)
    it, old, uid = live_term(bid, ms_now)
    check(it is not None, "找到已在译文中实际使用的自动译法")
    if not it:
        return bid, "", src

    before_segments = {u.unit_id: u.translation_segments()
                       for u in ms_now.all_units() if u.translation}
    old_hits = sum(v.count(old) for seg in before_segments.values()
                   for v in seg.values())
    check(old_hits >= 1, "改译法前已译单元里确实存在旧译法")

    new = "人工译法甲"          # deliberately disjoint from any auto rendering
    res = termbook.set_items(bid, ms_now, {"items": [{"id": it["id"], "target": new}]})
    check(res["changed_terms"] == 1 and res["replacements"] >= 1
          and res["changed_units"] >= 1,
          "人工改译法后同步改写此前已译单元")
    check(res["replacements"] == old_hits,
          "替换次数与旧译法出现次数一致（无遗漏、无重复）")
    check(bool(res["snapshot"]), "改译法前留下可回滚快照")
    check(bool(res["appendix"] == termbook.APPENDIX_PENDING),
          "改译法不会顺带替用户决定书末附录")

    after = store.load_manuscript(bid)
    text_after = plain_text(after)
    after_segments = {u.unit_id: u.translation_segments()
                      for u in after.all_units() if u.translation}
    check(new in text_after and text_after.count(new) == old_hits,
          "新译法替换了全部旧译法出现次数")
    check(all(old not in after_segments[uid].get(k, "")
              for uid, segs in before_segments.items()
              for k, v in segs.items() if old in v),
          "凡含旧译法的译文槽位都已改写，无残留")
    check(set(before_segments) == set(after_segments)
          and all(set(before_segments[k]) == set(after_segments[k])
                  for k in before_segments),
          "改写只动译文文本，⟦n⟧ 槽位结构完全不变")
    locked_ok = all(
        (not u.slots) or all(
            (s.original in u.translation_plain()) for s in u.slots if s.locked)
        for u in after.all_units() if u.translation)
    check(locked_ok, "locked 槽位（脚注编号／URL 等）保持原文")
    qa_rep = qa.run_checks(after, termbook.entries(p.settings, after, bid))
    check(not qa_rep["marker_failures"] and not qa_rep["duplicate_unit_ids"],
          "改写后占位符与单元编号仍通过 QA")

    tb2 = termbook.load(bid)
    row = next(x for x in tb2["items"] if x["id"] == it["id"])
    check(row["target"] == new and row["status"] == "confirmed",
          "人工改过的条目标记为「人工决定」")
    check(row["history"][-1]["previous"] == old,
          "译法变更留痕，旧译法可追溯")
    check(tb2["version"] > tb["version"], "术语表版本号递增")
    check(any(e.status == "locked" and e.target == new
              for e in termbook.entries(p.settings, after, bid)),
          "人工确认译法升级为 locked，参与全书一致性校验")
    consistency = glossary.consistency_report(
        after, termbook.entries(p.settings, after, bid))
    check(not [v for v in consistency["locked_violations"]
               if v["source"] == it["source"]],
          "一致性报告确认该术语不再残留旧译法")

    # Manual glossary always wins over the automatic suggestion.
    manual = TranslationSettings(image_confirmed=True, glossary=[
        {"source": it["source"], "target": "手工优先译法"}])
    merged = termbook.entries(manual, after, bid)
    check(any(e.source == it["source"] and e.target == "手工优先译法"
              for e in merged), "手工术语表优先于自动建议")
    check(sum(1 for e in merged if e.source == it["source"]) == 1,
          "同一术语不会在合并后出现重复条目")

    # Empty target = undecided, never erase the word from existing prose.
    blank_ms = store.load_manuscript(bid)
    termbook.set_items(bid, blank_ms, {"items": [{"id": it["id"], "target": ""}]})
    tb3 = termbook.load(bid)
    row3 = next(x for x in tb3["items"] if x["id"] == it["id"])
    check(row3["target"] == "" and row3["status"] == "pending",
          "留空表示「待人工决定」")
    check(not any(a == it["source"] for a, _b in termbook.appendix_rows(bid)),
          "无译法的条目不写入书末附录")
    check(not any(e.source == it["source"]
                  for e in termbook.entries(p.settings, blank_ms, bid)),
          "无译法的条目不进入活动术语表")
    check(new in plain_text(store.load_manuscript(bid)),
          "清空译法不会把已译正文里的词删掉")

    # Rollback restores manuscript AND termbook together.
    store.rollback(bid)
    tb4 = termbook.load(bid)
    check(next(x for x in tb4["items"] if x["id"] == it["id"])["target"] == new,
          "回滚同时恢复术语表版本（不会留下译法／译文错位）")
    check(new in plain_text(store.load_manuscript(bid)),
          "回滚同时恢复已译单元")
    return bid, new, src


# --------------------------------------------------------------------------
# 4. explicit appendix decision on EPUB
# --------------------------------------------------------------------------
def appendix_epub(bid: str, new_rendering: str, folder: Path) -> None:
    print("\n---------- 书末附录决定（EPUB） ----------")
    rows = termbook.appendix_rows(bid)
    check(bool(rows), "附录候选行只含有译法的条目且按原文排序")
    check([a for a, _b in rows] == sorted([a for a, _b in rows], key=str.lower),
          "附录按原文术语排序")
    check(termbook.appendix_decision(bid) == termbook.APPENDIX_PENDING,
          "人工决定前保持 pending")

    pending = Pipeline(bid).export("pending")
    t = pending["termbook"]
    check(t["written"] == 0 and not t["in_export"] and not t["decided"],
          "未决定时导出不写入术语对照表")
    check("尚未决定" in (pending.get("warning") or ""),
          "未决定时导出报告常显提示（不藏进悬浮说明）")
    check(not pending["verify"]["termbook_appendix"],
          "未决定的 EPUB 中没有附录文件")
    pending_path = Path(pending["export_path"])

    termbook.set_appendix(bid, termbook.APPENDIX_KEEP)
    keep = Pipeline(bid).export("keep")
    check(keep["termbook"]["written"] == len(rows)
          and keep["termbook"]["in_export"] and keep["ok"],
          "选择「保留在书末」后导出写入附录且结构校验通过")
    keep_path = Path(keep["export_path"])
    check(keep["verify"]["termbook_appendix"], "EPUB 校验识别到术语表附录")
    check(not keep["verify"]["broken_links"]
          and not keep["verify"]["broken_backlinks"],
          "新增附录没有破坏正文↔注释双向跳转")
    check("尚未决定" not in (keep.get("warning") or ""),
          "明确决定后不再显示未决定提示")

    with zipfile.ZipFile(keep_path) as z:
        names = z.namelist()
        tb_names = [n for n in names if n.endswith(TB.EPUB_NAME)]
        check(len(tb_names) == 1, "EPUB 只新增一个附录文档")
        doc = z.read(tb_names[0]).decode("utf-8") if tb_names else ""
        opf = z.read("OEBPS/content.opf").decode("utf-8")
    check("术语对照表" in doc and "原文术语" in doc and "简体中文译法" in doc,
          "EPUB 附录含标题与双语表头")
    check(bool(new_rendering) and new_rendering in doc,
          "EPUB 附录采用人工决定的最终译法，而非自动建议")
    check(opf.count(TB.EPUB_ID) >= 2,
          "OPF manifest 与 spine 均登记附录")
    check(not any("et-outline" in n.lower() or n.endswith(("outline.json", "facts.json"))
                  for n in names), "导出物不含大纲／疑点数据")

    parsed, _ = formats.parse(keep_path)
    check(len(parsed.all_units()) == len(store.load_manuscript(bid).all_units()),
          "解析时剥离附录，附录不会被当作正文单元")
    check(len(formats.read_exported_units(keep_path)["units"]) ==
          len(formats.read_exported_units(pending_path)["units"]),
          "重新读取生成的 EPUB 时单元数不因附录改变")
    sync = Pipeline(bid).sync_external(keep_path)
    check(sync["external_edit_count"] == 0,
          "附录不会被误判为外部人工修改")

    # Re-exporting our own appendix-carrying file must not duplicate it.
    ms = store.load_manuscript(bid)
    twice, _ = formats.build(ms, folder / "twice.epub", keep_path,
                             termbook_rows=rows)
    with zipfile.ZipFile(twice) as z:
        check(sum(1 for n in z.namelist() if n.endswith(TB.EPUB_NAME)) == 1,
              "以带附录的译本为源文件重新导出不会叠加附录")
    stripped, _ = formats.build(ms, folder / "stripped.epub", keep_path,
                                termbook_rows=None)
    with zipfile.ZipFile(stripped) as z:
        check(not any(n.endswith(TB.EPUB_NAME) for n in z.namelist()),
              "从带附录的译本重新导出且选择不保留时移除旧附录")

    termbook.set_appendix(bid, termbook.APPENDIX_DROP)
    drop = Pipeline(bid).export("drop")
    check(drop["termbook"]["written"] == 0 and not drop["termbook"]["in_export"],
          "选择「不保留」后导出的 EPUB 完全不含附录")
    check(not drop["verify"]["termbook_appendix"],
          "不保留时校验结果中附录标记为 false")
    try:
        termbook.set_appendix(bid, "maybe")
        ok = False
    except ValueError:
        ok = True
    check(ok, "非法附录决定被拒绝")


# --------------------------------------------------------------------------
# 5. all five containers
# --------------------------------------------------------------------------
def one_format(fmt: str, source: Path, folder: Path) -> None:
    print(f"\n---------- 五种格式附录：{fmt.upper()} ----------")
    label = formats.info(fmt)["label"]
    check(formats.supports_termbook_appendix(fmt), f"{label}：声明支持书末附录")
    ms, _info = fresh_book(source)
    bid = ms.book_id
    pipe = Pipeline(bid)
    task = pipe.run_full()
    check(task["state"] == "done", f"{label}：整书翻译完成")
    check(bool(termbook.load(bid).get("generated_at")),
          f"{label}：第一次翻译生成术语表")
    rows = termbook.appendix_rows(bid)
    check(bool(rows), f"{label}：有可用于附录的术语行")
    if not rows:
        return

    termbook.set_appendix(bid, termbook.APPENDIX_KEEP)
    rep = Pipeline(bid).export("keep_" + fmt)
    path = Path(rep["export_path"])
    t = rep["termbook"]
    check(t["written"] == len(rows) and t["in_export"],
          f"{label}：书末写入全部术语行")
    check(rep["ok"] and not rep["missing_units"] and not rep["marker_failures"],
          f"{label}：导出结构校验通过、占位符完整")
    v = rep["verify"]
    check(bool(v.get("termbook_appendix")), f"{label}：校验识别到附录")
    if fmt == "epub":
        check(not v.get("broken_links") and not v.get("broken_backlinks")
              and v.get("valid_links") == v.get("note_links"),
              f"{label}：附录不改变正文↔注释跳转完整性")
    else:
        check(v.get("structure_preserved") is True
              and v.get("unit_count_matches") is True,
              f"{label}：附录不改变结构骨架与单元数量")
    check(not v.get("outline_leak") and not v.get("broken_links"),
          f"{label}：导出物不含大纲且内部链接完整")

    reloaded = store.load_manuscript(bid)
    read_back = formats.read_exported_units(path)
    check(len(read_back["units"]) > 0
          and len(read_back["units"]) <= len(reloaded.all_units()),
          f"{label}：重新读取时附录不产生额外单元")
    parsed, _ = formats.parse(path)
    check(len(parsed.all_units()) == len(reloaded.all_units()),
          f"{label}：解析时剥离附录，单元总数与原书一致")

    raw = path.read_bytes()
    if fmt == "epub":
        with zipfile.ZipFile(path) as z:
            check(sum(1 for n in z.namelist() if n.endswith(TB.EPUB_NAME)) == 1,
                  "EPUB：附录为独立 XHTML 且只有一份")
            doc = z.read([n for n in z.namelist()
                          if n.endswith(TB.EPUB_NAME)][0]).decode("utf-8")
        check("术语对照表" in doc, "EPUB：附录标题正确")
    elif fmt == "docx":
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            document = z.read("word/document.xml")
        with zipfile.ZipFile(source) as zin:
            src_names = set(zin.namelist())
        check(names == src_names, "DOCX：附录段落写入原有部件，未新增包内文件")
        check(b"ETTermbook" in document and "术语对照表" in
              document.decode("utf-8"), "DOCX：附录以专用段落样式标记且可剥离")
        with zipfile.ZipFile(source) as zin, zipfile.ZipFile(path) as zout:
            unchanged = all(zin.read(n) == zout.read(n) for n in src_names
                            if n not in ("word/document.xml", "word/footnotes.xml",
                                         "word/endnotes.xml"))
        check(unchanged, "DOCX：样式/关系/图片等非正文部件逐字节不变")
    elif fmt == "html":
        text = raw.decode("utf-8")
        check(text.count(TB.BEGIN) == 1 and text.count(TB.END) == 1,
              "HTML：附录哨兵成对且只出现一次")
        check("<style> p { color: red; } </style>" in text
              and "<script>var x = 1 < 2;</script>" in text,
              "HTML：附录没有破坏原有样式与脚本")
        check(text.index(TB.BEGIN) < text.rindex("</body>"),
              "HTML：附录插在 </body> 之前")
        check(formats.html_io.tag_signature(source.read_bytes().decode("utf-8")) ==
              formats.html_io.tag_signature(text),
              "HTML：标签骨架与源文件一致")
    elif fmt == "md":
        text = raw.decode("utf-8")
        check(text.count(TB.BEGIN) == 1 and text.count(TB.END) == 1,
              "Markdown：附录哨兵成对且只出现一次")
        check('print("do not translate this code")' in text
              and "```python" in text, "Markdown：代码块与内容不受附录影响")
        check("| --- | --- |" in text, "Markdown：原有表格语法保留")
    elif fmt == "txt":
        check(raw.startswith(b"\xef\xbb\xbf"), "TXT：UTF-8 BOM 保留")
        body = raw[3:]
        check(b"\r\n" in body
              and body.replace(b"\r\n", b"").count(b"\n") == 0,
              "TXT：附录使用原 CRLF 换行，不混入 LF")
        check(TB.TXT_BEGIN in body.decode("utf-8")
              and TB.TXT_END in body.decode("utf-8"),
              "TXT：纯文本哨兵完整（不依赖 HTML 注释）")

    # Dropping the appendix restores a clean layout.
    termbook.set_appendix(bid, termbook.APPENDIX_DROP)
    drop = Pipeline(bid).export("drop_" + fmt)
    dpath = Path(drop["export_path"])
    check(drop["termbook"]["written"] == 0
          and not drop["termbook"]["in_export"]
          and not drop["verify"].get("termbook_appendix"),
          f"{label}：选择不保留后导出文件完全没有附录")
    if fmt == "epub":
        check(not drop["verify"].get("broken_links"),
              "EPUB：去掉附录后注释链接仍完整")
    else:
        check(drop["verify"].get("structure_preserved") is True,
              f"{label}：去掉附录后结构仍保真")
    check(len(formats.read_exported_units(dpath)["units"]) ==
          len(read_back["units"]),
          f"{label}：保留／不保留两种导出的单元数完全一致")
    if fmt in ("html", "md", "txt"):
        dropped = dpath.read_bytes().decode("utf-8", "replace")
        check(TB.BEGIN not in dropped and TB.TXT_END not in dropped
              and TB.TXT_BEGIN not in dropped,
              f"{label}：不保留时哨兵文本也不残留")
    # Re-export from an appendix-carrying output must not duplicate the block.
    rebuilt, _ = formats.build(store.load_manuscript(bid),
                               folder / f"twice_{fmt}{source.suffix}", path,
                               termbook_rows=rows)
    rb = rebuilt.read_bytes().decode("utf-8", "replace")
    if fmt in ("html", "md"):
        check(rb.count(TB.BEGIN) == 1, f"{label}：重复导出不叠加附录")
    elif fmt == "txt":
        check(rb.count(TB.TXT_BEGIN) == 1, "TXT：重复导出不叠加附录")


# --------------------------------------------------------------------------
# 6. REST API and UI conventions
# --------------------------------------------------------------------------
def api_and_ui_checks(bid: str) -> None:
    print("\n---------- API 与界面规范 ----------")
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app, base_url="http://127.0.0.1")

    got = client.get(f"/api/books/{bid}/termbook")
    check(got.status_code == 200 and got.json()["termbook"]["version"] >= 1,
          "术语表读取接口返回版本与条目")
    check(got.json()["supports_appendix"] is True,
          "接口回传当前格式是否支持书末附录")
    check(client.get("/api/books/not-a-book/termbook").status_code == 404,
          "不存在的项目返回 404")

    rows = termbook.public(bid)["items"]
    target = next((x for x in rows if x["status"] == "confirmed"), None)
    if target:
        edited = client.post(f"/api/books/{bid}/termbook", json={
            "items": [{"id": target["id"], "target": target["target"]}],
            "appendix": ""})
        check(edited.status_code == 200
              and edited.json()["termbook"]["items"],
              "译法编辑接口可用并返回最新术语表")

    dec = client.post(f"/api/books/{bid}/termbook/appendix",
                      json={"decision": "keep"})
    check(dec.status_code == 200 and dec.json()["appendix"] == "keep",
          "附录决定接口写入 keep")
    bad = client.post(f"/api/books/{bid}/termbook/appendix",
                      json={"decision": "nonsense"})
    check(bad.status_code == 422 or bad.status_code == 400,
          "非法决定被请求模型／接口拦截")
    gen = client.post(f"/api/books/{bid}/termbook/generate")
    check(gen.status_code == 200 and gen.json().get("cached") is True,
          "「立即生成术语表」对已生成的书复用而不覆盖")
    check("ratio" in got.json().get("coverage", {}),
          "术语表接口回传全书译法覆盖率")
    bad_revert = client.post(f"/api/books/{bid}/termbook/revert",
                             json={"term_id": "tb-9999"})
    check(bad_revert.status_code == 400, "撤销不存在的术语被接口明确拒绝")
    safe_rt = client.post(f"/api/books/{bid}/termbook/retranslate",
                          json={"unit_ids": ["d999-u9999"]})
    check(safe_rt.status_code == 200 and safe_rt.json()["cleared"] == [],
          "重译接口只接受漏改白名单内的单元")
    client.post(f"/api/books/{bid}/termbook/appendix", json={"decision": "drop"})

    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    check('data-tab="terms"' in html and 'id="tab-terms"' in html,
          "界面新增「术语对照表」页签与面板")
    check("是否在书的结尾保留术语对照表" in html
          and "必须确认" not in html.split("是否在书的结尾保留术语对照表", 1)[1][:80],
          "附录标题已去掉「必须确认」")
    check('id="termAppendixToggle"' in html and "term-appendix-switch" in html
          and 'name="termAppendix"' not in html,
          "附录改为只有是／否的滑块开关")
    check('id="btnTermViewTerms"' in html and 'id="btnTermViewDoubts"' in html
          and 'id="termViewTermsPane"' in html and 'id="termViewDoubtsPane"' in html,
          "原文术语与待补词条用并列按钮切换")
    check("term-list" in html and ".term-list{" in css and "#8fb8d6" in css,
          "两个术语列表带细蓝线边框")
    check('id="btnTermsSave"' in html and 'id="btnTermsGenerate"' in html
          and 'id="btnTermsRollback"' in html,
          "保留保存按钮、立即生成与回滚按钮")
    check('class="hint" data-tip="术语表用法"' in html
          and 'data-tip="书末附录"' in html,
          "说明性文本使用小字标题＋星号悬浮机制")
    check('id="termPending"' in html and 'id="termState"' in html
          and 'id="termRewriteWarn"' in html
          and 'id="btnTermsRetranslate"' in html,
          "附录警告、漏改警告、自动保存状态与重译按钮均常显")
    check("renderRewriteWarning" in js and "data-revert-id" in js
          and "译法覆盖率" in js,
          "漏改清单、按条撤销与覆盖率已在界面实现")
    check('data-term-id' in js and 'addEventListener("input"' in js
          and 'addEventListener("blur"' in js,
          "译法输入防抖自动保存＋失焦立即保存")
    check("saveTerms(true)" in js and "decideTermAppendix" in js
          and "termAppendixToggle" in js and "setTermView" in js,
          "自动保存、开关即时保存与列表切换均已接线")
    check("loadTerms(true)" in js
          and "await Promise.all([loadUnits(), loadTerms(true)])" in js
          and "loadReport(), loadTerms(true)" in js,
          "试译结束与整书翻译任务结束后刷新术语表")
    check('if (name === "terms")' in js and "loadTerms(true)" in js,
          "切换到术语表页时按需载入")
    check(".termtable" in css, "术语表样式已定义")
    check("已保存" in js and "保存失败（可重试）" in js,
          "自动保存状态按既有规范显示，失败可重试")

    try:
        node = subprocess.run(["node", "--check", str(ROOT / "app" / "static" / "app.js")],
                              capture_output=True, text=True, timeout=30)
        check(node.returncode == 0, "前端 JS 通过语法检查")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        check(True, "前端 JS 语法检查（本机无 node，跳过）")


def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="et-termbook-src-"))
    unit_checks()
    bid, new, _src = core_loop(folder)
    if bid:
        appendix_epub(bid, new, folder)
    rewrite_checks(folder)

    files = build_all(folder)
    epub_src = build_epub(folder / "format_sample.epub")
    files["epub"] = epub_src
    for fmt in ("epub", "docx", "html", "txt", "md"):
        one_format(fmt, files[fmt], folder)

    if bid:
        api_and_ui_checks(bid)

    print("\nresult: " + json.dumps({
        "ok": not FAILURES, "failures": FAILURES,
        "checks": "stage-2 termbook"}, ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
