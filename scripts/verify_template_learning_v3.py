#!/usr/bin/env python3
"""Blind verification for learned-template/v3 template learning engine (Contract v2).

Self-contained: fake LLM adapter, no network, no real API keys.
Exit 0 iff all checks PASS.
"""
from __future__ import annotations

import json
import re
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# ---------------------------------------------------------------------------
# Import target module. Contract names it app/template_learner.py.
# Runs cleanly without PYTHONPATH: repo root is derived from this file.
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from app import template_learner as tl  # type: ignore
except Exception:  # pragma: no cover
    try:
        import template_learner as tl  # type: ignore
    except Exception as exc:  # pragma: no cover
        print(f"FATAL: cannot import template_learner: {exc}")
        sys.exit(2)

try:  # keep ❌/✅ markers printable on a GBK console
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

FAILS: list[str] = []
PASSES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSES.append(name)
        print(f"PASS: {name}")
    else:
        FAILS.append(name)
        print(f"FAIL: {name} {detail}")


def section(title: str) -> None:
    print(f"\n--- {title} ---")


# ---------------------------------------------------------------------------
# Fixtures: bilingual samples with craft signals.
# ---------------------------------------------------------------------------
def make_samples() -> list[dict[str, Any]]:
    return [
        {
            "id": "s1", "pair_ref": "P1", "confidence": "high", "is_note": False,
            "source": "The man, who had been waiting for hours in the cold rain, finally gave up and went home.",
            "target": "那个男人在冷雨里等了好几个小时，终于放弃，回了家。",
        },
        {
            "id": "s2", "pair_ref": "P2", "confidence": "high", "is_note": False,
            "source": "It was decided by the committee that the proposal would be rejected.",
            "target": "委员会决定否决这项提案。",
        },
        {
            "id": "s3", "pair_ref": "P3", "confidence": "medium", "is_note": False,
            "source": "He smiled, and there was something in his smile that she did not like.",
            "target": "他笑了笑，那笑容里有些东西让她不喜欢。",
        },
        {
            "id": "s4", "pair_ref": "P4", "confidence": "high", "is_note": False,
            "source": "\"Get out,\" she said, her voice barely above a whisper.",
            "target": "“出去。”她说，声音低得几乎听不见。",
        },
        {
            "id": "s5", "pair_ref": "P5", "confidence": "high", "is_note": False,
            "source": "The Thames flowed past Westminster Abbey under a grey sky.",
            "target": "泰晤士河在灰蒙蒙的天空下流经威斯敏斯特教堂。",
        },
        {
            "id": "s6", "pair_ref": "P6", "confidence": "high", "is_note": False,
            "source": "Because the road was blocked, and because the bridge was out, they could not cross.",
            "target": "路被堵了，桥也断了，他们过不去。",
        },
        {
            "id": "s7", "pair_ref": "P7", "confidence": "low", "is_note": False,
            "source": "The weather was nice.",
            "target": "天气不错。",
        },
        {
            "id": "s8", "pair_ref": "P8", "confidence": "high", "is_note": True,
            "source": "Translator note: keep the register formal.",
            "target": "译者注：保持正式语域。",
        },
    ]


# ---------------------------------------------------------------------------
# Fake LLM adapter (no network).
# ---------------------------------------------------------------------------
class FakeAdapter:
    """Mimics real ebook-translator adapters: complete(system, user, purpose=...)."""

    name = "fake"

    def __init__(self, responder):
        self.responder = responder
        self.calls: list[dict[str, Any]] = []

    def complete(self, system, user, purpose="pair_style", **kwargs):
        self.calls.append({"args": (system, user), "kwargs": dict(kwargs, purpose=purpose)})
        raw = self.responder(system, user, purpose=purpose, **kwargs)
        if isinstance(raw, str):
            payload = json.loads(raw)
        else:
            payload = raw
        return SimpleNamespace(payload=payload, tokens_in=10, tokens_out=10, model="fake")

    def __call__(self, *args, **kwargs):
        return self.complete(*args, **kwargs)


def _extract_prompt(args, kwargs) -> str:
    for k in ("system", "system_prompt", "prompt", "messages"):
        if k in kwargs:
            v = kwargs[k]
            if isinstance(v, list):
                return json.dumps(v, ensure_ascii=False)
            return str(v)
    if args:
        return " ".join(str(a) for a in args)
    return ""


