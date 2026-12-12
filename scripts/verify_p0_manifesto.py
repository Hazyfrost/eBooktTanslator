"""End-to-end P0 verification using Communist Manifesto (Marx, Engels) EPUB.

Verifies:
1. Real EPUB import of Communist Manifesto (documents, units, multi-slot units).
2. P0-2 Short-unit packing & Partial Salvage (when 1 unit in a 4-unit batch has
   broken markers, the other 3 units are salvaged without re-translation and
   only the 1 broken unit is fetched individually).
3. P0-1 AI Review upgrades:
   - Locked glossary injection (bourgeoisie -> 资产阶级, proletariat -> 无产阶级)
   - Cross-chunk 2-unit <CONTEXT_ONLY> overlap
   - Multi-slot inline structure preservation on issue adoption (unit.downgraded == False)
   - Incremental chunk_cache hit on second review run (0 redundant model calls)
4. Full EPUB export structural validation.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-manifesto-"))))

from app import ai_review, batching, glossary, pipeline as pipeline_mod, rules, store  # noqa: E402
from app.llm import LLMResult, MockAdapter  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from app.schemas import GlossaryEntry  # noqa: E402

EPUB_PATH = Path(r"c:\Users\Chirnelle\Downloads\Communist Manifesto (Marx, Engels) (z-library.sk, 1lib.sk, z-lib.sk).epub")


def main() -> int:
    failures: list[str] = []

    def check(ok: bool, label: str) -> None:
        print(("PASS  " if ok else "FAIL  ") + label)
        if not ok:
            failures.append(label)

    check(EPUB_PATH.is_file(), f"找到《共产党宣言》测试 EPUB（{EPUB_PATH.stat().st_size} bytes）")
    ms, _ = import_book(EPUB_PATH)
    all_units = ms.all_units()
    vis_units = [u for u in ms.visible_units() if u.source_plain().strip()]
    multi_slot_units = [u for u in vis_units if sum(1 for s in u.slots if not s.locked) > 1]
    check(len(ms.documents) > 0 and len(vis_units) > 50,
          f"成功解析《共产党宣言》：{len(ms.documents)} 个章节文档、{len(vis_units)} 个可见段落、"
          f"{len(multi_slot_units)} 个多槽位内联格式段落")

    # Configure settings & lock core Marxist terms
    settings = store.load_settings(ms.book_id)
    settings.image_confirmed = True
    settings.names_lookup = False
    settings.names_web_fallback = False
    settings.glossary = [
        GlossaryEntry(source="bourgeoisie", target="资产阶级", status="locked"),
        GlossaryEntry(source="proletariat", target="无产阶级", status="locked"),
        GlossaryEntry(source="class struggle", target="阶级斗争", status="locked"),
    ]
    store.save_settings(ms.book_id, settings)

    # ---- Test P0-2: Partial Salvage on real Manifesto short units ----
    groups = batching.plan(vis_units, settings)
    batch_groups = [g for g in groups if g["kind"] == "batch" and len(g["units"]) >= 3]
    check(len(batch_groups) > 0, f"《共产党宣言》规划出 {len(batch_groups)} 组可合并短段批次")

    sample_batch = batch_groups[0]["units"]
    _, offs = batching.build_prompt(sample_batch, settings, ms.title)
    # Build a synthetic batch reply where unit #1 has corrupted markers ("坏标记")
    # while all other units in the batch have valid shifted markers.
    synthetic_parts: list[str] = []
    for idx, (u, off) in enumerate(zip(sample_batch, offs)):
        if idx == 1:
            synthetic_parts.append("没有标记的坏段落译文")
        else:
            marked = "".join(f"⟦{s.index + off}⟧测试译文片段{s.index}" for s in u.slots)
            synthetic_parts.append(marked)
    synthetic_text = batching.SEG.join(synthetic_parts)

    check(batching.split_output(synthetic_text, sample_batch, offs) is None,
          "旧版 split_output 对含单段瑕疵的批次返回 None（原本会整批作废）")
    salvaged = batching.salvage_output(synthetic_text, sample_batch, offs)
    check(salvaged is not None and salvaged[1] is None
          and sum(1 for x in salvaged if x is not None) == len(sample_batch) - 1,
          f"新版 salvage_output 成功抢救 {len(sample_batch) - 1}/{len(sample_batch)} 段合法译文，仅标记第 2 段需重译")

    # Verify Pipeline._translate_batch partial salvage execution
    orig_get_adapter = pipeline_mod.get_adapter
    single_fetches = {"count": 0}

    class PartialFailBatchAdapter(MockAdapter):
        def complete(self, system: str, user: str, purpose: str = "translate") -> LLMResult:
            if "【短段合并翻译】" in user:
                return LLMResult(payload={"text": synthetic_text}, tokens_in=40, tokens_out=20, model="mock")
            single_fetches["count"] += 1
            return super().complete(system, user, purpose)

    try:
        pipeline_mod.get_adapter = lambda *a, **k: PartialFailBatchAdapter("en")
        pipe = Pipeline(ms.book_id)
        batch_res = pipe._translate_batch(sample_batch)
        check(batch_res["fallback"] is True and batch_res["saved"] == len(sample_batch) - 2,
              f"Pipeline._translate_batch 部分回退成功：省下 {batch_res['saved']} 次请求")
        check(single_fetches["count"] == 1,
              f"仅对损坏的 1 个短段发起单段回退请求（实际单段请求数={single_fetches['count']}，而非 {len(sample_batch)}）")
        check(all(rules.validate_markers(u, p["text"]) for u, p in batch_res["payloads"]),
              "部分抢救＋单段补译合并后，整批所有单元 100% 通过标记校验")
    finally:
        pipeline_mod.get_adapter = orig_get_adapter

    # ---- Translate full Communist Manifesto (mock) so all units have translations ----
    pipe_full = Pipeline(ms.book_id)
    task = pipe_full.run_full(resume=True)
    check(task["state"] in ("done", "done_with_errors") and task["done"] == task["total"],
          f"《共产党宣言》整书翻译完成：{task['done']}/{task['total']} 段")

    # ---- Test P0-1: AI Review upgrades on translated Communist Manifesto ----
    ms_translated = store.load_manuscript(ms.book_id)
    vis_translated = [u for u in ms_translated.visible_units() if u.source_plain().strip()]
    chunks = list(ai_review._chunks(vis_translated))
    check(len(chunks) >= 2, f"AI 审阅将《共产党宣言》切分为 {len(chunks)} 个审阅批次")

    # Verify glossary injection & <CONTEXT_ONLY> overlap in batch #2 prompt
    c2 = chunks[1]
    c1_tail = chunks[0][-2:]
    joined_c2 = "\n".join(u.source_plain() for u in c2)
    rel_terms = glossary.relevant(pipe_full.items, joined_c2, "en")
    g_text = glossary.format_for_prompt(rel_terms)
    p_text = ai_review._prompt(ms.book_id, c2, 2, len(chunks),
                               glossary_text=g_text, prev_context=c1_tail)
    check("【本批适用的全书锁定术语" in p_text and ("资产阶级" in p_text or "无产阶级" in p_text),
          "AI 审阅 Prompt 自动注入本批命中的《共产党宣言》全书锁定术语（资产阶级/无产阶级）")
    check("<CONTEXT_ONLY>" in p_text and c1_tail[-1].unit_id in p_text,
          "AI 审阅 Prompt 自动注入上一批末尾 2 段 <CONTEXT_ONLY> 只读跨块上下文")

    # Pick a real multi-slot unit in Communist Manifesto and verify markers="keep" + non-downgrading adoption
    ms_multi = [u for u in vis_translated if sum(1 for s in u.slots if not s.locked) > 1]
    check(len(ms_multi) > 0, f"找到《共产党宣言》多槽位已译段落（共 {len(ms_multi)} 段）")
    target_multi = ms_multi[0]
    p_multi = ai_review._prompt(ms.book_id, [target_multi], 1, 1)
    check(f'<UNIT id="{target_multi.unit_id}" markers="keep">' in p_multi and "⟦0⟧" in p_multi,
          f"多槽位段落（{target_multi.unit_id}，{len(target_multi.slots)} 槽位）在审阅 Prompt 中携带 ⟦数字⟧ 标记与 markers=\"keep\"")

    # Run AI Review with a simulated review adapter that emits an issue on target_multi
    review_calls = {"count": 0}
    marked_replacement = "".join(
        f"⟦{s.index}⟧" + (s.original if s.locked else f"审阅修订后的中文片段{s.index}")
        for s in target_multi.slots
    )

    class ManifestoReviewAdapter(MockAdapter):
        def complete(self, system: str, user: str, purpose: str = "translate", **kw) -> LLMResult:
            if purpose == "review":
                review_calls["count"] += 1
                if target_multi.unit_id in user:
                    return LLMResult(payload={"issues": [{
                        "unit_id": target_multi.unit_id,
                        "type": "term",
                        "severity": "medium",
                        "confidence": "high",
                        "quote": target_multi.source_plain()[:40],
                        "problem": "术语与句式可更贴合宣言定本",
                        "suggestion": "统一译为资产阶级与无产阶级并保留槽位",
                        "replacement": marked_replacement,
                    }]}, tokens_in=120, tokens_out=45, model="mock", purpose="review")
                return LLMResult(payload={"issues": []}, tokens_in=100, tokens_out=10, model="mock", purpose="review")
            return super().complete(system, user, purpose)

    try:
        pipeline_mod.get_adapter = lambda *a, **k: ManifestoReviewAdapter("en")
        ai_review.start(ms.book_id)
        deadline = time.time() + 15
        while time.time() < deadline:
            st = ai_review.public(ms.book_id)
            if not st.get("running") and st.get("state") == "done":
                break
            time.sleep(0.1)
        st1 = ai_review.public(ms.book_id)
        first_calls = review_calls["count"]
        check(st1["state"] == "done" and first_calls == len(chunks) and len(st1["issues"]) == 1,
              f"首次 AI 审阅完成：请求 {first_calls} 批，检出 1 条多槽位术语问题")

        # Adopt the issue with marked replacement -> verify unit.downgraded is False
        issue_id = st1["issues"][0]["id"]
        ai_review.apply_issue(ms.book_id, issue_id, marked_replacement, mode="adopt")
        ms_after1 = store.load_manuscript(ms.book_id)
        u_after1 = ms_after1.unit(target_multi.unit_id)
        check(u_after1 is not None and u_after1.downgraded is False
              and rules.validate_markers(u_after1, u_after1.translation or ""),
              "采纳带 ⟦数字⟧ 的审阅替换后，多槽位段落 unit.downgraded == False 且内联结构零坍缩")

        # Also test plain-text replacement on multi-slot unit -> proportional distribution keeps downgraded == False
        ai_review._write_plain_translation(u_after1, "一段不带标记但需要保留多槽位结构的完整中文审阅修订译文。")
        check(u_after1.downgraded is False and rules.validate_markers(u_after1, u_after1.translation or "")
              and all(s.original if s.locked else u_after1.translation_segments().get(s.index, "")
                      for s in u_after1.slots),
              "采纳纯文本审阅替换时，多槽位段落按比例分配到各非锁定槽位，unit.downgraded == False")

        # Run AI Review a second time after adopting 1 unit edit -> 16/17 chunks hit cache, only 1 chunk re-reviewed!
        review_calls["count"] = 0
        ai_review.start(ms.book_id)
        deadline = time.time() + 15
        while time.time() < deadline:
            st2 = ai_review.public(ms.book_id)
            if not st2.get("running") and st2.get("state") == "done":
                break
            time.sleep(0.05)
        st2 = ai_review.public(ms.book_id)
        check(review_calls["count"] == 1 and st2.get("cache_hits") == len(chunks) - 1,
              f"修改 1 段后二次增量审阅：自动跳过未改动的 {st2.get('cache_hits')}/{len(chunks)} 批，仅重审修改的 {review_calls['count']} 批")

        # Run AI Review a third time with 0 edits -> 17/17 chunks hit cache, 0 model requests!
        review_calls["count"] = 0
        ai_review.start(ms.book_id)
        deadline = time.time() + 15
        while time.time() < deadline:
            st3 = ai_review.public(ms.book_id)
            if not st3.get("running") and st3.get("state") == "done":
                break
            time.sleep(0.05)
        st3 = ai_review.public(ms.book_id)
        check(review_calls["count"] == 0 and st3.get("cache_hits") == len(chunks),
              f"无改动再次审阅：100% 命中 chunk_cache（{st3.get('cache_hits')}/{len(chunks)} 批，新增模型请求 0 次）")
    finally:
        pipeline_mod.get_adapter = orig_get_adapter

    # ---- Export EPUB and verify structural integrity ----
    export_report = Pipeline(ms.book_id).export("manifesto_p0_verified")
    check(bool(export_report.get("ok")) and not export_report.get("downgraded_units"),
          f"《共产党宣言》最终导出 EPUB 结构校验通过（downgraded_units={len(export_report.get('downgraded_units') or [])}）")

    print("\nresult:", json.dumps({"ok": not failures, "failures": failures}, ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
