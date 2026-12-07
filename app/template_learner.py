"""learned-template/v3 template learning engine (Contract v2 / v4 §4.3)."""
from __future__ import annotations

import json
import re
from typing import Any

from . import languages

TRUNCATE_CHARS = 900

PAIR_STYLE_SYSTEM_V3 = """You are a translation-craft analyst. For each bilingual pair, extract CONCRETE craft rules.
Return JSON: {"genre_craft":[{dimension,trigger,operation,literal_pitfall,why_genre_specific,topic_tags,trigger_keywords,evidence:{pair_ref,source,target}}],
"universal_craft":[{dimension,trigger,operation,literal_pitfall,topic_tags,trigger_keywords,evidence:{pair_ref,source,target}}],
"exemplars":[{scope_tag,dimension,source,literal_pitfall,target,note,pair_ref}],
"avoid":[str],"terms":[{source,target}]}
Rules MUST name a concrete syntax/lexical trigger + operation. NO platitudes (忠实原文/自然流畅/信达雅/be natural and fluent).
Good: trigger="嵌套后置定语从句" operation="拆为独立短句，先主干后修饰" literal_pitfall="保留长定语链导致头重脚轻".
Bad: operation="忠实原文，语言流畅".
genre_craft = fits THIS genre only. universal_craft = anti-translationese across all genres.
OPTIONAL routing metadata on EVERY genre_craft / universal_craft rule (used for cross-template recall; omit if unsure):
- topic_tags: <=5 short topic labels (str, <=32 chars) this rule belongs to, e.g. ["辩证法","扬弃","认识论"].
- trigger_keywords: <=10 keywords in the SOURCE and TARGET languages (plus English/German/French stems) that signal this rule applies,
  e.g. ["dialectic","aufhebung","sublate","negation","contradiction"]. Prefer specific terms/stems over generic words."""

SYNTHESIZE_SYSTEM_V3 = """Merge chunk craft candidates into a final learned-template/v3 profile.
Dedupe by (dimension,trigger); tally support_count. Split genre_craft (genre-specific) vs universal_craft (cross-genre).
Prune platitudes. Select 4-6 diverse exemplars. Return same JSON keys as input plus "genre","scope","avoid","terms","quality_warning".
Keep evidence grounded in provided samples; never invent quotes.
Also merge and keep OPTIONAL routing metadata on each genre_craft / universal_craft rule:
- topic_tags: <=5 short topic labels (str, <=32 chars), union of candidates, most representative first.
- trigger_keywords: <=10 keywords (str, <=40 chars) in the source & target languages that signal this rule applies; dedupe case-insensitively.
Omit these keys entirely when no candidate provides them."""

_DIMENSIONS = ["句法重组", "词性转换", "衔接与断句", "选词与语域", "修辞与节奏", "对话与语气", "专名与文化词", "标点习惯"]
_BUCKETS = ["长句拆合", "主语语态转换", "连接词隐化", "修辞与语域", "对话与腔调", "专名与文化词"]
_PLATITUDES = re.compile(
    r"忠实原文|语言流畅|自然流畅|准确传达|信达雅|贴合语境|保持原味|符合中文习惯|通顺自然"
    r"|be\s+natural|natural\s+and\s+fluent|faithful\s+to\s+the\s+(?:original|source)|fluent\s+and\s+accurate"
    r"|accurate\s+and\s+fluent|smooth\s+and\s+natural|keep\s+the\s+original\s+flavou?r",
    re.I,
)
_STATS = re.compile(r"平均句长|字数比|每百字逗号")
_DEFAULT_SENT_END = r"[.?!。？！；;]"
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.I)
# Concrete structural/lexical markers that prove a rule is NOT a platitude.
_CONCRETE = re.compile(
    r"从句|定语|状语|被动|主动|名词化|代词|连接词|标点|语序|拆|合|省略|补|前置|后置"
    r"|relative\s+clause|participle|passive|active\s+voice|nominali[sz]|pronoun|conjunction|punctuation"
    r"|word\s+order|split|merge|omit|ellipsis|front|post-?modif|apposit|gerund|infinitive"
    r"|→|->|=>|「|」|『|』|`|“|”|‘|’|\"|'"
    r"|[\u3040-\u30ff]|[\uac00-\ud7af]",
    re.I,
)