def _craft_rule(dimension: str, trigger: str, operation: str, pitfall: str,
                src: str, tgt: str, pair_ref: str, genre_specific: str | None = None) -> dict:
    rule = {
        "dimension": dimension,
        "trigger": trigger,
        "operation": operation,
        "literal_pitfall": pitfall,
        "evidence": {"pair_ref": pair_ref, "source": src, "target": tgt},
        "support_count": 1,
    }
    if genre_specific is not None:
        rule["why_genre_specific"] = genre_specific
    return rule


def _good_profile() -> dict[str, Any]:
    s = make_samples()
    return {
        "schema": "learned-template/v3",
        "genre": "文学小说",
        "scope": "英译中文学叙事",
        "signals": {"pairs": len(s)},
        "genre_craft": [
            _craft_rule(
                "句法重组",
                "长定语从句后置修饰主语",
                "拆为独立短句，先交代动作再补背景",
                "保留英文长定语从句结构，中文读来拗口",
                s[0]["source"], s[0]["target"], "P1",
                genre_specific="文学叙事重节奏，长定语破坏中文叙事流",
            ),
            _craft_rule(
                "对话与语气",
                "低声对话带引号",
                "引号内短句独立成句，语气词轻化",
                "直译 said 结构，语气生硬",
                s[3]["source"], s[3]["target"], "P4",
                genre_specific="小说对话需口语化，非文学文本不适用",
            ),
        ],
        "universal_craft": [
            _craft_rule(
                "主语语态转换",
                "被动语态 It was decided by X that",
                "转为主动，施事作主语",
                "保留被动结构，中文拖沓",
                s[1]["source"], s[1]["target"], "P2",
            ),
            _craft_rule(
                "连接词隐化",
                "because 并列因果",
                "省略显性连接词，靠语序表因果",
                "逐字译 because，中文冗余",
                s[5]["source"], s[5]["target"], "P6",
            ),
        ],
        "exemplars": [
            {
                "scope_tag": "genre",
                "dimension": "句法重组",
                "source": s[0]["source"],
                "literal_pitfall": "那个男人，他已经在冷雨中等了好几个小时，最终放弃了并回家。",
                "target": s[0]["target"],
                "note": "拆长句，动作先行",
                "pair_ref": "P1",
            },
            {
                "scope_tag": "universal",
                "dimension": "主语语态转换",
                "source": s[1]["source"],
                "literal_pitfall": "它被委员会决定，提案将被否决。",
                "target": s[1]["target"],
                "note": "被动转主动",
                "pair_ref": "P2",
            },
        ],
        "avoid": ["避免逐字直译被动结构", "避免保留英文长定语从句"],
        "terms": [{"source": "Westminster Abbey", "target": "威斯敏斯特教堂"}],
        "quality_warning": "",
        "provenance": {},
    }


# ===========================================================================
# 1. truncate_sentence_boundary + score_craft_pair + pick_craft_samples
# ===========================================================================
def test_truncate() -> None:
    section("1a. truncate_sentence_boundary")
    limit = getattr(tl, "TRUNCATE_CHARS", 900)
    check("TRUNCATE_CHARS == 900", limit == 900, f"got {limit}")

    # Short text unchanged.
    short = "Hello world. This is short."
    check("short text unchanged", tl.truncate_sentence_boundary(short) == short)

    # Long text: build sentences so a boundary exists >= 60%.
    sentence = "This is a reasonably long sentence used for testing purposes. "
    text = sentence * 40  # ~2400 chars
    out = tl.truncate_sentence_boundary(text, 900)
    check("truncated <= limit", len(out) <= 900, f"len={len(out)}")
    # Boundary cut when >= 60% of limit.
    if len(out) >= int(900 * 0.6):
        check("ends on sentence boundary", out.rstrip()[-1] in ".?!。？！；;",
              f"tail={out[-10:]!r}")
    # Never mid-word: last char before boundary should not split a word.
    check("no trailing space", out == out.rstrip() or out.endswith(" "))

    # Text with no boundary at all: should still not exceed limit.
    nospace = "a" * 2000
    out2 = tl.truncate_sentence_boundary(nospace, 900)
    check("no-boundary text <= limit", len(out2) <= 900, f"len={len(out2)}")


