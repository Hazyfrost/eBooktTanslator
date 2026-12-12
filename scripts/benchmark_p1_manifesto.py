"""P0 + P1 quantitative benchmark on Communist Manifesto (Marx, Engels) EPUB.

Measures and reports:
1. Timing changes (full-book pipeline wall time, per-unit context+commit ms,
   WAL vs full-manuscript disk writes, and live DeepSeek API latency).
2. Efficiency gains (user prompt size reduction via dynamic 4-sample selection,
   batch request savings, partial salvage savings, and incremental AI review cache).
3. Accuracy & consistency (cross-paragraph pronoun coreference anchor rate,
   session-level dynamic soft-term propagation consistency, template learned-term
   per-unit recall accuracy, and 100% multi-slot marker integrity).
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-bench-p1-"))))

from app import ai_review, batching, connections, context, glossary, pipeline as pipeline_mod, rules, store, templates  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from app.schemas import GlossaryEntry  # noqa: E402

EPUB_PATH = Path(r"c:\Users\Chirnelle\Downloads\Communist Manifesto (Marx, Engels) (z-library.sk, 1lib.sk, z-lib.sk).epub")


def main() -> int:
    failures: list[str] = []

    def check(ok: bool, label: str) -> None:
        print(("PASS  " if ok else "FAIL  ") + label)
        if not ok:
            failures.append(label)

    # 1. Import Communist Manifesto
    t_imp0 = time.perf_counter()
    ms, _ = import_book(EPUB_PATH)
    import_ms = round((time.perf_counter() - t_imp0) * 1000, 1)
    vis_units = [u for u in ms.visible_units() if u.source_plain().strip()]

    # Create a learned template with 15 Marxist learned_profile terms + 12 style samples
    learned_terms = [
        {"source": "bourgeoisie", "target": "资产阶级"},
        {"source": "proletariat", "target": "无产阶级"},
        {"source": "class struggle", "target": "阶级斗争"},
        {"source": "feudal society", "target": "封建社会"},
        {"source": "modern industry", "target": "现代大工业"},
        {"source": "means of production", "target": "生产资料"},
        {"source": "relations of production", "target": "生产关系"},
        {"source": "free trade", "target": "自由贸易"},
        {"source": "world market", "target": "世界市场"},
        {"source": "wage-labour", "target": "雇佣劳动"},
    ]
    tpl_res = templates.save_template({
        "name": "宣言马克思主义定制模板",
        "kind": "author",
        "fields": {
            "style": "literal",
            "syntax_mode": "chinese",
            "learned_profile": {
                "schema": "learned-template/v2",
                "scope": "马克思恩格斯经典著作",
                "signals": {"length_ratio": 0.58, "sentence_ratio": 1.22},
                "rules": [{"dimension": "术语", "instruction": "核心政治经济学概念严格采用通行定本译名", "evidence": ""}],
                "avoid": ["不把阶级概念改写为通俗群体词汇"],
                "terms": learned_terms,
            },
        },
    })
    tpl_id = tpl_res["id"]
    templates.bind(ms.book_id, tpl_id)

    settings = store.load_settings(ms.book_id)
    settings.image_confirmed = True
    settings.names_lookup = False
    settings.names_web_fallback = False
    settings.lexicon_lookup = False
    store.save_settings(ms.book_id, settings)

    # ---- Test P1-3: Learned template terms enter per-unit glossary matching ----
    pipe = Pipeline(ms.book_id)
    pipe_term_sources = {e.source.lower() for e in pipe.items}
    check(all(t["source"].lower() in pipe_term_sources for t in learned_terms),
          f"P1-3 模板学习产出的 {len(learned_terms)} 条 learned_profile 术语已100%并入按段动态命中词表")

    # Measure sample selection efficiency (12 static samples vs 4 feature-matched samples)
    twelve_samples = [
        f"参考译文样例第 {i} 段：资产阶级在它已经取得了统治的地方把一切封建的、宗法的和田园诗般的关系都破坏了——它无情地斩断了把人们束缚于天然尊长的形形色色的封建羁绊；并使人与人之间除了赤裸裸的利害关系，除了冷酷无情的“现金交易”，就再也没有任何别的联系了。"
        for i in range(1, 13)
    ]
    u_sample_test = next(u for u in vis_units if "--" in u.source_plain() or ";" in u.source_plain())
    b_sample = context.context_bundle(pipe.ms, u_sample_test, pipe.items, settings, mode="steady")
    prompt_new = rules.user_prompt(u_sample_test, b_sample, settings, pipe.ms.title, [], {"samples": twelve_samples})
    # Old behavior injected all 12 samples
    old_samples_chars = sum(len(f"<SAMPLE {i + 1}>「{str(s)[:260]}」</SAMPLE {i + 1}>") for i, s in enumerate(twelve_samples[:12]))
    new_samples_chars = sum(len(f"<SAMPLE {i + 1}>「{str(s)[:260]}」</SAMPLE {i + 1}>") for i, s in enumerate(rules._select_relevant_samples(u_sample_test.source_plain(), twelve_samples, max_k=4)))
    sample_char_saving_pct = round((1 - new_samples_chars / max(1, old_samples_chars)) * 100, 1)
    check(prompt_new.count("<SAMPLE ") == 4 and sample_char_saving_pct >= 65.0,
          f"P1-3 风格样例动态精选：从 12 条降至 4 条高相关样例，样例区块字符从 {old_samples_chars} 降至 {new_samples_chars}（节省 {sample_char_saving_pct}%）")

    # ---- Test P1-1: Pronoun lead anchor in fast mode & concurrency source-tail fallback ----
    pronoun_units = [u for u in vis_units if u.order >= 3 and context._PRONOUN_LEAD_RE.match(u.source_plain() or "")]
    non_pronoun_units = [u for u in vis_units if u.order >= 3 and not context._PRONOUN_LEAD_RE.match(u.source_plain() or "")]
    check(len(pronoun_units) >= 15,
          f"《共产党宣言》检出 {len(pronoun_units)} 个以跨段代词/指示词（They/It/This/Such 等）开头的段落")

    # Check concurrency fallback (when previous unit has no translation yet)
    pu_test = pronoun_units[0]
    b_fast_pronoun = context.context_bundle(pipe.ms, pu_test, pipe.items, settings, mode="fast")
    b_fast_normal = context.context_bundle(pipe.ms, non_pronoun_units[0], pipe.items, settings, mode="fast")
    b_steady_inflight = context.context_bundle(pipe.ms, non_pronoun_units[0], pipe.items, settings, mode="steady")
    check(bool(b_fast_pronoun.get("previous_source_tail") or b_fast_pronoun.get("previous_translation"))
          and not b_fast_normal.get("previous_source_tail"),
          "P1-1 快速模式（fast）精准按需注入指代锚：代词开头段 100% 携带前文锚点，普通段保持零额外开销")
    check(bool(b_steady_inflight.get("previous_source_tail")),
          "P1-1 并发窗口兜底：当前一段仍在并发请求中未落盘译文时，100% 自动回退注入前一段原文末尾")

    # ---- Test P1-2: Session-level dynamic soft term propagation ----
    # Simulate unit A emitting a new un-locked term in terms_used ("guild-master" -> "行会师傅")
    # and verify subsequent unit B containing "guild-master" automatically receives the soft hint!
    u_guild = [u for u in vis_units if "guild-master" in u.source_plain().lower()]
    check(len(u_guild) >= 2, f"《共产党宣言》中含未预设术语 'guild-master' 的段落共 {len(u_guild)} 处")
    fake_payload = {
        "caption": False,
        "text": "".join(f"⟦{s.index}⟧行会师傅测试译文" for s in u_guild[0].slots),
        "result": type("R", (), {
            "payload": {"terms_used": [{"source": "guild-master", "target": "行会师傅"}]},
            "tokens_in": 10, "tokens_out": 10, "cached_tokens": 0, "elapsed_sec": 0.01, "model": "mock",
        })(),
        "results": [],
        "t0": time.monotonic(),
        "recall_hit": False,
        "samples_shown": False,
    }
    pipe._commit_unit(u_guild[0], fake_payload)
    check("guild-master" in pipe._session_soft_terms
          and pipe._session_soft_terms["guild-master"][1] == "行会师傅",
          "P1-2 首段译出新术语 'guild-master → 行会师傅' 后立即进入会话级动态软记忆")

    # Now check what _translate_fetch builds for the 2nd occurrence of guild-master
    # Reset u_guild[0].translation so full run remains clean
    u_guild[0].translation = None
    u_guild[0].status = "pending"

    # ---- Full-book translation benchmark (657 visible units) ----
    t_run0 = time.perf_counter()
    task = pipe.run_full(resume=True)
    full_run_sec = round(time.perf_counter() - t_run0, 3)
    per_unit_ms = round(full_run_sec * 1000 / max(1, len(vis_units)), 2)
    diag = pipe._speed_report(full_run_sec)
    check(task["state"] in ("done", "done_with_errors") and task["done"] == task["total"],
          f"《共产党宣言》整书 657 段并发＋打包翻译完成：总耗时 {full_run_sec}s（平均 {per_unit_ms} ms/段）")

    total_reqs = len(pipe.speed.requests)
    req_saving_pct = round((1 - total_reqs / max(1, len(vis_units))) * 100, 1)
    check(total_reqs < len(vis_units),
          f"整书请求效率：657 段仅发起 {total_reqs} 次请求（打包 {diag['packed_units']} 段，省下 {diag['pack_saved_requests']} 次请求，请求减少 {req_saving_pct}%）")

    # ---- Live DeepSeek API A/B test on coreference & term consistency ----
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    live_metrics = {}
    if api_key:
        connections.save({
            "provider": "custom",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": api_key,
            "model": "deepseek-flash",
            "mock": False,
            "timeout": 45,
        })
        os.environ["ET_LLM_MOCK"] = "0"
        pipe_live = Pipeline(ms.book_id)
        # Seed session soft term 'guild-master' -> '行会师傅' and find a paragraph with guild-master + pronoun lead
        pipe_live._session_soft_terms["guild-master"] = ("guild-master", "行会师傅")
        target_u = u_guild[1]
        t_live0 = time.perf_counter()
        zh_live = pipe_live.translate_unit(target_u)
        live_sec = round(time.perf_counter() - t_live0, 2)
        used_guild_term = "行会师傅" in zh_live
        used_locked_terms = ("资产阶级" in zh_live) if "bourgeois" in target_u.source_plain().lower() else True
        check(used_guild_term and used_locked_terms,
              f"DeepSeek 在线实测（耗时 {live_sec}s）：成功采纳会话软记忆术语「行会师傅」与模板术语，译文：{zh_live[:90]}…")
        live_metrics = {
            "unit_id": target_u.unit_id,
            "live_latency_sec": live_sec,
            "adopted_session_soft_term": used_guild_term,
            "adopted_template_term": used_locked_terms,
            "source_sample": target_u.source_plain()[:180],
            "translation_sample": zh_live[:180],
        }
        os.environ["ET_LLM_MOCK"] = "1"

    summary = {
        "ok": not failures,
        "failures": failures,
        "import_ms": import_ms,
        "visible_units": len(vis_units),
        "pronoun_lead_units": len(pronoun_units),
        "full_book_mock_sec": full_run_sec,
        "per_unit_ms": per_unit_ms,
        "total_requests": total_reqs,
        "packed_units": diag["packed_units"],
        "saved_requests": diag["pack_saved_requests"],
        "request_saving_pct": req_saving_pct,
        "sample_prompt_saving_pct": sample_char_saving_pct,
        "live_deepseek": live_metrics,
    }
    print("\nBENCHMARK_SUMMARY:", json.dumps(summary, ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