def _sent_end_re(target_lang: str) -> re.Pattern[str]:
    # truncate_sentence_boundary() is applied to BOTH source and target texts, so the
    # boundary regex must accept the target language's sentence enders AND the generic
    # [。！？；.!?] set (e.g. English source with ".!?" while target is Chinese).
    try:
        pat = languages.target_profile(target_lang).get("sentence_end_re") or _DEFAULT_SENT_END
    except Exception:
        pat = _DEFAULT_SENT_END
    if not pat:
        pat = _DEFAULT_SENT_END
    return re.compile(f"(?:{pat})|(?:{_DEFAULT_SENT_END})")


def truncate_sentence_boundary(text: str, limit: int = TRUNCATE_CHARS, target_lang: str = "zh-Hans") -> str:
    if not text:
        return ""
    text = text.strip()
    if len(text) <= limit:
        return text
    window = text[:limit]
    best = -1
    for m in _sent_end_re(target_lang).finditer(window):
        best = m.end()
    if best >= int(limit * 0.6):
        return window[:best].strip()
    cut = window.rfind(" ")
    if cut <= 0:
        cut = limit
    return window[:cut].strip()


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", (s or "")).lower()


def _ngrams(s: str, n: int = 6) -> set[str]:
    s = _norm(s)
    return {s[i:i + n] for i in range(max(0, len(s) - n + 1))} if len(s) >= n else ({s} if s else set())