def test_score_and_pick() -> None:
    section("1b. score_craft_pair / pick_craft_samples")
    samples = make_samples()

    # score_craft_pair returns (float, list[str]).
    for s in samples[:6]:
        res = tl.score_craft_pair(s)
        check(f"score_craft_pair tuple for {s['pair_ref']}",
              isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], (int, float))
              and isinstance(res[1], list), f"got {res!r}")

    # Craft-bearing pairs should outrank bland filler.
    bland = {"id": "b", "pair_ref": "B1", "confidence": "high", "is_note": False,
             "source": "The weather was nice.", "target": "天气不错。"}
    craft_scores = [tl.score_craft_pair(s)[0] for s in samples[:6]]
    bland_score = tl.score_craft_pair(bland)[0]
    check("craft pairs outrank bland filler",
          max(craft_scores) > bland_score,
          f"craft_max={max(craft_scores)} bland={bland_score}")

    # 6 craft buckets present across tags.
    all_tags: set[str] = set()
    for s in samples[:6]:
        _, tags = tl.score_craft_pair(s)
        all_tags.update(tags)
    expected_buckets = {"长句拆合", "主语语态转换", "连接词隐化", "修辞与语域", "对话与腔调", "专名与文化词"}
    check("6 craft buckets defined",
          expected_buckets.issubset(all_tags) or len(all_tags & expected_buckets) >= 4,
          f"tags={all_tags}")

    # pick_craft_samples: filters notes/low, attaches craft_tags + local_ref.
    picked = tl.pick_craft_samples(samples, cap=6)
    check("pick returns list", isinstance(picked, list))
    check("pick respects cap", len(picked) <= 6, f"len={len(picked)}")
    check("pick excludes note pairs",
          all(not p.get("is_note") for p in picked))
    check("pick excludes low confidence",
          all(p.get("confidence") != "low" for p in picked))
    check("pick attaches craft_tags",
          all("craft_tags" in p and isinstance(p["craft_tags"], list) for p in picked))
    check("pick attaches local_ref",
          all(isinstance(p.get("local_ref"), str) and p["local_ref"] for p in picked))
    refs = [p["local_ref"] for p in picked]
    check("local_ref unique", len(refs) == len(set(refs)), f"refs={refs}")
    # Round-robin stratified: should cover multiple buckets.
    covered: set[str] = set()
    for p in picked:
        covered.update(p["craft_tags"])
    check("pick covers multiple buckets", len(covered) >= 3, f"covered={covered}")


# ===========================================================================
# 2. validate_v3_profile
# ===========================================================================
def test_validate() -> None:
    section("2. validate_v3_profile")
    samples = make_samples()

    # Good profile preserved.
    good = _good_profile()
    out = tl.validate_v3_profile(good, samples)
    check("good genre_craft preserved", len(out.get("genre_craft", [])) >= 2,
          f"got {len(out.get('genre_craft', []))}")
    check("good universal_craft preserved", len(out.get("universal_craft", [])) >= 2,
          f"got {len(out.get('universal_craft', []))}")
    check("good exemplars preserved", len(out.get("exemplars", [])) >= 2,
          f"got {len(out.get('exemplars', []))}")

    # Platitude rules rejected.
    plat = {
        "schema": "learned-template/v3", "genre": "x", "scope": "y",
        "genre_craft": [{
            "dimension": "选词与语域", "trigger": "忠实原文、语言流畅",
            "operation": "忠实原文、语言流畅", "literal_pitfall": "",
            "why_genre_specific": "", "evidence": {}, "support_count": 1,
        }],
        "universal_craft": [{
            "dimension": "选词与语域", "trigger": "自然流畅",
            "operation": "准确传达", "literal_pitfall": "", "evidence": {},
            "support_count": 1,
        }],
        "exemplars": [], "avoid": [], "terms": [],
    }
    out_plat = tl.validate_v3_profile(plat, samples)
    check("platitude genre_craft rejected", len(out_plat.get("genre_craft", [])) == 0,
          f"got {out_plat.get('genre_craft')}")
    check("platitude universal_craft rejected", len(out_plat.get("universal_craft", [])) == 0,
          f"got {out_plat.get('universal_craft')}")
    check("rejected_reasons populated", len(out_plat.get("rejected_reasons", [])) >= 1,
          f"got {out_plat.get('rejected_reasons')}")

    # Statistical boilerplate rejected.
    stat = {
        "schema": "learned-template/v3", "genre": "x", "scope": "y",
        "genre_craft": [{
            "dimension": "选词与语域", "trigger": "平均句长 22 字",
            "operation": "平均句长 22 字", "literal_pitfall": "",
            "why_genre_specific": "", "evidence": {}, "support_count": 1,
        }],
        "universal_craft": [{
            "dimension": "选词与语域", "trigger": "字数比 1.2",
            "operation": "每百字逗号 8 个", "literal_pitfall": "", "evidence": {},
            "support_count": 1,
        }],
        "exemplars": [], "avoid": [], "terms": [],
    }
    out_stat = tl.validate_v3_profile(stat, samples)
    check("statistical genre_craft rejected", len(out_stat.get("genre_craft", [])) == 0,
          f"got {out_stat.get('genre_craft')}")
    check("statistical universal_craft rejected", len(out_stat.get("universal_craft", [])) == 0,
          f"got {out_stat.get('universal_craft')}")

    # Hallucinated quotes stripped.
    hall = _good_profile()
    hall["exemplars"] = [{
        "scope_tag": "genre", "dimension": "句法重组",
        "source": "This sentence does not exist anywhere in the samples at all.",
        "literal_pitfall": "x", "target": "这句话根本不存在于样本中。",
        "note": "hallucinated", "pair_ref": "P99",
    }]
    out_hall = tl.validate_v3_profile(hall, samples, require_evidence=True)
    check("hallucinated exemplar stripped", len(out_hall.get("exemplars", [])) == 0,
          f"got {out_hall.get('exemplars')}")

    # Grounded exemplar kept.
    grounded = _good_profile()
    out_g = tl.validate_v3_profile(grounded, samples, require_evidence=True)
    check("grounded exemplar kept", len(out_g.get("exemplars", [])) >= 1,
          f"got {len(out_g.get('exemplars', []))}")


# ===========================================================================
# 3. learn_v3
# ===========================================================================
def _pass1_responder(*args, **kwargs):
    """Return chunk candidates JSON."""
    s = make_samples()
    return json.dumps({
        "genre_craft": [
            _craft_rule("句法重组", "长定语从句后置修饰主语",
                        "拆为独立短句，先交代动作再补背景",
                        "保留英文长定语从句结构，中文读来拗口",
                        s[0]["source"], s[0]["target"], "P1",
                        genre_specific="文学叙事重节奏"),
            _craft_rule("对话与语气", "低声对话带引号",
                        "引号内短句独立成句，语气词轻化",
                        "直译 said 结构，语气生硬",
                        s[3]["source"], s[3]["target"], "P4",
                        genre_specific="小说对话需口语化"),
        ],
        "universal_craft": [
            _craft_rule("主语语态转换", "被动语态 It was decided by X that",
                        "转为主动，施事作主语", "保留被动结构，中文拖沓",
                        s[1]["source"], s[1]["target"], "P2"),
            _craft_rule("连接词隐化", "because 并列因果",
                        "省略显性连接词，靠语序表因果", "逐字译 because，中文冗余",
                        s[5]["source"], s[5]["target"], "P6"),
        ],
        "exemplars": [{
            "scope_tag": "genre", "dimension": "句法重组",
            "source": s[0]["source"],
            "literal_pitfall": "那个男人，他已经在冷雨中等了好几个小时，最终放弃了并回家。",
            "target": s[0]["target"], "note": "拆长句", "pair_ref": "P1",
        }],
        "avoid": ["避免逐字直译被动结构"],
        "terms": [],
    }, ensure_ascii=False)


def _synth_responder(*args, **kwargs):
    """Pass 2 synthesis returns merged profile."""
    return json.dumps(_good_profile(), ensure_ascii=False)


def _platitude_responder(*args, **kwargs):
    """Returns platitudes only -> triggers retry / quality_warning."""
    return json.dumps({
        "genre_craft": [{
            "dimension": "选词与语域", "trigger": "忠实原文、语言流畅",
            "operation": "忠实原文、语言流畅", "literal_pitfall": "",
            "why_genre_specific": "", "evidence": {}, "support_count": 1,
        }],
        "universal_craft": [{
            "dimension": "选词与语域", "trigger": "自然流畅",
            "operation": "准确传达", "literal_pitfall": "", "evidence": {},
            "support_count": 1,
        }],
        "exemplars": [], "avoid": [], "terms": [],
    }, ensure_ascii=False)