def _grounded(quote: str, samples: list[dict[str, Any]]) -> bool:
    q = _norm(quote)
    if not q:
        return False
    qg = _ngrams(quote)
    for s in samples:
        for key in ("source", "target", "src", "tgt"):
            v = _norm(str(s.get(key, "")))
            if not v:
                continue
            if q in v:
                return True
            if qg and len(qg & _ngrams(v)) >= max(1, len(qg) // 2):
                return True
    return False


def score_craft_pair(pair: dict[str, Any]) -> tuple[float, list[str]]:
    src = str(pair.get("source") or pair.get("src") or "")
    tgt = str(pair.get("target") or pair.get("tgt") or "")
    if not src or not tgt:
        return 0.0, []
    tags: list[str] = []
    score = 0.0
    sl, tl = len(src), len(tgt)
    if sl > 120 or re.search(r",\s*\w+ing\b|which|that\s+\w+", src):
        tags.append("长句拆合"); score += 2.0
    if re.search(r"\b(was|were|is|are|been)\s+\w+ed\b", src) or re.search(r"被|受到|遭到", tgt):
        tags.append("主语语态转换"); score += 1.5
    if re.search(r"\b(however|moreover|therefore|thus|hence|nevertheless)\b", src, re.I):
        tags.append("连接词隐化"); score += 1.5
    if re.search(r"[—–]|\.\.\.|!|\?", src) or re.search(r"比喻|仿佛|如同|宛如", tgt):
        tags.append("修辞与语域"); score += 1.5
    if re.search(r"[\"“”']", src) and re.search(r"[\"“”']", tgt):
        tags.append("对话与腔调"); score += 1.5
    if re.search(r"\b[A-Z][a-z]{2,}\b", src) and re.search(r"[\u4e00-\u9fff]", tgt):
        tags.append("专名与文化词"); score += 1.0
    ratio = tl / max(1, sl)
    if 0.4 <= ratio <= 1.2:
        score += 0.5
    return round(score, 2), tags


def pick_craft_samples(pairs: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    usable: list[dict[str, Any]] = []
    for p in pairs or []:
        if p.get("is_note") or p.get("note_only"):
            continue
        conf = str(p.get("confidence", "high")).lower()
        if conf not in ("high", "medium"):
            continue
        if not (p.get("source") or p.get("src")) or not (p.get("target") or p.get("tgt")):
            continue
        sc, tags = score_craft_pair(p)
        q = dict(p); q["_score"] = sc; q["craft_tags"] = tags
        usable.append(q)
    if not usable:
        return []
    usable.sort(key=lambda x: x["_score"], reverse=True)
    buckets: dict[str, list[dict[str, Any]]] = {b: [] for b in _BUCKETS}
    for p in usable:
        for t in p["craft_tags"]:
            if t in buckets:
                buckets[t].append(p)
    picked: list[dict[str, Any]] = []
    seen: set[int] = set()
    idx = 0
    while len(picked) < cap and any(buckets[b] for b in _BUCKETS):
        b = _BUCKETS[idx % len(_BUCKETS)]
        if buckets[b]:
            p = buckets[b].pop(0)
            if id(p) not in seen:
                seen.add(id(p)); picked.append(p)
        idx += 1
    if len(picked) < cap:
        step = max(1, len(usable) // max(1, cap))
        for p in usable[::step]:
            if len(picked) >= cap:
                break
            if id(p) not in seen:
                seen.add(id(p)); picked.append(p)
    for i, p in enumerate(picked, 1):
        p["local_ref"] = f"P{i}"
    return picked[:cap]


def _is_platitude(rule: dict[str, Any]) -> bool:
    blob = " ".join(str(rule.get(k, "")) for k in ("trigger", "operation", "literal_pitfall"))
    if _STATS.search(blob):
        return True
    if _PLATITUDES.search(blob):
        # Concrete structural/lexical markers (any language) rescue a rule from platitude rejection.
        return not bool(_CONCRETE.search(blob))
    return False


def _clean_rule(r: Any, samples: list[dict[str, Any]], require_evidence: bool, genre: bool) -> dict[str, Any] | None:
    if not isinstance(r, dict):
        return None
    ev = r.get("evidence") if isinstance(r.get("evidence"), dict) else {}
    src = str(ev.get("source", ""))[:140]
    tgt = str(ev.get("target", ""))[:140]
    if require_evidence and (not _grounded(src, samples) or not _grounded(tgt, samples)):
        src = tgt = ""
    out = {
        "dimension": str(r.get("dimension", ""))[:24],
        "trigger": str(r.get("trigger", ""))[:80],
        "operation": str(r.get("operation", ""))[:180],
        "literal_pitfall": str(r.get("literal_pitfall", ""))[:120],
        "evidence": {"pair_ref": str(ev.get("pair_ref", ""))[:24], "source": src, "target": tgt},
        "support_count": int(r.get("support_count", 1) or 1),
    }
    if genre:
        out["why_genre_specific"] = str(r.get("why_genre_specific", ""))[:120]
    if not out["trigger"] or not out["operation"]:
        return None
    if _is_platitude(out):
        return None
    return _attach_routing_meta(out, r)


def _clean_str_list(raw: Any, cap: int, max_len: int) -> list[str]:
    """Normalize an optional list of short strings: dedupe (case-insensitive), cap count and length."""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [x for x in re.split(r"[,，;；/|、\n]+", raw)]
    if not isinstance(raw, (list, tuple, set)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, dict):
            item = item.get("tag") or item.get("keyword") or item.get("value") or item.get("text") or ""
        if not isinstance(item, (str, int, float)):
            continue
        v = re.sub(r"\s+", " ", str(item)).strip()
        if not v:
            continue
        v = v[:max_len].strip()
        if not v:
            continue
        k = v.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
        if len(out) >= cap:
            break
    return out


def _attach_routing_meta(out: dict[str, Any], r: dict[str, Any]) -> dict[str, Any]:
    """Preserve optional topic_tags (<=5, str<=32) / trigger_keywords (<=10, str<=40) when present."""
    tags = _clean_str_list(r.get("topic_tags"), 5, 32)
    if tags:
        out["topic_tags"] = tags
    kws = _clean_str_list(r.get("trigger_keywords"), 10, 40)
    if kws:
        out["trigger_keywords"] = kws
    return out


def validate_v3_profile(raw: Any, samples: list[dict[str, Any]], *, require_evidence: bool = True) -> dict[str, Any]:
    rejected: list[str] = []
    if not isinstance(raw, dict):
        return {"genre": "", "genre_craft": [], "universal_craft": [], "exemplars": [],
                "avoid": [], "terms": [], "rejected_reasons": ["not a dict"]}
    gc = []
    for r in (raw.get("genre_craft") or [])[:8]:
        c = _clean_rule(r, samples, require_evidence, True)
        if c: gc.append(c)
        else: rejected.append(f"genre_craft rejected: {str(r)[:60]}")
    uc = []
    for r in (raw.get("universal_craft") or [])[:4]:
        c = _clean_rule(r, samples, require_evidence, False)
        if c: uc.append(c)
        else: rejected.append(f"universal_craft rejected: {str(r)[:60]}")
    ex = []
    for e in (raw.get("exemplars") or [])[:6]:
        if not isinstance(e, dict):
            continue
        s = str(e.get("source", ""))[:160]
        t = str(e.get("target", ""))[:160]
        if require_evidence and (not _grounded(s, samples) or not _grounded(t, samples)):
            rejected.append(f"exemplar ungrounded: {s[:40]}")
            continue
        ex.append({"scope_tag": str(e.get("scope_tag", "genre"))[:12], "dimension": str(e.get("dimension", ""))[:24],
                   "source": s, "literal_pitfall": str(e.get("literal_pitfall", ""))[:160],
                   "target": t, "note": str(e.get("note", ""))[:100], "pair_ref": str(e.get("pair_ref", ""))[:24]})
    avoid = [str(a)[:180] for a in (raw.get("avoid") or [])][:6]
    terms = []
    for t in (raw.get("terms") or [])[:40]:
        if isinstance(t, dict) and t.get("source") and t.get("target"):
            terms.append({"source": str(t["source"])[:120], "target": str(t["target"])[:120]})
    out = {"genre": str(raw.get("genre", ""))[:40], "genre_craft": gc, "universal_craft": uc,
           "exemplars": ex, "avoid": avoid, "terms": terms, "rejected_reasons": rejected}
    # Optional profile-level routing metadata (backward compatible: omitted when absent).
    p_tags = _clean_str_list(raw.get("topic_tags"), 5, 32)
    if p_tags:
        out["topic_tags"] = p_tags
    p_kws = _clean_str_list(raw.get("trigger_keywords"), 10, 40)
    if p_kws:
        out["trigger_keywords"] = p_kws
    return out


def _chunks(samples: list[dict[str, Any]], size: int = 8) -> list[list[dict[str, Any]]]:
    return [samples[i:i + size] for i in range(0, len(samples), size)] or [[]]


def _parse_payload(payload: Any) -> Any:
    if isinstance(payload, str):
        s = _FENCE.sub("", payload.strip())
        try:
            return json.loads(s)
        except Exception:
            return None
    return payload


def _record_usage(usage_recorder: Any, raw: Any, purpose: str = "template") -> None:
    if not usage_recorder:
        return
    try:
        usage_recorder(raw)
        return
    except TypeError:
        pass
    except Exception:
        return
    try:
        in_tok = getattr(raw, "tokens_in", None)
        out_tok = getattr(raw, "tokens_out", None)
        model = getattr(raw, "model", None)
        usage_recorder(in_tok, out_tok, model=model, purpose=purpose)
    except Exception:
        pass


def _call(adapter: Any, system: str, user: str, purpose: str, cache_mod: Any,
          version: str, usage_recorder: Any = None) -> tuple[dict[str, Any], str]:
    if adapter is None:
        return {}, "no adapter"
    cache_key = None
    if cache_mod is not None:
        try:
            cache_key = cache_mod.key(version, system, user)
            cached = cache_mod.get(cache_key)
            if isinstance(cached, dict):
                return cached, ""
            if isinstance(cached, str):
                parsed = _parse_payload(cached)
                if isinstance(parsed, dict):
                    return parsed, ""
        except Exception:
            cache_key = None
    raw = None
    err = ""
    try:
        try:
            raw = adapter.complete(system, user, purpose)
        except TypeError:
            raw = adapter.complete(system, user)
    except Exception as e:
        return {}, f"adapter error: {type(e).__name__}: {str(e)[:160]}"
    _record_usage(usage_recorder, raw, purpose="template")
    payload = getattr(raw, "payload", raw)
    parsed = _parse_payload(payload)
    if not isinstance(parsed, dict):
        err = "payload not a dict"
        parsed = {}
    if cache_key is not None and parsed:
        try:
            cache_mod.put(cache_key, parsed)
        except Exception:
            pass
    return parsed, err


def _merge_routing_meta(dst: dict[str, Any], src: dict[str, Any]) -> None:
    """Union optional topic_tags / trigger_keywords from a duplicate rule into dst (capped)."""
    if not isinstance(dst, dict) or not isinstance(src, dict):
        return
    for key, cap, max_len in (("topic_tags", 5, 32), ("trigger_keywords", 10, 40)):
        if key not in src:
            continue
        merged = _clean_str_list(list(dst.get(key) or []) + list(src.get(key) or []), cap, max_len)
        if merged:
            dst[key] = merged


def _merge(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    gc: dict[tuple, dict] = {}
    uc: dict[tuple, dict] = {}
    ex: list[dict] = []
    avoid: list[str] = []
    terms: dict[str, dict] = {}
    for c in chunks:
        for r in c.get("genre_craft") or []:
            k = (r.get("dimension"), r.get("trigger"))
            if k in gc:
                gc[k]["support_count"] = gc[k].get("support_count", 1) + 1
                _merge_routing_meta(gc[k], r)
            else: gc[k] = dict(r)
        for r in c.get("universal_craft") or []:
            k = (r.get("dimension"), r.get("trigger"))
            if k in uc:
                uc[k]["support_count"] = uc[k].get("support_count", 1) + 1
                _merge_routing_meta(uc[k], r)
            else: uc[k] = dict(r)
        ex.extend(c.get("exemplars") or [])
        avoid.extend(c.get("avoid") or [])
        for t in c.get("terms") or []:
            if isinstance(t, dict) and t.get("source"):
                terms[t["source"]] = t
    return {"genre_craft": list(gc.values()), "universal_craft": list(uc.values()),
            "exemplars": ex[:6], "avoid": avoid[:6], "terms": list(terms.values())[:40]}


def _pair_header(source_lang: str, target_lang: str, ui_language: str) -> str:
    """Declare the real source/target languages; meta descriptions stay in ui_language (Chinese)."""
    try:
        sp = languages.profile(source_lang)
        tp = languages.target_profile(target_lang)
    except Exception:
        return ""
    return (f"源语言：{sp.get('name_zh', source_lang)} ({sp.get('bcp47', source_lang)}) → "
            f"目标语言：{tp.get('name_zh', target_lang)} ({tp.get('native_name', target_lang)} / {tp.get('bcp47', target_lang)})\n"
            f"规则说明（trigger/operation）用中文（{ui_language}）；exemplars 的 source 用源语言、target 用目标语言；"
            f"trigger_keywords 用源语言与目标语言。")


def learn_v3(samples: list[dict[str, Any]], differences: Any = None, adapter: Any = None, *,
             level: str = "standard", signals: Any = None, focus: str = "", reference: str = "",
             local_context: Any = "", cancel_probe: Any = None, usage_recorder: Any = None,
             cache_mod: Any = None, source_lang: str = "auto", target_lang: str = "zh-Hans",
             ui_language: str = "zh-Hans") -> dict[str, Any]:
    samples = samples or []
    header = _pair_header(source_lang, target_lang, ui_language)
    prefix = "\n".join(x for x in (header, focus, reference) if x)
    ctx = local_context if isinstance(local_context, str) else json.dumps(local_context, ensure_ascii=False)
    quality_warning = ""
    if adapter is None:
        quality_warning = "No adapter available; craft rules may be thin."
    merged: dict[str, Any] = {"genre_craft": [], "universal_craft": [], "exemplars": [], "avoid": [], "terms": []}
    chunk_results: list[dict[str, Any]] = []
    errors: list[str] = []
    calls_attempted = 0
    calls_failed = 0
    for ch in _chunks(samples):
        lines = []
        for p in ch:
            ref = p.get("local_ref", "")
            lines.append(f"[{ref}] SRC: {truncate_sentence_boundary(str(p.get('source') or p.get('src') or ''), target_lang=target_lang)}\n"
                         f"TGT: {truncate_sentence_boundary(str(p.get('target') or p.get('tgt') or ''), target_lang=target_lang)}")
        user = (f"{prefix}\n{ctx}\n\n" if (prefix or ctx) else "") + "\n\n".join(lines)
        if cancel_probe and callable(cancel_probe) and cancel_probe():
            break
        calls_attempted += 1
        res, err = _call(adapter, PAIR_STYLE_SYSTEM_V3, user, "pair_style", cache_mod,
                         "pair-style-v5-craft", usage_recorder)
        if err:
            calls_failed += 1
            errors.append(err)
        chunk_results.append(res)
    merged = _merge(chunk_results)
    pass1_fatal = bool(chunk_results) and all(not r for r in chunk_results)
    if pass1_fatal and not quality_warning:
        last_err = str(errors[-1])[:180] if errors else "no error detail"
        quality_warning = f"模型调用全部失败（{last_err}）"
    if level in ("standard", "deep") and adapter is not None and not pass1_fatal:
        synth_user = (f"{prefix}\n\n" if prefix else "") + json.dumps(
            {"candidates": merged, "focus": focus, "reference": reference}, ensure_ascii=False)[:12000]
        calls_attempted += 1
        sres, serr = _call(adapter, SYNTHESIZE_SYSTEM_V3, synth_user, "synthesize", cache_mod,
                           "synth-v3", usage_recorder)
        if serr:
            calls_failed += 1
            errors.append(serr)
        if sres:
            merged = _merge([merged, sres])
            if sres.get("genre"): merged["genre"] = sres["genre"]
            if sres.get("quality_warning"): quality_warning = str(sres["quality_warning"])[:240]
    validated = validate_v3_profile(merged, samples, require_evidence=True)
    need = 3 if level == "quick" else 4
    valid_n = len(validated["genre_craft"]) + len(validated["universal_craft"])
    if valid_n < need and adapter is not None and validated["rejected_reasons"]:
        retry_user = (f"{prefix}\n\n" if prefix else "") + (
            f"Previous rules rejected: {validated['rejected_reasons'][:10]}\n"
            f"Provide concrete craft rules with grounded evidence.\n"
            + json.dumps({"candidates": merged}, ensure_ascii=False)[:8000])
        calls_attempted += 1
        rres, rerr = _call(adapter, SYNTHESIZE_SYSTEM_V3, retry_user, "synthesize_retry", cache_mod,
                           "synth-v3-retry", usage_recorder)
        if rerr:
            calls_failed += 1
            errors.append(rerr)
        if rres:
            merged2 = _merge([merged, rres])
            v2 = validate_v3_profile(merged2, samples, require_evidence=True)
            if len(v2["genre_craft"]) + len(v2["universal_craft"]) >= valid_n:
                validated = v2
                if rres.get("genre"): validated["genre"] = str(rres["genre"])[:40]
    if len(validated["genre_craft"]) + len(validated["universal_craft"]) < need and not quality_warning:
        quality_warning = "Thin craft rules extracted; consider more/cleaner bilingual pairs."
    if errors and not quality_warning:
        quality_warning = f"Adapter errors: {errors[0]}"[:240]
    all_failed = calls_attempted > 0 and calls_failed >= calls_attempted
    learned_by = "local" if all_failed else "template_learner.learn_v3"
    profile = {
        "schema": "learned-template/v3",
        "genre": validated.get("genre", ""),
        "scope": (focus or "")[:200],
        "source_lang": source_lang or "auto",
        "target_lang": target_lang or "zh-Hans",
        "signals": signals if isinstance(signals, dict) else {},
        "genre_craft": validated["genre_craft"],
        "universal_craft": validated["universal_craft"],
        "exemplars": validated["exemplars"],
        "avoid": validated["avoid"],
        "terms": validated["terms"],
        "quality_warning": quality_warning[:240],
        "provenance": {"level": level, "chunks": len(chunk_results), "samples": len(samples),
                       "calls_attempted": calls_attempted, "calls_failed": calls_failed},
    }
    if validated.get("topic_tags"):
        profile["topic_tags"] = validated["topic_tags"]
    if validated.get("trigger_keywords"):
        profile["trigger_keywords"] = validated["trigger_keywords"]
    return {"profile": profile, "learned_by": learned_by}


def clean_v3_profile(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or raw.get("schema") != "learned-template/v3":
        return None
    v = validate_v3_profile(raw, [], require_evidence=False)
    cleaned = {
        "schema": "learned-template/v3",
        "genre": v["genre"], "scope": str(raw.get("scope", ""))[:200],
        "source_lang": str(raw.get("source_lang", "") or "")[:32],
        "target_lang": str(raw.get("target_lang", "") or "")[:32],
        "signals": raw.get("signals") if isinstance(raw.get("signals"), dict) else {},
        "genre_craft": v["genre_craft"], "universal_craft": v["universal_craft"],
        "exemplars": v["exemplars"], "avoid": v["avoid"], "terms": v["terms"],
        "quality_warning": str(raw.get("quality_warning", ""))[:240],
        "provenance": raw.get("provenance") if isinstance(raw.get("provenance"), dict) else {},
    }
    if v.get("topic_tags"):
        cleaned["topic_tags"] = v["topic_tags"]
    if v.get("trigger_keywords"):
        cleaned["trigger_keywords"] = v["trigger_keywords"]
    return cleaned


def format_v3_prompt(profile: dict[str, Any]) -> str:
    if not isinstance(profile, dict):
        return ""
    out: list[str] = []
    if profile.get("genre"):
        out.append(f"【体裁定位】{profile['genre']}")
    if profile.get("quality_warning"):
        out.append(f"【质量提示】{profile['quality_warning']}")
    gc = profile.get("genre_craft") or []
    if gc:
        out.append("【体裁专属译法（换一种类型不适用）】")
        for r in gc[:8]:
            out.append(f"- {r.get('trigger','')} -> {r.get('operation','')} | 避开直译: {r.get('literal_pitfall','')}")
    uc = profile.get("universal_craft") or []
    if uc:
        out.append("【跨类型通用技法】")
        for r in uc[:4]:
            out.append(f"- {r.get('trigger','')} -> {r.get('operation','')} | 避开直译: {r.get('literal_pitfall','')}")
    ex = profile.get("exemplars") or []
    if ex:
        out.append("【黄金双语对照范例】")
        for e in ex[:6]:
            out.append(f"- 原文: {e.get('source','')}\n  ❌直译腔: {e.get('literal_pitfall','')}\n  ✅本书译法: {e.get('target','')}\n  要点: {e.get('note','')}")
    av = profile.get("avoid") or []
    if av:
        out.append("【避免做法】")
        for a in av[:6]:
            out.append(f"- {a}")
    return "\n".join(out)