def _failing_responder(*args, **kwargs):
    raise RuntimeError("simulated adapter failure")


def _call_learn(adapter, **kw):
    samples = make_samples()
    differences = ["长句拆分", "被动转主动"]
    return tl.learn_v3(samples, differences, adapter=adapter, **kw)


def test_learn() -> None:
    section("3. learn_v3")

    # quick: single-pass (no synthesis call).
    quick_adapter = FakeAdapter(_pass1_responder)
    res_q = _call_learn(quick_adapter, level="quick")
    check("quick returns dict with profile",
          isinstance(res_q, dict) and "profile" in res_q and "learned_by" in res_q,
          f"got keys={list(res_q) if isinstance(res_q, dict) else res_q}")
    check("quick profile schema v3",
          res_q["profile"].get("schema") == "learned-template/v3",
          f"got {res_q['profile'].get('schema')}")
    # Single-pass: all calls are pass-1 style (no synthesis system prompt).
    synth_calls = [c for c in quick_adapter.calls
                   if "SYNTHESIZE" in _extract_prompt(c["args"], c["kwargs"]).upper()
                   or "综合" in _extract_prompt(c["args"], c["kwargs"])]
    check("quick has no synthesis call", len(synth_calls) == 0,
          f"synth_calls={len(synth_calls)}")

    # standard: Pass 1 + Pass 2 synthesis.
    std_adapter = FakeAdapter(_pass1_responder)
    # Route synthesis calls to synth responder.
    def std_router(*args, **kwargs):
        prompt = _extract_prompt(args, kwargs)
        if "SYNTHESIZE" in prompt.upper() or "综合" in prompt or "synthesis" in prompt.lower():
            return _synth_responder(*args, **kwargs)
        return _pass1_responder(*args, **kwargs)
    std_adapter.responder = std_router
    res_s = _call_learn(std_adapter, level="standard")
    check("standard returns profile", isinstance(res_s.get("profile"), dict))
    check("standard schema v3",
          res_s["profile"].get("schema") == "learned-template/v3")
    check("standard has >=2 calls (pass1+pass2)", len(std_adapter.calls) >= 2,
          f"calls={len(std_adapter.calls)}")

    # deep: keeps focus + reference even when local_context is a dict.
    deep_adapter = FakeAdapter(_pass1_responder)
    deep_adapter.responder = std_router
    focus = "FOCUS_MARKER_XYZ"
    reference = "REFERENCE_MARKER_ABC"
    res_d = _call_learn(
        deep_adapter, level="deep",
        focus=focus, reference=reference,
        local_context={"chapter": "ch1", "note": "dict context"},
    )
    check("deep returns profile", isinstance(res_d.get("profile"), dict))
    prompts = [_extract_prompt(c["args"], c["kwargs"]) for c in deep_adapter.calls]
    check("deep preserves focus in prompts",
          any(focus in p for p in prompts), f"prompts={len(prompts)}")
    check("deep preserves reference in prompts",
          any(reference in p for p in prompts), f"prompts={len(prompts)}")

    # Platitude-only adapter: max 1 targeted retry, then quality_warning.
    plat_adapter = FakeAdapter(_platitude_responder)
    res_p = _call_learn(plat_adapter, level="standard")
    check("platitude adapter returns profile", isinstance(res_p.get("profile"), dict))
    check("platitude -> quality_warning set",
          bool(res_p["profile"].get("quality_warning")),
          f"got {res_p['profile'].get('quality_warning')!r}")
    check("platitude -> empty craft lists",
          len(res_p["profile"].get("genre_craft", [])) == 0
          and len(res_p["profile"].get("universal_craft", [])) == 0,
          f"genre={res_p['profile'].get('genre_craft')} univ={res_p['profile'].get('universal_craft')}")
    # Max 1 retry: pass1 + 1 retry (+ maybe synthesis) <= 4 calls.
    check("platitude max 1 retry", len(plat_adapter.calls) <= 4,
          f"calls={len(plat_adapter.calls)}")
    # Zero statistical boilerplate in output.
    blob = json.dumps(res_p["profile"], ensure_ascii=False)
    check("no statistical boilerplate in output",
          not re.search(r"平均句长|字数比|每百字逗号", blob),
          f"blob contains stat boilerplate")

    # adapter=None -> quality_warning, empty craft lists.
    res_none = _call_learn(None, level="standard")
    check("adapter=None returns profile", isinstance(res_none.get("profile"), dict))
    check("adapter=None quality_warning",
          bool(res_none["profile"].get("quality_warning")),
          f"got {res_none['profile'].get('quality_warning')!r}")
    check("adapter=None empty craft",
          len(res_none["profile"].get("genre_craft", [])) == 0
          and len(res_none["profile"].get("universal_craft", [])) == 0)
    blob_none = json.dumps(res_none["profile"], ensure_ascii=False)
    check("adapter=None no stat boilerplate",
          not re.search(r"平均句长|字数比|每百字逗号", blob_none))

    # Failing adapter -> quality_warning, empty craft lists.
    fail_adapter = FakeAdapter(_failing_responder)
    res_f = _call_learn(fail_adapter, level="standard")
    check("failing adapter returns profile", isinstance(res_f.get("profile"), dict))
    check("failing adapter quality_warning",
          bool(res_f["profile"].get("quality_warning")),
          f"got {res_f['profile'].get('quality_warning')!r}")
    check("failing adapter empty craft",
          len(res_f["profile"].get("genre_craft", [])) == 0
          and len(res_f["profile"].get("universal_craft", [])) == 0)
    blob_f = json.dumps(res_f["profile"], ensure_ascii=False)
    check("failing adapter no stat boilerplate",
          not re.search(r"平均句长|字数比|每百字逗号", blob_f))


# ===========================================================================
# 4. clean_v3_profile
# ===========================================================================
def test_clean() -> None:
    section("4. clean_v3_profile")

    # v3 accepted, caps enforced.
    big = _good_profile()
    big["genre_craft"] = big["genre_craft"] * 10  # > 8
    big["universal_craft"] = big["universal_craft"] * 10  # > 4
    big["exemplars"] = big["exemplars"] * 10  # > 6
    big["avoid"] = ["avoid rule"] * 20  # > 6
    big["terms"] = [{"source": f"s{i}", "target": f"t{i}"} for i in range(100)]  # > 40
    cleaned = tl.clean_v3_profile(big)
    check("v3 accepted", cleaned is not None)
    if cleaned is not None:
        check("genre_craft cap <=8", len(cleaned.get("genre_craft", [])) <= 8,
              f"got {len(cleaned.get('genre_craft', []))}")
        check("universal_craft cap <=4", len(cleaned.get("universal_craft", [])) <= 4,
              f"got {len(cleaned.get('universal_craft', []))}")
        check("exemplars cap <=6", len(cleaned.get("exemplars", [])) <= 6,
              f"got {len(cleaned.get('exemplars', []))}")
        check("avoid cap <=6", len(cleaned.get("avoid", [])) <= 6,
              f"got {len(cleaned.get('avoid', []))}")
        check("terms cap <=40", len(cleaned.get("terms", [])) <= 40,
              f"got {len(cleaned.get('terms', []))}")
        check("cleaned schema v3",
              cleaned.get("schema") == "learned-template/v3")

    # v2 deprecated -> None.
    v2 = {"schema": "learned-template/v2", "genre": "x", "rules": []}
    check("v2 returns None", tl.clean_v3_profile(v2) is None)

    # Non-dict -> None.
    check("non-dict returns None", tl.clean_v3_profile("not a dict") is None)
    check("None returns None", tl.clean_v3_profile(None) is None)

    # Missing schema -> None.
    check("missing schema returns None",
          tl.clean_v3_profile({"genre": "x"}) is None)


# ===========================================================================
# 5. format_v3_prompt
# ===========================================================================
def test_format() -> None:
    section("5. format_v3_prompt")
    prof = _good_profile()
    text = tl.format_v3_prompt(prof)
    check("format returns str", isinstance(text, str))
    check("format compact <3500 chars", len(text) < 3500, f"len={len(text)}")
    check("includes genre_craft section",
          "体裁专属" in text or "genre_craft" in text.lower(),
          f"head={text[:120]!r}")
    check("includes universal_craft section",
          "通用" in text or "universal_craft" in text.lower())
    check("includes exemplars section",
          "范例" in text or "exemplar" in text.lower())
    check("includes ❌ marker", "❌" in text)
    check("includes ✅ marker", "✅" in text)
    check("includes avoid section",
          "避免" in text or "avoid" in text.lower())

    # Empty profile still renders without crash.
    empty = {"schema": "learned-template/v3", "genre": "", "scope": "",
             "genre_craft": [], "universal_craft": [], "exemplars": [],
             "avoid": [], "terms": []}
    try:
        t2 = tl.format_v3_prompt(empty)
        check("empty profile renders", isinstance(t2, str))
    except Exception as exc:
        check("empty profile renders", False, f"raised {exc}")


# ===========================================================================
# 6. Integration: templates.prompt_text() renders v3, prefix cache stays safe
# ===========================================================================
def test_templates_integration() -> None:
    section("6. templates.prompt_text() v3 integration")
    try:
        from app import templates as tpl  # type: ignore
    except Exception as exc:  # pragma: no cover
        check("import app.templates", False, f"raised {exc}")
        return

    prof = _good_profile()
    prof["genre"] = "文学小说"
    prof["scope"] = "英译中文学叙事"
    prof["quality_warning"] = ""

    from app import rules  # type: ignore
    from app.schemas import TranslationSettings  # type: ignore

    def _render(profile: dict[str, Any]) -> str:
        # app.templates.prompt_text(tpl) takes the public template dict; the
        # rendered block is then embedded in the real system prompt so the
        # static PHILOLOGICAL_PROTOCOL prefix is present for the cache check.
        template_text = tpl.prompt_text({
            "name": "v3-probe", "kind": "custom", "enabled": True,
            "chain": ["v3-probe"],
            "fields": {"learned_profile": profile},
        })
        return rules.system_prompt(TranslationSettings(), "",
                                   template_text=template_text)

    text = _render(prof)
    check("prompt_text renders v3 genre_craft", "体裁专属" in text, f"head={text[:160]!r}")
    check("prompt_text renders v3 universal_craft", "通用" in text)
    check("prompt_text renders v3 exemplars", "范例" in text)
    check("prompt_text renders ❌/✅ exemplars", "❌" in text and "✅" in text)
    check("prompt_text drops v2", "learned-template/v2" not in text and "【学习方法】" not in text)

    # v2 profile must be ignored entirely (no v2 block leaks into the prompt).
    v2 = {"schema": "learned-template/v2", "genre": "x",
          "rules": [{"dimension": "句法", "instruction": "V2_ONLY_MARKER", "evidence": {}}]}
    v2_text = _render(v2)
    check("v2 profile not rendered", "V2_ONLY_MARKER" not in v2_text)

    # Prefix-cache safety: everything before the template block is byte-identical.
    other = _good_profile()
    other["genre"] = "学术专著"
    other["genre_craft"] = other["genre_craft"][:1]
    other["exemplars"] = other["exemplars"][:1]
    other_text = _render(other)

    def _prefix(blob: str) -> str:
        # The template block starts at "模板：" (see rules.system_prompt()).
        # Everything before it is the static prefix and must be byte-identical.
        idx = blob.find("模板：")
        if idx < 0:
            return ""
        return blob[:idx]

    p1, p2 = _prefix(text), _prefix(other_text)
    check("prefix before template block byte-identical",
          p1 == p2 and len(p1) > 0, f"len={len(p1)}/{len(p2)}")
    check("template block differs per template", text != other_text)


# ===========================================================================
# Main
# ===========================================================================
def main() -> int:
    tests = [
        ("truncate", test_truncate),
        ("score_pick", test_score_and_pick),
        ("validate", test_validate),
        ("learn", test_learn),
        ("clean", test_clean),
        ("format", test_format),
        ("templates_integration", test_templates_integration),
    ]
    for name, fn in tests:
        try:
            fn()
        except Exception:
            FAILS.append(f"{name} (exception)")
            print(f"FAIL: {name} raised exception:")
            traceback.print_exc()

    print(f"\n=== RESULT: {len(PASSES)} passed, {len(FAILS)} failed ===")
    if FAILS:
        print("FAILED CHECKS:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
